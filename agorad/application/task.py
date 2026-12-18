"""agorad.application.task — v4 TaskService（Req: F328）。

创建/读取/更新/内部 assign_for_dispatch 与 ownership 三级可见面；规则全录
docs/reqs/entries/F328.md。存储经 TaskStore Protocol 注入（真实存储同形
子集），公开写全走 OperationService（幂等 canonical＋版本 CAS）；req_id
auto 以 create_operation_id==operation_id 的既有任务为 canonical 锚点保证
重放稳定。v4 in_gate 由构造注入 gate_state 判定（装配侧传 gate.in_gate），
env_active_seconds_ago 恒 None；completion_result 由 CompletionWorkflow
accept 面写入（Req: F355），本服务只读投影。F357 起 waiting_on 由本服务
wait 面权威写入，external 交付确认 deliver/reverify/wait/nudge/escalate
入口亦在本服务（详见 docs/reqs/entries/F357.md）。
显式 start/cancel（Req: F330）：start 仅 assignee worker；cancel
root/owner——busy 由 WorkerBusy、门内 in_gate 由 GateState Protocol 构造
注入（均缺省 False），门内 done 置 cancel_state=queued（replace 直构）。
统一投影拆分（Req: F331）：TaskProjection 移至 application.task_projection
（本模块 re-export 同一对象保旧 import 面）；list 五视图（＋marks）经
classify 单源注入 worker_busy/gate_state；history/diff 走真实
task_v4_versions/task_v4_at_version 快照（分页/脱敏/只读零 operation）。
"""
import dataclasses
import difflib
import json
import os
import re
import secrets
import shlex
import threading
import time
import weakref
from typing import Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.application.read_model import (
    IN_FLIGHT,
    keyset_slice,
    page_token_for,
    parse_page_token,
    parse_sort,
    peer_row,
    sort_rows,
    view_keys,
    worker_env_map,
)
from agorad.application.task_projection import DEFAULT_REVIEW, TaskProjection, redact
from agorad.model import (
    Role,
    TaskCreateSpec,
    TaskResource,
    TaskState,
    can_update_field,
    transition_task,
    validate_after,
)

__all__ = ["GateState", "TaskProjection", "TaskService", "TaskStore",
           "WorkerBusy", "resolve_waiters", "task_lock"]

_REQ_ID_RE = re.compile(r"F\d+")
_MODEL_RE = re.compile(r"[^/]+/[^/]+")
_VIEWS = ("summary", "detail", "board", "diagnostic", "marks")
_HARNESSES = frozenset({"opencode", "dsh", "pi"})
_DELIVERABLES = frozenset({"managed", "external_branch", "out_of_band"})
_EXECUTION_KEYS = frozenset(
    {"model", "after", "req_id", "project_dir", "harness", "parent_task_id"})
_VERIFY_KEYS = frozenset(
    {"cmd", "review_cmd", "verify_base_exempt", "timeout_ms"})
_DELIVERY_KEYS = frozenset({"deliverable", "target_branch"})
# worker 建单显式覆盖即拒（F328 逐字清单：project_dir/target_branch/model/
# deliverable/verify_base_exempt/review_cmd/harness/group＋verify.timeout_ms；
# review_policy 无 spec 键位，创建恒缺省）
_WORKER_COVER_EXEC = frozenset({"model", "project_dir", "harness"})
_WORKER_COVER_VERIFY = frozenset({"verify_base_exempt", "review_cmd",
                                  "timeout_ms"})
# worker update 恒拒键位（own 亦拒）
_WORKER_UPDATE_DENIED = frozenset(
    {"verify", "verify.cmd", "verify.timeout_ms", "review_cmd",
     "review_policy"})
# worker update execution 子字段恒拒（F329；harness/parent_task_id/
# req_id 对所有角色恒不可变，单列于 _norm_update_value）
_WORKER_EXEC_DENY = frozenset({"model", "project_dir"})
_OPT_STR = ("assignee_principal_id", "project_dir", "target_branch", "model",
            "group", "harness", "req_id", "parent_task_id",
            "create_operation_id",
            "cancel_state", "cancel_reason",  # 后两个 Req: F330
            "waiting_on")  # Req: F357 受控等待

# 模块级 per-task 锁（Req: F342）：DispatchWorkflow.start／
# RecoveryWorkflow.recover／TaskService.cancel 共用一把——cancel×start×
# recover 交叉写单进程内全互斥（覆盖全部效果与 cancel 提交）；锁序
# per-task→per-run（executor 内层），禁反向。
_TASK_LOCKS = weakref.WeakValueDictionary()
_TASK_LOCKS_GUARD = threading.Lock()


def task_lock(task_id):
    """per-task 互斥锁：同 task 的 start/cancel/recover 串行。锁随持有
    者存活（with 块持强引用），无在飞使用者即回收——不随 task 数无界增长。"""
    if not isinstance(task_id, str) or not task_id:
        raise _invalid("task_id 须非空 str")
    with _TASK_LOCKS_GUARD:
        lock = _TASK_LOCKS.get(task_id)
        if lock is None:
            lock = _TASK_LOCKS[task_id] = threading.Lock()
        return lock


_SHA40 = re.compile(r"[0-9a-f]{40}\Z")  # 小写归一后的 40hex 闸
_RESOLVED_DEP = frozenset({"merged", "closed", "cancelled", "blocked"})
_SYSTEM = "system-agorad"  # 服务侧消息 from（system kind 用户不可伪造）


def _norm_sha40(value, name):
    """40hex 小写归一（deliver 的 commit/base 信任边界闸）。"""
    if not isinstance(value, str) \
            or not re.fullmatch(r"[0-9A-Fa-f]{40}", value):
        raise _invalid(f"{name} 须完整 40 位 hex")
    return value.lower()


def _notify_wait_resolved(store, task, dep_id, dep_state, now):
    """waiter 双通知（assignee＋owner，同一 recipient 至多一条）——调用方
    mutate 内直 put_message_v4（同 UoW 同事务，重放零重复；禁经
    MailboxService.create 造成嵌套 UoW，Req: F357）。"""
    body = f"受控等待解除：依赖 {dep_id} 已 {dep_state}"
    for to in dict.fromkeys((task.assignee_principal_id,
                             task.owner_principal_id)):
        if not to:
            continue
        store.put_message_v4({
            "id": "msg-" + secrets.token_hex(6), "sequence": 0,
            "channel": "task", "kind": "note", "task_id": task.id,
            "repo": None, "from_principal_id": _SYSTEM,
            "to_principal_id": to, "body": body, "tag": None,
            "created_at_ms": now, "wake": True})


def resolve_waiters(store, dep_id, dep_state, now) -> int:
    """依赖终态→清 waiting_on==dep 的 waiter（version+1＋双通知，同一
    recipient 至多一条；Req: F357 单源接线面）。仅可在既有 operation 的
    mutate 内调用（store 同 UoW 落账），禁独立 operation/UoW。"""
    n = 0
    for row in store.tasks_v4_all():
        if row.get("waiting_on") != dep_id:
            continue
        task = data_to_resource(row)
        updated = dataclasses.replace(task, waiting_on=None,
                                      version=task.version + 1,
                                      updated_at_ms=now)
        store.put_task_v4(resource_to_data(updated))
        _notify_wait_resolved(store, task, dep_id, dep_state, now)
        n += 1
    return n


def _wait_cycle(tasks, task_id, wait_on):
    """waiting_on＋after 双边环检测（显式栈纯函数，报路径；F124 v4 面）。"""
    seen, stack = {task_id}, [(wait_on, [task_id])]
    while stack:
        cur, path = stack.pop()
        if cur == task_id:
            raise _Fail(ApiError(
                code="state_conflict",
                message=f"wait: 依赖成环（{' → '.join(path + [cur])}）"
                        "——修正等待/前驱后重试"))
        if cur in seen:
            continue
        seen.add(cur)
        row = tasks.get(cur)
        if row is None:
            continue
        for nxt in (row.get("waiting_on"), (row.get("after") or [None])[0]):
            if nxt:
                stack.append((nxt, path + [cur]))


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class _Fail(Exception):
    """mutate 内拒绝壳：frozen ApiError 不可穿 contextlib CM（同 identity）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class TaskStore(Protocol):
    """task 持久化最小面（真实存储同形子集，实例注入）。"""

    def uow(self): ...
    def get_task_v4(self, task_id): ...
    def tasks_v4_all(self): ...
    def put_task_v4(self, data) -> dict: ...
    def get_principal(self, principal_id): ...  # assign worker 存在闸
    def task_v4_versions(self, task_id): ...  # Req: F331 历史索引只读
    def task_v4_at_version(self, task_id, version): ...  # Req: F331 精确快照
    # Req: F369 worker_env 只读派生面（worker_env_map 消费；
    # fake 缺席两法→peer worker_env=None 宽容降级）
    def workflow_runs_all(self): ...
    def get_operation(self, principal_id, action, operation_id): ...


@runtime_checkable
class WorkerBusy(Protocol):
    """worker 忙判定注入（Req: F330）：__call__(task)->bool；缺省恒 False。"""

    def __call__(self, task) -> bool: ...


@runtime_checkable
class GateState(Protocol):
    """验证门状态注入（Req: F330）：in_gate(task_id)->bool；缺省恒 False。"""

    def in_gate(self, task_id) -> bool: ...


def data_to_resource(d: dict) -> TaskResource:
    """store dict → TaskResource（缺省补齐；after list→tuple）。"""
    kw = {k: d[k] for k in _OPT_STR if d.get(k) is not None}
    cr = d.get("completion_result")  # Req: F355
    return TaskResource(
        id=d["id"], version=d["version"], state=TaskState(d["state"]),
        title=d["title"], goal=d["goal"],
        owner_principal_id=d["owner_principal_id"],
        after=tuple(d.get("after") or ()),
        review_policy=dict(d.get("review_policy") or DEFAULT_REVIEW),
        verify=dict(d.get("verify") or {}),
        delivery=dict(d.get("delivery") or {}),
        created_at_ms=d.get("created_at_ms", 0),
        updated_at_ms=d.get("updated_at_ms", 0),
        completion_result=dict(cr) if cr is not None else None, **kw)


def resource_to_data(t: TaskResource) -> dict:
    """TaskResource → store dict（None 省键、version=0 待 store 派号）。"""
    d = {"id": t.id, "version": 0, "state": t.state.value, "title": t.title,
         "goal": t.goal, "owner_principal_id": t.owner_principal_id,
         "review_policy": dict(t.review_policy), "verify": dict(t.verify),
         "delivery": dict(t.delivery), "created_at_ms": t.created_at_ms,
         "updated_at_ms": t.updated_at_ms, "after": list(t.after)}
    if t.completion_result is not None:  # Req: F355
        d["completion_result"] = dict(t.completion_result)
    for k in _OPT_STR:
        v = getattr(t, k)
        if v is not None:
            d[k] = v
    return d


def _reject_unknown(d, keys, name):
    if not isinstance(d, dict):
        raise _invalid(f"{name} 须对象 dict，得到 {type(d).__name__}")
    unknown = sorted(set(d) - keys)
    if unknown:
        raise _invalid(f"{name} 未知键: {unknown}")


def _opt_str(value, name):
    if value is None or isinstance(value, str):
        return value
    raise _invalid(f"{name} 须 str 或缺省")


def _norm_execution_values(value):
    """execution.model/project_dir/harness 值校验——创建/更新共用单源
    （Req: F329：update 执行面不再绕过创建面校验）。"""
    model = _opt_str(value.get("model"), "execution.model")
    if model is not None and not _MODEL_RE.fullmatch(model):
        raise _invalid("model 须 provider/model 形")
    project_dir = _opt_str(value.get("project_dir"), "execution.project_dir")
    if project_dir is not None and not os.path.isabs(project_dir):
        raise _invalid("project_dir 须绝对路径")
    harness = _opt_str(value.get("harness"), "execution.harness")
    if harness is not None and harness not in _HARNESSES:
        raise _invalid(f"harness 须 opencode/dsh/pi，得到 {harness!r}")
    return model, project_dir, harness


# ---- verify 命令卫生静态闸（Req: F429 复原 F99 判据，两阻断类）----

_DEP_SEGMENTS = frozenset({"venv", ".venv", "node_modules", "site-packages"})
_SHELL_PUNCT = frozenset("();<>|&")
_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_DOLLAR_HOME_RE = re.compile(r"\$\{HOME\}|\$HOME(?![A-Za-z0-9_])")
_HYGIENE_HINTS = {
    "ABSOLUTE_CD": "绝对 cd/pushd 改写 cwd 语义、脱离任务 env（ag-df192c 假红）"
                   "——改用相对路径 cd",
    "PROJECT_PATH": "绝对路径落在主仓内，verify 将读改主检出而非任务 env 副本"
                    "——改用相对路径或依赖目录（venv/node_modules）",
}


def _quoted_literal(tok):
    return len(tok) >= 2 and tok[0] in "\"'" and tok[-1] == tok[0]


def _expand_home(text, home):
    """$HOME/${HOME}/~ 展开（~user 形态不属本 HOME，保持字面）；home 空＝
    home 相关判定跳过（F99 fail-open），文本原样返回。"""
    if not home:
        return text
    text = _DOLLAR_HOME_RE.sub(home, text)
    return home + text[1:] if text == "~" or text.startswith("~/") else text


def _hygiene_findings(cmd, project_dir):
    """verify 命令纯静态分析（只读不执行、不展开命令替换），返回
    (code, fragment) 列表。ABSOLUTE_CD＝cd/pushd 首操作数绝对路径
    （含 $HOME/~ 展开与赋值前缀/引号包命令字形态）；PROJECT_PATH＝
    非引号字面量 token 中落主仓内（非依赖段）的绝对路径（剥 VAR=
    前缀按冒号分段，realpath 归一两侧）。引号字面量放行；shlex 解析
    失败＝fail-open 静默放行。已知限：命令替换/变量间接/ANSI-C 引用
    与引号拼接形态放行（F99 同款静态限）。"""
    project = os.path.realpath(project_dir) if project_dir else None
    home = os.environ.get("HOME") or ""
    try:
        # 换行与 ; 同为命令分隔符：先归一，免 true\ncd /tmp 单段逃过 cd 判
        lex = shlex.shlex(cmd.replace("\r", "\n").replace("\n", "; "),
                          posix=False, punctuation_chars=True)
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return []
    segs, seg = [], []
    for tok in toks + [";"]:  # 哨兵切尾段
        if tok and all(c in _SHELL_PUNCT for c in tok):
            if seg:
                segs.append(seg)
                seg = []
        else:
            seg.append(tok)
    findings = []
    for seg in segs:
        body = list(seg)
        while body and _ASSIGN_RE.match(body[0]) \
                and not _quoted_literal(body[0]):
            body.pop(0)  # 赋值前缀（ENV=a cd /tmp）：剥出真命令字
        cd_tok = None
        if body and body[0].strip("\"'") in ("cd", "pushd"):
            for tok in body[1:]:
                if tok.startswith("-") and tok != "-":
                    continue
                raw = tok[1:-1] if _quoted_literal(tok) else tok
                if os.path.isabs(_expand_home(raw, home)):
                    cd_tok = tok
                    findings.append(("ABSOLUTE_CD", tok))
                break  # 只判首个非旗标操作数
        for tok in seg:
            if tok is cd_tok or _quoted_literal(tok):
                continue  # cd 已判；引号字面量放行（grep 模式不误杀）
            for piece in _expand_home(
                    _ASSIGN_RE.sub("", tok, count=1), home).split(":"):
                if not piece.startswith("/") or project is None:
                    continue
                abs_p = os.path.realpath(piece)
                rel = ("" if abs_p == project
                       else abs_p[len(project) + 1:]
                       if abs_p.startswith(project + os.sep) else None)
                if rel is not None \
                        and _DEP_SEGMENTS.isdisjoint(rel.split(os.sep)) \
                        and ("PROJECT_PATH", tok) not in findings:
                    findings.append(("PROJECT_PATH", tok))
    return findings


def _reject_dirty_verify_cmd(cmd, project_dir):
    """登记面卫生闸（F429）：命中即拒、零副作用，报因含 code/fragment/hint。"""
    try:
        findings = _hygiene_findings(cmd or "", project_dir)
    except ValueError:  # NUL 等不可静态判定输入：fail-open（F99 同哲学）
        return
    for code, fragment in findings:
        raise _invalid(f"verify.cmd 卫生闸拒绝 code={code} "
                       f"fragment={fragment!r} hint={_HYGIENE_HINTS[code]}")


class TaskService:
    """task 创建/读取/更新/内部派发入口（公开写经 OperationService）。"""

    def __init__(self, store: TaskStore, operations: OperationService, *,
                 clock=None, worker_busy: WorkerBusy | None = None,
                 gate_state: GateState | None = None,
                 completion=None, ancestry=None,
                 root_principal_id: str = "pr-root-bootstrap",
                 reclaimer=None):
        """completion/reverify 委托与 non_ff ancestry 判定为可选注入
        （Req: F357）——缺省调用对应入口 state_conflict（非裸
        AttributeError）；root_principal_id 为 escalate 兜底收件人；
        reclaimer＝终态 env 回收挂点（Req: F410，可选 callable）。"""
        self._store = store
        self._operations = operations
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._worker_busy = worker_busy or (lambda task: False)
        self._gate_state = gate_state or (lambda task_id: False)
        self._completion = completion
        self._ancestry = ancestry
        self._root_principal_id = root_principal_id
        self._reclaimer = reclaimer

    # ---- 共用小闸 ----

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
        if isinstance(expected_version, bool) \
                or not isinstance(expected_version, int):
            raise _invalid("expected_version 须 int（bool 拒）")
        return expected_version

    def _visibility(self, role, actor, row):
        """单任务可见闸：root 全量；dispatcher own＋after/parent 后代；
        worker assignee=self 或直接 own；否则 unauthorized。"""
        if role is Role.ROOT:
            return
        if role is Role.DISPATCHER:
            if row["owner_principal_id"] == actor \
                    or row["id"] in self._dispatch_visible(actor)[0]:
                return
        elif row.get("assignee_principal_id") == actor \
                or row["owner_principal_id"] == actor:
            return
        raise ApiError(code="unauthorized",
                       message=f"task {row['id']} 对 {actor} 不可见")

    def _dispatch_visible(self, actor):
        """dispatcher 可见 id 集：own ＋ parent/after 后代闭包。"""
        rows = self._store.tasks_v4_all()
        vis = {r["id"] for r in rows if r["owner_principal_id"] == actor}
        changed = True
        while changed:
            changed = False
            for r in rows:
                if r["id"] in vis:
                    continue
                if r.get("parent_task_id") in vis \
                        or set(r.get("after") or ()) & vis:
                    vis.add(r["id"])
                    changed = True
        return vis, rows

    def visible_task_ids(self, actor_principal_id, actor_role):
        """只读三级可见 id 集（Req: F361 timer scope 复用单源，禁复制
        闭包算法）：root 返 None＝全量哨兵；dispatcher own＋parent/after
        闭包；worker assignee 或直接 own。"""
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        if role is Role.ROOT:
            return None
        if role is Role.DISPATCHER:
            return self._dispatch_visible(actor)[0]
        return {r["id"] for r in self._store.tasks_v4_all()
                if r.get("assignee_principal_id") == actor
                or r["owner_principal_id"] == actor}

    # ---- 创建（Req: F328 创建规则） ----

    def create(self, actor_principal_id, actor_role, spec: TaskCreateSpec,
               operation_id) -> TaskResource:
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        payload = self.prepare_create(actor, role, spec, operation_id)

        def _mutate():
            try:  # frozen ApiError 禁穿 CM：壳化接力，失败零 operation
                res = self.create_in_uow(actor, role, spec, operation_id,
                                         expected_payload=payload)
            except ApiError as err:
                raise _Fail(err) from None
            # result 须 dict：UoW 内权威行入账（同旧 _create_mutate 契约）
            return self._store.get_task_v4(res.id)

        try:
            out = self._operations.execute(
                action="task_create", principal_id=actor,
                operation_id=operation_id, payload=payload,
                expected_version=None, current_version=lambda: None,
                mutate=_mutate)
        except _Fail as f:  # UoW 复核拒绝（窗内漂移）转真 ApiError
            raise f.err from None
        return data_to_resource(out.result)

    def prepare_create(self, actor, role, spec: TaskCreateSpec,
                       operation_id) -> dict:
        """创建载荷纯校验/规范化单源（Req: F368）：零写零 operation——
        create 的 canonical payload 与 create_in_uow 内层共用本单源
        （内层权威落账）。"""
        actor = self._seg(actor)
        role = self._role(role)
        if not isinstance(spec, TaskCreateSpec):
            raise _invalid("spec 须 TaskCreateSpec")
        goal = spec.goal
        if not isinstance(goal, str) or not goal.strip():
            raise _invalid("goal 须非空 str")
        title = spec.title
        if not isinstance(title, str):
            raise _invalid("title 须 str")
        if not title:
            title = goal.split("\n", 1)[0][:40]
        group = self._norm_group(spec.group)
        _reject_unknown(spec.execution, _EXECUTION_KEYS, "execution")
        _reject_unknown(spec.verify, _VERIFY_KEYS, "verify")
        _reject_unknown(spec.delivery, _DELIVERY_KEYS, "delivery")
        model, project_dir, harness = _norm_execution_values(spec.execution)
        parent_id = _opt_str(spec.execution.get("parent_task_id"),
                             "execution.parent_task_id")
        verify = self._norm_verify(spec.verify)
        delivery = self._norm_delivery(spec.delivery)
        rows = {r["id"]: data_to_resource(r)
                for r in self._store.tasks_v4_all()}
        if role is Role.WORKER:
            if not parent_id:
                raise ApiError(code="unauthorized",
                               message="worker 不可独立创建顶层任务")
            parent = rows.get(parent_id)
            if parent is None:
                raise ApiError(code="not_found",
                               message=f"父任务不存在: {parent_id}")
            for k in _WORKER_COVER_EXEC:
                if k in spec.execution:
                    raise ApiError(code="unauthorized",
                                   message=f"worker 不可显式覆盖 {k}")
            if spec.group is not None:
                raise ApiError(code="unauthorized",
                               message="worker 不可显式覆盖 group")
            if spec.delivery:
                raise ApiError(code="unauthorized",
                               message="worker 不可显式覆盖 delivery")
            for k in _WORKER_COVER_VERIFY:
                if k in spec.verify:
                    raise ApiError(code="unauthorized",
                                   message=f"worker 不可显式覆盖 verify.{k}")
            model = parent.model  # 继承：project_dir/target_branch/model/
            project_dir = parent.project_dir  # deliverable/verify_base_exempt/
            harness = parent.harness  # review_cmd/harness/group
            group = parent.group
            delivery = dict(parent.delivery) or {"deliverable": "managed"}
            inherited = parent.verify
            verify = {**{k: inherited[k]
                         for k in ("review_cmd", "verify_base_exempt")
                         if k in inherited}, **verify}
        elif parent_id and parent_id not in rows:
            raise ApiError(code="not_found",
                           message=f"父任务不存在: {parent_id}")
        _reject_dirty_verify_cmd(verify.get("cmd"), project_dir)  # F429
        req_raw = _opt_str(spec.execution.get("req_id"), "execution.req_id")
        req_id = self._resolve_req_id(req_raw, operation_id, rows.values())
        after = validate_after(None, spec.execution.get("after"), rows)
        payload = {"owner_principal_id": actor, "goal": goal, "title": title,
                   "group": group, "req_id": req_id, "after": list(after),
                   "parent_task_id": parent_id, "model": model,
                   "project_dir": project_dir, "harness": harness,
                   "verify": verify, "delivery": delivery}
        return payload

    def create_in_uow(self, actor, role, spec: TaskCreateSpec,
                      operation_id, expected_payload=None) -> TaskResource:
        """仅限既有 operation 的 mutate 内调用（Req: F368）：不开 UoW、
        不写 task_create OperationRecord；同一 prepare 单源重跑（UoW
        权威读）后落账；恒抛 ApiError（含 _create_mutate 拒绝壳解包）
        ——Plan apply 侧接 _Fail 全回滚，task create 侧壳化接力。
        expected_payload 非 None 时权威读载荷≠canonical 即 state_
        conflict fail-closed（评审环 R1-F1：双跑漂移静默分叉防杜）。"""
        payload = self.prepare_create(actor, role, spec, operation_id)
        if expected_payload is not None and payload != expected_payload:
            raise ApiError(
                code="state_conflict",
                message="创建载荷窗内漂移（canonical≠权威读）——"
                        "回滚零账可重试")
        try:
            row = self._create_mutate(payload, operation_id)
        except _Fail as f:  # 拒绝壳解包：契约＝恒 ApiError（评审环 R1-F2）
            raise f.err from None
        return data_to_resource(row)

    @staticmethod
    def _norm_group(group):
        if group is None:
            return None
        if not isinstance(group, str):
            raise _invalid("group 须 str")
        g = group.strip()
        if not 1 <= len(g) <= 64:
            raise _invalid("group trim 后须 1..64 字符")
        return g

    @staticmethod
    def _norm_verify(vf):
        out = {}
        if "cmd" in vf:
            cmd = vf["cmd"]
            if not isinstance(cmd, str) or not cmd.strip():
                raise _invalid("verify.cmd 须非空 shell 串")
            out["cmd"] = cmd
        if "review_cmd" in vf:
            rc = vf["review_cmd"]
            if rc is not None \
                    and (not isinstance(rc, str) or not rc.strip()):
                raise _invalid("verify.review_cmd 须非空 str 或缺省")
            if rc is not None:
                out["review_cmd"] = rc
        if "verify_base_exempt" in vf:
            if not isinstance(vf["verify_base_exempt"], bool):
                raise _invalid("verify.verify_base_exempt 须 bool")
            out["verify_base_exempt"] = vf["verify_base_exempt"]
        if "timeout_ms" in vf:
            t = vf["timeout_ms"]
            if isinstance(t, bool) or not isinstance(t, int) or t < 1:
                raise _invalid("verify.timeout_ms 须 int ≥1（bool 拒）")
            out["timeout_ms"] = t
        return out

    @staticmethod
    def _norm_delivery(dl):
        out = {"deliverable": "managed"}
        if dl.get("deliverable") is not None:
            if dl["deliverable"] not in _DELIVERABLES:
                raise _invalid("deliverable 须 managed/external_branch/"
                               "out_of_band")
            out["deliverable"] = dl["deliverable"]
        tb = dl.get("target_branch")
        if tb is not None:
            if not isinstance(tb, str) or not tb.strip():
                raise _invalid("delivery.target_branch 须非空 str")
            out["target_branch"] = tb
        return out

    @staticmethod
    def _resolve_req_id(req_raw, operation_id, rows):
        r"""显式 ^F\d+$ 查重；auto 分配下一号并以 create_operation_id 锚点
        复用既有 req_id（重放 canonical 稳定）；坏格式 invalid_argument。"""
        if req_raw is None:
            return None
        if req_raw == "auto":
            anchor = next((r for r in rows
                           if r.create_operation_id == operation_id
                           and r.req_id), None)
            if anchor is not None:
                return anchor.req_id
            nums = [int(m.group(0)[1:]) for r in rows
                    if (m := _REQ_ID_RE.fullmatch(r.req_id or ""))]
            return f"F{max(nums, default=0) + 1}"
        if not _REQ_ID_RE.fullmatch(req_raw):
            raise _invalid(f"req_id 须 ^F\\d+$ 或 auto，得到 {req_raw!r}")
        if any(r.req_id == req_raw and r.create_operation_id != operation_id
               for r in rows):  # 排除自锚任务——同 operation 重放须可重建载荷
            raise ApiError(code="conflict",
                           message=f"req_id 已被占用: {req_raw}")
        return req_raw

    def _create_mutate(self, payload, operation_id):
        rows = self._store.tasks_v4_all()
        cand = payload["req_id"]
        if cand is not None and any(
                r.get("req_id") == cand
                and r.get("create_operation_id") != operation_id
                for r in rows):
            raise _Fail(ApiError(code="conflict",
                        message=f"req_id 已被占用: {cand}（UoW 复查；"
                                "调用方须用 auto 重试，禁止双发）"))
        new_id = "ag-" + secrets.token_hex(6)
        if self._store.get_task_v4(new_id) is not None:  # 撞既有 fail-closed
            raise _Fail(ApiError(code="conflict",
                                 message=f"task id 撞既有任务: {new_id}"))
        now = self._clock()
        d = {"id": new_id, "version": 0, "state": "todo",
             "title": payload["title"], "goal": payload["goal"],
             "owner_principal_id": payload["owner_principal_id"],
             "review_policy": dict(DEFAULT_REVIEW),
             "verify": payload["verify"], "delivery": payload["delivery"],
             "created_at_ms": now, "updated_at_ms": now,
             "after": payload["after"],
             "create_operation_id": operation_id}
        for k in ("group", "model", "project_dir", "harness", "req_id",
                  "parent_task_id"):
            if payload.get(k) is not None:
                d[k] = payload[k]
        return self._store.put_task_v4(d)

    # ---- 读取（Req: F328 ownership 三级） ----

    def get(self, actor_principal_id, actor_role, task_id) -> TaskResource:
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        self._visibility(role, actor, row)
        return data_to_resource(row)

    def list(self, actor_principal_id, actor_role, *, view="summary",
             fields=None, repo=None, state=None, owner=None,
             updated_since=None, sort="id", page_token=None,
             limit=20) -> dict:
        """统一读模型（Req: F369）：五 view 恒 {items,next_page_token,
        summary?}——board 附 summary 且分页前对全过滤集计算，token 只基于
        items；过滤→排序→分页→投影（read_model 单源：排序恒
        (sort_key,id)、主键降序 id 兜底仍升序；page_token opaque
        "<sort_key>:<id>"）。worker 仅 view=summary 且显式 repo 时扩同仓
        他人 in-flight 协作摘要恰五键（不受 fields 裁剪；repo 不在成员集
        空页，禁枚举他仓）。全只读零 operation。"""
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        if view not in _VIEWS:
            raise _invalid(f"未知 view: {view!r}（可选: {'|'.join(_VIEWS)}）")
        field, desc = parse_sort(sort)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise _invalid("limit 须 int 1..50（bool 拒）")
        if state is not None:  # str 值或 TaskState 实例；非法即拒
            try:
                state = TaskState(state).value
            except ValueError:
                raise _invalid(f"state 非法 TaskState: {state!r}（可选: "
                               f"{'|'.join(s.value for s in TaskState)}）") from None
        if owner is not None and (not isinstance(owner, str) or not owner):
            raise _invalid("owner 须非空 str 或缺省")
        if repo is not None and (not isinstance(repo, str) or not repo):
            raise _invalid("repo 须非空 str 或缺省")
        if updated_since is not None and (type(updated_since) is not int
                                          or updated_since < 0):
            raise _invalid("updated_since 须非负 int（bool 拒）或缺省")
        start = parse_page_token(page_token, field)
        keys = view_keys(view)
        if fields is not None:
            if not isinstance(fields, (list, tuple)) \
                    or not all(isinstance(f, str) for f in fields):
                raise _invalid("fields 须 str 序列")
            unknown = sorted(set(fields) - keys)
            if unknown:
                raise _invalid(f"fields 须为 {view} 投影键集，越界: {unknown}")
        # worker 同仓成员闸（Req: F369）：成员集＝自己 assignee 任务的非空
        # project_dir 集；repo 不在集内空页——禁枚举他仓
        peer = role is Role.WORKER and view == "summary" \
            and repo is not None
        if peer and repo not in {r["project_dir"]
                                 for r in self._store.tasks_v4_all()
                                 if r.get("assignee_principal_id") == actor
                                 and r.get("project_dir")}:
            return {"items": [], "next_page_token": None}
        if role is Role.ROOT:
            rows = self._store.tasks_v4_all()
        elif role is Role.DISPATCHER:
            vis, rows = self._dispatch_visible(actor)
            rows = [r for r in rows if r["id"] in vis]
        else:
            rows = [r for r in self._store.tasks_v4_all()
                    if r.get("assignee_principal_id") == actor
                    or r["owner_principal_id"] == actor]
        ext_ids = frozenset()
        if peer:  # 扩域追加同仓他人 in-flight（自有/直接 own 行保持原全键）
            own_ids = {r["id"] for r in rows}
            ext = [r for r in self._store.tasks_v4_all()
                   if r["id"] not in own_ids
                   and r.get("project_dir") == repo
                   and r["state"] in IN_FLIGHT]
            rows = rows + ext
            ext_ids = frozenset(r["id"] for r in ext)
        if repo is not None:
            rows = [r for r in rows if r.get("project_dir") == repo]
        if state is not None:
            rows = [r for r in rows if r["state"] == state]
        if owner is not None:
            rows = [r for r in rows if r["owner_principal_id"] == owner]
        if updated_since is not None:
            rows = [r for r in rows
                    if (r.get("updated_at_ms") or 0) >= updated_since]
        rows = sort_rows(list(rows), field, desc)  # 拷贝——fake 存储行集防变异
        full = rows  # 全过滤集（board summary 计算面，分页前）
        rows = keyset_slice(rows, field, desc, start)
        page = rows[:limit]
        now = self._clock()
        # classify 单源注入（Req: F331）：五视图同实现，detail/diagnostic
        # 同 now 同分类；池＝分页前全过滤集（跨页分类稳定）
        kw = {"tasks_map": {r["id"]: r for r in full},
              "worker_busy": self._worker_busy,
              "gate_state": self._gate_state}
        # 扩域投影在分页后 row 层（Req: F369）：worker_env 一次派生仅覆盖
        # 本页 peer 行；peer 行恒五键不受 fields 裁剪
        envs = worker_env_map(
            self._store, [r["id"] for r in page if r["id"] in ext_ids])
        if view == "marks":
            items = TaskProjection.marks(page)
        else:
            items = []
            for r in page:
                if r["id"] in ext_ids:  # peer 行恒五键，fields 不裁
                    items.append(peer_row(r, envs.get(r["id"])))
                    continue
                if view == "detail":
                    item = TaskProjection.detail(r, now, **kw)
                elif view == "diagnostic":
                    item = TaskProjection.diagnostic(r, now, **kw)
                else:  # summary/board 同为 per-row summary
                    item = TaskProjection.summary(r)
                items.append({k: v for k, v in item.items() if k in fields}
                             if fields is not None else item)
        if view == "marks" and fields is not None:
            items = [{k: v for k, v in i.items() if k in fields}
                     for i in items]
        out = {"items": items,
               "next_page_token": page_token_for(field, page[-1])
               if len(rows) > limit else None}
        if view == "board":
            out["summary"] = TaskProjection.board_summary(full, now)
        return out

    # ---- 历史与版本 diff（Req: F331，只读零 operation） ----

    def history(self, actor_principal_id, actor_role, task_id, cursor=None,
                limit=20) -> dict:
        """真实 task_v4_versions 快照元数据（version 升序分页）；scope 同
        get；limit 须 int 1..50、cursor 须 int（bool 拒）或缺省——非法即
        invalid_argument；响应经 redact 递归脱敏。"""
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        if cursor is not None and type(cursor) is not int:
            raise _invalid("cursor 须 int 或缺省")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise _invalid("limit 须 int 1..50")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        self._visibility(role, actor, row)
        rest = [v for v in redact(self._store.task_v4_versions(task_id))
                if v["version"] > (cursor or 0)]
        page = rest[:limit]
        return {"versions": page, "next_page_token":
                page[-1]["version"] if len(rest) > limit else None}

    def diff(self, actor_principal_id, actor_role, task_id, from_version,
             to_version) -> dict:
        """两历史快照的 canonical JSON unified diff；from>to 或非 int
        （bool 拒）invalid_argument，任务/版本缺失 not_found；from==to
        空串；只读无 operation_id；响应经 redact 递归脱敏（不得含
        token）。"""
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        if type(from_version) is not int or type(to_version) is not int:
            raise _invalid("from/to_version 须 int（bool 拒）")
        if from_version > to_version:
            raise _invalid("from_version 不得大于 to_version")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        self._visibility(role, actor, row)
        snaps = []
        for v in (from_version, to_version):
            s = self._store.task_v4_at_version(task_id, v)
            if s is None:
                raise ApiError(code="not_found",
                               message=f"task 版本不存在: {task_id}@{v}")
            snaps.append(s)
        if from_version == to_version:
            return {"diff": ""}
        canon = lambda s: json.dumps(redact(s), ensure_ascii=False,
                                     sort_keys=True).splitlines()
        d = difflib.unified_diff(canon(snaps[0]), canon(snaps[1]),
                                 fromfile=f"v{from_version}",
                                 tofile=f"v{to_version}", lineterm="")
        return {"diff": "\n".join(d)}

    # ---- 更新（Req: F328 读/更新规则） ----

    def update(self, actor_principal_id, actor_role, task_id, patch,
               expected_version, operation_id) -> TaskResource:
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        self._visibility(role, actor, row)
        if not isinstance(patch, dict) or not patch:
            raise _invalid("patch 须非空 dict")
        state = TaskState(row["state"])
        applied = {}
        for name, value in patch.items():
            if not isinstance(name, str):
                raise _invalid("patch 键须 str")
            if role is Role.WORKER and name in _WORKER_UPDATE_DENIED:
                raise ApiError(code="unauthorized",
                               message=f"worker 不可更新 {name}")
            if role is Role.WORKER and name == "execution" \
                    and isinstance(value, dict) \
                    and (_WORKER_EXEC_DENY & set(value)):
                # 权限闸先于值校验（F329）：worker 覆盖 model/project_dir
                # 恒 unauthorized，即便值本身非法
                raise ApiError(code="unauthorized",
                               message="worker 不可显式覆盖 execution."
                                       "model/project_dir")
            if not can_update_field(name, state, in_gate=False):
                raise _invalid(f"字段不可更新@{state.value}: {name}")
            applied[name] = self._norm_update_value(name, value)
        proj = row.get("project_dir")  # F429：行可缺键（创建时未带）
        if "execution" in applied \
                and applied["execution"].get("project_dir") is not None:
            new_proj = applied["execution"]["project_dir"]
            if new_proj != proj:  # 换 project_dir 单独更新同闸（两步布防）
                _reject_dirty_verify_cmd(
                    (row.get("verify") or {}).get("cmd"), new_proj)
            proj = new_proj
        for name in ("verify", "verify.cmd"):  # F429：verify 登记同闸
            if name in applied:
                _reject_dirty_verify_cmd(
                    applied[name] if name == "verify.cmd"
                    else applied[name].get("cmd"), proj)
        if "after" in applied:  # 重跑环检测
            res = {r["id"]: data_to_resource(r)
                   for r in self._store.tasks_v4_all()}
            applied["after"] = validate_after(task_id, applied["after"], res)
        wire = {k: (list(v) if k == "after" else v)
                for k, v in applied.items()}
        out = self._operations.execute(
            action="task_update", principal_id=actor,
            operation_id=operation_id,
            payload={"task_id": task_id, "patch": wire},
            expected_version=expected_version,
            current_version=lambda: self._store.get_task_v4(task_id)
            ["version"],
            mutate=lambda: self._update_mutate(task_id, applied))
        return data_to_resource(out.result)

    def _norm_update_value(self, name, value):
        if name in ("execution", "verify", "delivery"):
            keys = {"execution": _EXECUTION_KEYS, "verify": _VERIFY_KEYS,
                    "delivery": _DELIVERY_KEYS}[name]
            _reject_unknown(value, keys, name)
            if name == "verify":
                return self._norm_verify(value)
            if name == "delivery":
                return self._norm_delivery(value)
            if "req_id" in value:  # req_id 创建面锚定，不可整体换 execution 改
                raise _invalid("req_id 不可经 execution 更新")
            for k in ("harness", "parent_task_id"):  # 恒不可变（F329）：
                if k in value:  # 出现即拒，不查值、不查存在性
                    raise _invalid(f"execution.{k} 恒不可变")
            model, project_dir, _ = _norm_execution_values(value)
            return {k: v for k, v in (("model", model),
                                      ("project_dir", project_dir))
                    if v is not None}
        if name in ("title", "goal"):
            if not isinstance(value, str):
                raise _invalid(f"{name} 须 str")
            if name == "goal" and not value.strip():
                raise _invalid("goal 须非空 str")
            return value
        if name == "group":
            if value is None:  # 仅 update 面拒显式 null（创建面缺省合法）
                raise _invalid("group 不可显式置 null")
            return self._norm_group(value)
        if name == "verify.cmd":
            if not isinstance(value, str) or not value.strip():
                raise _invalid("verify.cmd 须非空 shell 串")
            return value
        if name == "verify.timeout_ms":
            if isinstance(value, bool) or not isinstance(value, int) \
                    or value < 1:
                raise _invalid("verify.timeout_ms 须 int ≥1（bool 拒）")
            return value
        if name == "review_cmd":
            if value is not None \
                    and (not isinstance(value, str) or not value.strip()):
                raise _invalid("review_cmd 须非空 str 或 null")
            return value
        return value  # after 留待 validate_after 归一

    def _update_mutate(self, task_id, applied):
        row = self._store.get_task_v4(task_id)
        for name, value in applied.items():
            if name == "verify.cmd":
                row.setdefault("verify", {})["cmd"] = value
            elif name == "verify.timeout_ms":
                row.setdefault("verify", {})["timeout_ms"] = value
            elif name == "review_cmd":  # v3 review_cmd 的 v4 落点＝verify dict
                if value is None:
                    (row.get("verify") or {}).pop("review_cmd", None)
                else:
                    row.setdefault("verify", {})["review_cmd"] = value
            elif name == "after":
                row["after"] = list(value)
            elif name == "execution":  # store 无 execution 键：映射扁平字段
                for k in ("model", "project_dir"):
                    if value.get(k) is not None:
                        row[k] = value[k]
            else:
                row[name] = value
        row["updated_at_ms"] = self._clock()
        row["version"] = 0  # 版本由 store 派号（＝旧版本+1）
        return self._store.put_task_v4(row)

    # ---- 内部派发（Req: F328） ----

    def assign_for_dispatch(self, task_id, worker_principal_id,
                            expected_version) -> TaskResource:
        worker = self._seg(worker_principal_id, "worker_principal_id")
        self._int_version(expected_version)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        if self._store.get_principal(worker) is None:
            raise ApiError(code="not_found",
                           message=f"worker principal 不存在: {worker}")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        payload = {"task_id": task_id, "worker_principal_id": worker}
        # 语义 operation_id＝dispatch:{task_id}:{expected_version}；store
        # ident 段禁 ':'（单射不变量），落键以 '_' 派生（principal=root＋
        # action 固定，无碰撞面）。
        op_key = f"dispatch_{task_id}_{expected_version}"
        pre = self._operations.replay(action="task_dispatch",
                                      principal_id="root",
                                      operation_id=op_key, payload=payload,
                                      expected_version=expected_version)
        if pre is not None:  # 同键重放：现态已 dispatched 不算业务拒
            return data_to_resource(pre.result)
        try:
            out = self._operations.execute(
                action="task_dispatch", principal_id="root",
                operation_id=op_key, payload=payload,
                expected_version=expected_version,
                current_version=lambda: self._store.get_task_v4(task_id)
                ["version"],
                mutate=lambda: self._assign_mutate(task_id, worker))
        except _Fail as f:  # todo/blocked 闸在 mutate 内（版本闸先行）
            raise f.err from None
        return data_to_resource(out.result)

    def _assign_mutate(self, task_id, worker):
        row = self._store.get_task_v4(task_id)
        try:
            updated = transition_task(data_to_resource(row),
                                      TaskState.DISPATCHED, self._clock())
        except ApiError as err:  # 状态已在窗内漂移（CAS 失守面，fail-closed）
            raise _Fail(err) from None
        d = resource_to_data(updated)
        d["assignee_principal_id"] = worker
        return self._store.put_task_v4(d)

    # ---- 显式 start/cancel（Req: F330）----
    # 次序：权限闸→状态预读（幂等/state_conflict/busy 拒）→execute（CAS＋落账）

    def start(self, actor_principal_id, actor_role, task_id, expected_version,
              operation_id) -> TaskResource:
        """assignee worker 开工：三起始态→running；running 幂等（预读
        返回当前 resource 不增版）；其余态 state_conflict 零副作用。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        if role is not Role.WORKER \
                or row.get("assignee_principal_id") != actor:
            raise ApiError(code="unauthorized",
                           message=f"task {task_id} 仅派任 worker 可开工")
        task = data_to_resource(row)
        if task.state is TaskState.RUNNING:  # 同目标幂等：不增版零记录
            return task
        if task.state not in (TaskState.DISPATCHED, TaskState.VERIFY_FAILED,
                              TaskState.REOPENED):
            raise ApiError(code="state_conflict",
                           message=f"start 非法起始态: {task.state.value}",
                           details={"version": task.version,
                                    "from": task.state.value,
                                    "to": TaskState.RUNNING.value})
        try:
            out = self._operations.execute(
                action="task_start", principal_id=actor,
                operation_id=operation_id, payload={"task_id": task_id},
                expected_version=expected_version,
                current_version=lambda: self._store.get_task_v4(task_id)
                ["version"],
                mutate=lambda: self._start_mutate(task_id))
        except _Fail as f:  # 状态窗内漂移（CAS 失守面）：壳转真 ApiError
            raise f.err from None
        return data_to_resource(out.result)

    def _start_mutate(self, task_id):
        row = self._store.get_task_v4(task_id)
        try:  # UoW 复核目标态（窗内漂移 fail-closed，同 assign 口径）
            updated = transition_task(data_to_resource(row), TaskState.RUNNING,
                                      self._clock())
        except ApiError as err:
            raise _Fail(err) from None
        return self._store.put_task_v4(resource_to_data(updated))

    def cancel(self, actor_principal_id, actor_role, task_id, expected_version,
               operation_id, force=False,
               cancel_reason: str | None = None) -> TaskResource:
        """root/owner 取消：非终态→cancelled（busy 闸 force 可破，forced
        经 operation payload 入账）；done 门内 queued（replace 直构不走
        transition）；merged/closed 拒；cancelled/queued 幂等不增版。
        per-task 锁内提交（Req: F342——与 start/recover 互斥）。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(force, bool):
            raise _invalid("force 须 bool")
        if cancel_reason is not None and not isinstance(cancel_reason, str):
            raise _invalid("cancel_reason 须 str 或缺省")
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        with task_lock(task_id):  # F342：与 start/recover 同锁互斥
            return self._cancel_locked(actor, role, task_id, expected_version,
                                       operation_id, force, cancel_reason)

    def _cancel_locked(self, actor, role, task_id, expected_version,
                       operation_id, force, cancel_reason):
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        if role is not Role.ROOT and row["owner_principal_id"] != actor:
            raise ApiError(code="unauthorized",
                           message=f"task {task_id} 仅 root/owner 可取消")
        task = data_to_resource(row)
        queued = task.state is TaskState.DONE and self._gate_state(task_id)
        if queued:  # 门内：排队面不打断 worker——busy 闸不适用，force 无关
            if task.cancel_state == "queued":  # 重复 queued 幂等不重写
                return task
        else:
            if task.state is TaskState.CANCELLED:  # 目标态幂等不增版
                return task
            if task.state in (TaskState.MERGED, TaskState.CLOSED):
                raise ApiError(code="state_conflict",
                               message=f"终态 {task.state.value} 不可取消",
                               details={"version": task.version,
                                        "from": task.state.value})
            if self._worker_busy(task) and not force:
                raise ApiError(code="state_conflict",
                               message="worker 忙，拒绝取消（可 force）",
                               details={"reason": "worker_busy"})
        # force/cancel_reason 入 canonical payload＝forced 审计账
        payload = {"task_id": task_id, "force": force,
                   "cancel_reason": cancel_reason}
        try:
            out = self._operations.execute(
                action="task_cancel", principal_id=actor,
                operation_id=operation_id, payload=payload,
                expected_version=expected_version,
                current_version=lambda: self._store.get_task_v4(task_id)
                ["version"],
                mutate=lambda: self._cancel_mutate(task_id, cancel_reason))
        except _Fail as f:  # 状态窗内漂移（CAS 失守面）：壳转真 ApiError
            raise f.err from None
        saved = data_to_resource(out.result)
        if saved.state is TaskState.CANCELLED \
                and self._reclaimer is not None:  # queued 未结算不回收（F410）
            self._reclaimer(task_id, "cancel")  # 直迁提交后回收
        return saved

    def _cancel_mutate(self, task_id, cancel_reason):
        row = self._store.get_task_v4(task_id)
        task = data_to_resource(row)
        now = self._clock()
        if task.state is TaskState.DONE and self._gate_state(task_id):
            # 门内不迁移：queued 直构（禁走 transition_task/_TRANSITIONS）
            if task.cancel_state == "queued":
                raise _Fail(ApiError(
                    code="state_conflict", message="cancel_state 已 queued",
                    details={"version": task.version}))
            updated = dataclasses.replace(task, cancel_state="queued",
                                          cancel_reason=cancel_reason,
                                          version=task.version + 1,
                                          updated_at_ms=now)
        else:
            try:  # UoW 复核目标态；结算清 queued 面、reason 缺席保留旧值
                updated = dataclasses.replace(
                    transition_task(task, TaskState.CANCELLED, now),
                    cancel_reason=cancel_reason
                    if cancel_reason is not None else task.cancel_reason,
                    cancel_state=None)
            except ApiError as err:
                raise _Fail(err) from None
            saved = self._store.put_task_v4(resource_to_data(updated))
            resolve_waiters(self._store, task_id, "cancelled", now)  # F357
            return saved
        return self._store.put_task_v4(resource_to_data(updated))  # queued 面

    # ---- external 交付确认/重验/受控等待/nudge/escalate（Req: F357）----

    @staticmethod
    def _owner_gate(actor, role, row, action):
        """root 或任务 owner dispatcher（worker/非 owner 拒）——deliver/
        reverify/wait/nudge/escalate 共用权限闸。"""
        if role is Role.ROOT:
            return
        if role is Role.DISPATCHER and row["owner_principal_id"] == actor:
            return
        raise ApiError(code="unauthorized",
                       message=f"task {row['id']} 仅 root/owner dispatcher "
                               f"可 {action}")

    def deliver(self, actor_principal_id, actor_role, task_id,
                expected_version, outcome, *, commit, base=None, reason=None,
                operation_id) -> TaskResource:
        """external done+awaiting_external 交付确认：delivered＝done→merged
        →closed 两跳单写（version+2）；failed/non_ff＝done→blocked。全程
        持 task_lock（与 complete/cancel/reverify 互斥），漂移在 mutate 内
        复核回滚零账；non_ff 走注入 ancestry 三分支。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        if outcome not in ("delivered", "failed", "non_ff"):
            raise _invalid(f"outcome 须 delivered/non_ff/failed: {outcome!r}")
        commit = _norm_sha40(commit, "commit")
        if base is not None:
            base = _norm_sha40(base, "base")
        if reason is not None and not isinstance(reason, str):
            raise _invalid("reason 须 str 或缺省")
        if outcome == "non_ff" and base is None:
            raise _invalid("non_ff 须携带 base（40hex）")
        payload = {"task_id": task_id, "outcome": outcome, "commit": commit,
                   "base": base, "reason": reason}
        return self._deliver_locked(actor, role, task_id, expected_version,
                                    payload, outcome, commit, base, reason,
                                    operation_id)

    def _deliver_locked(self, actor, role, task_id, expected_version, payload,
                        outcome, commit, base, reason, operation_id):
        with task_lock(task_id):  # 预读＋execute 全程持锁
            row = self._store.get_task_v4(task_id)
            if row is None:
                raise ApiError(code="not_found",
                               message=f"task 不存在: {task_id}")
            self._owner_gate(actor, role, row, "交付确认")
            probe = self._operations.replay("task_deliver", actor,
                                            operation_id, payload,
                                            expected_version)
            if probe is not None:  # 同 op 重放返首响应，零副作用
                return data_to_resource(probe.result)
            self._deliver_precheck(row, commit)  # execute 前零 operation
            verdict = None
            if outcome == "non_ff":
                # Req: F431 祖先探测在 UoW 外（task_lock 内、重放早退后
                # 预算）——写事务内禁子进程（gitstore 守卫），既往探测
                # 被拦后遭宽 except 吞成 external_base，diverged 不可达。
                verdict = self._non_ff_probe(row, commit, base)
            try:
                out = self._operations.execute(
                    action="task_deliver", principal_id=actor,
                    operation_id=operation_id, payload=payload,
                    expected_version=expected_version,
                    current_version=lambda: self._store.get_task_v4(task_id)
                    ["version"],
                    mutate=lambda: self._deliver_mutate(task_id, outcome,
                                                        commit, base, reason,
                                                        verdict))
            except _Fail as f:
                raise f.err from None
            saved = data_to_resource(out.result)
            if saved.state is TaskState.CLOSED \
                    and self._reclaimer is not None:  # F410 external 终局回收
                self._reclaimer(task_id, "closed")
            return saved

    @staticmethod
    def _deliver_precheck(row, commit):
        """execute 前零 operation 闸：external＋done＋awaiting＋在案 commit
        （不得只比 live completion_result——恰等于在案 handoff）。"""
        d = row.get("delivery") or {}
        if d.get("deliverable") != "external_branch":
            raise ApiError(code="state_conflict",
                           message=f"task {row['id']} 非 external_branch"
                                   "交付——task_deliver 仅受理外部交付确认")
        if row["state"] != "done" or d.get("status") != "awaiting_external":
            raise ApiError(code="state_conflict",
                           message=f"task {row['id']} 当前 {row['state']}/"
                                   f"{d.get('status')!r}——仅 done＋"
                                   "awaiting_external 可确认交付")
        if d.get("commit") != commit:
            raise ApiError(code="state_conflict",
                           message=f"过期 commit：在案 handoff "
                                   f"{str(d.get('commit'))[:12]}，收到 "
                                   f"{commit[:12]}——stale 确认拒绝，"
                                   "状态零改写")

    def _deliver_mutate(self, task_id, outcome, commit, base, reason,
                        verdict):
        row = self._store.get_task_v4(task_id)
        try:
            self._deliver_precheck(row, commit)  # 漂移复核（_Fail 回滚零账）
        except ApiError as err:  # frozen ApiError 禁穿 UoW CM（F317）
            raise _Fail(err) from None
        task = data_to_resource(row)
        now = self._clock()
        d = dict(task.delivery)
        if outcome == "delivered":
            d["status"], d["error"] = "delivered", None
            merged = self._store.put_task_v4(resource_to_data(
                transition_task(task, TaskState.MERGED, now)))
            closed = transition_task(data_to_resource(merged),
                                     TaskState.CLOSED, now)
            saved = self._store.put_task_v4(
                resource_to_data(dataclasses.replace(closed, delivery=d)))
            resolve_waiters(self._store, task_id, "closed", now)
            return saved  # 同 UoW 两跳两版（version+2，F357 单写＝单事务）
        d["status"] = "failed"
        if outcome == "failed":
            d["reason"] = (reason or "").strip() or "external_delivery_failed"
        else:  # non_ff 三分支：判定值由 _non_ff_probe 在 UoW 外预算（F431）
            d.update(verdict)
        try:  # UoW 复核目标态（窗内漂移 fail-closed）
            blocked = transition_task(task, TaskState.BLOCKED, now)
        except ApiError as err:
            raise _Fail(err) from None
        saved = self._store.put_task_v4(
            resource_to_data(dataclasses.replace(blocked, delivery=d)))
        resolve_waiters(self._store, task_id, "blocked", now)
        return saved

    def _non_ff_probe(self, row, commit, base):
        """ancestry 探测（Req: F431 UoW 外——写事务内禁子进程）三分支
        判定值：True＝协议矛盾（state_conflict 零账）；False＝diverged
        ＋base；探测病（git 机械病/spawn 病）＝external_base。注入缺失
        ＝state_conflict。"""
        if self._ancestry is None:
            raise ApiError(code="state_conflict",
                           message="ancestry 判定未注入")
        try:
            ff = self._ancestry(row.get("project_dir"), base, commit)
        except (OSError, RuntimeError):  # 探测真会抛的错（is_ancestor 契约）
            return {"error": "external_base"}
        if ff:
            raise ApiError(
                code="state_conflict",
                message="non_ff 的 base 已是 handoff 祖先——推送应可 "
                        "fast-forward，请核对 non_ff 来源与实际远端 tip"
                        "（零状态改写）")
        return {"error": "diverged", "base": base}

    def reverify(self, actor_principal_id, actor_role, task_id,
                 expected_version, operation_id):
        """done 驻留重排回验证门：仅权限/参数闸后委托构造注入
        completion.reverify（本模块禁 import completion——防环）。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        self._owner_gate(actor, role, row, "reverify")
        if self._completion is None:  # 缺省注入缺失＝state_conflict
            raise ApiError(code="state_conflict",
                           message="completion 工作流未注入——reverify "
                                   "不可用")
        return self._completion.reverify(actor, task_id, expected_version,
                                         operation_id)

    def wait(self, actor_principal_id, actor_role, task_id, expected_version,
             wait_on, operation_id) -> dict:
        """受控等待（F124 v4 面）：仅 running 登记 waiting_on（version+1）；
        wait_on=None 清除；同值重入/清除已 None 零 operation 零 bump；
        依赖已 merged/closed/cancelled/blocked 立即 resolved（零登记零
        bump，双通知与 wait operation 同 UoW）。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        if wait_on is not None and (not isinstance(wait_on, str)
                                    or not wait_on):
            raise _invalid("wait_on 须非空 str 或 None（清除）")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        self._owner_gate(actor, role, row, "wait")
        return self._wait_decide(actor, operation_id, task_id,
                                 expected_version, wait_on, row)

    def _wait_decide(self, actor, operation_id, task_id, expected_version,
                     wait_on, row):
        task = data_to_resource(row)
        if task.state is not TaskState.RUNNING:
            raise ApiError(code="state_conflict",
                           message=f"task {task_id} 当前 {task.state.value}"
                                   "——受控等待仅 running 任务可登记")
        if wait_on == row.get("waiting_on"):
            return {"task": task, "resolved": False}  # 零 operation 零 bump
        try:
            out = self._operations.execute(
                action="task_wait", principal_id=actor,
                operation_id=operation_id,
                payload={"task_id": task_id, "wait_on": wait_on},
                expected_version=expected_version,
                current_version=lambda: self._store.get_task_v4(task_id)
                ["version"],
                mutate=lambda: self._wait_mutate(task_id, wait_on))
        except _Fail as f:
            raise f.err from None
        result = out.result
        return {"task": data_to_resource(result["task"]),
                "resolved": result["resolved"]}

    def _wait_mutate(self, task_id, wait_on):
        row = self._store.get_task_v4(task_id)
        task = data_to_resource(row)
        now = self._clock()
        if task.state is not TaskState.RUNNING:  # mutate 内权威复核
            raise _Fail(ApiError(code="state_conflict",
                                 message=f"task {task_id} 非 running——"
                                         "受控等待仅 running 可登记"))
        if wait_on is None:  # 清除（version+1）
            cleared = dataclasses.replace(task, waiting_on=None,
                                          version=task.version + 1,
                                          updated_at_ms=now)
            return {"task": self._store.put_task_v4(
                resource_to_data(cleared)), "resolved": False}
        if wait_on == task_id:
            raise _Fail(ApiError(code="state_conflict",
                                 message="wait_on 不得为任务自身"))
        dep = self._store.get_task_v4(wait_on)
        if dep is None:  # 权威复核依赖存在
            raise _Fail(ApiError(code="not_found",
                                 message=f"依赖任务不存在: {wait_on}"))
        if dep["state"] in _RESOLVED_DEP:  # 立即 resolved：零 bump 零登记
            _notify_wait_resolved(self._store, task, wait_on, dep["state"],
                                  now)
            return {"task": dict(row), "resolved": True}  # JSON 安全落账
        _wait_cycle({r["id"]: r for r in self._store.tasks_v4_all()},
                    task_id, wait_on)  # waiting_on＋after 双边环
        registered = dataclasses.replace(task, waiting_on=wait_on,
                                         version=task.version + 1,
                                         updated_at_ms=now)
        return {"task": self._store.put_task_v4(
            resource_to_data(registered)), "resolved": False}

    def _notify_gate(self, actor_principal_id, actor_role, task_id,
                     operation_id, action):
        """nudge/escalate 共闸：参数＋存在＋root/owner dispatcher（task
        零 bump 面共用）。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        self._owner_gate(actor, role, row, action)
        return actor, row, data_to_resource(row)

    def nudge(self, actor_principal_id, actor_role, task_id,
              operation_id) -> dict:
        """催办：TASK 通道 note＋wake 推给当前 assignee（task 零 bump，
        重放零重复）；无 assignee 或 merged/closed/cancelled 零 operation
        返回 {nudged: false, reason}。"""
        actor, _, task = self._notify_gate(actor_principal_id, actor_role,
                                           task_id, operation_id, "nudge")
        probe = self._operations.replay("task_nudge", actor, operation_id,
                                        {"task_id": task_id}, None)
        if probe is not None:  # 重放先于状态早退：恒返首响应
            return probe.result
        if not task.assignee_principal_id:
            return {"nudged": False, "reason": "no_assignee"}
        if task.state in (TaskState.MERGED, TaskState.CLOSED,
                          TaskState.CANCELLED):
            return {"nudged": False, "reason": f"terminal_{task.state.value}"}
        try:
            out = self._operations.execute(
                action="task_nudge", principal_id=actor,
                operation_id=operation_id, payload={"task_id": task_id},
                expected_version=None, current_version=lambda: None,
                mutate=lambda: self._nudge_mutate(actor, task_id,
                                                  task.assignee_principal_id))
        except _Fail as f:  # 窗内漂移零消息零账（Req: F358），同 op 可重试
            raise f.err from None
        return out.result

    def _nudge_mutate(self, actor, task_id, to):
        """UoW 内重读权威复核（Req: F358）：冻结态/无 assignee/收件人
        漂移一律 _Fail 回滚——零消息零 operation，同 op 可干净重试。"""
        task = data_to_resource(self._store.get_task_v4(task_id))
        if (task.state in (TaskState.MERGED, TaskState.CLOSED,
                           TaskState.CANCELLED)
                or not task.assignee_principal_id
                or task.assignee_principal_id != to):
            raise _Fail(ApiError(
                code="state_conflict",
                message=f"nudge 窗内漂移：{task_id} 收件人/状态已变——"
                        "零消息零账，可重试"))
        self._store.put_message_v4({
            "id": "msg-" + secrets.token_hex(6), "sequence": 0,
            "channel": "task", "kind": "note", "task_id": task_id,
            "repo": None, "from_principal_id": actor, "to_principal_id": to,
            "body": f"nudge：任务 {task_id} 请推进", "tag": None,
            "created_at_ms": self._clock(), "wake": True})
        return {"nudged": True, "to": to}

    def escalate(self, actor_principal_id, actor_role, task_id,
                 operation_id) -> dict:
        """升级：SYSTEM 通道 escalate＋wake，from=system-agorad（调用方
        不可选 system kind）；收件人＝owner（principal 非 worker），owner
        缺失或 worker → 注入 root_principal_id。"""
        actor, _, task = self._notify_gate(actor_principal_id, actor_role,
                                           task_id, operation_id, "escalate")
        to = self._root_principal_id
        owner = self._store.get_principal(task.owner_principal_id) \
            if task.owner_principal_id else None
        if owner is not None and owner.get("role") != "worker":
            to = task.owner_principal_id
        try:
            out = self._operations.execute(
                action="task_escalate", principal_id=actor,
                operation_id=operation_id, payload={"task_id": task_id},
                expected_version=None, current_version=lambda: None,
                mutate=lambda: self._escalate_mutate(task_id, to))
        except _Fail as f:  # 窗内漂移零消息零账（Req: F358），同 op 可重试
            raise f.err from None
        return out.result

    def _escalate_mutate(self, task_id, to):
        """UoW 内重读 task＋owner principal 重算收件人（Req: F358）：
        owner/root 漂移（重算 ≠ 调用前预读）_Fail 回滚零消息零账。"""
        task = data_to_resource(self._store.get_task_v4(task_id))
        fresh = self._root_principal_id
        owner = self._store.get_principal(task.owner_principal_id) \
            if task.owner_principal_id else None
        if owner is not None and owner.get("role") != "worker":
            fresh = task.owner_principal_id
        if fresh != to:
            raise _Fail(ApiError(
                code="state_conflict",
                message=f"escalate 窗内漂移：{task_id} owner/root 收件人"
                        "已变——零消息零账，可重试"))
        self._store.put_message_v4({
            "id": "msg-" + secrets.token_hex(6), "sequence": 0,
            "channel": "system", "kind": "escalate", "task_id": task_id,
            "repo": None, "from_principal_id": _SYSTEM,
            "to_principal_id": to,
            "body": f"escalate：任务 {task_id} 需 owner 处置", "tag": None,
            "created_at_ms": self._clock(), "wake": True})
        return {"escalated": True, "to": to}
