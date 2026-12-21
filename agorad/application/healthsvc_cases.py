"""Req: F451——healthsvc 其余四窗上移 application 层（单 append 审计窗 11
处直接复用 append_event_now；零 v4 形状，store/clock/msg 实参直传）。铁则
随 F450：窗分离禁合并；record 身处窗内；开关/提交时机零扰动；窗内 return
以信号回传调用方。"""
import dataclasses

from agorad.domain import Event


def wait_resolved_window(store, msg, tid, dep, dep_state, now):
    """受控等待解析窗体（F124 CAS 锚互锁）：waiting_on 仍是该依赖才抹＋ wait_resolved 审计＋双通道 record 同窗。让位回 None（信号——并发换 登记：新等待不抹，下轮按新依赖重判）；命中回 msgs（dispatch 归调用方）。"""
    with store.uow():
        fresh = store.get_task(tid)
        if fresh is None or fresh.waiting_on != dep:
            return None  # 并发换登记：新等待不抹（下轮按新依赖重判）
        task = dataclasses.replace(fresh, waiting_on=None, updated_ms=now)
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor="health", event="wait_resolved",
            task=tid,
            detail={"dependency": dep,
                    "note": f"dependency_state={dep_state}"}))
        msgs = []
        if msg is not None:
            verdict = ("成功——可继续执行"
                       if dep_state in ("merged", "closed")
                       else "未成功——需处置（按裁定继续或取消）")
            text = (f"受控等待解除：任务 {tid} 等待的依赖 {dep}" f" 已结束（{dep_state}，{verdict}）")
            if task.worker_sid:
                msgs.append(msg.record(
                    ts_ms=now, from_sid="health", to_sid=task.worker_sid,
                    task_id=tid, kind="process", body=text)[0])
            if task.dispatcher_sid:
                msgs.append(msg.record(
                    ts_ms=now, from_sid="health",
                    to_sid=task.dispatcher_sid, task_id=tid,
                    kind="result", body=text)[0])
        return msgs


def fail_streak_backfill_window(store, clock, tid, t, box):
    """重派后连败回填窗体：写前重读新鲜行值（C 册：快照 n 到写点隔整轮 tick，门侧并发 bump 可被旧值覆盖）。box[0] 承载爬梯后的 n——原窗内重绑在 upsert 败时仍生效，返回值做不到，holder 原样。"""
    with store.uow():
        fresh = store.get_task(tid) or t  # 行缺席回落预检行
        # transition(dispatched) 已把 fresh 清零（再 dispatch 清连败）：
        # 保留预检累计值爬梯（R4：纯回读恒 0＝梯子恒 1 震荡，达限
        # zombie 永不可达）；max 仅让位复位后到达的门侧并发 bump
        box[0] = max(box[0], fresh.fail_streak)
        store.upsert_task(dataclasses.replace(
            fresh, fail_streak=box[0] + 1, updated_ms=clock()))


def mark_infra_backstop_window(store, tid, since_ms, now):
    """宽限兜底标记窗体（v2 CAS＋grace 身份复核——B 册终闸 R1）：仅 grace 仍是判定那份∧state==done∧非 in_gate∧窗内无新心跳才撤计时＋落标记。 回 False＝判定窗已被动作（owner 活着，health 免审计免投队）。"""
    with store.uow():
        fresh = store.get_task(tid)
        g = (fresh.gate.verify_infra_grace if fresh is not None else None)
        if (fresh is None or not g
            or g.get("since_ms") != since_ms
            or fresh.state != "done" or fresh.gate.in_gate
                or (fresh.last_seen_ms or 0) > (g.get("since_ms") or 0)):
            return False  # 含心跳面（R3）：窗内 worker 已动作＝owner 活着
        store.upsert_task(dataclasses.replace(
            fresh,
            gate=dataclasses.replace(
                fresh.gate, verify_infra_grace=None,
                verify_infra_backstop=now),
            updated_ms=now))
        return True


def clear_infra_grace_window(store, clock, tid, since_ms):
    """心跳撤销面窗体（R3，mark 同型）：grace.since_ms 仍是判定那份才清。 回 False＝窗内门体已装新宽限或任务已除籍（陈旧清除不得误伤新周期）。"""
    with store.uow():
        fresh = store.get_task(tid)
        g = (fresh.gate.verify_infra_grace if fresh is not None else None)
        if fresh is None or not g or g.get("since_ms") != since_ms:
            return False
        store.upsert_task(dataclasses.replace(
            fresh,
            gate=dataclasses.replace(fresh.gate, verify_infra_grace=None),
            updated_ms=clock()))
        return True
