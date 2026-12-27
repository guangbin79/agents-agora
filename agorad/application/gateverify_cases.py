"""Req: F451——gateverify 二十一处 UoW 开窗上移 application 层（薄用例模块；
_audit/lane_wait 复用 append_event_now；零 v4 形状，store/clock/msg/
autocancel_timers/lane 实参直传）。铁则随 F450：窗分离禁合并；record／
autocancel_timers 身处窗内；lane 投影突变保持在窗内（§4 事务成后置）；
开关/提交时机零扰动；窗内 return/竞速让位以信号回传调用方。"""
import dataclasses
import time

from agorad.domain import (
    FROZEN_TASK_STATES,
    Artifact,
    BaseProbe,
    DeliveryState,
    Event,
    reset_fail_streak,
    task_transition,
)


def accept_done_window(store, tid, worker_sid, c, usage, now):
    """done 受理窗体：running 竞速复核（并发 cancel 等）＋done 落账＋审计。 回 raced 文案（调用方 _deny——结构化 state 拒，不让裸 InvalidTransition 逃到 transport，B册 F-1）或 None（受理）。"""
    with store.uow():
        fresh = store.get_task(tid)
        if fresh.state != "running":  # 受理窗竞速（并发 cancel 等）：
            # 结构化 state 拒，不让裸 InvalidTransition 逃到 transport（B册 F-1）
            return f"任务 {tid} 当前 {fresh.state} 非 running——仅 running 受理 done"
        task = task_transition(fresh, "done", now_ms=now)
        task = dataclasses.replace(task, commit=c, rebased_from=None)
        if usage is not None:  # Req: F211 与终态同 UoW（§5 崩溃恢复原子）
            task = dataclasses.replace(task, usage=usage)
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor=worker_sid, event="done", task=tid,
            detail={"commit": c}))
    return None


def overrun_window(store, tid, now):
    """看门狗超限终局窗体：done→blocked（gate_overrun 专用边，非质量败）。 竞窗任务已被处置回 False（信号——调用方直返，跳过 _result）。"""
    with store.uow():
        fresh = store.get_task(tid)
        if fresh is None or fresh.state != "done":
            return False  # 竞窗：任务已被处置（v2 get 语义等价面）
        task = task_transition(fresh, "blocked", delivery_failure=True, now_ms=now)
        task = dataclasses.replace(
            task, delivery=dataclasses.replace(
                fresh.delivery or DeliveryState(),
                status="failed", error="gate_overrun"))
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="blocked", task=tid,
            detail={"note": "gate_overrun"}))
    return True


def gate_latch_window(store, tid, integration, now):
    """门闩窗体：in_gate＝True＋gate_env＋verify_infra_grace 撤销（F130 转 in_gate 撤销宽限计时）＋gate_enter 审计同事务。"""
    with store.uow():  # 门闩＋gate_env＋事件同事务
        fresh = store.get_task(tid)
        gate = dataclasses.replace(
            fresh.gate, in_gate=True, gate_env=integration,
            verify_infra_grace=None)  # Req: F130 转 in_gate 撤销宽限计时
        store.upsert_task(dataclasses.replace(fresh, gate=gate, updated_ms=now))
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="gate_enter", task=tid,
            detail={"gate_env": integration}))


def reopen_window(store, tid, e, now):
    """门内异常重开窗体：done→reopened（门内异常 note 截 120）。"""
    with store.uow():
        x = store.get_task(tid)
        task = task_transition(x, "reopened", now_ms=now)
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="reopened", task=tid,
            detail={"note": f"门内异常: {str(e)[:120]}"}))


def lane_acquire_window(store, lane, tid, repo, limit, slot, acquired_at, waited, now):
    """车道取闸窗体：gate_resource_acquire 审计＋内存 lane 投影窗内翻转 （v2 同键；事务成后置——uow 提交败不留 waiting 残影，投影突变在窗内）。"""
    with store.uow():
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="gate_resource_acquire",
            task=tid,
            detail={"repo": repo, "limit": limit, "slot": slot,
                    "duration": round(waited, 3)}))
        lane[tid] = {"waiting": False, "resource": repo,
                     "limit": limit, "slot": slot,
                     "acquired_at": acquired_at,
                     "waited": round(waited, 3)}  # v2 同键


def lane_release_window(store, lane, tid, res, handle, held, now):
    """车道还闸窗体：gate_resource_release 审计＋投影 released_at 翻转 （评审环 B-F2；finally 面全释放归调用方）。"""
    with store.uow():
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="gate_resource_release",
            task=tid,
            detail={"repo": res["repo"], "limit": res["limit"],
                    "duration": round(held, 3)}))
        lane[tid] = {"waiting": False, "resource": res["repo"],
                     "limit": res["limit"],
                     "slot": handle.slot if handle else 0,
                     "acquired_at": res["acquired_at"],
                     "released_at": time.time()}


def gate_enter_notify_window(store, msg, clock, tid, t):
    """门启动拍双通道通知窗体（v2 run() 同位同序）：milestone→worker＋ result→dispatcher——两 record 同一 UoW＝同生共死（评审环 C4 注释修正： 并非独立互压）。回 msgs（dispatch 归调用方，整体尽力而为归调用方）。"""
    with store.uow():
        msgs = []
        if t.worker_sid:
            m, _ = msg.record(
                ts_ms=clock(), from_sid=t.dispatcher_sid,
                to_sid=t.worker_sid, task_id=tid, kind="milestone",
                body="已入验证门：verify 运行中——绿/败另有消息")
            msgs.append(m)
        if t.dispatcher_sid:
            m, _ = msg.record(
                ts_ms=clock(), from_sid="agorad",
                to_sid=t.dispatcher_sid, task_id=tid, kind="result",
                body=f"任务 {tid} 已入验证门（verify 运行中）")
            msgs.append(m)
        return msgs


def base_probe_window(store, tid, red, cmd, base, now):
    """base 探针落账窗体：probe 投影（red/green）＋updated_ms。"""
    with store.uow():
        fresh = store.get_task(tid)
        store.upsert_task(dataclasses.replace(
            fresh, probe=BaseProbe(result="red" if red else "green",
                                   cmd=cmd, base=base,
                                   ran_at_ms=now), updated_ms=now))


def gate_review_window(store, tid, cmd, head, now):
    """门审绿落账窗体：review_cache 记档＋review_fail_streak 复位（绿即 复位——轮次态非任务态）。"""
    with store.uow():
        fresh = store.get_task(tid)
        gate = dataclasses.replace(
            fresh.gate, review_cache={"cmd": cmd, "commit": head,
                                      "ok": True, "ran_at_ms": now},
            review_fail_streak=0)  # 绿即复位（轮次态非任务态）
        store.upsert_task(dataclasses.replace(fresh, gate=gate, updated_ms=now))


def review_fail_window(store, msg, tid, body, now):
    """评审红窗体（与质量 fail_streak 解耦）：三轮分歧 blocked＋升级人工 判读；未达阈值 reopened 弹回 worker（done→blocked 分歧终局＝自动边 直写——domain 矩阵该边仅 F98 旗，bump_fail_streak 自动 blocked 同款 bypass，事件带 review_disagreement 留痕）。回 (msg, n)。"""
    with store.uow():
        fresh = store.get_task(tid)
        out = None
        n = fresh.gate.review_fail_streak + 1
        gate = dataclasses.replace(fresh.gate, review_fail_streak=n)
        if n >= 3:
            task = dataclasses.replace(
                fresh, state="blocked", gate=gate, updated_ms=now)
            store.append_event(Event(
                seq=0, ts_ms=now, actor="gate", event="blocked", task=tid,
                detail={"note": "review_disagreement"}))
            if msg is not None and task.dispatcher_sid:
                out, _ = msg.record(
                    ts_ms=now, from_sid="gate",
                    to_sid=task.dispatcher_sid, task_id=tid, kind="result",
                    body=f"任务 {tid} 门审与 worker 三轮分歧"
                         "（review_disagreement）——已 blocked；人工判读："
                         "代码问题修代码，评审器误报调 review_cmd 或取消重派",
                    dedup_key=f"transition:{tid}:blocked:{now}")
        else:
            task = task_transition(fresh, "reopened", now_ms=now)
            task = dataclasses.replace(task, gate=gate)
            store.append_event(Event(
                seq=0, ts_ms=now, actor="gate", event="review_failed",
                task=tid))
            if msg is not None and task.worker_sid:
                out, _ = msg.record(
                    ts_ms=now, from_sid="gate", to_sid=task.worker_sid,
                    task_id=tid, kind="process", body=body)
        store.upsert_task(task)
    return out, n


def rebased_window(store, tid, r, e, now):
    """rebase 落库窗体（先落库再验证——崩溃幂等）：commit/rebased_from＋ rebased 审计行。"""
    with store.uow():
        fresh = store.get_task(tid)
        store.upsert_task(dataclasses.replace(
            fresh, commit=r, rebased_from=e, updated_ms=now))
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="rebased", task=tid,
            detail={"from": e, "to": r}))


def infra_park_window(store, tid, now):
    """宽限兜底终局窗体：兜底标记在身再败＝blocked（exhausted 专用边）。 锁内复核不齐回 False（信号——竞态窗标记已被 reverify 撤＝新周期首败）。"""
    with store.uow():
        fresh = store.get_task(tid)
        if (fresh is not None
                and fresh.gate.verify_infra_backstop is not None
                and fresh.state == "done"):
            task = task_transition(fresh, "blocked", infra_exhausted=True, now_ms=now)
            task = dataclasses.replace(
                task, blocked_reason="verify_infra_backstop_exhausted")
            store.upsert_task(task)
            return True
        return False


def infra_grace_window(store, grace, tid, now):
    """宽限装计时窗体：verify_infra_grace 登记（行缺席＝零写零行为）。"""
    with store.uow():
        fresh = store.get_task(tid)
        if fresh is None:
            return
        store.upsert_task(dataclasses.replace(
            fresh,
            gate=dataclasses.replace(fresh.gate,
                                     verify_infra_grace=grace),
            updated_ms=now))


def conflict_window(store, msg, tid, before, now):
    """同步冲突弹回窗体（F32）：reopened 不计质量连败＋worker 弹回通知。 回 msg（dispatch 归调用方）。"""
    with store.uow():
        fresh = store.get_task(tid)
        task = task_transition(fresh, "reopened", now_ms=now)
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="reopened", task=tid))
        out = None
        if msg is not None and task.worker_sid:
            out, _ = msg.record(
                ts_ms=now, from_sid="gate", to_sid=task.worker_sid,
                task_id=tid, kind="process",
                body=f"同步冲突：{before}——解冲突后重新 post(done, commit)")
    return out


def land_window(store, msg, autocancel_timers, tid, now):
    """崩溃残留收口窗体（上篇唯一成功出口）：merged→closed 两跳同事务 （tasksvc._deliver_ok 同款）＋autocancel＋merged/closed 审计＋dispatcher 双通道＋worker milestone（F212 legacy 行窗内补齐）＋worker 撤牌同事务 （Req: F463 崩窗消除）。回 (task, msgs, revoke)。"""
    with store.uow():
        fresh = store.get_task(tid)
        task = task_transition(fresh, "merged", now_ms=now)
        task = reset_fail_streak(task, now_ms=now)
        task = task_transition(task, "closed", now_ms=now + 1)
        store.upsert_task(task)
        autocancel_timers(tid, "closed", now + 1)  # Req: F145
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="merged", task=tid,
            detail={"commit": task.commit}))
        store.append_event(Event(
            seq=0, ts_ms=now + 1, actor="gate", event="closed", task=tid))
        msgs = []
        if msg is not None and task.dispatcher_sid:
            for ts_ms, state, text in (
                    (now, "merged", f"@{(task.commit or '')[:7]} 崩溃残留收口"
                     "（权威已含交付）"),
                    (now + 1, "closed", f"任务 {tid} 已 closed；"
                     f"commit={task.commit or '-'}")):
                msgs.append(msg.record(
                    ts_ms=ts_ms, from_sid="gate",
                    to_sid=task.dispatcher_sid, task_id=tid, kind="result",
                    body=text,
                    dedup_key=f"transition:{tid}:{state}:"
                              f"{task.updated_ms}")[0])
        if msg is not None and task.worker_sid:
            # Req: F212 (F200) legacy 行 merged 窗 worker milestone（v2
            # _succeed/_post 双通道镜像——交付面 _finish_delivered 已有、
            # 基类收口行原缺口本单补齐；同事务原子）
            msgs.append(msg.record(
                ts_ms=now, from_sid="gate", to_sid=task.worker_sid,
                task_id=tid, kind="milestone",
                body=f"merged @{(task.commit or '')[:7]}"
                     "——环境已回收")[0])
        revoke = None  # Req: F463 撤牌与终态写同事务（崩窗消除）
        if task.worker_sid:  # 先 get 留 token 文本（F152 双键清理用）
            revoke = store.get_credential(task.worker_sid)
            store.delete_credential(task.worker_sid)
    return task, msgs, revoke


def tail_window(store, msg, autocancel_timers, tid, now):
    """门尾原子结算窗体（F-4/F36 R2）：排队取消经本点消费——pending 且非 merged/closed/cancelled→cancelled（done 直结：矩阵无出边）、merged→ closed（不逆转历史）、余者仅清门闩；迁移＋事件＋消息同 UoW。行缺席回 None（信号——调用方直返，跳过 dispatch/回收/fire after）；命中回 (task, msgs, cancelled, revoke)。"""
    with store.uow():
        fresh = store.get_task(tid)
        if fresh is None:
            return None
        pending = fresh.gate.pending_cancel
        reason = fresh.gate.pending_cancel_reason
        gate = dataclasses.replace(fresh.gate, pending_cancel=False,
                                   pending_cancel_reason=None,
                                   in_gate=False, gate_env=None)
        task = dataclasses.replace(fresh, gate=gate, updated_ms=now)
        msgs = []
        cancelled = False
        revoke = None  # Req: F152——撤牌前留牌文本（双键清理用）
        if pending and task.state not in FROZEN_TASK_STATES:
            if task.state == "done":  # 驻留 done 直结（F36 R2 同款）
                task = dataclasses.replace(task, state="cancelled")
            else:
                task = task_transition(task, "cancelled", now_ms=now)
            if reason:
                task = dataclasses.replace(task, cancel_reason=reason)
            cancelled = True
            autocancel_timers(tid, "cancelled", now)  # Req: F145
            store.append_event(Event(
                seq=0, ts_ms=now, actor="gate", event="cancelled", task=tid,
                detail={"reason": reason} if reason else None))
            if task.worker_sid:
                revoke = store.get_credential(task.worker_sid)
                store.delete_credential(task.worker_sid)
            if msg is not None and task.dispatcher_sid:
                msgs.append(msg.record(
                    ts_ms=now, from_sid="gate",
                    to_sid=task.dispatcher_sid, task_id=tid, kind="result",
                    body=f"task {tid} cancelled at gate tail",
                    dedup_key=f"transition:{tid}:cancelled:{now}")[0])
        elif task.state == "merged":
            # Req: F463 注记：v4 不可达支（merged 不入门尾）——撤牌同事务化不涉及
            task = task_transition(task, "closed", now_ms=now)
            autocancel_timers(tid, "closed", now)  # Req: F145
            store.append_event(Event(
                seq=0, ts_ms=now, actor="gate", event="closed", task=tid))
            if msg is not None and task.dispatcher_sid:
                msgs.append(msg.record(
                    ts_ms=now, from_sid="gate",
                    to_sid=task.dispatcher_sid, task_id=tid, kind="result",
                    body=f"任务 {tid} 已 closed；commit={task.commit or '-'}",
                    dedup_key=f"transition:{tid}:closed:{task.updated_ms}")[0])
        store.upsert_task(task)
    return task, msgs, cancelled, revoke


def record_artifact_window(store, tid, meta, cmd, started_ms, now):
    """产物落账窗体：Artifact 行＋gate.gate_artifact 投影＋审计行（行缺席 零写；异常归调用方尽力而为）。"""
    with store.uow():
        fresh = store.get_task(tid)
        art = Artifact(task_id=tid, phase=meta["phase"],
                       path=meta["path"], cmd=cmd, rc=meta["rc"],
                       failure_kind=meta["failure_kind"],
                       duration_s=meta["duration_s"],
                       bytes=meta["bytes"], error=meta["error"],
                       started_at_ms=started_ms, ended_at_ms=now)
        store.insert_artifact(art)
        store.upsert_task(dataclasses.replace(
            fresh, gate=dataclasses.replace(
                fresh.gate, gate_artifact=art), updated_ms=now))
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event="gate_artifact_written",
            task=tid,
            detail={"phase": art.phase, "rc": art.rc,
                    "failure_kind": art.failure_kind, "bytes": art.bytes,
                    "path": art.path}))


def quality_fail_window(store, msg, tid, to, body, reason, now):
    """质量败窗体：迁移＋审计＋worker 弹回（同 UoW）。回 msg——连败计数 与通知面归调用方（通知尽力而为 F54：败不得断连败计数或改写门结果）。"""
    with store.uow():
        fresh = store.get_task(tid)
        task = task_transition(fresh, to, now_ms=now)
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor="gate", event=to, task=tid,
            detail={"reason": reason} if reason else None))
        out = None
        if msg is not None and task.worker_sid:
            out, _ = msg.record(
                ts_ms=now, from_sid="gate", to_sid=task.worker_sid,
                task_id=tid, kind="process", body=body)
    return out



