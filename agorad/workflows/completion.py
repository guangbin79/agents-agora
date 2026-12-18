"""agorad.workflows.completion — 版本钉住的完成工作流（Req: F355）。

complete(actor, role, task_id, expected_version, result, operation_id)
-> {task, run, outcome}：入口 task_lock 仅覆盖校验＋accept＋ensure_run
（drive 不持锁；装配侧 gate_state=gate.in_gate）。result 严格二选一
（commit 40hex 小写归一／out_of_band）；managed/external 必须 commit、
OOB 必须 OOB 且仅 verify_only review mode，不匹配 state_conflict 零
operation。accept＝独立稳定 operation（completion_accept、expected_
version CAS）running→done＋写 completion_result；随后 ensure completion
run（registry 钉版本，重启不漂移）。accept↔run crash：done＋相同
result 恢复（同/异 caller op 皆可），异 result state_conflict；resume
禁读 live HEAD（head＝持久 result.sha、base＝gate.env_base）。commit
初次 accept 要求 current_head==result.sha 且 env_base 为 40hex。

drive＝WorkflowExecutor 逐 step：start(verify_env)→review→integration→
delivery；每 step finish 同 UoW 结算 task+run（mutate 内重读校验，外层
零 task CAS），结算点复核 cancel queued→completion_cancel 收口
（suppressed_by_cancel）。delivery 外发＋结算持同一 task_lock 与
cancel 互斥（queued 零外发；closed 后 cancel 被终态闸拒）；外发前重读
live current_head 安全复核（不进 canonical），漂移即 completion_settle
reopened（outcome=head_changed，零 delivery）。F430：主支前移同收口——
宿主集成相位 rebase 冲突（outcome=conflict）与交付 non-ff 都映射
head_changed（reopened/succeeded/零交付，冲突清单经宿主两步通知送达
worker），零 blocked 判死。managed/OOB 全绿同 UoW
done→merged→closed 两跳＋run SUCCEEDED；external（Req: F357）delivery
零 effect plan，绿后驻留 done+awaiting_external（version+1，handoff 入
delivery，run SUCCEEDED），notify effect_id=<run_id>-notify-await-0
probe-first 零重复，notify 已记录后 complete 重入 state_conflict；
notify 仅在终态提交后经 gate 纯通知（effect_id probe-first，重放零重复
外发）；closed/awaiting＋相同 result 重入纯通知 resume，其他重入
state_conflict。reverify（Req: F357）：done 驻留重排（①task_reverify
CAS bump＋②ensure run 跨 task_lock，②前重读防 cancel 孤儿 run）。

review：verify_only 经 ReviewService 稳定记 review_not_required 恰一次；
opencode/command 无当前证明时 run 同组合（调用恒在 Completion
operation/UoW 外；expected_version＝accept 后重读 task.version，
version_conflict＋queued 走 cancel 结算）；attestation 只认已有当前
passed attestation（禁 run），缺席→done/FAILED review_required；
failed→reopened/SUCCEEDED；error→done/FAILED（证据保留、零自动重试，
同 head/base passed attestation 后再次 complete 继续）。run 的确定性
invalid_argument/state_conflict（缺 command/env_builder/sessions 等）
同收口 review_error→done/FAILED 不留 waiting；非 queued version_
conflict 与 not_found 仍穿出（Req: F356）。delivery 前证明被外部
new head/base run supersede→state_conflict fail-closed 零外发，attest
pinned 后重入恢复。状态映射与 Gate 幂等全录 docs/reqs/entries/F355.md。
"""
import dataclasses
import re
import time

from agorad.api import ApiError
from agorad.access.completion_gate import (COMPLETION_EFFECT,
                                           EFFECT_PRINCIPAL,
                                           GateUnavailable,
                                           RecoverableGateError)
from agorad.application.task import (data_to_resource, resolve_waiters,
                                     resource_to_data, task_lock)
from agorad.model import (Role, TaskState, transition_task, WorkflowName,
                          WorkflowRunState)
from agorad.workflows.executor import WorkflowExecutor
from agorad.workflows.registry import (Effect, EffectPlan, SYSTEM_PRINCIPAL,
                                       run_from_data)

__all__ = ["CompletionWorkflow", "CompletionEffectRunner", "DELIVERED",
           "AWAITING_EXTERNAL", "CANCELLED_OUTCOME"]

_WORKFLOW_VERSION = 1
DELIVERED = "delivered"
AWAITING_EXTERNAL = "awaiting_external"  # Req: F357 external 驻留 outcome
CANCELLED_OUTCOME = "suppressed_by_cancel"
_ZEROS = "0" * 40  # ReviewService 形参闸需 40hex（verify_only 不落账）
_INFLIGHT = frozenset(s.value for s in (WorkflowRunState.PENDING,
                                        WorkflowRunState.RUNNING,
                                        WorkflowRunState.WAITING))
_TERMINAL = frozenset(s.value for s in (WorkflowRunState.SUCCEEDED,
                                        WorkflowRunState.FAILED,
                                        WorkflowRunState.CANCELLED))
_SHA_RE = re.compile(r"[0-9A-Fa-f]{40}\Z")
# 步骤冻结：step→(effect action, next_step)；next_step "done"＝终局
_STEPS = {"start": ("verify_env", "review"),
          "review": ("review", "integration"),
          "integration": ("verify_integration", "delivery"),
          "delivery": ("deliver", "done")}
# step→(失败 task 态, outcome 名)；infra→run FAILED 的 outcome 名
_FAIL_TO = {"start": (TaskState.VERIFY_FAILED, "env_verify_failed"),
            "integration": (TaskState.REOPENED, "integration_failed"),
            "review": (TaskState.REOPENED, "review_failed")}
_INFRA_NAME = {"start": "env_verify_infra_error",
               "integration": "integration_infra_error",
               "review": "review_error"}


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


def _err(code, message) -> ApiError:
    return ApiError(code=code, message=message)


class _Shell(Exception):
    """frozen ApiError 不可穿 UoW CM——mutate 内抛壳，CM 外转真错（F317）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


class _CancelQueued(Exception):
    """cancel queued（或已 cancelled）壳：结算点复核命中，转收口。"""


class _HeadChanged(Exception):
    """delivery 前 live current_head 漂移壳：零外发，转 settle reopened。"""


def _run_to_data(run) -> dict:
    return {"id": run.id, "name": run.name.value,
            "workflow_version": run.workflow_version, "version": run.version,
            "state": run.state.value, "step": run.step, "attempt": run.attempt,
            "task_id": run.task_id, "created_at_ms": run.created_at_ms,
            "updated_at_ms": run.updated_at_ms}


class CompletionEffectRunner:
    """F340 EffectRunner 契约实现（run 位置构造期钉死，每 step 新实例）。
    效果＝gate 效果＋review 判定；finish＝task+run 同 UoW 结算＋cancel
    复核。workflow 零 Gitx/runner/SessionGateway 直调——宿主面全经
    CompletionGate。"""

    def __init__(self, store, operations, gate, review, *, run_id, step,
                 attempt, task_id, clock=None):
        self._store = store
        self._operations = operations
        self._gate = gate
        self._review = review
        self._run_id = run_id
        self._step = step
        self._attempt = attempt
        self._task_id = task_id
        self._clock = clock or (lambda: int(time.time() * 1000))

    def execute(self, effect) -> dict:
        return getattr(self, f"_do_{effect.action}")(effect)

    def finish(self, run_id, outcome) -> dict:
        """独立 UoW：cancel queued 复核→outcome 分支结算 task+run 同账。"""
        now = self._clock()
        payload = {k: outcome[k] for k in
                   ("run_id", "step", "attempt", "workflow_version")}

        def mutate():
            cur = self._store.get_workflow_run(run_id)
            if cur is None:
                raise _Shell(_err("not_found",
                                  f"workflow run 不存在: {run_id}"))
            if cur["state"] in _TERMINAL:
                raise _Shell(_err("state_conflict",
                                  f"run 已终态 {cur['state']}，禁重复 finish"))
            task_row = self._store.get_task_v4(self._task_id)
            if task_row.get("state") == "cancelled" \
                    or task_row.get("cancel_state") == "queued":
                raise _CancelQueued()  # 下一安全点：取消收口，停后续效果
            if task_row.get("state") != "done":
                raise _Shell(_err("state_conflict", f"complete 结算须 done，"
                                  f"得 {task_row.get('state')}"))
            settle = self._settle(outcome, task_row, cur, now)
            return {**outcome, "task": settle["task"], "run": settle["run"],
                    "outcome": settle["outcome"]}

        res = self._operations.execute(
            "workflow_finish", SYSTEM_PRINCIPAL,
            f'{outcome["run_id"]}-{outcome["step"]}-{outcome["attempt"]}',
            payload=payload, expected_version=None,
            current_version=lambda: (self._store.get_workflow_run(run_id)
                                     or {}).get("version"),
            mutate=mutate)
        return res.result

    # ---- 效果 ----

    def _effect_id(self, effect) -> str:
        return f"{self._run_id}-{self._step}-{self._attempt}-" \
               f"{effect.audit['idx']}"

    def _pinned(self, effect):
        """head/base＝持久 completion_result＋effect 记录（禁 live HEAD）。"""
        p = effect.params
        return p.get("task_id"), p.get("head"), p.get("base")

    def _do_verify_env(self, effect) -> dict:
        tid, head, base = self._pinned(effect)
        out = self._gate.verify_env(tid, head, base, self._effect_id(effect))
        return {"outcome": out.get("outcome")}

    def _do_verify_integration(self, effect) -> dict:
        tid, head, base = self._pinned(effect)
        out = self._gate.verify_integration(tid, head, base,
                                            self._effect_id(effect))
        return {"outcome": out.get("outcome"),
                "conflict_files": out.get("conflict_files")}

    def _do_deliver(self, effect) -> dict:
        p = effect.params
        task_row = self._store.get_task_v4(p["task_id"])
        if task_row.get("cancel_state") == "queued" \
                or task_row.get("state") == "cancelled":
            raise _CancelQueued()  # queued 已存在：零外发
        if task_row.get("state") != "done":
            raise _Shell(_err("state_conflict",
                              f"delivery 须 done，得 {task_row.get('state')}"))
        result = task_row.get("completion_result") or {}
        oob = result.get("kind") == "out_of_band"
        head, base = (None, None) if oob else (result.get("sha"),
                                               p.get("base"))
        if not oob:  # 最终 delivery 前安全复核（不进 canonical）
            if self._gate.current_head(p["task_id"]) != head:
                raise _HeadChanged()
            policy = (task_row.get("review_policy") or {}) \
                .get("mode", "verify_only")
            if policy != "verify_only" \
                    and self._proof(p["task_id"], head, base, None) is None:
                # 无 UoW 现场：直接 ApiError（门内证明被外部 supersede 的
                # fail-closed 信号——attest pinned 后重入恢复，Req: F356）
                raise _err("state_conflict",
                           "交付前无当前 head/base 的 passed review")
        out = self._gate.deliver(p["task_id"], head, base,
                                 self._effect_id(effect),
                                 integration_sha=p.get("integration_sha"))
        if out.get("outcome") == "head_changed":
            # F430 主支在集成验证后又动了：零交付，head_changed 收口退 worker
            raise _HeadChanged()
        return {"outcome": out.get("outcome"), "error": out.get("error")}

    def _do_review(self, effect) -> dict:
        p = effect.params
        tid = p["task_id"]
        task = data_to_resource(self._store.get_task_v4(tid))
        mode = (task.review_policy or {}).get("mode", "verify_only")
        result = task.completion_result or {}
        oob = result.get("kind") == "out_of_band"
        head = None if oob else result.get("sha")
        base = None if oob else self._gate.env_base(tid)
        if mode == "verify_only":  # ReviewService 稳定记 review_not_required
            self._review.run(tid, _ZEROS, _ZEROS, task.version, "verify_only",
                             self._effect_id(effect))
            return {"outcome": "review_ok", "proof": "verify_only"}
        if mode == "attestation":  # 只认已有当前 passed attestation（禁 run）
            row = self._proof(tid, head, base, "attestation")
            if row is not None:
                return {"outcome": "review_ok", "proof": "attestation",
                        "review_id": row["id"]}
            return {"outcome": "review_required"}
        row = self._proof(tid, head, base, None)  # 机器模式：当前证明即免跑
        if row is not None:
            return {"outcome": "review_ok", "proof": row["mode"],
                    "review_id": row["id"]}
        command = None
        if mode == "command":
            command = (self._store.get_task_v4(tid).get("verify") or {}) \
                .get("review_cmd")
        try:  # ReviewService 调用恒在 Completion operation/UoW 外
            row = self._review.run(tid, head, base, task.version, mode,
                                   self._effect_id(effect), command=command)
        except ApiError as e:
            if e.code == "version_conflict":  # cancel queued 撞版本：走 cancel
                cur = self._store.get_task_v4(tid)
                if cur.get("cancel_state") == "queued" \
                        or cur.get("state") == "cancelled":
                    raise _CancelQueued() from None
                raise
            if e.code not in ("invalid_argument", "state_conflict"):
                raise  # not_found 等仍穿出——禁扩成裸 ApiError 捕获（F356）
            return {"outcome": "review_error",  # 确定性配置错：FAILED 终态
                    "error": e.message}  # 不留 waiting（Req: F356）
        if row["state"] == "passed":
            return {"outcome": "review_ok", "proof": mode,
                    "review_id": row["id"]}
        if row["state"] == "failed":
            return {"outcome": "review_failed", "review_id": row["id"]}
        return {"outcome": "review_error",  # 非终态/失效态：证据保留零自动重试
                "error": (row.get("evidence") or {}).get("error"),
                "review_id": row["id"]}

    def _proof(self, task_id, head, base, mode):
        """当前 passed review（superseded/cancelled 不算）。"""
        for row in self._store.reviews_v4_all():
            if (row["task_id"] == task_id and row["state"] == "passed"
                    and row["head_sha"] == head and row["base_sha"] == base
                    and (mode is None or row["mode"] == mode)):
                return row
        return None

    # ---- 结算分支（task+run 同 UoW） ----

    def _run_write(self, cur, state, now, *, step=None, advance=False):
        d = dict(cur)
        d.update(version=0, state=state, updated_at_ms=now)
        if advance:
            d.update(step=step, attempt=cur["attempt"] + 1)
        return self._store.put_workflow_run(d)

    def _settle(self, outcome, task_row, cur, now) -> dict:
        results = (outcome.get("effect_result") or {}).get("results") or []
        eff = results[0] if results else {}
        o = eff.get("outcome") if isinstance(eff, dict) else None
        step = outcome["step"]
        task = data_to_resource(task_row)

        def task_to(to):
            updated = transition_task(task, to, now)
            return self._store.put_task_v4(resource_to_data(updated))

        if step == "delivery":
            if (task.delivery or {}).get("deliverable", "managed") \
                    == "external_branch":
                # Req: F357 external 驻留：零 effect 后 task 保持 done
                # version+1，handoff 四键入 delivery，run SUCCEEDED
                return self._settle_awaiting(task, task_row, cur, now)
            if o == "delivered":  # 两跳同 UoW 单写：消灭 merged 中间窗
                closed = transition_task(
                    transition_task(task, TaskState.MERGED, now),
                    TaskState.CLOSED, now)
                saved = self._store.put_task_v4(
                    resource_to_data(closed))
                resolve_waiters(self._store, task.id, "closed", now)
                return {"task": saved,
                        "run": self._run_write(cur, "succeeded", now),
                        "outcome": {"outcome": DELIVERED,
                                    "notify_effect_id":
                                        f"{cur['id']}-notify-1-0"}}
            saved = task_to(TaskState.BLOCKED)  # 终局失败
            resolve_waiters(self._store, task.id, "blocked", now)
            return {"task": saved,
                    "run": self._run_write(cur, "failed", now),
                    "outcome": {"outcome": "delivery_failed",
                                "error": eff.get("error")}}
        if step == "integration" and o == "conflict":
            # F430 rebase 冲突＝head_changed 同收口：退回 worker 重做（冲突
            # 清单已由宿主 post+inject 送达），零 blocked 判死
            return {"task": task_to(TaskState.REOPENED),
                    "run": self._run_write(cur, "succeeded", now),
                    "outcome": {"outcome": "head_changed",
                                "conflict_files": eff.get("conflict_files")}}
        if o == "passed" or (step == "review" and o == "review_ok"):
            return {"task": task_row,
                    "run": self._run_write(cur, "waiting", now, step=_STEPS[
                        step][1], advance=True),
                    "outcome": {"outcome": o}}
        if o == "failed" or o == "review_failed":
            to, name = _FAIL_TO[step]
            return {"task": task_to(to),
                    "run": self._run_write(cur, "succeeded", now),
                    "outcome": {"outcome": name}}
        if o == "review_required":  # attestation 缺席：禁 run，显式重试面
            return {"task": task_row,
                    "run": self._run_write(cur, "failed", now),
                    "outcome": {"outcome": "review_required"}}
        return {"task": task_row,  # 确定性 infra：done/FAILED，outcome 保留
                "run": self._run_write(cur, "failed", now),
                "outcome": {"outcome": _INFRA_NAME.get(step, "infra_error"),
                            "error": eff.get("error"),
                            "review_id": eff.get("review_id")}}

    def _settle_awaiting(self, task, task_row, cur, now) -> dict:
        """external 全绿驻留（Req: F357）：task 保持 done version+1，
        delivery 写 awaiting_external/commit/handoff_at（保留 deliverable/
        target_branch），run SUCCEEDED，notify effect_id 固定。"""
        d = dict(task.delivery)
        d.update(status=AWAITING_EXTERNAL,
                 commit=(task.completion_result or {}).get("sha"),
                 handoff_at=now)
        updated = dataclasses.replace(task, delivery=d,
                                      version=task.version + 1,
                                      updated_at_ms=now)
        return {"task": self._store.put_task_v4(resource_to_data(updated)),
                "run": self._run_write(cur, "succeeded", now),
                "outcome": {"outcome": AWAITING_EXTERNAL,
                            "notify_effect_id":
                                f"{cur['id']}-notify-await-0"}}


class CompletionWorkflow:
    """版本钉住完成入口（F340 registry/executor 复用，零网关直调）。"""

    def __init__(self, registry, operations, review, gate, *, reclaimer=None,
                 clock=None):
        self._registry = registry
        self._store = registry.store
        self._operations = operations
        self._review = review
        self._gate = gate
        # Req: F410 终态 env 回收挂点（可选注入；callable(task_id, site)）
        self._reclaimer = reclaimer
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._executor = WorkflowExecutor(registry, operations,
                                          clock=self._clock)
        try:  # 重复装配（同 registry 双实例）幂等
            registry.register(WorkflowName.COMPLETION, _WORKFLOW_VERSION,
                              self._plan_factory)
        except ApiError as e:
            if e.code != "conflict":
                raise
        registry.activate(WorkflowName.COMPLETION, _WORKFLOW_VERSION)

    def _op(self, action, oid, payload, mutate, *, principal=SYSTEM_PRINCIPAL,
            ev=None, ver_of=None):
        """稳定 operation 包装：_Shell 转 ApiError（UoW CM 不可穿冻结错）。"""
        try:
            return self._operations.execute(action, principal, oid, payload,
                                            expected_version=ev,
                                            current_version=ver_of
                                            or (lambda: None), mutate=mutate)
        except _Shell as s:
            raise s.err from None

    # ---- 入口 ----

    def complete(self, actor_principal_id, actor_role, task_id,
                 expected_version, result, operation_id) -> dict:
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        if not isinstance(operation_id, str) or not operation_id \
                or ":" in operation_id:  # ':' 为 store ident 段保留符
            raise _invalid("operation_id 须非空 str 且不含 ':'")
        if isinstance(expected_version, bool) \
                or not isinstance(expected_version, int):
            raise _invalid("expected_version 须 int（bool 拒）")
        result = self._norm_result(result)
        payload = {"task_id": task_id, "result": result}
        try:
            with task_lock(task_id):  # 仅覆盖校验＋accept＋ensure_run
                plan = self._complete_locked(actor, role, task_id,
                                             expected_version, result,
                                             operation_id)
        except GateUnavailable as e:  # head/base 读面 fail-closed
            raise _err(e.code, str(e)) from None
        if plan["kind"] == "response":  # 同键重放
            return plan["response"]
        if plan["kind"] == "closed":  # 纯通知恢复（零 verify/deliver）
            outcome, run_id = plan["outcome"], plan["run_id"]
            if outcome.get("outcome") == DELIVERED:
                self._reclaim_env(task_id, "closed")  # F410 重入同键补挂
        else:  # drive 锁外（delivery step 自持 task_lock 与 cancel 互斥）
            out = self.drive(task_id, plan["run_id"])
            outcome, run_id = out["outcome"], out["run"].id
        final = self._op("task_complete", operation_id, payload,
                         lambda: self._final_mutate(task_id, run_id, outcome),
                         principal=actor)
        return self._response(final.result)

    def _seg(self, value):
        if not isinstance(value, str) or not value:
            raise _invalid("principal_id 须非空 str")
        return value

    def _role(self, value):
        try:
            return value if isinstance(value, Role) else Role(value)
        except ValueError:
            raise _invalid(f"未知 role: {value!r}") from None

    def _norm_result(self, result) -> dict:
        if not isinstance(result, dict):
            raise _invalid("result 须对象 dict")
        kind = result.get("kind")
        if kind == "commit":
            if set(result) != {"kind", "sha"}:
                raise _invalid("commit result 键须恰 {kind, sha}")
            sha = result["sha"]
            if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
                raise _invalid("commit.sha 须完整 40 位 hex")
            return {"kind": "commit", "sha": sha.lower()}  # 小写归一
        if kind == "out_of_band":
            if set(result) - {"kind", "reference", "summary"} \
                    or not isinstance(result.get("reference"), str) \
                    or not result["reference"]:
                raise _invalid("out_of_band result 须非空 str reference"
                               "（summary 可选）")
            out = {"kind": "out_of_band", "reference": result["reference"]}
            if "summary" in result:
                if not isinstance(result["summary"], str):
                    raise _invalid("summary 须 str")
                out["summary"] = result["summary"]
            return out
        raise _invalid(f"result.kind 须 commit/out_of_band: {kind!r}")

    def _complete_locked(self, actor, role, task_id, expected_version,
                         result, operation_id) -> dict:
        """锁内段：校验＋（accept）＋ensure_run。返回 {kind: response}（同键
        重放）、{kind: closed, run_id, outcome}（纯通知恢复）或 {kind: drive,
        run_id}（锁外续跑）。"""
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise _err("not_found", f"task 不存在: {task_id}")
        if not (role is Role.ROOT
                or (role is Role.WORKER
                    and row.get("assignee_principal_id") == actor)):
            raise _err("unauthorized", f"task {task_id} 仅 root/assignee "
                                       f"worker 可 complete")
        self._check_kind(row, result)  # 类型匹配闸：零 operation
        payload = {"task_id": task_id, "result": result}
        probe = self._operations.replay("task_complete", actor, operation_id,
                                        payload, None)
        if probe is not None:  # 同键重放：首跑响应，零副作用
            return {"kind": "response", "response": self._response(
                probe.result)}
        state = TaskState(row["state"])
        if state is TaskState.CLOSED:
            outcome, run_id = self._resume_closed(row, task_id, result)
            return {"kind": "closed", "run_id": run_id, "outcome": outcome}
        if state is TaskState.DONE:
            if data_to_resource(row).completion_result != result:
                raise _err("state_conflict",
                           "result 与持久 completion_result 不符（accept 后"
                           "不可变）")
            if (row.get("delivery") or {}).get("status") == "awaiting_external":
                # Req: F357 DONE+awaiting：禁 ensure_run/新 run/重跑 review
                # verify——纯通知恢复（同 effect_id）或 notify 已记录拒
                outcome, run_id = self._resume_awaiting(task_id)
                return {"kind": "closed", "run_id": run_id,
                        "outcome": outcome}
            run_id = self._ensure_run(task_id).id
        elif state is TaskState.RUNNING:
            self._precheck_commit(task_id, result)
            self._accept(actor, task_id, result, expected_version,
                         operation_id)
            run_id = self._ensure_run(task_id).id
        else:
            raise _err("state_conflict",
                       f"complete 非法起始态: {state.value}")
        return {"kind": "drive", "run_id": run_id}

    def _final_mutate(self, task_id, run_id, outcome) -> dict:
        return {"task": self._store.get_task_v4(task_id),
                "run": self._store.get_workflow_run(run_id),
                "outcome": outcome}

    def _response(self, recorded) -> dict:
        return {"task": data_to_resource(recorded["task"]),
                "run": run_from_data(recorded["run"]),
                "outcome": recorded["outcome"]}

    def reverify(self, actor_principal_id, task_id, expected_version,
                 operation_id) -> dict:
        """done 驻留重排回验证门（Req: F357；权限闸归 TaskService）：入口
        task_lock 横跨①task_reverify operation（CAS、done/version+1 直构、
        锁内采 baseline_run_ids 入 result，Req: F358）②ensure/new run
        （registry.new_run 自带 UoW，严禁放进①mutate）；②前重读
        state==DONE 防 cancel 插孤儿 run；drive 锁外。同 op 重放零第二个
        run、响应稳定；①在案恢复按基线差分（零第三 run）。"""
        actor = self._seg(actor_principal_id)
        if not isinstance(operation_id, str) or not operation_id \
                or ":" in operation_id:
            raise _invalid("operation_id 须非空 str 且不含 ':'")
        if isinstance(expected_version, bool) \
                or not isinstance(expected_version, int):
            raise _invalid("expected_version 须 int（bool 拒）")
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        return self._reverify_locked(actor, task_id, expected_version,
                                     operation_id, {"task_id": task_id})

    def _reverify_locked(self, actor, task_id, expected_version, operation_id,
                         payload):
        final_probe = self._operations.replay("task_reverify_final", actor,
                                              operation_id, payload, None)
        if final_probe is not None:  # 同 op 重放：首响应零新 run
            return self._response(final_probe.result)
        with task_lock(task_id):
            bump_probe = self._operations.replay("task_reverify", actor,
                                                 operation_id, payload,
                                                 expected_version)
            if bump_probe is not None:  # ①已在案＝恢复面（同 op 重试/crash）
                run_id = self._reverify_recover(
                    task_id, bump_probe.result.get("baseline_run_ids"))
            else:  # ①未在案：全闸后 bump
                self._reverify_gates(task_id)
                self._op("task_reverify", operation_id, payload,
                         lambda: self._reverify_bump(task_id,
                                                     expected_version),
                         principal=actor, ev=expected_version,
                         ver_of=lambda: self._store.get_task_v4(task_id)
                         ["version"])
                # ②前重读：窗内 cancel 只能落 cancelled（gate 已证无在飞
                # run）——防 ensure_run 插孤儿 run
                if TaskState(self._store.get_task_v4(task_id)
                             ["state"]) is not TaskState.DONE:
                    raise _err("state_conflict",
                               "reverify 窗内漂移（cancel 已收口）"
                               "——禁孤儿 run")
                run_id = self._ensure_run(task_id).id  # in-flight 复用／新建
        out = self.drive(task_id, run_id)
        final = self._op("task_reverify_final", operation_id, payload,
                         lambda: {"task": self._store.get_task_v4(task_id),
                                  "run": self._store.get_workflow_run(run_id),
                                  "outcome": out["outcome"]},
                         principal=actor)
        return self._response(final.result)

    def _reverify_recover(self, task_id, baseline) -> str:
        """①在案的恢复面（Req: F358 基线差分）：CANCELLED 先收口拒；
        baseline 缺失/非 list/含非 str 一律 state_conflict fail-closed
        （禁默认空集）；当前 completion run 集减 baseline＝本次重验面——
        有新 run（不区分 in-flight/终态）重放/续跑恰该 run，无新 run 才
        新建恰一个；旧终态 run 在基线内永不当本次重验（settle→final 窗
        零第三 run 零重复 verify/notify）。diff>1 锁下不可达，出现按
        (created_at_ms, id) 确定性取一。"""
        state = TaskState(self._store.get_task_v4(task_id)["state"])
        if state is TaskState.CANCELLED:
            raise _err("state_conflict", "reverify 窗内 cancel 已收口")
        if not isinstance(baseline, list) \
                or not all(isinstance(r, str) for r in baseline):
            raise _err("state_conflict", "reverify baseline 缺失/非法"
                                        "——fail-closed（禁默认空集）")
        base = set(baseline)
        runs = [r for r in self._store.workflow_runs_all()
                if r["task_id"] == task_id
                and r["name"] == WorkflowName.COMPLETION.value
                and r["id"] not in base]
        if not runs:
            return self._ensure_run(task_id).id
        if len(runs) > 1:  # 锁下不可达；防御性确定性收敛
            return max(runs, key=lambda r: (r["created_at_ms"],
                                            r["id"]))["id"]
        return runs[0]["id"]

    def _reverify_gates(self, task_id):
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise _err("not_found", f"task 不存在: {task_id}")
        state = TaskState(row["state"])
        if state is not TaskState.DONE:
            raise _err("state_conflict",
                       f"reverify 仅 done 驻留可重排: {state.value}")
        if row.get("cancel_state") == "queued" \
                or state is TaskState.CANCELLED:
            raise _err("state_conflict", "cancel queued/终态任务不可 reverify")
        if (row.get("delivery") or {}).get("status") == "awaiting_external":
            raise _err("state_conflict", "awaiting_external 外部交付驻留——"
                                        "确认/失败走 deliver，不改写 handoff")
        if self._gate.in_gate(task_id):  # 在飞 completion run＝门内
            raise _err("state_conflict",
                       "门内任务不可 reverify（等在飞 run 收口）")

    def _reverify_bump(self, task_id, expected_version):
        """①task_reverify mutate：锁内＋UoW 内先采调用前该 task 全部
        completion run id 为 baseline_run_ids 入本 operation result
        （Req: F358——恢复按差分判定，禁锁外预读/恢复重算）；CAS 后
        done/version+1 直构（不走 transition_task——done 无 done 出边）。"""
        baseline = sorted(r["id"] for r in self._store.workflow_runs_all()
                          if r["task_id"] == task_id
                          and r["name"] == WorkflowName.COMPLETION.value)
        task = data_to_resource(self._store.get_task_v4(task_id))
        if task.state is not TaskState.DONE \
                or task.cancel_state == "queued" \
                or (task.delivery or {}).get("status") == "awaiting_external":
            raise _Shell(_err("state_conflict", "reverify 窗内漂移零账"))
        saved = self._store.put_task_v4(resource_to_data(
            dataclasses.replace(task, version=task.version + 1,
                                updated_at_ms=self._clock())))
        return {"task": saved, "baseline_run_ids": baseline}

    def _check_kind(self, row, result):
        deliverable = (row.get("delivery") or {}).get("deliverable",
                                                      "managed")
        kind = result["kind"]
        if deliverable in ("managed", "external_branch") and kind != "commit":
            raise _err("state_conflict", "managed/external 交付须 commit "
                       "result——请先在 env 提交（git commit）后以 "
                       "{kind: commit, sha} 重试 complete")
        if deliverable == "out_of_band" and kind != "out_of_band":
            raise _err("state_conflict", "out_of_band 交付须 out_of_band "
                       "result")
        if kind == "out_of_band" and (row.get("review_policy") or {}) \
                .get("mode", "verify_only") != "verify_only":
            raise _err("state_conflict", "OOB result 仅允许 verify_only "
                       "review mode")

    def _precheck_commit(self, task_id, result):
        """commit 初次 accept：env_base 40hex＋current_head==sha（UoW 外）。"""
        if result["kind"] != "commit":
            return
        base = self._gate.env_base(task_id)  # 缺失/非法 fail-closed
        if not re.fullmatch(r"[0-9a-f]{40}", base):
            raise _err("state_conflict", f"env_base 非法: {base!r}")
        head = self._gate.current_head(task_id)
        if head != result["sha"]:
            raise _err("state_conflict", f"current_head {head} 与 "
                       f"result.sha {result['sha']} 不符（请提交后重试）")

    def _accept(self, actor, task_id, result, expected_version, operation_id):
        """独立稳定 operation：running→done＋completion_result（CAS）。"""
        payload = {"task_id": task_id, "result": result}

        def mutate():
            task = data_to_resource(self._store.get_task_v4(task_id))
            if task.state is not TaskState.RUNNING:
                raise _Shell(_err("state_conflict", f"accept 非法起始态: "
                                  f"{task.state.value}"))
            done = dataclasses.replace(
                transition_task(task, TaskState.DONE, self._clock()),
                completion_result=dict(result))
            return self._store.put_task_v4(resource_to_data(done))

        return self._op("completion_accept", f"{operation_id}-accept", payload,
                        mutate, principal=actor, ev=expected_version,
                        ver_of=lambda: self._store.get_task_v4(task_id)
                        ["version"])

    def _ensure_run(self, task_id):
        """在飞 run resume；无在飞（首跑/crash 窗/FAILED 重试）新建。"""
        rows = [r for r in self._store.workflow_runs_all()
                if r["task_id"] == task_id
                and r["name"] == WorkflowName.COMPLETION.value
                and r["state"] in _INFLIGHT]
        if rows:
            return run_from_data(max(rows,
                                     key=lambda r: (r["updated_at_ms"],
                                                    r["id"])))
        return self._registry.new_run(WorkflowName.COMPLETION, task_id)

    # ---- drive（锁外；delivery step 持 task_lock 与 cancel 互斥） ----

    def drive(self, task_id, run_id) -> dict:
        """crash 恢复面：续跑在飞 run（终态 run 探测回放零新效果）。"""
        while True:
            run = self._registry.resume(run_id)
            if run.state.value in _TERMINAL:
                outcome = self._finish_outcome(run_id)
                if outcome.get("outcome") == DELIVERED:
                    outcome = self._notify_outcome(task_id, outcome)
                    self._reclaim_env(task_id, "closed")  # F410 终态后回收
                elif outcome.get("outcome") == AWAITING_EXTERNAL:
                    outcome = self._notify_outcome(task_id, outcome,
                                                   name=AWAITING_EXTERNAL)
                return self._respond(task_id, run_id, outcome)
            runner = CompletionEffectRunner(
                self._store, self._operations, self._gate, self._review,
                run_id=run_id, step=run.step, attempt=run.attempt,
                task_id=task_id, clock=self._clock)
            try:
                if run.step == "delivery":  # 外发＋结算同锁，与 cancel 互斥
                    with task_lock(task_id):
                        self._executor.step(run_id, runner)
                else:
                    self._executor.step(run_id, runner)
            except (_CancelQueued, _HeadChanged) as shell:
                run = self._registry.resume(run_id)
                if isinstance(shell, _HeadChanged):
                    try:
                        return self._settle_head_changed(run, task_id)
                    except _CancelQueued:
                        run = self._registry.resume(run_id)
                return self._settle_cancel(run, task_id)

    def _finish_outcome(self, run_id) -> dict:
        """终态 run 的结算 outcome：finish 落账位（历史倒数第二快照）读记录。"""
        pos = self._store.workflow_run_versions(run_id)[-2]
        rec = self._store.get_operation(
            SYSTEM_PRINCIPAL, "workflow_finish",
            f"{run_id}-{pos['step']}-{pos['attempt']}")
        if rec is None:
            raise _err("state_conflict", f"终态 run 缺 finish 记录: {run_id}")
        return rec.result["outcome"]

    def _notify_outcome(self, task_id, outcome, *, name=DELIVERED) -> dict:
        try:  # 终态提交后纯通知；crash 重放经 gate probe 零重复外发
            self._gate.notify(task_id, outcome["notify_effect_id"])
            return {"outcome": name, "notify": "sent"}
        except RecoverableGateError:
            return {"outcome": name, "notify": "pending"}

    def _reclaim_env(self, task_id, site):
        """终态 env 回收（Req: F410）：终态已提交后尽力而为——reclaimer
        自身吞异常，缺席（None＝装配留空）零效果。"""
        if self._reclaimer is not None:
            self._reclaimer(task_id, site)

    def _respond(self, task_id, run_id, outcome) -> dict:
        return {"task": data_to_resource(self._store.get_task_v4(task_id)),
                "run": run_from_data(self._store.get_workflow_run(run_id)),
                "outcome": outcome}

    # ---- closed 重入（纯通知恢复） ----

    def _resume_closed(self, row, task_id, result):
        if data_to_resource(row).completion_result != result:
            raise _err("state_conflict", "closed 重入：result 与持久 "
                       "completion_result 不符")
        run_id = self._latest_succeeded_run(task_id, "closed 重入")
        notify_effect = f"{run_id}-notify-1-0"
        if self._store.get_operation(SYSTEM_PRINCIPAL, COMPLETION_EFFECT,
                                     notify_effect) is not None:
            raise _err("state_conflict", "closed 重入：notify 已完成")
        outcome = self._notify_outcome(task_id, {"outcome": DELIVERED,
                                                 "notify_effect_id":
                                                     notify_effect})
        return outcome, run_id

    def _resume_awaiting(self, task_id):
        """DONE+awaiting_external 重入（Req: F357）：同 effect_id 纯通知
        恢复；notify 已记录→state_conflict（终态驻留重入恒拒）。"""
        run_id = self._latest_succeeded_run(task_id, "awaiting 重入")
        notify_effect = f"{run_id}-notify-await-0"
        if self._store.get_operation(SYSTEM_PRINCIPAL, COMPLETION_EFFECT,
                                     notify_effect) is not None:
            raise _err("state_conflict", "awaiting 重入：notify 已完成")
        outcome = self._notify_outcome(
            task_id, {"outcome": AWAITING_EXTERNAL,
                      "notify_effect_id": notify_effect},
            name=AWAITING_EXTERNAL)
        return outcome, run_id

    def _latest_succeeded_run(self, task_id, why):
        runs = [r for r in self._store.workflow_runs_all()
                if r["task_id"] == task_id
                and r["name"] == WorkflowName.COMPLETION.value
                and r["state"] == "succeeded"]
        if not runs:
            raise _err("state_conflict", f"{why}：缺 completion run")
        return max(runs, key=lambda r: (r["updated_at_ms"], r["id"]))["id"]

    # ---- 取消收口 ----

    def _settle_cancel(self, run, task_id) -> dict:
        """completion_cancel：task done→cancelled（清 queued）＋run
        cancelled＋suppressed_by_cancel，同 UoW。"""
        now = self._clock()
        with task_lock(task_id):
            payload = {"run_id": run.id, "task_id": task_id,
                       "step": run.step, "attempt": run.attempt}
            outcome = {"outcome": CANCELLED_OUTCOME, "suppressed_by_cancel":
                       True}

            def mutate():
                cur = self._store.get_workflow_run(run.id)
                if cur is None:
                    raise _Shell(_err("not_found",
                                      f"workflow run 不存在: {run.id}"))
                if cur["state"] == "cancelled":  # 重复结算幂等
                    return {"task": self._store.get_task_v4(task_id),
                            "run": cur, "outcome": outcome}
                if cur["state"] in ("succeeded", "failed"):
                    raise _Shell(_err("state_conflict", f"run 已终态 "
                                      f"{cur['state']}，禁 cancel 结算"))
                task_row = self._store.get_task_v4(task_id)
                if task_row.get("state") != "cancelled":
                    if task_row.get("cancel_state") != "queued" \
                            or task_row.get("state") != "done":
                        raise _Shell(_err("state_conflict", "cancel 结算须 "
                                          "done+queued 或已 cancelled"))
                    updated = dataclasses.replace(
                        transition_task(
                            data_to_resource(task_row), TaskState.CANCELLED,
                            now),
                        cancel_state=None)
                    task_row = self._store.put_task_v4(
                        resource_to_data(updated))
                    resolve_waiters(self._store, task_id, "cancelled", now)
                d = dict(cur)
                d.update(version=0, state="cancelled", updated_at_ms=now)
                return {"task": task_row,
                        "run": self._store.put_workflow_run(d),
                        "outcome": outcome}

            out = self._op("completion_cancel", f"{run.id}-cancel", payload,
                           mutate, ev=run.version,
                           ver_of=lambda: (self._store.get_workflow_run(
                               run.id) or {}).get("version"))
        self._reclaim_env(task_id, "gate_cancel")  # F410 门尾结算后回收
        return self._respond(task_id, run.id, out.result["outcome"])

    def _settle_head_changed(self, run, task_id) -> dict:
        """completion_settle：task done→reopened＋run SUCCEEDED，零 delivery。"""
        now = self._clock()
        payload = {"run_id": run.id, "task_id": task_id, "step": run.step,
                   "attempt": run.attempt, "outcome": "head_changed"}
        outcome = {"outcome": "head_changed"}

        def mutate():
            cur = self._store.get_workflow_run(run.id)
            if cur["state"] == "succeeded":  # 重复结算幂等
                return {"task": self._store.get_task_v4(task_id),
                        "run": cur, "outcome": outcome}
            if cur["state"] in ("failed", "cancelled"):
                raise _Shell(_err("state_conflict", f"run 已终态 "
                                  f"{cur['state']}，禁 head_changed 结算"))
            task_row = self._store.get_task_v4(task_id)
            if task_row.get("state") == "cancelled" \
                    or task_row.get("cancel_state") == "queued":
                raise _CancelQueued()
            task = data_to_resource(task_row)
            if task.state is not TaskState.DONE:
                raise _Shell(_err("state_conflict", f"head_changed 结算须 "
                                  f"done，得 {task.state.value}"))
            reopened = self._store.put_task_v4(resource_to_data(
                transition_task(task, TaskState.REOPENED, now)))
            d = dict(cur)
            d.update(version=0, state="succeeded", updated_at_ms=now)
            return {"task": reopened, "run": self._store.put_workflow_run(d),
                    "outcome": outcome}

        out = self._op("completion_settle",
                       f"{run.id}-settle-{run.step}-{run.attempt}", payload,
                       mutate, ver_of=lambda: (self._store.get_workflow_run(
                           run.id) or {}).get("version"))
        return self._respond(task_id, run.id, out.result["outcome"])

    # ---- pinned factory（restart 不漂移） ----

    def _plan_factory(self, run) -> EffectPlan:
        """确定性 plan：task 字段＋持久 result＋effect 记录（禁 live HEAD）；
        external delivery＝零 effect plan（禁 gate.deliver 外发，F357）。"""
        task = data_to_resource(self._store.get_task_v4(run.task_id))
        result = task.completion_result or {}
        oob = result.get("kind") == "out_of_band"
        head = None if oob else result.get("sha")
        base = None if oob else self._gate.env_base(run.task_id)
        action, next_step = _STEPS[run.step]
        next_state = WorkflowRunState.SUCCEEDED if next_step == "done" \
            else WorkflowRunState.WAITING
        if run.step == "delivery" and (task.delivery or {}) \
                .get("deliverable", "managed") == "external_branch":
            return EffectPlan((), next_state, next_step)
        integ_sha = None
        if run.step == "delivery":
            # F430/终闸C1：交付源＝验证记录里的重放 tip（账面 worker 不可
            # 写）——集成效果记录确定性位 start 恒单 finish 步进，delivery
            # attempt-1 即 integration 位；缺记录/畸形记录＝integ_sha
            # None（宿主 fail-closed integration_missing），禁工厂炸楔死
            # run（终闸 R2 ocr medium 锚）。
            rec = self._store.get_operation(
                EFFECT_PRINCIPAL, COMPLETION_EFFECT,
                f"{run.id}-integration-{run.attempt - 1}-0")
            if rec is not None:
                result = (rec.result or {}).get("result")
                if isinstance(result, dict):
                    integ_sha = result.get("integration_sha")
        return EffectPlan(
            (Effect(action, {"task_id": run.task_id, "head": head,
                             "base": base, "integration_sha": integ_sha},
                    audit={"idx": 0}),),
            next_state, next_step)
