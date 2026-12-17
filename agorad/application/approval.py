"""agorad.application.approval — v4 ApprovalService（Req: F363，P2C-3）。

规则全录 docs/reqs/entries/F363.md：公开写走 OperationService（幂等
canonical＋CAS）；reply 两段 UoW（approval_reply CAS→resolving＋
attempted / approval_settle 派生 op id→终态＋requester 消息同事务，
UoW1 崩溃同 op 重试经 resolving 预读直续）。spec 原文入 canonical，
normalize（剥下划线键＋AGORA_APPROVAL 前缀）仅 check/execute 比较、diff
只回键名。消息 task channel/APPROVAL、from=system-agorad、wake=True，
仅持久化零 inject/outbox（通知归 Task4）。deadline 首次 mutate 计算。
幂等唯一靠 operation_id；scope＝visible_task_ids＋requester 独立分支。
"""
import dataclasses
import json
import re
import secrets
import time
from typing import Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.domain import FROZEN_TASK_STATES
from agorad.model import Role, can_reply_approval
from agorad.model.approval import Approval, ApprovalState, transition_approval

__all__ = ["ApprovalService", "ApprovalStore", "approval_to_data",
           "data_to_approval"]

_SYSTEM = "system-agorad"          # 系统消息/结算 principal（同 registry）
_MAX_TIMEOUT_MS = 86_400_000       # timeout_ms 上限＝24h
_SPEC_MAX_CHARS = 2000             # spec 序列化上限（命令面防膨胀）
_SPEC_MAX_DEPTH = 64               # spec 嵌套深度上限（防 RecursionError）
_SPEC_ENV = "AGORA_APPROVAL"       # bash 命令前缀形态的批准引用
_CASCADE_BATCH = 32                # cascade 首批/续扫单批上限（F364）
_APPROVAL_STATES = ("pending", "resolving", "approved", "rejected",
                    "rejected_sibling", "expired", "expired_sibling",
                    "orphaned", "cancelled", "executed")
_TASK_TERMINAL = FROZEN_TASK_STATES  # 门端追认收编（F362/F364 既有字面量，Req: F365）


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class _Fail(Exception):
    """mutate 内拒绝壳：frozen ApiError 不可穿 contextlib CM（同 task）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class ApprovalStore(Protocol):
    """approval 持久化最小面（真实存储同形子集，实例注入）。"""

    def uow(self): ...
    def get_approval_v4(self, approval_id): ...
    def approvals_v4_all(self): ...
    def put_approval_v4(self, data) -> dict: ...
    def get_task_v4(self, task_id): ...
    def get_message_v4(self, message_id): ...
    def put_message_v4(self, data) -> dict: ...


def approval_to_data(a: Approval) -> dict:
    """Approval → store dict（version=0 待 store 派号；state 取 value）。"""
    d = dataclasses.asdict(a)
    d["state"] = a.state.value
    d["version"] = 0
    return d


def data_to_approval(d: dict) -> Approval:
    """store dict → Approval。"""
    return Approval(
        id=d["id"], task_id=d["task_id"],
        requester_principal_id=d["requester_principal_id"],
        question=d["question"], state=ApprovalState(d["state"]),
        deadline_at_ms=d["deadline_at_ms"], spec=d["spec"],
        attempted_decision=d.get("attempted_decision"),
        resolved_at_ms=d.get("resolved_at_ms"), metadata=d["metadata"],
        version=d["version"], create_operation_id=d["create_operation_id"],
        created_at_ms=d["created_at_ms"], updated_at_ms=d["updated_at_ms"])


# ---- spec 绑定规范化单源（v3 同规平移；normalize 仅 check/execute 比较
# 用——安全绑定非兼容层）----

def _spec_values_ok(v, depth=0):
    """JSON 标量/容器递归判：str 键、字符串 isprintable、深度 ≤64
    （深嵌套/环状 fail-closed 返 False，不裸 RecursionError）。"""
    if depth > _SPEC_MAX_DEPTH:
        return False
    if isinstance(v, str):
        return v.isprintable()
    if isinstance(v, list):
        return all(_spec_values_ok(x, depth + 1) for x in v)
    if isinstance(v, dict):
        return all(isinstance(k, str)
                   and _spec_values_ok(x, depth + 1) for k, x in v.items())
    return v is None or isinstance(v, (int, float, bool))


def _valid_spec(spec):
    """None（不带）或严格 {tool: 非空 str, input: dict}；字符串可打印递归
    ＋JSON 严格序列化 ≤2000（NaN/inf fail-closed）；原文存审计不规范化。"""
    if spec is None:
        return None
    if not isinstance(spec, dict) or set(spec) != {"tool", "input"}:
        raise _invalid("spec 须 None 或严格 {tool, input}")
    if not isinstance(spec["tool"], str) or not spec["tool"]:
        raise _invalid("spec.tool 须非空 str")
    if not isinstance(spec["input"], dict):
        raise _invalid("spec.input 须 dict")
    if not _spec_values_ok(spec["input"]):
        raise _invalid("spec 字符串值须可打印（无控制字符）")
    try:
        raw = json.dumps(spec, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as e:
        raise _invalid(f"spec 不可 JSON 序列化: {e}") from None
    if len(raw) > _SPEC_MAX_CHARS:
        raise _invalid(f"spec 序列化超 {_SPEC_MAX_CHARS} 字符上限")
    return spec


def _strip_approval_env(cmd):
    """剥命令前缀的 AGORA_APPROVAL= 赋值（含引号形态），按段逐段。"""
    out = []
    for chunk in re.split(r"(&&|\|\||;|\|)", cmd):
        if chunk in ("&&", "||", ";", "|"):
            out.append(chunk)
            continue
        out.append(re.sub(
            r"(^|\n)[ \t]*" + _SPEC_ENV
            + r"=(?:\"[^\"]*\"|'[^']*'|\S+)[ \t]*",
            r"\1", chunk))
    return "".join(out)


def _norm_spec(spec):
    """剥 input 的 _-前缀键＋命令前缀引用赋值；无空白折叠/分隔符重排
    （字面精确：引号内空白差异即不匹配）；非 {tool,input} 形→None。"""
    if not isinstance(spec, dict):
        return None
    tool, inp = spec.get("tool"), spec.get("input")
    if not isinstance(tool, str) or not isinstance(inp, dict):
        return None
    clean = {k: v for k, v in inp.items() if not k.startswith("_")}
    if isinstance(clean.get("command"), str):
        clean["command"] = _strip_approval_env(clean["command"]).strip()
    return {"tool": tool, "input": clean}


def _canon_spec(spec):
    """canonical JSON（sort_keys＋紧分隔）：1 vs 1.0、true vs 1 在此分野。"""
    return json.dumps(spec, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def _spec_diff(stored, incoming, task_binding):
    """失配对照只回键名不回值（防探针收割登记原文）；任一面非归一化形
    或任务不绑定降级 reason。"""
    if stored is None:
        return {"reason": "registered_spec_missing"}
    if incoming is None:
        return {"reason": "incoming_spec_malformed"}
    if not task_binding:
        return {"reason": "task_mismatch"}
    sk, ik = set(stored["input"]), set(incoming["input"])
    return {"tool_registered": stored["tool"],
            "tool_incoming": incoming["tool"],
            "keys_registered": sorted(sk),
            "keys_incoming": sorted(ik),
            "value_diff_keys": sorted(
                k for k in sk & ik
                if _canon_spec(stored["input"][k])
                != _canon_spec(incoming["input"][k]))}


def _outcome_body(aid, line, reason):
    """回流消息体：首行恒含 approval id（不复制 spec 防泄漏）。"""
    body = f"[agora] approval {aid} {line}"
    if reason:
        body += f"\nreason: {reason}"
    return body


def _transition_row(store, row, to, now, attempted=None):
    """模型迁移＋put 落账（模块级——workflow/cascade 复用）；非法迁移壳
    转 _Fail 回滚零账。"""
    try:
        a = transition_approval(data_to_approval(row), to, now,
                                attempted_decision=attempted)
    except ApiError as err:
        raise _Fail(err) from None
    return store.put_approval_v4(approval_to_data(a))


def _put_message(store, aid, task_id, to_principal, body, now) -> str:
    """同 mutate 直写 task channel/APPROVAL 消息（模块级复用面）。"""
    mid = "msg-" + secrets.token_hex(8)
    if store.get_message_v4(mid) is not None:  # 撞既有 fail-closed
        raise _Fail(ApiError(code="conflict",
                             message=f"approval {aid} message id 撞既有: "
                                     f"{mid}"))
    store.put_message_v4({
        "id": mid, "sequence": 0, "channel": "task", "kind": "approval",
        "task_id": task_id, "repo": None, "from_principal_id": _SYSTEM,
        "to_principal_id": to_principal, "body": body, "tag": None,
        "created_at_ms": now, "wake": True})
    return mid


def fold_cascade_first_batch(store, a, now):
    """F364 sibling 级联折叠：primary 终态（rejected/expired）同一次 put
    折叠 cascade metadata＋首批 ≤_CASCADE_BATCH 兄弟迁移＋兄弟消息（同
    mutate 同事务）。成员集＝当时全部同 requester_principal pending 兄弟
    id 排序列表——从此冻结，终态后新建请求绝不入列；冻结时 resolving/
    后续 requeue 者不追加（F364 明示边界）。返回折叠后的 primary 模型
    （调用方单次 put）。"""
    sib = (ApprovalState.REJECTED_SIBLING
           if a.state is ApprovalState.REJECTED
           else ApprovalState.EXPIRED_SIBLING)
    members = sorted(r["id"] for r in store.approvals_v4_all()
                     if r["id"] != a.id
                     and r["requester_principal_id"]
                     == a.requester_principal_id
                     and r["state"] == "pending")
    batch = members[:_CASCADE_BATCH]
    for sid in batch:
        srow = store.get_approval_v4(sid)
        if srow is None or srow["state"] != "pending":
            continue  # 窗内漂移防御（同 UoW 读一致，理论不可达）
        _transition_row(store, srow, sib, now)
        _put_message(store, sid, srow["task_id"],
                     srow["requester_principal_id"],
                     _outcome_body(sid, sib.value, None), now)
    return dataclasses.replace(a, metadata={
        **a.metadata, "cascade_member_ids": members,
        "cascade_cursor": batch[-1] if batch else None,
        "cascade_pending": len(members) > len(batch)})


class ApprovalService:
    """approval 创建/裁决/取消/绑定判定/执行入口（公开写经
    OperationService；check/get/list 只读零 operation）。"""

    def __init__(self, store: ApprovalStore, operations: OperationService, *,
                 tasks, clock=None):
        """tasks＝TaskService 注入（scope 复用 visible_task_ids 单源）。"""
        self._store = store
        self._operations = operations
        self._tasks = tasks
        self._clock = clock or (lambda: int(time.time() * 1000))

    # ---- 共用小闸（同 timer 服务款）----

    @staticmethod
    def _role(role):
        if isinstance(role, Role):
            return role
        try:
            return Role(role)
        except ValueError:
            raise _invalid(f"未知 role: {role!r}") from None

    @staticmethod
    def _seg(principal_id, name="principal_id"):
        if not isinstance(principal_id, str) or not principal_id:
            raise _invalid(f"{name} 须非空 str")
        return principal_id

    @staticmethod
    def _op_id(operation_id):
        if not isinstance(operation_id, str) or not operation_id \
                or ":" in operation_id:
            # ':' 禁入——store operation ident 段保留分隔符（单射不变量）
            raise _invalid("operation_id 须非空 str 且不含 ':'")
        return operation_id

    @staticmethod
    def _int_version(expected_version):
        if type(expected_version) is not int:
            raise _invalid("expected_version 须 int（bool 拒）")
        return expected_version

    @staticmethod
    def _reason(reason):
        if reason is not None and (not isinstance(reason, str)
                                   or not 1 <= len(reason) <= 2000
                                   or not reason.isprintable()):
            raise _invalid("reason 须 1..2000 可打印 str 或缺省")
        return reason

    @staticmethod
    def _drift_fail(approval_id, row, note=""):
        raise _Fail(ApiError(  # 窗内漂移 fail-closed 回滚零账
            code="state_conflict",
            message=f"approval {approval_id} 窗内漂移: {row['state']}{note}"
                    "——回滚零账可重试"))

    def _recheck(self, perm):
        """UoW 复核权限/模型不变量：壳转真 ApiError（回滚零账）。"""
        try:
            perm()
        except ApiError as err:
            raise _Fail(err) from None

    def _transition_row(self, row, to, now, attempted=None):
        """模型迁移＋put 落账；非法迁移壳转真 ApiError 回滚零账。"""
        return _transition_row(self._store, row, to, now, attempted)

    def _put_message(self, aid, task_id, to_principal, body, now) -> str:
        """同 mutate 直写 task channel/APPROVAL 消息（仅持久化；
        inject/outbox 统一归 Task4 ApprovalWorkflow）。"""
        return _put_message(self._store, aid, task_id, to_principal, body,
                            now)

    # ---- request（Req: F363 创建规则）----

    def request(self, actor_principal_id, actor_role, task_id, question, *,
                reason=None, timeout_ms=1_800_000, spec=None,
                operation_id) -> dict:
        """建 pending approval：形状检查在 execute 前（零 operation）；
        deadline 首次 mutate 计算（重放不重算、异载荷
        idempotency_conflict）；同 mutate 直写 APPROVAL 消息给 task
        当前 owner（首行含 approval id、不复制 spec）。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        if not isinstance(question, str) \
                or not 1 <= len(question) <= 256 \
                or not question.isprintable():
            raise _invalid("question 须 1..256 可打印非空 str")
        self._reason(reason)
        if type(timeout_ms) is not int or not 1 <= timeout_ms \
                <= _MAX_TIMEOUT_MS:
            raise _invalid(
                f"timeout_ms 须 int 1..{_MAX_TIMEOUT_MS} 毫秒（bool 拒）")
        _valid_spec(spec)
        task = self._store.get_task_v4(task_id)
        if task is None:
            raise ApiError(code="not_found",
                           message=f"task 不存在: {task_id}")
        self._request_perm(actor, role, task)  # 预读权限闸（mutate 内复核）
        payload = {"task_id": task_id, "question": question, "reason": reason,
                   "timeout_ms": timeout_ms, "spec": spec}
        try:
            out = self._operations.execute(
                action="approval_create", principal_id=actor,
                operation_id=operation_id, payload=payload,
                expected_version=None, current_version=lambda: None,
                mutate=lambda: self._request_mutate(actor, role, task_id,
                                                    question, reason,
                                                    timeout_ms, spec,
                                                    operation_id))
        except _Fail as f:  # mutate 内拒绝：壳转真 ApiError（事务已回滚）
            raise f.err from None
        return out.result

    @staticmethod
    def _request_perm(actor, role, task):
        """root／task owner dispatcher／worker assignee 或直接 own。"""
        if role is Role.ROOT:
            return
        if role is Role.DISPATCHER:
            if task["owner_principal_id"] == actor:
                return
        elif task.get("assignee_principal_id") == actor \
                or task["owner_principal_id"] == actor:
            return
        raise ApiError(code="unauthorized",
                       message=f"task {task['id']} 对 {actor} 不可建 "
                               f"approval")  # 非 root/owner/assignee

    def _request_mutate(self, actor, role, task_id, question, reason,
                        timeout_ms, spec, operation_id):
        task = self._store.get_task_v4(task_id)
        if task is None or task["state"] in _TASK_TERMINAL \
                or not task.get("owner_principal_id"):
            raise _Fail(ApiError(
                code="state_conflict",
                message=f"task {task_id} 终态/缺席/无 owner——不可建 "
                        f"approval"))
        try:  # UoW 复核权限（窗内漂移 fail-closed）
            self._request_perm(actor, role, task)
        except ApiError as err:
            raise _Fail(err) from None
        now = self._clock()
        deadline = now + timeout_ms  # 首次 mutate 计算——重放不重算
        aid = "ap-" + secrets.token_hex(8)
        if self._store.get_approval_v4(aid) is not None:  # 撞既有 fail-closed
            raise _Fail(ApiError(code="conflict",
                                 message=f"approval id 撞既有: {aid}"))
        a = Approval(id=aid, task_id=task_id, requester_principal_id=actor,
                     question=question, state=ApprovalState.PENDING,
                     deadline_at_ms=deadline, spec=spec,
                     attempted_decision=None, resolved_at_ms=None,
                     metadata={}, version=0,
                     create_operation_id=operation_id,
                     created_at_ms=now, updated_at_ms=now)
        row = self._store.put_approval_v4(approval_to_data(a))
        ask = f"[agora] approval {aid} requires decision\nquestion: " \
              f"{question}"
        if reason:
            ask += f"\nreason: {reason}"
        mid = self._put_message(aid, task_id, task["owner_principal_id"],
                                ask, now)
        return {**row, "message_id": mid}

    # ---- 读取（get/list 与 scope＋requester 独立分支）----

    def _visible(self, actor, role, row) -> bool:
        if role is Role.ROOT:
            return True
        if row["requester_principal_id"] == actor:
            return True  # 独立 requester 分支——被改派/换号后仍可读自建
        vis = self._tasks.visible_task_ids(actor, role)
        return vis is None or row["task_id"] in vis

    def get(self, actor_principal_id, actor_role, approval_id) -> dict | None:
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        if not isinstance(approval_id, str) or not approval_id:
            raise _invalid("approval_id 须非空 str")
        row = self._store.get_approval_v4(approval_id)
        if row is None or not self._visible(actor, role, row):
            return None  # 缺席/foreign 同形 null
        return row

    def list(self, actor_principal_id, actor_role, *, task_id=None,
             state=None, page_token=None, limit=20) -> dict:
        """scope 过滤→task_id/state 过滤→(created_at_ms,id) 升序→keyset
        分页（"<created_at_ms>:<id>"）；默认含终态历史，分页不饥饿。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        if task_id is not None and (not isinstance(task_id, str)
                                    or not task_id):
            raise _invalid("task_id 须非空 str 或缺省")
        if state is not None and state not in _APPROVAL_STATES:
            raise _invalid(f"state 非法: {state!r}（可选: "
                           f"{'|'.join(_APPROVAL_STATES)}）")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise _invalid("limit 须 int 1..50（bool 拒）")
        start = self._parse_token(page_token)
        rows = [r for r in self._store.approvals_v4_all()
                if self._visible(actor, role, r)
                and (task_id is None or r["task_id"] == task_id)
                and (state is None or r["state"] == state)]
        rows.sort(key=lambda r: (r["created_at_ms"], r["id"]))
        if start is not None:  # keyset：严格排在 token (created,id) 之后
            rows = [r for r in rows if (r["created_at_ms"], r["id"]) > start]
        page = rows[:limit]
        return {"items": page,
                "next_page_token": (f"{page[-1]['created_at_ms']}:"
                                    f"{page[-1]['id']}"
                                    if len(rows) > limit else None)}

    @staticmethod
    def _parse_token(page_token):
        if page_token is None:
            return None
        if not isinstance(page_token, str):
            raise _invalid('page_token 须 "<created_at_ms>:<id>" 二元组串')
        created, sep, aid = page_token.partition(":")
        # 自家产 token 宽松收；长度上界免依赖 CPython int 位限
        if not sep or not aid or ":" in aid \
                or not re.fullmatch(r"[0-9]{1,18}", created):
            raise _invalid('page_token 须 "<created_at_ms>:<id>" 二元组串')
        return (int(created), aid)

    # ---- reply（两段 UoW 与恢复分支）----

    def reply(self, actor_principal_id, actor_role, approval_id,
              expected_version, decision, reason, operation_id) -> dict:
        """入口预读：terminal 同 decision 返当前（零 operation 零写）、异
        decision 或其余终态 state_conflict；resolving 且 attempted==本次
        decision 跳过 UoW1 直续 settle（崩溃恢复，与 resume_reply 单源），
        异/缺 attempted state_conflict（缺 attempted 对账归 resume/
        Task4 requeue）；pending 才两段 UoW。UoW2 settle 派生 op id、
        canonical 仅 approval_id/decision（去 reason——异 reason 恢复
        重放首结果不冲突），reason 从 metadata 首写者取。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if decision not in ("approve", "reject"):
            raise _invalid(f"decision 须 approve|reject: {decision!r}")
        self._reason(reason)
        if not isinstance(approval_id, str) or not approval_id:
            raise _invalid("approval_id 须非空 str")
        row = self._store.get_approval_v4(approval_id)
        if row is None:
            raise ApiError(code="not_found",
                           message=f"approval 不存在: {approval_id}")
        self._reply_perm(actor, role, row)  # worker 即使 nested owner 永拒
        outcome = "approved" if decision == "approve" else "rejected"
        st = row["state"]
        if st in ("approved", "rejected"):
            if st == outcome:  # terminal 同 decision：零 operation 零写
                return row
            raise ApiError(code="state_conflict",
                           message=f"approval {approval_id} 已终态 {st}——"
                                   f"decision {decision} 冲突",
                           details={"state": st})  # 异 decision
        if st == "resolving" and row.get("attempted_decision") != outcome:
            raise ApiError(
                code="state_conflict",
                message=f"approval {approval_id} resolving attempted="
                        f"{row.get('attempted_decision')!r}——decision "
                        f"{decision} 冲突", details={"state": st})
        if st not in ("pending", "resolving"):  # 其余终态不可裁决
            raise ApiError(
                code="state_conflict",
                message=f"approval {approval_id} 非法起始态: {st}",
                details={"state": st})
        try:
            if st == "pending":  # UoW1：CAS＋重读 pending→resolving
                self._operations.execute(
                    action="approval_reply", principal_id=actor,
                    operation_id=operation_id,
                    payload={"approval_id": approval_id,
                             "decision": decision, "reason": reason,
                             "expected_version": expected_version},
                    expected_version=expected_version,
                    current_version=lambda: self._store.get_approval_v4(
                        approval_id)["version"],
                    mutate=lambda: self._reply_uow1_mutate(
                        actor, role, approval_id, outcome, reason))
        except _Fail as f:  # 窗内漂移（CAS 失守面）：壳转真 ApiError
            raise f.err from None
        return self._settle_execute(approval_id, decision).result

    def _settle_execute(self, approval_id, decision):
        """UoW2 单源（reply/resume 共用）：settle 派生 op id——恰一消息、
        同 op 重放零重复；canonical 仅 approval_id/decision（approve|
        reject 词汇）、不含 reason/expected_version=None。"""
        try:
            return self._operations.execute(
                action="approval_settle", principal_id=_SYSTEM,
                operation_id=f"approval-settle-{approval_id}",
                payload={"approval_id": approval_id, "decision": decision},
                expected_version=None, current_version=lambda: None,
                mutate=lambda: self._settle_mutate(
                    approval_id,
                    "approved" if decision == "approve" else "rejected"))
        except _Fail as f:
            raise f.err from None

    def _reply_perm(self, actor, role, row):
        """仅 root 或 task 当前 owner dispatcher（can_reply_approval 单源
        ——worker 即使 nested owner 永拒）。"""
        task = self._store.get_task_v4(row["task_id"])
        owner = task["owner_principal_id"] if task is not None else None
        if can_reply_approval(actor, role, owner):
            return
        raise ApiError(
            code="unauthorized",
            message=f"approval {row['id']} 仅 root/task 当前 owner "
                    f"dispatcher 可裁决")

    def _reply_uow1_mutate(self, actor, role, approval_id, outcome, reason):
        row = self._store.get_approval_v4(approval_id)
        if row["state"] != "pending":
            self._drift_fail(approval_id, row)
        self._recheck(lambda: self._reply_perm(actor, role, row))
        now = self._clock()
        a = data_to_approval(row)
        a = dataclasses.replace(  # attempted_decision 与 reason 同账（F364）
            a, metadata={**a.metadata, "attempted_reason": reason})
        a = transition_approval(a, ApprovalState.RESOLVING, now,
                                attempted_decision=outcome)
        return self._store.put_approval_v4(approval_to_data(a))

    def _settle_mutate(self, approval_id, outcome):
        row = self._store.get_approval_v4(approval_id)
        if row["state"] != "resolving" \
                or row.get("attempted_decision") != outcome:
            self._drift_fail(approval_id, row,
                             f" attempted={row.get('attempted_decision')!r}")
        now = self._clock()
        a = data_to_approval(row)
        a = transition_approval(a, ApprovalState(outcome), now,
                                attempted_decision=outcome)
        if outcome == "rejected":  # sibling 首批 ≤32 同 UoW（F364）
            a = fold_cascade_first_batch(self._store, a, now)
        stored = self._store.put_approval_v4(approval_to_data(a))
        reason = (row.get("metadata") or {}).get("attempted_reason")
        self._put_message(  # 同事务写 requester 回流消息
            approval_id, row["task_id"], row["requester_principal_id"],
            _outcome_body(approval_id, outcome, reason), now)
        return stored

    # ---- resume_reply（内部系统面——F364 恢复单源/sweep 对账入口）----

    def resume_reply(self, approval_id) -> dict:
        """resolving 恢复单源：attempted∈approved/rejected 续同一 settle
        （重放首结果）；attempted 缺席→requeue 回 pending（显式清
        attempted，op id 带 version）；其余 attempted 值＝毒行
        manual_review 不自动决；非 resolving skipped。返回分桶形供
        sweep 计数。"""
        if not isinstance(approval_id, str) or not approval_id:
            raise _invalid("approval_id 须非空 str")
        row = self._store.get_approval_v4(approval_id)
        if row is None:
            raise ApiError(code="not_found",
                           message=f"approval 不存在: {approval_id}")
        if row["state"] != "resolving":
            return {"approval_id": approval_id, "skipped": True,
                    "reason": f"state:{row['state']}"}
        attempted = row.get("attempted_decision")
        if attempted in ("approved", "rejected"):
            out = self._settle_execute(
                approval_id,
                "approve" if attempted == "approved" else "reject")
            return {"approval_id": approval_id, "state": attempted,
                    "resumed": True, "replayed": out.replayed}
        if attempted is None:
            try:
                out = self._operations.execute(
                    action="approval_requeue", principal_id=_SYSTEM,
                    operation_id=f"approval-requeue-{approval_id}"
                                 f"-v{row['version']}",
                    payload={"approval_id": approval_id},
                    expected_version=None, current_version=lambda: None,
                    mutate=lambda: self._requeue_mutate(approval_id))
            except _Fail as f:  # 窗内漂移：壳转真 ApiError（同 settle）
                raise f.err from None
            return {"approval_id": approval_id, "state": "pending",
                    "requeued": True, "replayed": out.replayed}
        return {"approval_id": approval_id, "manual_review": True,
                "detail": f"attempted={attempted!r}"}  # 毒行不自动决

    def _requeue_mutate(self, approval_id):
        row = self._store.get_approval_v4(approval_id)
        if row["state"] != "resolving" \
                or row.get("attempted_decision") is not None:
            self._drift_fail(approval_id, row)
        now = self._clock()
        a = transition_approval(data_to_approval(row),
                                ApprovalState.PENDING, now)
        # transition 的 attempted=None＝保持原值——须显式 replace 清空
        a = dataclasses.replace(a, attempted_decision=None)
        return self._store.put_approval_v4(approval_to_data(a))

    # ---- cancel（pending CAS；cancelled 幂等）----

    def cancel(self, actor_principal_id, actor_role, approval_id,
               expected_version, operation_id) -> dict:
        """cancelled 直接返当前资源（零 operation 零写）；resolving/其余
        终态 state_conflict 零 operation；pending 才 approval_cancel
        （payload 含 approval_id，expected_version CAS，mutate 重读）。
        requester 分支独立于 task scope——换号/被改派后仍可。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(approval_id, str) or not approval_id:
            raise _invalid("approval_id 须非空 str")
        row = self._store.get_approval_v4(approval_id)
        if row is None:
            raise ApiError(code="not_found",
                           message=f"approval 不存在: {approval_id}")
        self._cancel_perm(actor, role, row)
        if row["state"] == "cancelled":  # 目标态幂等：零 operation 零写
            return row
        if row["state"] != "pending":
            raise ApiError(
                code="state_conflict",
                message=f"approval {approval_id} 非法起始态: "
                        f"{row['state']}——仅 pending 可取消",
                details={"state": row["state"]})
        try:
            out = self._operations.execute(
                action="approval_cancel", principal_id=actor,
                operation_id=operation_id,
                payload={"approval_id": approval_id},
                expected_version=expected_version,
                current_version=lambda: self._store.get_approval_v4(
                    approval_id)["version"],
                mutate=lambda: self._cancel_mutate(actor, role,
                                                   approval_id))
        except _Fail as f:
            raise f.err from None
        return out.result

    def _cancel_perm(self, actor, role, row):
        """root／task 当前 owner dispatcher／requester（独立于 scope）。"""
        if role is Role.ROOT:
            return
        if role is Role.DISPATCHER:
            task = self._store.get_task_v4(row["task_id"])
            if task is not None and task["owner_principal_id"] == actor:
                return
        if row["requester_principal_id"] == actor:
            return
        raise ApiError(
            code="unauthorized",
            message=f"approval {row['id']} 仅 root/task owner/requester "
                    f"可取消")

    def _cancel_mutate(self, actor, role, approval_id):
        row = self._store.get_approval_v4(approval_id)
        if row["state"] != "pending":
            self._drift_fail(approval_id, row)
        self._recheck(lambda: self._cancel_perm(actor, role, row))
        now = self._clock()
        stored = self._transition_row(row, ApprovalState.CANCELLED, now)
        self._put_message(approval_id, row["task_id"],
                          row["requester_principal_id"],
                          _outcome_body(approval_id, "cancelled", None),
                          now)
        return stored

    # ---- check（只读绑定判定；Req: F365 可选 actor scoped） ----

    def check(self, approval_id, task_id, spec, *,
              actor_principal_id=None, actor_role=None) -> dict:
        """只读零 operation 零写：normalize 双面同规＋canonical JSON
        sort_keys 精确比较；match＝task 绑定∧spec 相等；allowed＝approved
        且 match（executed 后恒 False）；失配附键名级 diff，值不回传。
        提供 actor（HTTP/MCP 传输面强制）时复用 get/list 可见性——
        foreign 与缺席同形 not_found（不形成已认证无 scope 裸探针面）；
        缺省内部调用保持原语义（无 scope 判定）。"""
        if not isinstance(approval_id, str) or not approval_id:
            raise ApiError(code="not_found", message="approval 不存在")
        row = self._store.get_approval_v4(approval_id)
        if actor_principal_id is None:  # 内部调用：无 scope 判定
            if row is None:
                raise ApiError(code="not_found",
                               message=f"approval 不存在: {approval_id}")
        elif row is None or not self._visible(  # 传输面：复用 get/list 可见性
                self._seg(actor_principal_id), self._role(actor_role), row):
            raise ApiError(code="not_found",
                           message=f"approval 不存在: {approval_id}")
        stored = _norm_spec(row["spec"])
        try:
            incoming = _norm_spec(spec)
            if incoming is not None \
                    and not _spec_values_ok(incoming["input"]):
                incoming = None  # 错形/深嵌套/环状 fail-closed→malformed
        except (AttributeError, TypeError, ValueError):
            incoming = None  # 非 str 键等毒形不裸崩（同形降级 malformed）
        bound = row["task_id"] == task_id
        match = (stored is not None and incoming is not None and bound
                 and _canon_spec(stored) == _canon_spec(incoming))
        out = {"approval": row["id"], "state": row["state"],
               "task": row["task_id"], "match": match,
               "allowed": row["state"] == "approved" and match}
        if not match:
            out["detail"] = _spec_diff(stored, incoming, task_binding=bound)
        return out

    # ---- execute（非 requester 携原 spec 闭环执行）----

    def execute(self, actor_principal_id, actor_role, approval_id,
                expected_version, task_id, spec, operation_id) -> dict:
        """仅 root/task 当前 owner dispatcher 且非 requester（requester
        即使 root/owner 也 unauthorized，worker 永拒）；探针先行（同 op
        重放返首结果而非 state_conflict）；state 非 approved→
        state_conflict 零 operation；approved 但 spec/task 不符→零写
        executed=false；精确匹配→executed＋requester outcome 消息同事务。
        """
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(approval_id, str) or not approval_id:
            raise _invalid("approval_id 须非空 str")
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        _valid_spec(spec)
        payload = {"approval_id": approval_id, "task_id": task_id,
                   "spec": spec, "expected_version": expected_version}
        probe = self._operations.replay(  # 同 op 重放例外：探针先行
            action="approval_execute", principal_id=actor,
            operation_id=operation_id, payload=payload,
            expected_version=expected_version)
        if probe is not None:
            return probe.result
        row = self._store.get_approval_v4(approval_id)
        if row is None:
            raise ApiError(code="not_found",
                           message=f"approval 不存在: {approval_id}")
        self._execute_perm(actor, role, row)
        if row["state"] != "approved":  # state_conflict 零 operation
            raise ApiError(
                code="state_conflict",
                message=f"approval {approval_id} 非法起始态: "
                        f"{row['state']}——仅 approved 可执行",
                details={"state": row["state"]})
        stored = _norm_spec(row["spec"])
        incoming = _norm_spec(spec)
        match = (stored is not None and incoming is not None
                 and row["task_id"] == task_id
                 and _canon_spec(stored) == _canon_spec(incoming))
        if not match:  # spec/task 不符：零写零 operation executed=false
            return {"approval": row, "match": False, "executed": False}
        try:
            out = self._operations.execute(
                action="approval_execute", principal_id=actor,
                operation_id=operation_id, payload=payload,
                expected_version=expected_version,
                current_version=lambda: self._store.get_approval_v4(
                    approval_id)["version"],
                mutate=lambda: self._execute_mutate(actor, role,
                                                    approval_id, task_id))
        except _Fail as f:
            raise f.err from None
        return out.result

    def _execute_perm(self, actor, role, row):
        """仅 root/task 当前 owner dispatcher 且非 requester——requester
        即使 root/owner 也拒，worker 永拒。"""
        if role is Role.WORKER:
            raise ApiError(code="unauthorized",
                           message="worker 不可执行 approval")
        if actor == row["requester_principal_id"]:
            raise ApiError(
                code="unauthorized",
                message=f"approval {row['id']} requester 不可自执行")
        if role is Role.ROOT:
            return
        task = self._store.get_task_v4(row["task_id"])
        if task is not None and task["owner_principal_id"] == actor:
            return
        raise ApiError(
            code="unauthorized",
            message=f"approval {row['id']} 仅 root/task 当前 owner "
                    f"dispatcher 可执行")

    def _execute_mutate(self, actor, role, approval_id, task_id):
        row = self._store.get_approval_v4(approval_id)
        if row["state"] != "approved" or row["task_id"] != task_id:
            self._drift_fail(approval_id, row)
        self._recheck(lambda: self._execute_perm(actor, role, row))
        now = self._clock()
        stored = self._transition_row(row, ApprovalState.EXECUTED, now)
        self._put_message(  # 同事务写 requester outcome 消息
            approval_id, row["task_id"], row["requester_principal_id"],
            _outcome_body(approval_id, f"executed by {actor}", None), now)
        return {"approval": stored, "match": True, "executed": True}
