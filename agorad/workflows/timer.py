"""agorad.workflows.timer — Timer firing/outbox/崩溃对账（Req: F362，P2C-2）。

TimerWorkflow（不接生产，扫描执行侧为库模块）。UoW1＝timer_fire
（system-agorad，operation_id=timer-fire-<timer_id>，canonical 恒
{"timer_id"}、expected_version=None）：mutate 内权威重读 timer pending、
task 非 terminal、target 资格（worker＝dispatched/running/verify_failed/
reopened 且 assignee 非空；dispatcher＝非终态且 owner 非空），pending→
firing 与 put_message_v4 同事务（TASK/timer、to=触发时 assignee/owner、
body 首行 "[agora] timer <id>"＋原 body、wake=True、id=msg-<hex>）；资
格不符预检零 operation、漂移 _Abort 回滚零账。OperationRecord result 定
形 receipt {timer_id,message_id,to_principal,due_at_ms}——timer message
即事件通知，不新增 receipt/event 对象族。UoW1 提交后 UoW 外 wake_session
注入（缺配置/Recoverable 保持 firing 不计 progress，no_session 视为已尽
力投递），wake 成功/no_session 后独立 timer_finish（op id=
timer-finished-<timer_id>）重读 firing→fired，外部 I/O 绝不进 mutate。
崩溃对账按 timer id：firing＋timer_fire 在案→重试 wake（at-least-once
inject，接收方按消息首行 timer id 去重）再 finish，禁跳过 wake 直接
fired；firing＋记录缺→timer-requeue-<timer_id>-v<version> 回 pending 重
走（version 进 op id 防旧幂等记录卡死）；消息已提交后 wake 失败禁回
pending。与 P2C 计划"message exists→fired"差异：恢复先重试 outbox 再
fired；missing→pending 是 UoW1 原子性下防御分支；不承诺 exactly-once
inject，只承诺不重复建消息/不丢 fired。scan 每批≤32 按 (due,id) 升序
keyset：先 firing 恢复、再 terminal task pending auto-cancel（system
timer_cancel，blocked 不取消）、再 due pending fire；gate-out/wake 未决
不阻塞后续行不计 progress；catch_up 至无进展或 8 轮，跨轮 skip 集防忙
等。overdue_rows 内部投影（pending/firing 且 due<=now，最僵在前）；规则
全录 docs/reqs/entries/F362.md。
"""
import secrets
import time

from agorad.access.effect_runner import (
    RecoverableEffectError,
    UnrecoverableEffectError,
    wake_session,
)
from agorad.api import ApiError
from agorad.application.timer import data_to_timer, timer_to_data
from agorad.domain import FROZEN_TASK_STATES
from agorad.model import Channel, MessageKind
from agorad.model.timer import TimerState, transition_timer
from agorad.workflows.registry import SYSTEM_PRINCIPAL

__all__ = ["TimerWorkflow", "WakePending"]

_BATCH = 32                            # scan 单批上限
_MAX_ROUNDS = 8                        # catch_up 防御轮数上限
_WORKER_STATES = frozenset(("dispatched", "running", "verify_failed",
                            "reopened"))
_TERMINAL_TASK = FROZEN_TASK_STATES  # 门端追认收编（既有字面量，Req: F365）


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


def _transition(row, to, now):
    """store dict→Timer→合法迁移；异形行/非 int now（同 application/
    timer._cancel_mutate 款）转 _Abort 壳零写防御，detail 携真因。"""
    try:
        return transition_timer(data_to_timer(row), to, now)
    except ApiError as e:
        raise _Abort(f"model:{e.message}") from None


class _Abort(Exception):
    """mutate 内漂移壳：UoW 回滚零账（禁 frozen ApiError 穿 CM，F317 同
    款），fire/cancel/requeue 外层改判本轮 skip；detail 携诊断（模型异形
    行 vs 并发漂移可区分）。"""

    def __init__(self, detail=""):
        super().__init__(detail)
        self.detail = detail


class WakePending(Exception):
    """wake 未完成（缺配置/绑定 session 不 alive/基础设施瞬断/消息缺席
    防御）——timer 保持 firing 待恢复，不计 progress；
    args[0]∈{"recoverable","no_config","no_message"}。"""


def _skip(timer_id, reason, detail="") -> dict:
    """零写 skip 形（gate/state/drift），fire/cancel/requeue 共用。"""
    out = {"timer_id": timer_id, "skipped": True, "reason": reason}
    if detail:
        out["detail"] = detail
    return out


class TimerWorkflow:
    """timer due 扫描执行：fire 管道（UoW1→wake→UoW2）、auto-cancel、
    崩溃对账、overdue 投影。identity/sessions 缺省 None＝缺配置。"""

    def __init__(self, store, operations, *, identity=None, sessions=None,
                 clock=None):
        self._store = store
        self._operations = operations
        self._identity = identity
        self._sessions = sessions
        self._clock = clock or (lambda: int(time.time() * 1000))

    # ---- target 资格（预检与 mutate 同一谓词）----

    @staticmethod
    def _eligibility(timer_row, task):
        """合法返回投递 principal；task terminal/缺席或资格不符返 None。"""
        if task is None or task["state"] in _TERMINAL_TASK:
            return None
        if timer_row["target_role"] == "worker":
            to = task.get("assignee_principal_id")
            return to if task["state"] in _WORKER_STATES and to else None
        to = task.get("owner_principal_id")
        return to or None  # dispatcher：非终态且 owner 非空

    # ---- fire 管道（UoW1→wake→UoW2）----

    def fire_one(self, timer_id, now=None) -> dict:
        """单 timer 全管道：skip＝零写；firing＝wake 未决；fired 携
        receipt＋wake outcome。"""
        now = self._clock() if now is None else now
        receipt = self._fire_commit(timer_id, now)
        if receipt.get("skipped"):
            return receipt
        try:
            wake = self._wake(receipt)
        except WakePending as w:
            return {**receipt, "state": "firing", "wake": w.args[0]}
        out = self._finish_commit(timer_id, now)
        return receipt if out.get("skipped") else {**receipt, **out,
                                                   "wake": wake}

    def _fire_commit(self, timer_id, now) -> dict:
        """UoW1：pending→firing＋timer 消息同事务；资格不符预检零
        operation，窗内漂移 mutate 权威拒绝回滚零账。"""
        row = self._store.get_timer_v4(timer_id)
        if row is None or row["state"] != "pending":
            return _skip(timer_id, "state")
        if self._eligibility(row, self._store.get_task_v4(
                row["task_id"])) is None:
            return _skip(timer_id, "gate")  # 资格不符零写零 operation
        try:
            return self._operations.execute(
                action="timer_fire", principal_id=SYSTEM_PRINCIPAL,
                operation_id=f"timer-fire-{timer_id}",
                payload={"timer_id": timer_id}, expected_version=None,
                current_version=lambda: None,
                mutate=lambda: self._fire_mutate(timer_id, now)).result
        except _Abort as a:
            return _skip(timer_id, "drift", a.detail)

    def _fire_mutate(self, timer_id, now) -> dict:
        row = self._store.get_timer_v4(timer_id)
        if row is None or row["state"] != "pending":
            raise _Abort()  # cancel/fire/auto-cancel 竞态：UoW 重读裁决
        to = self._eligibility(row, self._store.get_task_v4(row["task_id"]))
        if to is None:
            raise _Abort()  # task 漂移 terminal/资格漂移：零写回滚
        message_id = "msg-" + secrets.token_hex(6)
        stored = self._store.put_message_v4({
            "id": message_id, "sequence": 0, "channel": Channel.TASK.value,
            "kind": MessageKind.TIMER.value, "task_id": row["task_id"],
            "repo": None, "from_principal_id": SYSTEM_PRINCIPAL,
            "to_principal_id": to,
            "body": f"[agora] timer {timer_id}\n{row['body']}",
            "tag": None, "created_at_ms": now, "wake": True})
        self._store.put_timer_v4(timer_to_data(
            _transition(row, TimerState.FIRING, now)))
        # receipt（timer_id,message_id,to_principal,due_at_ms）＝op result
        return {"timer_id": timer_id, "message_id": stored["id"],
                "to_principal": to, "due_at_ms": row["due_at_ms"]}

    def _wake(self, receipt) -> str:
        """UoW 外注入（outbox）：wake_session 复用；恒按 receipt
        to_principal 投递（换号跟随 receipt 不重解析）。任何未完成
        （typed 错误/网关基础设施瞬断/消息缺席防御）→ WakePending
        保持 firing 待重试，不炸 scan。"""
        msg = self._store.get_message_v4(receipt["message_id"])
        if msg is None:  # 防御：UoW1 原子性下不可达（消息与 op 同事务）
            raise WakePending("no_message")
        try:
            return wake_session(self._sessions, self._identity,
                                receipt["to_principal"],
                                text=msg["body"])["outcome"]
        except RecoverableEffectError:
            raise WakePending("recoverable") from None
        except UnrecoverableEffectError:
            raise WakePending("no_config") from None
        except Exception as e:  # 网关裸异常（daemon 瞬断等）＝本轮未投递
            raise WakePending("recoverable") from e

    def _finish_commit(self, timer_id, now) -> dict:
        """UoW2：firing→fired（fired_at_ms 落时点）；已 fired 幂等零写。"""

        def mutate():
            row = self._store.get_timer_v4(timer_id)
            if row["state"] == "fired":
                return {"timer_id": timer_id, "state": "fired",
                        "fired_at_ms": row.get("fired_at_ms")}
            if row["state"] != "firing":
                raise _Abort()  # 漂移防御：零写
            stored = self._store.put_timer_v4(timer_to_data(
                _transition(row, TimerState.FIRED, now)))
            return {"timer_id": timer_id, "state": "fired",
                    "fired_at_ms": stored["fired_at_ms"]}

        try:
            return self._operations.execute(
                action="timer_finish", principal_id=SYSTEM_PRINCIPAL,
                operation_id=f"timer-finished-{timer_id}",
                payload={"timer_id": timer_id}, expected_version=None,
                current_version=lambda: None, mutate=mutate).result
        except _Abort:
            return _skip(timer_id, "drift")

    # ---- 崩溃对账 ----

    def _recover_firing(self, row, now) -> dict:
        """firing 对账：fire 记录在案→重试 wake 再 finish（at-least-
        once inject，接收方按消息首行 timer id 去重）；记录缺（UoW1
        原子性下不可达的防御分支）→requeue 回 pending，version 进
        op id。"""
        timer_id = row["id"]
        rec = self._store.get_operation(SYSTEM_PRINCIPAL, "timer_fire",
                                        f"timer-fire-{timer_id}")
        receipt = rec.result if rec is not None else None
        if receipt is None or "message_id" not in receipt:
            return self._requeue_commit(row, now)
        try:
            self._wake(receipt)
        except WakePending:
            return {"timer_id": timer_id, "state": "firing",
                    "wake": "pending"}  # 消息已提交禁回 pending
        return self._finish_commit(timer_id, now)

    def _requeue_commit(self, row, now) -> dict:
        timer_id = row["id"]

        def mutate():
            cur = self._store.get_timer_v4(timer_id)
            if cur["state"] != "firing":
                raise _Abort()
            self._store.put_timer_v4(timer_to_data(
                _transition(cur, TimerState.PENDING, now)))
            return {"timer_id": timer_id, "state": "pending"}

        try:
            return self._operations.execute(
                action="timer_requeue", principal_id=SYSTEM_PRINCIPAL,
                operation_id=f"timer-requeue-{timer_id}-v{row['version']}",
                payload={"timer_id": timer_id}, expected_version=None,
                current_version=lambda: None, mutate=mutate).result
        except _Abort as a:
            return _skip(timer_id, "drift", a.detail)

    # ---- auto-cancel ----

    def auto_cancel_one(self, timer_id, now=None) -> dict:
        """terminal task（merged/closed/cancelled/行缺席）的 pending
        timer→cancelled；blocked/非终态/漂移零写。"""
        now = self._clock() if now is None else now
        row = self._store.get_timer_v4(timer_id)
        if row is None or row["state"] != "pending":
            return _skip(timer_id, "state")
        task = self._store.get_task_v4(row["task_id"])
        if not (task is None or task["state"] in _TERMINAL_TASK):
            return _skip(timer_id, "gate")
        try:
            return self._operations.execute(
                action="timer_cancel", principal_id=SYSTEM_PRINCIPAL,
                operation_id=f"timer-cancel-{timer_id}",
                payload={"timer_id": timer_id}, expected_version=None,
                current_version=lambda: None,
                mutate=lambda: self._cancel_mutate(timer_id, now)).result
        except _Abort as a:
            return _skip(timer_id, "drift", a.detail)

    def _cancel_mutate(self, timer_id, now) -> dict:
        row = self._store.get_timer_v4(timer_id)
        if row["state"] != "pending":
            raise _Abort()  # fire 先提交→见 firing 不动
        task = self._store.get_task_v4(row["task_id"])
        if not (task is None or task["state"] in _TERMINAL_TASK):
            raise _Abort()
        stored = self._store.put_timer_v4(timer_to_data(
            _transition(row, TimerState.CANCELLED, now)))
        return {"timer_id": timer_id, "state": "cancelled",
                "cancelled_at_ms": stored["cancelled_at_ms"]}

    # ---- scan / catch_up ----

    def scan(self, now=None, skip=None) -> dict:
        """一轮 keyset 扫描（每批≤32，(due,id) 升序）：firing 恢复→
        terminal pending auto-cancel→due pending fire；skip＝跨轮跳过
        集（timer id），gate-out/wake 未决不阻塞后续行不计 progress。"""
        now = self._clock() if now is None else now
        skip = set(skip or ())
        rows = sorted(self._store.timers_v4_all(),
                      key=lambda r: (r["due_at_ms"], r["id"]))
        out = {"fired": [], "auto_cancelled": [], "requeued": [],
               "wake_pending": [], "skipped": []}
        for i in range(0, len(rows), _BATCH):
            batch = rows[i:i + _BATCH]
            for row in batch:  # 相 1：firing 恢复
                if row["state"] == "firing" and row["id"] not in skip:
                    self._bucket(out, self._recover_firing(row, now))
            for row in batch:  # 相 2：terminal task pending auto-cancel
                if row["state"] != "pending" or row["id"] in skip:
                    continue
                task = self._store.get_task_v4(row["task_id"])
                if task is None or task["state"] in _TERMINAL_TASK:
                    self._bucket(out, self.auto_cancel_one(row["id"], now))
            for row in batch:  # 相 3：due pending fire
                if (row["state"] == "pending" and row["id"] not in skip
                        and row["due_at_ms"] <= now):
                    self._bucket(out, self.fire_one(row["id"], now))
        out["progress"] = len(out["fired"]) + len(out["auto_cancelled"])
        return out

    @staticmethod
    def _bucket(out, res):
        if res.get("skipped"):
            out["skipped"].append(res["timer_id"])
        elif res.get("state") == "firing":
            out["wake_pending"].append(res["timer_id"])
        elif res.get("state") == "fired":
            out["fired"].append(res["timer_id"])
        elif res.get("state") == "cancelled":
            out["auto_cancelled"].append(res["timer_id"])
        elif res.get("state") == "pending":  # requeue 回走
            out["requeued"].append(res["timer_id"])
        else:  # 无 state 的裸 receipt（finish drift 防御）＝未知态零 progress
            out["skipped"].append(res["timer_id"])

    def catch_up(self, now=None) -> dict:
        """轮询 scan 至无进展或 8 轮；跨轮 skip 集（每次调用重置）——
        gate-out/wake 未决行本轮不再重试，防忙等。"""
        now = self._clock() if now is None else now
        skip = set()
        wake = set()  # wake 未决跨轮独立累积（区分 gate-out 语义）
        total = {"fired": [], "auto_cancelled": [], "requeued": [],
                 "rounds": 0}
        while total["rounds"] < _MAX_ROUNDS:
            res = self.scan(now, skip)
            total["rounds"] += 1
            skip.update(res["skipped"])
            wake.update(res["wake_pending"])
            skip.update(res["wake_pending"])
            for key in ("fired", "auto_cancelled", "requeued"):
                total[key] += res[key]
            if res["progress"] == 0:
                break
        total["wake_pending"] = sorted(wake)
        total["skipped"] = sorted(skip - wake)
        total["progress"] = len(total["fired"]) + \
            len(total["auto_cancelled"])
        return total

    # ---- 投影 ----

    def overdue_rows(self, now=None) -> list:
        """内部投影：pending/firing 且 due<=now，due 升序最僵在前，含
        overdue_ms；不受 skip 集影响。"""
        now = self._clock() if now is None else now
        rows = [r for r in self._store.timers_v4_all()
                if r["state"] in ("pending", "firing")
                and r["due_at_ms"] <= now]
        rows.sort(key=lambda r: (r["due_at_ms"], r["id"]))
        return [dict(r, overdue_ms=now - r["due_at_ms"]) for r in rows]

    def next_wait_seconds(self, default, now=None) -> int:
        """有 overdue 恒 default；否则 min(default, max(1, ceil((最近
        未 due 的 due-now)/1000)))；无 pending/firing 用 default。"""
        if type(default) is not int or default < 1:
            raise _invalid("default 须正 int 秒")
        now = self._clock() if now is None else now
        live = [r for r in self._store.timers_v4_all()
                if r["state"] in ("pending", "firing")]
        if any(r["due_at_ms"] <= now for r in live) or not live:
            return default
        due = min(r["due_at_ms"] for r in live)
        return min(default, max(1, (due - now + 999) // 1000))
