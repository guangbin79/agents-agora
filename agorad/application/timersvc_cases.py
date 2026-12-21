"""Req: F451——timersvc 六处 UoW 开窗上移 application 层（薄用例模块，
零 v4 形状，store/clock/协作面实参直传）。铁则随 F450：窗分离禁合并（UoW
不可嵌套）；record 身处窗内；开关/提交时机零扰动；窗内 return 以命中值
回传调用方（提交时机不变），raise 保持窗内回滚语义。"""
from agorad.contracts import ContractError
from agorad.domain import FROZEN_TASK_STATES, Event, TimerState, timer_transition

TASK_TERMINAL = FROZEN_TASK_STATES  # Req: F270 单源引用（终态 timer 停扫）


def create_window(store, max_pending, same_payload, row, timer, params, key,
                  now, actor_sid, created_ev):
    """timer_create 窗体：终态闸＋幂等命中＋上限复核＋事件＋插入同一 uow （全局写锁下 read-decide-write 原子——并发同键重试不双入账、上限不被 击穿）。幂等命中回命中行（信号——调用方直返，零新行/零事件）； ContractError 窗内抛＝回滚语义原样。"""
    with store.uow():
        # 评审环 R2：终态闸（终态自动取消只在迁移时点执行——事后建的
        # timer 无人再取消，永久滞留 overdue/向死任务发消息）＋uow 内
        # 复读任务行防「读后任务恰终态」竞窗
        live = store.get_task(timer.task_id)
        if live is None or live.state in TASK_TERMINAL:
            raise ContractError(
                "conflict",
                f"{timer.task_id}: 任务已终态（{live.state if live else '?'}"
                "）——终态任务不再受理 timer")
        # 评审环 B2/A1：幂等命中先于上限判定（16 满时同键同载荷重试仍
        # 返原 timer）
        if key is not None:
            hit = store.timer_for_key(timer.task_id, key)
            if hit is not None:
                if not same_payload(hit, params):
                    raise ContractError(
                        "conflict",
                        f"client_key {key!r} 已用于本任务他 timer"
                        f"（{hit.id}）且载荷不同——同键载荷须一致")
                return row(hit)  # 幂等命中：零新行/零事件
        pending = sum(1 for x in store.timers_for_task(timer.task_id)
                      if x.state is TimerState.PENDING)
        if pending >= max_pending:
            raise ContractError(
                "conflict",
                f"{timer.task_id}: pending timer {pending}>={max_pending}"
                "——先取消或等触发")
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=created_ev,
            task=timer.task_id,
            detail={"timer": timer.id, "target": params["target"],
                    "due_ms": timer.due_ms}))
        store.upsert_timer(timer)
    return None


def cancel_window(store, row, timer, timer_id, now, actor_sid, cancelled_ev):
    """timer_cancel 窗体（read-decide-write）：幂等已取消回现行（信号）； firing/fired 竞态窗 ContractError 不伪造取消（窗内抛＝回滚）。"""
    with store.uow():
        fresh = store.get_timer(timer_id)  # read-decide-write
        if fresh is None or fresh.state is not TimerState.PENDING:
            if fresh is not None and fresh.state is TimerState.CANCELLED:
                return row(fresh)
            raise ContractError(  # 竞态窗：firing/fired 不伪造取消
                "conflict",
                f"timer {timer_id} 已 "
                f"{(fresh.state if fresh else timer.state).value}"
                "——不伪造取消")
        store.upsert_timer( timer_transition(fresh, TimerState.CANCELLED, now_ms=now))
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=cancelled_ev,
            task=fresh.task_id, detail={"timer": timer_id}))
    return None


def reconcile_one(store, now, tm, to, reconciled_ev):
    """firing 残留对账单笔窗体：窗内复读 state 漂移即让位（原 continue 语义——迭代就此结束，调用方零分支）。"""
    with store.uow():
        fresh = store.get_timer(tm.id)  # read-decide-write
        if fresh is None or fresh.state is not TimerState.FIRING:
            return
        store.upsert_timer(timer_transition(fresh, to, now_ms=now))
        store.append_event(Event(
            seq=0, ts_ms=now, actor="agorad", event=reconciled_ev,
            task=fresh.task_id,
            detail={"timer": fresh.id, "action": to.value}))


def fire_window(store, msg, compose_body, tm, to_sid, now, fired_ev):
    """timer 触发窗体：pending→firing＋message＋receipt＋event 同事务。 竞态已被取消/触发回 None（信号——调用方幂等让位）；命中回 Message （提交后 dispatch 归调用方，at-least-once）。"""
    with store.uow():  # pending→firing＋message＋receipt＋event 同事务
        fresh = store.get_timer(tm.id)
        if fresh is None or fresh.state is not TimerState.PENDING:
            return None  # 竞态：已被取消/触发——幂等让位
        store.upsert_timer( timer_transition(fresh, TimerState.FIRING, now_ms=now))
        out, _ = msg.record(
            ts_ms=now, from_sid="agorad", to_sid=to_sid,
            task_id=tm.task_id, kind="timer",
            body=compose_body(fresh), dedup_key=fresh.id,
            timer_id=fresh.id)
        store.append_event(Event(
            seq=0, ts_ms=now, actor="agorad", event=fired_ev,
            task=tm.task_id, detail={"timer": tm.id, "to": to_sid}))
    return out


def fired_window(store, clock, tm):
    """崩窗3 后半：在线结果落账独立窗（firing→FIRED；窗内读 clock）。"""
    with store.uow():  # 崩窗3 后半：在线结果落账独立窗
        fresh = store.get_timer(tm.id)
        if fresh is not None and fresh.state is TimerState.FIRING:
            store.upsert_timer(timer_transition(
                fresh, TimerState.FIRED, now_ms=clock()))
