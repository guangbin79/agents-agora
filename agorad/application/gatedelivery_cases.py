"""Req: F451——gatedelivery 九处 UoW 开窗上移 application 层（薄用例模块，
零 v4 形状，store/clock/msg/autocancel_timers 实参直传）。铁则随 F450：
窗分离禁合并；record 须身处窗内；autocancel_timers 身处调用方窗内
（cancel_task_timers_uow 不自开事务）；开关/提交时机零扰动；窗内竞速让位
以信号回传调用方。"""
import dataclasses

from agorad.domain import DeliveryState, Event, reset_fail_streak, task_transition


def accept_done_window(store, tid, worker_sid, ref, usage, now):
    """done 受理窗体：running 竞速复核（受理窗竞速让位信号）＋done 落账 ＋审计行。回 raced 文案（调用方 _deny）或 None（受理）。"""
    with store.uow():
        fresh = store.get_task(tid)
        if fresh.state != "running":  # 受理窗竞速
            return f"任务 {tid} 当前 {fresh.state} 非 running——仅 running 受理 done"
        task = task_transition(fresh, "done", now_ms=now)  # 零提交
        if usage is not None:  # Req: F211 与终态同 UoW（§5 崩溃恢复原子）
            task = dataclasses.replace(task, usage=usage)
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor=worker_sid, event="done", task=tid,
            detail={"note": ref[:200]}))
    return None


def recovery_patch_window(store, tid, now):
    """managed failed+done 崩窗补账窗体：failed 落账而 blocked 未达→只补 blocked 绝不自动重试。回是否补中。"""
    with store.uow():
        fresh = store.get_task(tid)
        if fresh.state != "done":  # 崩窗：failed 落账而 blocked 未达
            return False
        store.upsert_task(task_transition(
            fresh, "blocked", delivery_failure=True, now_ms=now))
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="delivery_failed_recovery",
            task=tid))
        return True


def close_out_of_band_window(store, msg, autocancel_timers, tid, now):
    """review-only 直接收口窗体：merged（note=out_of_band 零合入留痕）→ closed 两跳同事务＋worker 撤牌同事务（Req: F463 崩窗消除）＋merged 窗双通道。回 (task, msgs, revoke)——dispatch/终态邮件双呼归调用方（提交后）。"""
    with store.uow():
        fresh = store.get_task(tid)
        task = task_transition(fresh, "merged", now_ms=now)
        task = reset_fail_streak(task, now_ms=now)
        task = task_transition(task, "closed", now_ms=now + 1)
        store.upsert_task(task)
        autocancel_timers(tid, "closed", now + 1)  # Req: F145
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="merged", task=tid,
            detail={"note": "out_of_band"}))
        store.append_event(Event(
            seq=0, ts_ms=now + 1, actor="gate", event="closed", task=tid))
        msgs = []
        if msg is not None:
            for ts_ms, kind, to_sid, text in (
                    (now, "result", task.dispatcher_sid,
                     f"任务 {tid} merged review-only 交付（verify 绿，零合入）"),
                    (now, "milestone", task.worker_sid,
                     "review-only 交付在案（零合入）——环境已回收"),
                    (now + 1, "result", task.dispatcher_sid,
                     f"任务 {tid} 已 closed；交付物引用见 done 审计")):
                if not to_sid:
                    continue
                msgs.append(msg.record(
                    ts_ms=ts_ms, from_sid="gate", to_sid=to_sid,
                    task_id=tid, kind=kind, body=text,
                    dedup_key=f"transition:{tid}:{kind}:{ts_ms}"
                    if kind != "milestone" else None)[0])
        revoke = None  # Req: F463 撤牌与终态写同事务（崩窗消除）
        if task.worker_sid:  # 先 get 留 token 文本（F152 双键清理用）
            revoke = store.get_credential(task.worker_sid)
            store.delete_credential(task.worker_sid)
    return task, msgs, revoke


def rebased_window(store, tid, r, e0, now):
    """rebase 落库窗体（先落库再验证——崩溃幂等）：commit/rebased_from ＋rebased 审计行。"""
    with store.uow():  # 先落库再验证（崩溃幂等）
        fresh = store.get_task(tid)
        store.upsert_task(dataclasses.replace(
            fresh, commit=r, rebased_from=e0, updated_ms=now))
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="rebased", task=tid,
            detail={"from": e0, "to": r}))


def reqs_regen_window(store, tid, sha, deliver, e0, now):
    """reqs 索引 regen 落库窗体：commit/rebased_from 收口＋reqs_regen 审计行（留痕在 _reqs_regen 单点）。"""
    with store.uow():
        fresh = store.get_task(tid)
        store.upsert_task(dataclasses.replace(
            fresh, commit=sha, rebased_from=fresh.rebased_from or e0,
            updated_ms=now))
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="reqs_regen", task=tid,
            detail={"from": deliver, "to": sha}))


def handoff_window(store, msg, tid, sha, branch, base, attempt, now):
    """绿 handoff 唯一出口窗体：投影 awaiting_external（机器可读，本地无 同步义务）＋驻留 done＋通知面带齐四要素（确认权在外部派发方）。回 (msg, msgs)——dispatch 归调用方（提交后）。"""
    with store.uow():
        fresh = store.get_task(tid)
        nd = dataclasses.replace(
            fresh.delivery, status="awaiting_external", commit=sha,
            base=base, attempt=attempt, local_status="not_required",
            error=None, conflict_files=None,
            handoff_at_ms=now)  # Req: F144 v2 handoff_at 驻留龄投影
        task = reset_fail_streak(fresh, now_ms=now)
        task = dataclasses.replace(task, delivery=nd)
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="awaiting_external",
            task=tid,
            detail={"commit": sha, "base": base, "attempt": attempt}))
        out, msgs = None, []
        if msg is not None:
            if task.dispatcher_sid:
                out, _ = msg.record(
                    ts_ms=now, from_sid="gate", to_sid=task.dispatcher_sid,
                    task_id=tid, kind="result",
                    body=f"任务 {tid} handoff 就绪（awaiting_external）："
                         f"commit={sha} target={branch} base={base} "
                         f"attempt={attempt}"
                         "——外部确认经 task_deliver(delivered/non_ff/failed)",
                    dedup_key=f"awaiting_external:{tid}:{sha}")
            if task.worker_sid:
                msgs.append(msg.record(
                    ts_ms=now, from_sid=task.dispatcher_sid,
                    to_sid=task.worker_sid, task_id=tid, kind="milestone",
                    body=f"handoff 就绪 @{sha[:7]}（base {base[:7]}，"
                         f"第 {attempt} 次）——等待外部派发方 task_deliver"
                         "(delivered/non_ff/failed)")[0])
    return out, msgs


def delivery_fail_window(store, msg, tid, attempt, error, note,
                         conflict_files, note_cap, body, now):
    """交付失败终局窗体（F98 专用边）：delivery.status=failed＋done→blocked （不计连败、不弹 worker）＋审计行＋dispatcher result。回 (task, msg)—— dispatch/终态邮件归调用方（提交后）。"""
    with store.uow():
        fresh = store.get_task(tid)
        nd = dataclasses.replace(
            fresh.delivery or DeliveryState(), status="failed",
            error=error, attempt=attempt,
            conflict_files=list(conflict_files) if conflict_files else None)
        task = task_transition(fresh, "blocked", delivery_failure=True, now_ms=now)
        task = dataclasses.replace(task, delivery=nd)
        store.upsert_task(task)
        detail = {"error": error, "attempt": attempt}
        if note:
            detail["note"] = str(note)[:note_cap]
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="delivery_failed",
            task=tid, detail=detail))
        out = None
        if msg is not None and task.dispatcher_sid:
            out, _ = msg.record(
                ts_ms=now, from_sid="gate", to_sid=task.dispatcher_sid,
                task_id=tid, kind="result", body=body,
                dedup_key=f"transition:{tid}:blocked:{now}")
    return task, out


def finish_delivered_window(store, msg, autocancel_timers, tid, sha, base,
                            attempt, ahead, now):
    """managed 终局窗体：投影 delivered/synced＋merged→closed 全链同事务 ＋autocancel＋审计行＋三通道通知＋worker 撤牌同事务（Req: F463 崩窗 消除）。回 (task, msgs, revoke)——dispatch/终态邮件双呼归调用方（提交后）。"""
    with store.uow():
        fresh = store.get_task(tid)
        nd = dataclasses.replace(
            fresh.delivery or DeliveryState(), status="delivered",
            commit=sha, local_status="synced", error=None,
            attempt=attempt, conflict_files=None,
            delivered_at_ms=now)
        if base is not None:
            nd = dataclasses.replace(nd, base=base)
        if ahead is not None:
            nd = dataclasses.replace(nd, origin_ahead=ahead)
        task = task_transition(fresh, "merged", now_ms=now)
        task = reset_fail_streak(task, now_ms=now)
        task = task_transition(task, "closed", now_ms=now + 1)
        task = dataclasses.replace(task, delivery=nd, commit=sha)
        store.upsert_task(task)
        autocancel_timers(tid, "closed", now + 1)  # Req: F145
        detail = {"commit": sha}
        if task.rebased_from:
            detail["rebased_from"] = task.rebased_from
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="merged", task=tid,
            detail=detail))
        store.append_event(Event(
            seq=0, ts_ms=now + 1, actor="gate", event="closed", task=tid))
        msgs = []
        if msg is not None:
            for ts_ms, kind, to_sid, text in (
                    (now, "result", task.dispatcher_sid,
                     f"任务 {tid} merged @{sha[:7]} local=synced——沉淀: "
                     "聚本任务 note/task page 走 knowledge ingest"),
                    (now, "milestone", task.worker_sid,
                     f"merged @{sha[:7]}——本地目标支已交付，环境已回收"),
                    (now + 1, "result", task.dispatcher_sid,
                     f"任务 {tid} 已 closed；commit={sha}")):
                if not to_sid:
                    continue
                msgs.append(msg.record(
                    ts_ms=ts_ms, from_sid="gate", to_sid=to_sid,
                    task_id=tid, kind=kind, body=text,
                    # Req: F144 键掺 kind＋时点：merged/closed 双 result 不
                    # 撞键（撞键回读原行＝closed 通知被吞——覆盖矩阵破口）
                    dedup_key=f"transition:{tid}:{kind}:{ts_ms}")[0])
        revoke = None  # Req: F463 撤牌与终态写同事务（崩窗消除）
        if task.worker_sid:  # 先 get 留 token 文本（F152 双键清理用）
            revoke = store.get_credential(task.worker_sid)
            store.delete_credential(task.worker_sid)
    return task, msgs, revoke


def recover_failed_window(store, tid, now):
    """恢复面补账窗体：failed 落账而 blocked 未达（终局——恢复面绝不重试）。"""
    with store.uow():
        fresh = store.get_task(tid)
        if fresh.state == "done":
            store.upsert_task(task_transition(
                fresh, "blocked", delivery_failure=True,
                now_ms=now))
            store.append_event(Event(
                seq=0, ts_ms=now, actor="gate", event="delivery_failed_recovery",
                task=tid))
