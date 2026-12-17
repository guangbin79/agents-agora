"""agorad.application.review — v4 ReviewService（Req: F345）。

结构化 review 资源＋verify_only 默认＋opencode/command/attestation 三
执行模式。公开写全走 OperationService（run principal＝缺省
system-agorad、opencode/command transport 传 actor 时透传该 actor
（Req: F359）、verify_only 授权通过后恒 system-agorad（Req: F360）、
attest principal=actor；expected_version＝显式调用方 task.version 做
CAS）。幂等键＝task_id+head+base+mode+policy_version+规范化 command
（不含 session id）：同组合异 operation_id 重放返回当前 review，新
HEAD/base/policy 创建新 run 并令旧 review superseded（历史保留）。
verify_only 不创建 Review 对象、不伪造 passed：稳定 operation_id
review-not-required:<task_id>＋expected_version=None 幂等（store 落键
':'→'_' 派生，同 task.assign_for_dispatch 口径）。协议：rc∈{0,1}
findings 为准（blocker/high→failed 否则 passed）、rc≥2 恒 error；
true/空输出/坏 JSON/错 head/base/超时均 error 不变绿。执行（env_builder
checkout/command_runner/sessions 网关）恒在 UoW 外——gitstore UoW 守卫
禁子进程；中途被新 run superseded 的 in-flight review 终态零写。
attestation 仅 root 或任务 owner dispatcher（worker 拒、非 owner 拒），
须供完整 head/base/findings/reviewer/evidence，非密码学证明。attest
受理 review_policy.mode∈{opencode,command,attestation}（机器任务真实
人工恢复，policy_version 继承；Req: F356），verify_only 含缺省仍拒。
get/list scope 同 task 可见性（缺席/foreign 同形不漏存在性）。
"""
import json
import re
import secrets
import threading
import time
import weakref
from dataclasses import replace
from typing import Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.model.identity import Role
from agorad.model.review import (Review, ReviewState, transition_review,
                                 validate_findings)

__all__ = ["ReviewService", "ReviewStore", "DEFAULT_REVIEW_TIMEOUT_MS",
           "REVIEW_POLL_INTERVAL_S"]

DEFAULT_REVIEW_TIMEOUT_MS = 600000  # opencode 完成超时缺省（Req: F345；
# Req: F354 busy 与无 assistant 两等待共用同一 deadline）
REVIEW_POLL_INTERVAL_S = 0.2  # opencode 轮询间隔（Req: F354——200ms 避免宿主 50ms 高频）
_SYSTEM = "system-agorad"  # 与 workflows.registry.SYSTEM_PRINCIPAL 同值
_MODES = ("verify_only", "opencode", "command", "attestation")
_RUN_MODES = ("opencode", "command")  # run 受理的执行模式（attestation
# 走 attest 专面——人审闸＋组合键隔离，评审环 C1/F2）
_ATTEST_MODES = ("opencode", "command", "attestation")  # attest 受理的
# review_policy.mode（机器任务真实人工恢复，Req: F356；verify_only 拒）
_RE_SHA = re.compile(r"[0-9A-Fa-f]{40}\Z")
_SURROGATE = re.compile(r"[\ud800-\udfff]")
_BLOCKING = frozenset({"blocker", "high"})

# per-review-id 执行互斥（进程内；同 task.py _TASK_LOCKS 口径）——并发
# 同组合双驱动零重复副作用（评审环 B5）
_EXEC_LOCKS_GUARD = threading.Lock()
_EXEC_LOCKS = weakref.WeakValueDictionary()


def _exec_lock(rid):
    with _EXEC_LOCKS_GUARD:
        lk = _EXEC_LOCKS.get(rid)
        if lk is None:
            lk = threading.Lock()
            _EXEC_LOCKS[rid] = lk
        return lk


def _ms(v):
    """毫秒时间戳数值守卫（bool 拒；网关面外部门数据，Req: F354）。"""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _reject_surrogates(value, name):
    """孤立代理对拒（trust boundary：'\ud800' 等 UTF-8 不可编码 str 穿
    两级 JSON 闸后在 store encode 崩 StorageError＝5xx，评审环 B4）。"""
    if isinstance(value, str):
        if _SURROGATE.search(value):
            raise ApiError(code="invalid_argument",
                           message=f"{name} 含孤立代理对（UTF-8 不可编码）")
    elif isinstance(value, dict):
        for k, v in value.items():
            _reject_surrogates(k, f"{name} 键")
            _reject_surrogates(v, name)
    elif isinstance(value, list):
        for v in value:
            _reject_surrogates(v, name)


@runtime_checkable
class ReviewStore(Protocol):
    """review 持久化最小面（真实存储同形子集，实例注入）。"""

    def uow(self): ...
    def get_task_v4(self, task_id): ...
    def tasks_v4_all(self): ...
    def put_review_v4(self, data) -> dict: ...
    def get_review_v4(self, review_id): ...
    def reviews_v4_all(self): ...


def review_to_data(r: Review) -> dict:
    """Review → canonical dict（version=0 供 store 派号；嵌套深拷贝）。"""
    return {"id": r.id, "task_id": r.task_id, "head_sha": r.head_sha,
            "base_sha": r.base_sha, "mode": r.mode,
            "state": r.state.value, "version": 0,
            "findings": [dict(f) for f in r.findings],
            "reviewer": dict(r.reviewer), "evidence": dict(r.evidence),
            "policy_version": r.policy_version,
            "created_at_ms": r.created_at_ms, "updated_at_ms": r.updated_at_ms}


def review_from_data(d: dict) -> Review:
    """store dict → Review（state 由 value 还原；dict 键由 store 契约保）。"""
    return Review(id=d["id"], task_id=d["task_id"], head_sha=d["head_sha"],
                  base_sha=d["base_sha"], mode=d["mode"],
                  state=ReviewState(d["state"]), version=d["version"],
                  findings=[dict(f) for f in d.get("findings") or ()],
                  reviewer=dict(d.get("reviewer") or {}),
                  evidence=dict(d.get("evidence") or {}),
                  policy_version=d.get("policy_version", 1),
                  created_at_ms=d.get("created_at_ms", 0),
                  updated_at_ms=d.get("updated_at_ms", 0))


class ReviewService:
    """review 资源统一入口：run/attest 写面＋get/list 只读面。"""

    def __init__(self, store: ReviewStore, operations: OperationService, *,
                 clock=None, sessions=None, command_runner=None,
                 env_builder=None):
        self._store = store
        self._operations = operations
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._sessions = sessions
        self._runner = command_runner
        self._env_builder = env_builder

    # ---- 共用小闸（同 task/mailbox 口径） ----

    @staticmethod
    def _role(role):
        if isinstance(role, Role):
            return role
        try:
            return Role(role)
        except ValueError:
            raise ApiError(code="invalid_argument",
                           message=f"未知 role: {role!r}") from None

    @staticmethod
    def _seg(principal_id, name="principal_id"):
        if not isinstance(principal_id, str) or not principal_id:
            raise ApiError(code="invalid_argument", message=f"{name} 须非空 str")
        return principal_id

    def _sha(self, value, name):
        if not isinstance(value, str) or not _RE_SHA.fullmatch(value):
            raise ApiError(code="invalid_argument",
                           message=f"{name} 须完整 40 位 hex")
        return value.lower()  # 小写归一

    @staticmethod
    def _mode(mode):
        if not isinstance(mode, str) or mode not in _MODES:
            raise ApiError(code="invalid_argument",
                           message=f"mode 非法: {mode!r}（可选: "
                                   f"{'|'.join(_MODES)}）")
        return mode

    @staticmethod
    def _op_id(operation_id):
        if not isinstance(operation_id, str) or not operation_id \
                or ":" in operation_id:
            raise ApiError(code="invalid_argument",
                           message="operation_id 须非空 str 且不含 ':'")
        return operation_id

    @staticmethod
    def _int_version(expected_version):
        if isinstance(expected_version, bool) \
                or not isinstance(expected_version, int):
            raise ApiError(code="invalid_argument",
                           message="expected_version 须 int（bool 拒）")
        return expected_version

    def _policy(self, task, mode):
        """task.review_policy 一致闸（缺省 verify_only；不一致
        state_conflict）。返回 policy_version 作幂等键分量。"""
        policy = task.get("review_policy") or {}
        if mode != policy.get("mode", "verify_only"):
            raise ApiError(code="state_conflict",
                           message=f"mode {mode} 与 review_policy "
                                   f"{policy.get('mode', 'verify_only')!r} 不一致")
        pv = policy.get("policy_version", 1)
        if isinstance(pv, bool) or not isinstance(pv, int) or pv < 1:
            raise ApiError(code="invalid_argument",
                           message="review_policy.policy_version 须正 int")
        return pv

    def _attest_policy(self, task):
        """attest 的 policy 闸（Req: F356）：mode∈{opencode,command,
        attestation} 放行——机器任务真实人工恢复不再被强制 mode==
        attestation；verify_only（含缺省）仍 state_conflict。policy_
        version 继承当前 review_policy 并严格校验正 int（bool 拒）。"""
        policy = task.get("review_policy") or {}
        if policy.get("mode", "verify_only") not in _ATTEST_MODES:
            raise ApiError(code="state_conflict",
                           message=f"attestation 不受理 review_policy "
                                   f"{policy.get('mode', 'verify_only')!r}"
                                   "（仅 opencode/command/attestation）")
        pv = policy.get("policy_version", 1)
        if isinstance(pv, bool) or not isinstance(pv, int) or pv < 1:
            raise ApiError(code="invalid_argument",
                           message="review_policy.policy_version 须正 int")
        return pv

    # ---- 幂等组合键（不含 session id） ----

    @staticmethod
    def _combo(task_id, head, base, mode, pv, command):
        return (task_id, head, base, mode, pv, command)

    @staticmethod
    def _row_combo(row):
        # command 分量仅 command 模式取 evidence——attestation evidence
        # 调用方自由 dict，含 "command" 键也不进组合键（评审环 ocr#6）
        return (row["task_id"], row["head_sha"], row["base_sha"],
                row["mode"], row["policy_version"],
                row["evidence"].get("command") if row["mode"] == "command"
                else None)

    def _find_by_combo(self, combo):
        for row in self._store.reviews_v4_all():
            if self._row_combo(row) == combo:
                return row
        return None

    def _current(self, review_id):
        """当前态 review dict（重放返回最新版本——superseded 链可见）。"""
        row = self._store.get_review_v4(review_id)
        if row is None:  # 弃单极小窗：按 create 结果兜底
            raise ApiError(code="not_found",
                           message=f"review 不存在: {review_id}")
        return row

    # ---- run（Req: F345 规则 1-6） ----

    def run(self, task_id, head_sha, base_sha, expected_version, mode,
            operation_id, command=None, *, actor_principal_id=None,
            actor_role=None) -> dict:
        tid = self._seg(task_id, "task_id")
        head, base = self._sha(head_sha, "head_sha"), self._sha(base_sha,
                                                                "base_sha")
        self._int_version(expected_version)
        mode = self._mode(mode)
        op_id = self._op_id(operation_id)
        task = self._store.get_task_v4(tid)
        if task is None:
            raise ApiError(code="not_found", message=f"task 不存在: {tid}")
        principal = _SYSTEM  # 缺省＝Completion 内部 system 调用（F345 不变）
        if actor_principal_id is not None or actor_role is not None:
            # Req: F359——transport 恒传 authenticate actor；仅 root 或
            # 任务 owner dispatcher（worker/非 owner 拒），canonical
            # payload 不变、operation principal 透传该 actor
            # （verify_only 例外——Req: F360 恒 system-agorad）
            principal = self._seg(actor_principal_id)
            role = self._role(actor_role)
            if role is Role.WORKER:
                raise ApiError(code="unauthorized",
                               message="review.run 仅 root 或任务 owner "
                                       "dispatcher")
            if role is Role.DISPATCHER \
                    and task["owner_principal_id"] != principal:
                raise ApiError(code="unauthorized",
                               message=f"task {tid} 非 {principal} 所有")
        pv = self._policy(task, mode)
        if mode == "verify_only":
            # Req: F360——授权（root/owner gate）与记账 principal 分离：
            # 稳定键只认 system-agorad，调用方 actor 不分账
            return self._run_verify_only(tid)
        if mode not in _RUN_MODES:  # attestation 走 attest 专面（人审闸＋
            # 组合键隔离——机器 run 不得产 attestation review，评审环 C1/F2）
            raise ApiError(code="invalid_argument",
                           message="run 仅受理 verify_only/opencode/command"
                                   "——attestation 走 attest")
        command_norm = None
        if mode == "command":
            if not isinstance(command, str) or not command.strip():
                raise ApiError(code="invalid_argument",
                               message="command 须非空 str")
            command_norm = command.strip()  # 规范化＝strip，不折空白
            _reject_surrogates(command_norm, "command")  # 孤立代理对拒
                                                     # （UTF-8 不可编码，评审环 B4）
        # opencode/command 恒需真实评审 checkout（env_builder/project_dir）
        if mode in ("opencode", "command") and (
                self._env_builder is None or not task.get("project_dir")):
            raise ApiError(code="state_conflict",
                           message="opencode/command 需 env_builder＋"
                                   "task.project_dir（真实评审 checkout）")
        if mode == "command" and self._runner is None:
            raise ApiError(code="state_conflict",
                           message="command 模式需 command_runner")
        if mode == "opencode" and self._sessions is None:
            raise ApiError(code="state_conflict",
                           message="opencode 模式需 sessions 网关")
        combo = self._combo(tid, head, base, mode, pv, command_norm)
        hit = self._find_by_combo(combo)
        if hit is not None:  # 同组合重放（异 operation_id 亦然；含崩溃
            # 遗留 queued 的收殓驱动——评审环 B3）
            self._drive_if_queued(hit["id"], task, command_norm)
            return self._current(hit["id"])
        payload = {"task_id": tid, "head_sha": head, "base_sha": base,
                   "mode": mode, "policy_version": pv,
                   "command": command_norm}
        out = self._operations.execute(
            action="review_run", principal_id=principal, operation_id=op_id,
            payload=payload, expected_version=expected_version,
            current_version=lambda: self._store.get_task_v4(tid)["version"],
            mutate=lambda: self._start_mutate(combo, mode, command_norm))
        self._drive_if_queued(out.result["review"]["id"], task, command_norm)
        return self._current(out.result["review"]["id"])

    def _drive_if_queued(self, rid, task, command_norm):
        """queued 驱动唯一入口（per-review 锁＋锁下状态复核）：并发双驱动
        零重复副作用（评审环 B5），崩溃遗留 queued 由任意同组合调用收殓
        （评审环 B3）；执行恒在 UoW 外。"""
        if self._store.get_review_v4(rid)["state"] != "queued":
            return
        with _exec_lock(rid):
            cur = self._store.get_review_v4(rid)
            if cur["state"] != "queued":  # 他驱动已完成/被 superseded
                return
            self._execute_and_finish(cur, task, command_norm)

    def _run_verify_only(self, tid) -> dict:
        """稳定 operation_id＋expected_version=None：换 operation_id/
        任务版本变化/调用方 principal 变化均重放，重复调用只记一次
        （Req: F345 规则 1；Req: F360——principal 恒 system-agorad，
        授权在 run 入口做，actor 不进幂等键）。"""
        def mutate():
            return {"status": "review_not_required", "task_id": tid,
                    "mode": "verify_only"}
        self._operations.execute(
            action="review_not_required", principal_id=_SYSTEM,
            # ':' 禁入 store ident 段——落键 '_' 派生（Req: F360 前按
            # actor 分账三条；今 principal 固定，跨 operation_id/
            # task.version/调用方 principal 均恰一条）
            operation_id=f"review-not-required_{tid}",
            payload={"task_id": tid, "mode": "verify_only"},
            expected_version=None, current_version=lambda: None,
            mutate=mutate)
        return {"status": "review_not_required", "task_id": tid,
                "mode": "verify_only"}

    def _start_mutate(self, combo, mode, command_norm) -> dict:
        hit = self._find_by_combo(combo)
        if hit is not None:  # UoW 内二次查重：并发同组合收敛
            return {"review": hit}
        now = self._clock()
        rid = "rv-" + secrets.token_hex(6)
        reviewer = {"principal_id": f"pr-reviewer-{combo[0]}",
                    "role": "worker"}  # 复用 task worker principal 禁止
        evidence = {"command": command_norm} if mode == "command" else {}
        r = Review(id=rid, task_id=combo[0], head_sha=combo[1],
                   base_sha=combo[2], mode=mode, state=ReviewState.QUEUED,
                   version=0, findings=[], reviewer=reviewer,
                   evidence=evidence, policy_version=combo[4],
                   created_at_ms=now, updated_at_ms=now)
        stored = self._store.put_review_v4(review_to_data(r))
        self._supersede_olds(combo[0], rid, now)
        return {"review": stored}

    def _supersede_olds(self, task_id, keep_id, now):
        """同 task 旧 review（非终态 cancelled/superseded）→ superseded，
        历史全保留（Req: F345 规则 6）。"""
        for row in self._store.reviews_v4_all():
            if row["task_id"] != task_id or row["id"] == keep_id \
                    or row["state"] in ("cancelled", "superseded"):
                continue
            r = transition_review(review_from_data(row),
                                  ReviewState.SUPERSEDED, now)
            self._store.put_review_v4(review_to_data(r))

    # ---- 模式执行（恒在 UoW 外；终态落账见 _finish） ----

    def _execute_and_finish(self, cur, task, command_norm):
        try:
            if cur["mode"] == "command":
                outcome = self._exec_command(cur, task, command_norm)
            else:
                outcome = self._exec_opencode(cur, task)
        except Exception as exc:  # 网关/runner 异常均 error 不变绿
            outcome = {"error": f"internal: {exc}", "findings": [],
                       "evidence": {}}
        self._finish(cur["id"], outcome)

    def _checkout(self, task, base_sha):
        # base_sha 走关键字——真实 gitx.build_env_at(project_dir, tid,
        # branch=None, base_sha=None)，位置传参落 branch 形参（评审环 B1）
        return self._env_builder.build_env_at(task["project_dir"],
                                              task["id"], base_sha=base_sha)

    def _exec_command(self, cur, task, command_norm) -> dict:
        cwd = self._checkout(task, cur["base_sha"])
        env = {"AGORA_REVIEW_TASK_ID": cur["task_id"],
               "AGORA_REVIEW_BASE": cur["base_sha"],
               "AGORA_REVIEW_HEAD": cur["head_sha"],
               "AGORA_REVIEW_OUT": "review.json"}
        res = self._runner.run_review(command_norm, cwd, env,
                                      DEFAULT_REVIEW_TIMEOUT_MS)
        evidence = {"command": command_norm}
        if not isinstance(res, dict):
            return {"error": "command_runner 返回非 dict", "findings": [],
                    "evidence": evidence}
        evidence["rc"] = res.get("rc")
        if res.get("error"):
            evidence["error"] = str(res["error"])
            return {"error": f"command unavailable: {res['error']}",
                    "findings": [], "evidence": evidence}
        rc = res.get("rc")
        if isinstance(rc, bool) or not isinstance(rc, int):
            return {"error": f"rc 非法: {rc!r}", "findings": [],
                    "evidence": evidence}
        if rc >= 2:  # rc≥2 恒 error（协议规则 5）
            return {"error": f"command rc={rc}", "findings": [],
                    "evidence": evidence}
        findings, err = self._parse_report(res.get("report"), cur)
        if err:
            return {"error": err, "findings": [], "evidence": evidence}
        return {"findings": findings, "evidence": evidence, "error": None}

    def _exec_opencode(self, cur, task) -> dict:
        cwd = self._checkout(task, cur["base_sha"])
        boot = (f"Review task {cur['task_id']}: base {cur['base_sha']} → "
                f"head {cur['head_sha']}（checkout {cwd}）。完成后输出 JSON "
                f"report：{{\"head\":…,\"base\":…,\"findings\":[…]}}，"
                "findings 每项含 severity/code/message/path/line/rule_id。")
        sid = self._sessions.create(cwd, boot, model=task.get("model"),
                                    harness=task.get("harness"))
        # model/harness 走关键字——真实网关 HarnessRouter.create(env, boot,
        # title=None, model=None, harness=None)，位置传参错位落 title
        # （评审环 B2）
        deadline = self._clock() + DEFAULT_REVIEW_TIMEOUT_MS
        evidence = {"session_id": sid}
        while self._clock() < deadline:
            sess = self._sessions.session(sid)
            if sess is None:  # 会话缺席 fail-closed（Req: F354 完成判断＝busy 口径）
                return {"error": f"session 不存在: {sid}", "findings": [],
                        "evidence": evidence}
            tm = sess.get("time") if isinstance(sess, dict) else None
            if isinstance(tm, dict) and _ms(tm.get("updated")) \
                    and _ms(tm.get("idle")) and tm["updated"] > tm["idle"]:
                time.sleep(REVIEW_POLL_INTERVAL_S)  # busy＝回合未落，不读报告
                continue
            text = self._assistant_report(sid)
            if text is None:  # 启动竞态：继续有界等待，禁把 user/idle 当空报告
                time.sleep(REVIEW_POLL_INTERVAL_S)
                continue
            findings, err = self._parse_report(text, cur)
            if err:
                return {"error": err, "findings": [], "evidence": evidence}
            return {"findings": findings, "evidence": evidence, "error": None}
        return {"error": f"timeout after {DEFAULT_REVIEW_TIMEOUT_MS}ms",
                "findings": [], "evidence": evidence}

    def _assistant_report(self, sid):
        """messages(sid) 末条 assistant 的 text parts 拼接（Req: F354）；
        尾随 idle/tool/user 不阻止取件；无 assistant→None＝继续等待，
        assistant 已现无文本→""（settled 空报告，空输出闸立即 error）。
        shortcut: oc messages 单页缺省 50 条——超长转录可能取不到 assistant，fail-closed 走 timeout/error，分页另单。
        """
        for m in reversed(self._sessions.messages(sid)):
            if not isinstance(m, dict) \
                    or (m.get("type") or m.get("role")) != "assistant":
                continue
            content = m.get("content")
            if isinstance(content, str):  # 顶层 content 串形状
                return content
            parts = []
            for p in content if isinstance(content, list) else []:
                if isinstance(p, str):
                    parts.append(p)
                elif isinstance(p, dict) and p.get("type") in (None, "text") \
                        and isinstance(p.get("text"), str):
                    parts.append(p["text"])
            return "".join(parts)
        return None

    def _parse_report(self, report, cur):
        """OUT 报文闸：true/空/坏 JSON/错 head/base/findings 均 error
        （返回 (findings, error)，不变绿；Req: F345 协议）。"""
        if not isinstance(report, str) or not report.strip():
            return None, "report 空输出"
        try:
            data = json.loads(report)
        except ValueError:
            return None, "report 非 JSON"
        if not isinstance(data, dict):
            return None, f"report 非对象: {data!r}"
        if data.get("head") != cur["head_sha"] \
                or data.get("base") != cur["base_sha"]:
            return None, "report head/base 与本 run 不符"
        try:
            findings = validate_findings(data.get("findings"))
            for f in findings:  # 机器产出照过 trust boundary 闸（B4）
                _reject_surrogates(f, "report finding")
        except ApiError as err:
            return None, f"report findings 非法: {err.message}"
        return findings, None

    def _finish(self, rid, outcome):
        """queued→running→terminal 落账（UoW 内；superseded 中途截胡零写）。"""
        findings = outcome.get("findings") or []
        error = outcome.get("error")
        with self._store.uow():
            row = self._store.get_review_v4(rid)
            if row is None or row["state"] != "queued":
                return  # 已被新 run superseded/cancelled——终态零写
            now = self._clock()
            r = transition_review(review_from_data(row), ReviewState.RUNNING,
                                  now)
            r = replace(r, findings=validate_findings(findings),
                        evidence={**r.evidence, **(outcome.get("evidence")
                                                   or {})})
            self._store.put_review_v4(review_to_data(r))
            terminal = (ReviewState.ERROR if error
                        else (ReviewState.FAILED
                              if any(f["severity"] in _BLOCKING
                                     for f in r.findings)
                              else ReviewState.PASSED))
            if error:
                r = replace(r, evidence={**r.evidence,
                                         "error": str(error)})
            r = transition_review(r, terminal, self._clock())
            self._store.put_review_v4(review_to_data(r))

    # ---- attest（Req: F345 规则 2/6/7） ----

    _ATTEST_KEYS = frozenset({"head_sha", "base_sha", "findings", "reviewer",
                              "evidence"})

    def attest(self, actor_principal_id, actor_role, task_id, attestation,
               expected_version, operation_id) -> dict:
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        tid = self._seg(task_id, "task_id")
        op_id = self._op_id(operation_id)
        self._int_version(expected_version)
        if role.value == "worker":  # worker assignee 即使在场也拒
            raise ApiError(code="unauthorized",
                           message="attestation 仅 root 或任务 owner dispatcher")
        if not isinstance(attestation, dict) \
                or set(attestation) != self._ATTEST_KEYS:
            raise ApiError(code="invalid_argument",
                           message="attestation 须完整 head/base/findings/"
                                   "reviewer/evidence 五键")
        _reject_surrogates(attestation, "attestation")  # 评审环 B4
        head = self._sha(attestation["head_sha"], "head_sha")
        base = self._sha(attestation["base_sha"], "base_sha")
        try:
            findings = validate_findings(attestation["findings"])
        except ApiError as err:
            raise ApiError(code="invalid_argument",
                           message=f"findings 非法: {err.message}") from None
        reviewer, evidence = attestation["reviewer"], attestation["evidence"]
        if not isinstance(reviewer, dict) or not isinstance(evidence, dict):
            raise ApiError(code="invalid_argument",
                           message="reviewer/evidence 须 dict")
        task = self._store.get_task_v4(tid)
        if task is None:
            raise ApiError(code="not_found", message=f"task 不存在: {tid}")
        if role.value == "dispatcher" \
                and task["owner_principal_id"] != actor:
            raise ApiError(code="unauthorized",
                           message=f"task {tid} 非 {actor} 所有")
        pv = self._attest_policy(task)  # 机器 policy 放行（Req: F356）
        combo = self._combo(tid, head, base, "attestation", pv, None)
        hit = self._find_by_combo(combo)
        if hit is not None:
            return self._current(hit["id"])
        payload = {"task_id": tid, "head_sha": head, "base_sha": base,
                   "findings": findings, "reviewer": reviewer,
                   "evidence": evidence, "policy_version": pv}
        out = self._operations.execute(
            action="review_attest", principal_id=actor, operation_id=op_id,
            payload=payload, expected_version=expected_version,
            current_version=lambda: self._store.get_task_v4(tid)["version"],
            mutate=lambda: self._attest_mutate(combo, findings, reviewer,
                                               evidence))
        return self._current(out.result["review"]["id"])

    def _attest_mutate(self, combo, findings, reviewer, evidence) -> dict:
        hit = self._find_by_combo(combo)
        if hit is not None:
            return {"review": hit}
        now = self._clock()
        rid = "rv-" + secrets.token_hex(6)
        r = Review(id=rid, task_id=combo[0], head_sha=combo[1],
                   base_sha=combo[2], mode="attestation",
                   state=ReviewState.QUEUED, version=0,
                   findings=validate_findings(findings),
                   reviewer=dict(reviewer), evidence=dict(evidence),
                   policy_version=combo[4], created_at_ms=now,
                   updated_at_ms=now)
        stored = self._store.put_review_v4(review_to_data(r))
        self._supersede_olds(combo[0], rid, now)
        # 同 UoW 内直达终态：blocker/high→failed 否则 passed（无外部执行）
        r = transition_review(review_from_data(stored), ReviewState.RUNNING,
                              now)
        r = transition_review(
            r, ReviewState.FAILED if any(f["severity"] in _BLOCKING
                                         for f in r.findings)
            else ReviewState.PASSED, self._clock())
        return {"review": self._store.put_review_v4(review_to_data(r))}

    # ---- get/list 只读面（scope 同 task 可见性） ----

    def get(self, actor_principal_id, actor_role, review_id):
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        if not isinstance(review_id, str) or not review_id:
            raise ApiError(code="invalid_argument", message="review_id 须非空 str")
        row = self._store.get_review_v4(review_id)
        if row is None or not self._visible(actor, role, row):
            return None  # 缺席与 scope 外同形——不漏存在性
        return row

    def list(self, actor_principal_id, actor_role, task_id, mode=None,
             state=None, page_token=None, limit=20) -> dict:
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        tid = self._seg(task_id, "task_id")
        if isinstance(limit, bool) or not isinstance(limit, int) \
                or not 1 <= limit <= 50:
            raise ApiError(code="invalid_argument",
                           message="limit 须 int 1..50（bool 拒）")
        if page_token is not None and (not isinstance(page_token, str)
                                       or not page_token):
            raise ApiError(code="invalid_argument",
                           message="page_token 须非空 str review id（或缺省）")
        for nm, v, allowed in (("mode", mode, _MODES),
                               ("state", state,
                                tuple(s.value for s in ReviewState))):
            if v is None:
                continue
            if not isinstance(v, str) or v not in allowed:
                raise ApiError(code="invalid_argument",
                               message=f"未知 {nm}: {v!r}（可选: "
                                       f"{'|'.join(allowed)}）")
        empty = {"items": [], "next_page_token": None}
        task = self._store.get_task_v4(tid)
        if task is None or not self._visible(actor, role, {"task_id": tid}):
            return empty  # task 缺席/scope 外同形空页
        rows = [r for r in self._store.reviews_v4_all()
                if r["task_id"] == tid
                and (mode is None or r["mode"] == mode)
                and (state is None or r["state"] == state)]
        rest = [r for r in rows if r["id"] > page_token] \
            if page_token else rows
        page = rest[:limit]
        return {"items": page,
                "next_page_token": page[-1]["id"]
                if len(rest) > limit else None}

    def _visible(self, actor, role, row):
        """review 可见性＝task 可见性（owner 语义）：root 全量；
        dispatcher own＋parent/after 后代闭包；worker assignee=self 或
        直接 own；task 缺席 fail-closed。"""
        if role.value == "root":
            return True
        task = self._store.get_task_v4(row["task_id"])
        if task is None:
            return False  # task 缺席：非 root 不见（不漏存在性）
        if role.value == "dispatcher":
            return row["task_id"] in self._dispatch_visible(actor)
        return (task.get("assignee_principal_id") == actor
                or task["owner_principal_id"] == actor)

    def _dispatch_visible(self, actor):
        """dispatcher 任务可见集：own ＋ parent/after 后代闭包（同 task）。"""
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
        return vis
