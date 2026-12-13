"""agorad.workflows.response — ResponseWorkflow 消息路由/唤醒/outbox
恢复（Req: F344）。

respond(message_id, operation_id) -> {run, effect_result, replayed}（peer/
staff 等不可处理消息返回 {skipped: True, message_id}）：先扫
workflow_runs_all 中 name=response 且 task_id==message_id 的既有 run
（run 主体即消息，task_id 恒为 message_id）——终态 run 命中即返回既有
run＋首 effect_result（workflow_finish 记录回放）、replayed=True，不建
新 run 不再 inject；在飞 run（wake Recoverable 失败遗留 waiting）命中则
resume——重放未成功 wake（outbox pending 重试，规则 6），本 call 做了新
执行故 replayed=False。无命中才走：response_start 同键重放探针
（principal=system-agorad、canonical payload 仅 {message_id}——
to_principal/session 不入，避免 rebind 后 canonical 漂移）→消息闸（peer/
staff 或通道外 kind 返回 skipped，零 run 零 operation）→registry.new_run
（pinned workflow_version）→WorkflowExecutor.step（ResponseEffectRunner
逐 effect 记账 action=response_effect）→response_start 落账首结果。

投递面：不重路由（task 路由在 mailbox create 时已冻结到
to_principal_id），恒以消息 to_principal 的当前 active binding session
投递——to_principal/session_at_execution/body_hash/status 只写 effect
record result，绝不进 canonical payload/params。wake=true 经
effect_runner.wake_session 唤醒：inject 恰一次（sid 须 alive，死号
Recoverable 穿透——原消息与 ack cursor 不动、outbox 零记录供重试）；
无绑定 outcome=no_session 且 run succeeded（pull 即投递面）。wake=false
空 plan 仅记录不 inject。UnrecoverableEffectError 以 response_fail 收口
run failed（同 recovery_fail 口径）后原样再抛。
"""
import hashlib
import time

from agorad.api import ApiError
from agorad.access.effect_runner import (UnrecoverableEffectError,
                                         wake_session)
from agorad.model import Channel, MessageKind, WorkflowName, WorkflowRunState
from agorad.workflows.executor import WorkflowExecutor
from agorad.workflows.registry import (Effect, EffectPlan, SYSTEM_PRINCIPAL,
                                       TERMINAL_STATES, run_from_data)

__all__ = ["ResponseWorkflow", "ResponseEffectRunner", "RESPONSE_EFFECT"]

RESPONSE_EFFECT = "response_effect"  # 逐 effect 记账 action
_WORKFLOW_VERSION = 1
_PROCESSABLE_KINDS = {  # 规则 1：各通道可处理 kind；其余 skipped
    Channel.TASK: frozenset({MessageKind.NOTE, MessageKind.QUESTION,
                             MessageKind.ANSWER}),
    Channel.DIRECT: frozenset({MessageKind.NOTE, MessageKind.QUESTION,
                               MessageKind.ANSWER, MessageKind.COORD}),
    Channel.SYSTEM: None,  # 系统通知全 kind 可处理（to_principal 投递）
}


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


def _run_to_data(run) -> dict:
    return {"id": run.id, "name": run.name.value,
            "workflow_version": run.workflow_version, "version": run.version,
            "state": run.state.value, "step": run.step, "attempt": run.attempt,
            "task_id": run.task_id, "created_at_ms": run.created_at_ms,
            "updated_at_ms": run.updated_at_ms}


class ResponseEffectRunner:
    """F340 EffectRunner 契约实现（响应面）。run 位置（run_id/step/
    attempt）构造期钉死，零跨 run 共享状态。deliver 效果读取消息现值并
    投递：result 定形五字段（message_id/to_principal/session_at_execution/
    body_hash/status），params 仅 {message_id}。"""

    def __init__(self, identity, sessions, operations, store, *,
                 run_id, step, attempt, message_id, clock=None):
        self._identity = identity
        self._sessions = sessions
        self._operations = operations
        self._store = store
        self._run_id = run_id
        self._step = step
        self._attempt = attempt
        self._message_id = message_id
        self._clock = clock or (lambda: int(time.time() * 1000))

    # ---- EffectRunner 契约 ----

    def execute(self, effect) -> dict:
        idx = effect.audit["idx"]
        oid = f"{self._run_id}-{self._step}-{self._attempt}-{idx}"
        payload = {"run_id": self._run_id, "step": self._step,
                   "attempt": self._attempt, "idx": idx,
                   "action": effect.action, "params": dict(effect.params)}
        probe = self._operations.replay(RESPONSE_EFFECT, SYSTEM_PRINCIPAL,
                                        oid, payload, None)
        if probe is not None:  # 已提交 outbox：回放首 result，零重执行
            return probe.result
        return self._operations.execute(
            RESPONSE_EFFECT, SYSTEM_PRINCIPAL, oid, payload,
            expected_version=None, current_version=lambda: None,
            mutate=lambda: self._mutate(effect)).result

    def finish(self, run_id, outcome) -> dict:
        """独立 UoW 推进 run（F340 契约：state=next_state、step=next_step、
        attempt+1）；operation 幂等保证不重复产生资源效果。"""
        oid = f'{outcome["run_id"]}-{outcome["step"]}-{outcome["attempt"]}'

        def mutate():
            cur = self._store.get_workflow_run(outcome["run_id"])
            d = dict(cur)
            d.update(version=0, state=outcome["plan"]["next_state"],
                     step=outcome["plan"]["next_step"],
                     attempt=cur["attempt"] + 1, updated_at_ms=self._clock())
            return {**outcome, "run": self._store.put_workflow_run(d)}

        return self._operations.execute(
            "workflow_finish", SYSTEM_PRINCIPAL, oid,
            payload={k: outcome[k] for k in
                     ("run_id", "step", "attempt", "workflow_version")},
            expected_version=None,
            current_version=lambda: (self._store.get_workflow_run(
                outcome["run_id"]) or {}).get("version"),
            mutate=mutate).result

    # ---- 内部 ----

    def _mutate(self, effect) -> dict:
        """单 effect 执行记账：Unrecoverable 捕获入记录（重放零重执行）；
        Recoverable 让其穿 UoW（回滚零记录——outbox pending，重试重执行）。"""
        try:
            result = self._deliver(effect.params)
        except UnrecoverableEffectError as e:
            return {"params": dict(effect.params),
                    "error": {"code": e.code, "message": str(e)}}
        return {"params": dict(effect.params), "result": result}

    def _deliver(self, p) -> dict:
        """投递核：五字段 result；to_principal/session_at_execution/
        body_hash/status 只在此（effect record result），不入 params。"""
        msg = self._store.get_message_v4(p["message_id"])
        to = msg["to_principal_id"]
        base = {"message_id": p["message_id"], "to_principal": to,
                "body_hash": hashlib.sha256(
                    msg["body"].encode("utf-8")).hexdigest()}
        if to is None:  # 广播无个人投递目标——pull 即投递面
            return {**base, "session_at_execution": None,
                    "status": "no_session"}
        out = wake_session(self._sessions, self._identity, to, text=(
            f"[agora] {msg['channel']}/{msg['kind']} message "
            f"{msg['id']} from {msg['from_principal_id']}: {msg['body']}"))
        return {**base, "session_at_execution": out["session_id"],
                "status": out["outcome"]}


class ResponseWorkflow:
    """消息响应入口（F340 registry/executor 复用，零网关直调）。"""

    def __init__(self, registry, operations, *, identity, sessions,
                 clock=None):
        self._registry = registry
        self._store = registry.store
        self._operations = operations
        self._identity = identity
        self._sessions = sessions
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._executor = WorkflowExecutor(registry, operations,
                                          clock=self._clock)
        try:  # 重复装配（同 registry 双实例）幂等
            registry.register(WorkflowName.RESPONSE, _WORKFLOW_VERSION,
                              self._plan_factory)
        except ApiError as e:
            if e.code != "conflict":
                raise
        registry.activate(WorkflowName.RESPONSE, _WORKFLOW_VERSION)

    # ---- 入口 ----

    def respond(self, message_id, operation_id) -> dict:
        if not isinstance(message_id, str) or not message_id:
            raise _invalid("message_id 须非空 str")
        if not isinstance(operation_id, str) or not operation_id \
                or ":" in operation_id:  # ':' 为 store ident 段保留符
            raise _invalid("operation_id 须非空 str 且不含 ':'")
        existing = self._find_run(message_id)
        if existing is not None:
            if existing.state in TERMINAL_STATES:  # 规则 3：既有 run 去重
                return {"run": existing,
                        "effect_result": self._finish_effect(existing),
                        "replayed": True}
            out = self._drive(existing)  # 规则 6：在飞 resume 重放未成功 wake
            return {"run": out["run"], "effect_result": out["effect_result"],
                    "replayed": False}
        probe = self._operations.replay(
            action="response_start", principal_id=SYSTEM_PRINCIPAL,
            operation_id=operation_id, payload={"message_id": message_id},
            expected_version=None)
        if probe is not None:  # 同键重放：首跑结果，零副作用
            return {"run": run_from_data(probe.result["run"]),
                    "effect_result": probe.result["effect_result"],
                    "replayed": True}
        msg = self._store.get_message_v4(message_id)
        if msg is None:
            raise ApiError(code="not_found",
                           message=f"message 不存在: {message_id}")
        if not self._processable(msg):  # 规则 1：peer/staff 等零效果跳过
            return {"skipped": True, "message_id": message_id}
        run = self._registry.new_run(WorkflowName.RESPONSE, message_id)
        out = self._drive(run)
        res = self._operations.execute(
            action="response_start", principal_id=SYSTEM_PRINCIPAL,
            operation_id=operation_id, payload={"message_id": message_id},
            expected_version=None, current_version=lambda: None,
            mutate=lambda: {"run": _run_to_data(out["run"]),
                            "effect_result": out["effect_result"]})
        return {"run": run_from_data(res.result["run"]),
                "effect_result": res.result["effect_result"],
                "replayed": False}

    # ---- 内部 ----

    def _processable(self, msg) -> bool:
        ch = Channel(msg["channel"])
        kinds = _PROCESSABLE_KINDS.get(ch, frozenset())
        return kinds is None or MessageKind(msg["kind"]) in kinds

    def _find_run(self, message_id):
        """既有 response run（task_id==message_id，任意状态取最新）——
        去重同时覆盖相同/不同 operation_id 的 respond。"""
        rows = [r for r in self._store.workflow_runs_all()
                if r["task_id"] == message_id
                and r["name"] == WorkflowName.RESPONSE.value]
        if not rows:
            return None
        return run_from_data(max(rows, key=lambda r: (r["updated_at_ms"],
                                                      r["id"])))

    def _finish_effect(self, run) -> dict:
        """终态 run 首 effect_result：workflow_finish 记录在 finish 落账
        位置（历史倒数第二快照）的 (step, attempt) 上（executor 同口径）。"""
        history = self._store.workflow_run_versions(run.id)
        pos = history[-2]
        probe = self._operations.replay(
            action="workflow_finish", principal_id=SYSTEM_PRINCIPAL,
            operation_id=f'{run.id}-{pos["step"]}-{pos["attempt"]}',
            payload={"run_id": run.id, "step": pos["step"],
                     "attempt": pos["attempt"],
                     "workflow_version": run.workflow_version},
            expected_version=None)
        return (probe.result or {}).get("effect_result", {}) \
            if probe is not None else {}

    def _drive(self, run) -> dict:
        runner = ResponseEffectRunner(
            self._identity, self._sessions, self._operations, self._store,
            run_id=run.id, step=run.step, attempt=run.attempt,
            message_id=run.task_id, clock=self._clock)
        try:
            return self._executor.step(run.id, runner)
        except UnrecoverableEffectError as err:
            self._settle_failed(run, err)  # run failed 后原样再抛
            raise

    def _settle_failed(self, run, err):
        """Unrecoverable 收口：run failed＋error 入 response_fail payload
        （同 recovery_fail 口径；消息与 cursor 不动）。"""
        now = self._clock()
        payload = {"run_id": run.id, "message_id": run.task_id,
                   "step": run.step, "attempt": run.attempt,
                   "error": {"code": getattr(err, "code", None) or "internal",
                             "message": str(err)}}

        def mutate():
            cur = self._store.get_workflow_run(run.id)
            if cur["state"] != "failed":  # 终态直写（F340 finish 同口径）
                d = dict(cur)
                d.update(version=0, state="failed", updated_at_ms=now)
                return {"run": self._store.put_workflow_run(d)}
            return {"run": cur}  # 重复 settle 幂等

        self._operations.execute(
            action="response_fail", principal_id=SYSTEM_PRINCIPAL,
            operation_id=f"{run.id}-fail", payload=payload,
            expected_version=None, current_version=lambda: None,
            mutate=mutate)

    def _plan_factory(self, run) -> EffectPlan:
        """确定性 plan：消息不可变→同 run 同 plan。wake=true 单 deliver
        效果（params 仅 message_id）；wake=false 空 plan 仅记录不 inject。"""
        msg = self._store.get_message_v4(run.task_id)
        effects = ()
        if msg["wake"]:
            effects = (Effect("deliver", {"message_id": run.task_id},
                              audit={"idx": 0}),)
        return EffectPlan(effects, WorkflowRunState.SUCCEEDED, "done")
