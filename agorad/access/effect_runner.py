"""agorad.access.effect_runner — dispatch 逐效果执行面（Req: F341）。

access 孤岛：仅 stdlib（禁 agorad.api/model import——错误类本地定义，
网关全鸭子类型构造注入，真件适配归 workflow 装配侧）。F340 EffectRunner
契约实现，run 位置构造期钉死（每次 step 新实例，零跨 run 状态）。逐
effect 独立记账：operation_id=<run_id>-<step>-<attempt>-<idx>、payload
稳定、execute 前 replay 探针——已完成效果返回记录结果（输出链 env→
sid→pointer 按记录结果解链），resume 只执行未完成效果。Recoverable
穿 UoW 回滚零记录；Unrecoverable 落记录（result 携 error，重放零重
执行），run failed/task blocked 的 settle 归 workflow（dispatch_fail）。

网关鸭子面：gitx.build_env(project_dir, task_id)->env；
sessions.create(env, boot, model, harness)->sid（boot 已含首条注入，
wake 禁重复 prompt）／sessions.alive(sid)->bool（可 None＝禁换绑）／
sessions.terminate(sid)->bool（F430 重派接管删除面，缺席/病＝接管
闸复核兜底）；identity.create_worker_identity(task_id, session_id)->view(.pointer_file)
／current_session(principal_id)->str|None／bind_pointer(pid, sid,
pointer)->dict；operations: OperationService 同形；store: get/put_
workflow_run（finish 用）。F344 response 唤醒核 wake_session 另需
sessions.inject(sid, text)（现网关面同形）。
"""
import os
import sys
import time

__all__ = ["RecoverableEffectError", "UnrecoverableEffectError",
           "DispatchEffectRunner", "EFFECT_ACTION", "EFFECT_PRINCIPAL",
           "wake_session"]

EFFECT_ACTION = "dispatch_effect"
# 与 workflows.registry.SYSTEM_PRINCIPAL 同值——access 孤岛禁 import，
# 对齐由 tests/v4/test_dispatch_workflow.py 钉死
EFFECT_PRINCIPAL = "system-agorad"

_RECOVERY_EFFECT = "recovery_effect"  # 与 workflows.recovery.RECOVERY_EFFECT
# 同值（access 孤岛禁 workflows import——对齐由单测钉）
_ENV_IDX = 1        # dispatch 效果序：preflight(0)→build_env(1)（completion_gate 同值）
_RECOVERY_ENV_IDX = 2  # recovery 效果序：preflight(0)→probe_session(1)→create_session(2)


def _on_disk(env_dir):
    """env_on_disk 缺省同语义（F71）；鸭子网关注入 gitx.env_on_disk。"""
    return bool(env_dir) and os.path.isdir(str(env_dir))


def recorded_env(store, task_id):
    """env 权威读面（Req: F410）：最新 succeeded dispatch run 的 build_env
    记录与最新 succeeded recovery run 的 create_session 记录按运行新近度
    取一——恢复重建（recovery 更新）后读面解析到新路径，重派复用（dispatch
    更新）后认新 build_env 记录。返回 (env, base, error)。"""
    cands = []
    for name, idx, action in (("dispatch", _ENV_IDX, EFFECT_ACTION),
                              ("recovery", _RECOVERY_ENV_IDX,
                               _RECOVERY_EFFECT)):
        runs = [r for r in store.workflow_runs_all()
                if r["task_id"] == task_id and r["name"] == name
                and r["state"] == "succeeded"]
        for run in sorted(runs, key=lambda r: (r["updated_at_ms"], r["id"]),
                          reverse=True):
            rec = store.get_operation(EFFECT_PRINCIPAL, action,
                                      f"{run['id']}-start-1-{idx}")
            if rec is None:
                continue
            result = (rec.result or {}).get("result")
            if not isinstance(result, dict):  # 畸形记录＝该 run 缺席（fail-soft）
                continue
            env = result.get("env")
            if isinstance(env, str) and env:  # ghost 无 env＝该 run 零重建
                cands.append(((run["updated_at_ms"], run["id"]),
                              env, result.get("base")))
                break  # 回溯到最近一次真记录，勿被 ghost 抹掉重建记忆
    if not cands:
        return None, None, (f"task {task_id} 无 env 权威记录"
                            "（dispatch build_env/recovery create_session "
                            "记录均缺席）")
    _k, env, base = max(cands, key=lambda c: c[0])
    return env, base, None


def resolve_build_env(gitx, store, task_id, project_dir, on_disk=None,
                      with_base=True):
    """复用优先（Req: F410）：recorded_env 权威 env 在盘即复用——沿用旧
    base（缺席/非法现取 head），env 落进本次 build_env 记录；不在盘才
    build_env。on_disk 由调用方注入 gitx.env_on_disk（F71 判据）。
    with_base=False＝只要 env（recovery create_session 记录无 base 位，
    且鸭子网关可能无 head 面）。"""
    env, base, err = recorded_env(store, task_id)
    if err is None and (on_disk or _on_disk)(env):
        if with_base and (not isinstance(base, str) or not base):
            base = gitx.head(env)
        return {"env": env, "base": base} if with_base else {"env": env}
    env = gitx.build_env(project_dir, task_id)
    return ({"env": env, "base": gitx.head(env)} if with_base
            else {"env": env})


class RecoverableEffectError(Exception):
    """瞬时失败：零记录可重试（run 保持 waiting／task 保持 dispatched）。"""


class UnrecoverableEffectError(Exception):
    """永久失败：先落记录（重放零重执行）再由 workflow settle；code 对齐
    ApiError 语义（如 state_conflict——换绑闸 sessions 缺席／旧号仍活）。"""

    def __init__(self, message, *, code="internal"):
        super().__init__(message)
        self.code = code


class DispatchEffectRunner:
    """F340 EffectRunner 契约实现。run 位置（run_id/step/attempt）构造期
    钉死——每次 step 新建实例，实例零跨 run 共享状态（_chain 为本轮解链
    缓存，由 plan 顺序回填）。"""

    def __init__(self, gitx, sessions, identity, operations, store, *,
                 run_id, step, attempt, task_id, notify=None, clock=None):
        self._gitx = gitx
        self._sessions = sessions
        self._identity = identity
        self._operations = operations
        self._store = store
        self._run_id = run_id
        self._step = step
        self._attempt = attempt
        self._task_id = task_id
        self._notify = notify
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._chain = {}  # action → 记录结果（probe 命中同样回填）

    # ---- EffectRunner 契约 ----

    def execute(self, effect) -> dict:
        idx = effect.audit["idx"]
        oid = f"{self._run_id}-{self._step}-{self._attempt}-{idx}"
        payload = {"run_id": self._run_id, "step": self._step,
                   "attempt": self._attempt, "idx": idx,
                   "action": effect.action, "params": dict(effect.params)}
        probe = self._operations.replay(EFFECT_ACTION, EFFECT_PRINCIPAL,
                                        oid, payload, None)
        if probe is not None:  # 已完成效果：返回记录结果，零重执行
            return self._settle_result(effect, probe.result)
        out = self._operations.execute(
            EFFECT_ACTION, EFFECT_PRINCIPAL, oid, payload, expected_version=None,
            current_version=lambda: None,
            mutate=lambda: self._mutate(effect))
        return self._settle_result(effect, out.result)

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

        res = self._operations.execute(
            "workflow_finish", EFFECT_PRINCIPAL, oid,
            payload={k: outcome[k] for k in
                     ("run_id", "step", "attempt", "workflow_version")},
            expected_version=None,
            current_version=lambda: (self._store.get_workflow_run(
                outcome["run_id"]) or {}).get("version"),
            mutate=mutate)
        return res.result

    # ---- 内部 ----

    def _mutate(self, effect) -> dict:
        """单 effect 执行记账：Unrecoverable 捕获入记录（重放零重执行）；
        Recoverable 让其穿 UoW（回滚零记录，重试重执行）。"""
        try:
            result = self._handle(effect)
        except UnrecoverableEffectError as e:
            return {"params": dict(effect.params),
                    "error": {"code": e.code, "message": str(e)}}
        return {"params": dict(effect.params), "result": result}

    def _settle_result(self, effect, recorded) -> dict:
        if "error" in recorded:  # 记录在案的永久失败：原样再抛（零重执行）
            raise UnrecoverableEffectError(
                recorded["error"]["message"],
                code=recorded["error"].get("code", "internal"))
        self._chain[effect.action] = recorded["result"]
        return recorded

    def _handle(self, effect) -> dict:
        return getattr(self, f"_do_{effect.action}")(effect.params)

    def _do_preflight(self, p) -> dict:
        # host 前提预检：project_dir 缺席为永久配置错（不进 waiting 环）
        if not p.get("project_dir") or not os.path.isdir(p["project_dir"]):
            raise UnrecoverableEffectError(
                f"preflight project_dir 不存在: {p.get('project_dir')!r}",
                code="invalid_argument")
        return {"ok": True, "project_dir": p["project_dir"]}

    def _do_build_env(self, p) -> dict:
        # Req: F410 复用优先——权威记录 env 在盘复用（沿用旧 base），不在盘
        # 才新建；env/base 落进本次 build_env 记录（F355 base 权威不变）
        return resolve_build_env(
            self._gitx, self._store, p["task_id"], p["project_dir"],
            on_disk=getattr(self._gitx, "env_on_disk", None))

    def _do_create_session(self, p) -> dict:
        env = self._chain["build_env"]["env"]  # 输出链：env 从记录结果取
        sid = self._sessions.create(env, p["boot"], p.get("model"),
                                    p.get("harness"))
        return {"sid": sid}

    def _do_issue_identity(self, p) -> dict:
        sid = self._chain["create_session"]["sid"]
        view = self._identity.create_worker_identity(p["task_id"], sid)
        return {"pointer_file": view.pointer_file,
                "principal_id": p["worker_principal_id"]}

    def _do_bind(self, p) -> dict:
        sid = self._chain["create_session"]["sid"]
        pointer = self._chain["issue_identity"]["pointer_file"]
        pid = p["worker_principal_id"]
        old = self._identity.current_session(pid)
        if old is not None:  # 换绑面（F321 同闸，access 本地分类）
            if self._sessions is None:  # 探活缺席禁换绑——永久拒绝
                raise UnrecoverableEffectError(
                    "探活不可用（sessions 未注入），禁换绑",
                    code="state_conflict")
            if not self._sessions.alive(sid):  # 新建 session 或在启动：可等
                raise RecoverableEffectError(
                    f"bind 目标 session 不 alive: {sid!r}")
            if old != sid and self._sessions.alive(old):
                # F430 重派接管：旧会话先尽力而为 terminate（网关现成删除）
                # 再复核——查不到即接管成功；仍查得到才沿用永久拒绝（禁
                # 永久 waiting 环语义保留）。对正在跑回合的旧会话，删除
                # 之后是否查得到未对真件实证——如实标注于 F430.md。
                self._terminate_best_effort(old)
                if self._sessions.alive(old):
                    raise UnrecoverableEffectError(
                        f"bind 旧 session 仍 alive: {old!r}",
                        code="state_conflict")
        self._identity.bind_pointer(pid, sid, pointer)
        return {"bound": True, "session_id": sid}

    def _terminate_best_effort(self, sid) -> None:
        """尽力而为会话删除：网关无 terminate 面/删除病一律留痕放弃——
        接管成败只认复核探活结果，不在本面猜测。dsh/pi 容器收割面未建
        （F223 v1＝oc 宿主）→AttributeError 确定性留痕降级。"""
        terminate = getattr(self._sessions, "terminate", None)
        if not callable(terminate):
            return
        try:
            self._sessions.terminate(sid)
        except Exception as e:  # noqa: BLE001 ——留痕降级，不在本面猜测
            print(f"agorad-v4 session terminate failed on {sid!r}: {e}",
                  file=sys.stderr, flush=True)

    def _do_wake(self, p) -> dict:
        # wake 只记录通知/完成——BOOT 已随 create_session 注入，禁重复 prompt
        sid = self._chain["create_session"]["sid"]
        if self._notify is not None:
            self._notify(p["task_id"], sid)
        return {"woken": True, "session_id": sid}


def wake_session(sessions, identity, to_principal, *, text) -> dict:
    """F344 response 唤醒核（F340 鸭子网关复用）：to_principal 当前
    active binding sid→alive 复核→SessionGateway.inject(sid, text)。
    无绑定 sid=None→no_session（不 inject，pull 即投递面）；sid 存在但
    不 alive→Recoverable（原消息与 ack cursor 不动，outbox pending 供
    重试）；identity/sessions 未注入为永久配置错。"""
    if identity is None or sessions is None:
        raise UnrecoverableEffectError(
            "identity/sessions 未注入，禁唤醒", code="state_conflict")
    sid = identity.current_session(to_principal)
    if sid is None:
        return {"session_id": None, "outcome": "no_session"}
    if not sessions.alive(sid):
        raise RecoverableEffectError(f"绑定 session 不 alive: {sid!r}")
    sessions.inject(sid, text)
    return {"session_id": sid, "outcome": "woken"}
