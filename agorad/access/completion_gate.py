"""agorad.access.completion_gate — completion 唯一宿主端口（Req: F355）。

access 孤岛：仅 stdlib＋agorad.access 兄弟模块（禁 agorad.api/model——
错误类本地定义，网关全鸭子类型构造注入）。CompletionGate 是
CompletionWorkflow 的唯一宿主面：

- 读面 current_head(task_id)／env_base(task_id)：env_base 从 dispatch
  build_env effect 记录（最新 succeeded dispatch run 的
  <run_id>-start-1-1 记录 result.base）解析——dispatch 期权威记录，禁读
  live HEAD；current_head 经 gitx.head(env) 取 live HEAD。记录缺失或
  base 非 40hex 一律 fail-closed（GateUnavailable）。
- 效果面 verify_env／verify_integration／deliver／notify：统一稳定
  effect_id=<run_id>-<step>-<attempt>-<idx> probe-first——已完成效果回放
  记录结果零重执行；effect_id 同时下传宿主协议（协议侧幂等去重键）。
  Gate 提供 probe-first＋effect_id 键＝at-least-once＋去重键；宿主协议
  无 effect_id 幂等去重时不得声称 exactly-once。
- in_gate(task_id)：done 且存在 in-flight（pending/running/waiting）
  completion run——TaskService.cancel 门内 queued 判据（装配侧注入
  gate_state=gate.in_gate）。

宿主效果端口（host）契约：verify_env(task_id, *, head, base, effect_id)、
verify_integration(同形)、deliver(task_id, *, head, base, effect_id)、
notify(task_id, *, effect_id)——返回确定性结果 dict（如
{"outcome": "passed"/"failed"/"infra_error"/"delivered"}，原样落记录回
放）；瞬时失败抛 RecoverableGateError（不落记录，重放重执行）。OOB 交付
head/base 传 None（workflow 侧决定），宿主自行解释。F431：宿主 verify
效果可返回 notify_body（延后的 store 写面，如冲突清单），gate 记账相位
经宿主 announce(task_id, body)（UoW 内）补投——返回 notify_body 的宿主
必须实现 announce，否则通知静默丢失（B 册 F1 登记面：生产宿主两者同在，
鸭子替身两者皆无）。
"""
import re
import time

from agorad.access.effect_runner import EFFECT_ACTION, EFFECT_PRINCIPAL

__all__ = ["COMPLETION_EFFECT", "CompletionGate", "GateUnavailable",
           "RecoverableGateError"]

COMPLETION_EFFECT = "completion_effect"  # 效果记账 action
_SHA_RE = re.compile(r"[0-9a-f]{40}\Z")
_INFLIGHT = frozenset({"pending", "running", "waiting"})
_BUILD_ENV_IDX = 1  # dispatch 效果序：preflight(0)→build_env(1)→…


class GateUnavailable(Exception):
    """head/base 读面 fail-closed（记录缺失/字段非法）——workflow 转
    state_conflict。code 供 workflow 映射。"""

    def __init__(self, message, *, code="state_conflict"):
        super().__init__(message)
        self.code = code


class RecoverableGateError(Exception):
    """宿主瞬时失败：不落记录（重放重执行），run 保持 waiting。"""


class CompletionGate:
    """效果 probe-first 记账＋head/base 读面＋in_gate 判据（零业务迁移）。"""

    def __init__(self, store, operations, *, gitx, host, clock=None):
        self._store = store
        self._operations = operations
        self._gitx = gitx
        self._host = host
        self._clock = clock or (lambda: int(time.time() * 1000))

    # ---- head/base 读面（env_base 权威＝dispatch effect 记录） ----

    def _env_record(self, task_id):
        rows = [r for r in self._store.workflow_runs_all()
                if r["task_id"] == task_id and r["name"] == "dispatch"
                and r["state"] == "succeeded"]
        if not rows:
            raise GateUnavailable(
                f"task {task_id} 无 succeeded dispatch run")
        latest = max(rows, key=lambda r: (r["updated_at_ms"], r["id"]))
        # dispatch 单步工作流：效果恒落 start/attempt=1 位（finish 推进
        # 后快照 attempt=2，不随 latest 快照漂移）
        rec = self._store.get_operation(
            EFFECT_PRINCIPAL, EFFECT_ACTION,
            f"{latest['id']}-start-1-{_BUILD_ENV_IDX}")
        if rec is None:
            raise GateUnavailable(
                f"task {task_id} build_env effect 记录缺失")
        result = (rec.result or {}).get("result") or {}
        env, base = result.get("env"), result.get("base")
        if not isinstance(env, str) or not env:
            raise GateUnavailable(f"task {task_id} env 记录非法: {env!r}")
        return env, base

    def env_base(self, task_id):
        _, base = self._env_record(task_id)
        if not isinstance(base, str) or not _SHA_RE.fullmatch(base):
            raise GateUnavailable(
                f"task {task_id} env_base 缺失或非法: {base!r}")
        return base

    def current_head(self, task_id):
        env, _ = self._env_record(task_id)
        head = self._gitx.head(env)
        if not isinstance(head, str) or not _SHA_RE.fullmatch(head.lower()):
            raise GateUnavailable(
                f"task {task_id} current_head 非法: {head!r}")
        return head.lower()

    # ---- in_gate（TaskService.cancel 门内 queued 判据） ----

    def in_gate(self, task_id):
        row = self._store.get_task_v4(task_id)
        if row is None or row.get("state") != "done":
            return False
        return any(r["task_id"] == task_id and r["name"] == "completion"
                   and r["state"] in _INFLIGHT
                   for r in self._store.workflow_runs_all())

    # ---- 效果面（probe-first＋effect_id 下传） ----

    # Req: F431 验收类效果：命令相位在写锁外执行（子进程等待不再占
    # store 单写者锁），记账相位锁内落 operation。deliver/notify 维持
    # 既有锁内形态（外呼经宿主 helper 线程，短外呼可接受）。
    _UNLOCKED = ("verify_env", "verify_integration")

    def verify_env(self, task_id, head, base, effect_id):
        return self._effect("verify_env", task_id, effect_id,
                            head=head, base=base)

    def verify_integration(self, task_id, head, base, effect_id):
        return self._effect("verify_integration", task_id, effect_id,
                            head=head, base=base)

    def deliver(self, task_id, head, base, effect_id, integration_sha=None):
        # F430：integration_sha＝verify_integration 效果记录的重放 tip
        # （账面权威）——managed 交付唯一源。
        return self._effect("deliver", task_id, effect_id, head=head,
                            base=base, integration_sha=integration_sha)

    def notify(self, task_id, effect_id):
        return self._effect("notify", task_id, effect_id)

    def _effect(self, action, task_id, effect_id, **params):
        payload = {"task_id": task_id, "effect_id": effect_id,
                   "action": action, "params": params}
        probe = self._operations.replay(COMPLETION_EFFECT, EFFECT_PRINCIPAL,
                                        effect_id, payload, None)
        if probe is not None:  # 已完成效果：回放记录结果，零重执行
            return probe.result["result"]
        if action in self._UNLOCKED:
            # Req: F431 两步走：命令相位锁外（UoW 外真探测），记账相位
            # 锁内落 operation 并补投宿主 store 写面（notify_body）。
            # 两步间崩溃＝operation 无记录，重放探针 miss 重跑命令
            # （验收命令可重复执行）；跨进程并发双跑命令同此窗口收敛
            # （operation 幂等，账恰一）。
            out = getattr(self._host, action)(task_id, effect_id=effect_id,
                                              **params)

            def mutate():
                body = out.get("notify_body")
                if body:  # 宿主延后的 store 写面（冲突清单两步通知）
                    announce = getattr(self._host, "announce", None)
                    if announce is not None:
                        announce(task_id, body)
                return {"params": params, "result": out}

            res = self._operations.execute(
                COMPLETION_EFFECT, EFFECT_PRINCIPAL, effect_id, payload,
                expected_version=None, current_version=lambda: None,
                mutate=mutate)
            return res.result["result"]

        def mutate():
            # Recoverable 穿 UoW（回滚零记录，重试重执行）；确定性结果落记录
            out = getattr(self._host, action)(task_id, effect_id=effect_id,
                                              **params)
            return {"params": params, "result": out}

        res = self._operations.execute(
            COMPLETION_EFFECT, EFFECT_PRINCIPAL, effect_id, payload,
            expected_version=None, current_version=lambda: None,
            mutate=mutate)
        return res.result["result"]
