"""Req: F451——tasksvc 二十七处 UoW 开窗上移 application 层（薄用例模块；
单 append 审计窗 10 处复用 append_event_now；零 v4 形状，store/clock/msg/
merge_seen/cancel_task_timers 实参直传）。铁则随 F450：窗分离禁合并
（_settle_cancel 门内驻留仍内联排队不自行开窗）；record／merge_seen/
cancel_task_timers 身处窗内；开关/提交时机零扰动；窗内 return/raise 以
信号/异常原样穿透（GuardConflict 随窗迁居本模块——卫兵拒回滚后补审计）。"""
import dataclasses

from agorad.contracts import ContractError
from agorad.domain import (
    ACTIVE_TASK_STATES,
    FROZEN_TASK_STATES,
    WAIT_DONE_STATES,
    Credential,
    Event,
    bump_fail_streak,
    reset_fail_streak,
    task_transition,
)

ACTIVE = ACTIVE_TASK_STATES  # Req: F290 单源引用（在飞六态）
FROZEN = FROZEN_TASK_STATES  # Req: F270 冻结集引用——cancel 不触碰
TERMINAL_NOTIFY = WAIT_DONE_STATES  # Req: F290 同一对象（终态通知）


class GuardConflict(ContractError):
    """dispatch UoW 内卫兵拒（身份/复核）——回滚后补审计行再抛。"""


def create_window(store, task, tid, actor_sid, now, fallback_note, registered,
                  created_ev, verify_ev):
    """建单落库窗体：任务行＋created 审计＋fallback_note/原子登记照落。"""
    with store.uow():
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=created_ev, task=tid))
        if fallback_note:
            store.append_event(Event(
                seq=0, ts_ms=now, actor=actor_sid,
                event="target_branch_fallback", task=tid,
                detail={"note": fallback_note}))
        if registered:  # 原子登记审计行照落
            store.append_event(Event(
                seq=0, ts_ms=now, actor=actor_sid, event=verify_ev, task=tid))


def dispatch_window(store, msg, merge_seen, max_depth, quota, tid, t, wsid,
                    token, now, env, env_base, gen, delivery, probe_row,
                    stale_note, report, actor_sid, cred_path, dispatched_ev):
    """派发落库窗体：身份卫兵（read-decide-write）＋链深/配额复核＋废旧牌 ＋新牌入账＋dispatched 迁移＋审计＋凭据指针消息同 uow。卫兵拒 raise GuardConflict（调用方回滚后补审计清理）；回 msg（提交后 dispatch 归 调用方）。"""
    with store.uow():
        fresh = store.get_task(tid)  # 身份卫兵（read-decide-write）
        if (fresh.state not in ("todo", "blocked", "running")
                or (fresh.state == "running" and t.state != "running")
                or fresh.worker_sid != t.worker_sid):
            # running 仅当预检也判过 running（stalled 边）才放行——
            # todo/blocked 预检后窗内漂移到 running＝他车道接管（TOCTOU）
            raise GuardConflict(
                "conflict", f"{tid}: running 不可重派（session_replaced）")
        if fresh.chain_depth >= max_depth:  # 守卫内复核（B7）
            raise GuardConflict( "conflict", f"{tid}: chain_depth>={max_depth}")
        pool = fresh.root_sid or fresh.dispatcher_sid
        active = sum(1 for x in store.tasks_all()
                     if x.id != tid and x.state in ACTIVE
                     and (x.root_sid or x.dispatcher_sid) == pool)
        if active >= quota:
            raise GuardConflict(
                "conflict",
                f"{tid}: quota[{pool}]: 活动任务 {active}>={quota}")
        if t.worker_sid:  # 重派废旧牌（v2 _revoke_worker 语义：防双绑）
            store.delete_credential(t.worker_sid)
        store.put_credential(Credential(
            sid=wsid, token=token, task_id=tid, created_ms=now))
        task = task_transition(fresh, "dispatched", now_ms=now)
        task = dataclasses.replace(
            task, worker_sid=wsid, env_dir=env, env_base=env_base,
            worker_gen=gen,  # Req: F231 判死证据随派入行
            delivery=delivery if delivery is not None else fresh.delivery)
        if probe_row is not None:  # Req: F305 探针缓存同 UoW
            task = dataclasses.replace(task, probe=probe_row)
        store.upsert_task(merge_seen(task))
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=dispatched_ev, task=tid,
            detail={"worker": wsid, **({"note": stale_note} if stale_note else {})}))
        if report:  # 物化审计（ag-0d2daa）
            store.append_event(Event(
                seq=0, ts_ms=now, actor=actor_sid, event="checkout_materialize",
                task=tid, detail={"note": report}))
        out = None
        if msg is not None:  # 凭据指针随迁移同事务落消息
            out, _ = msg.record(
                ts_ms=now, from_sid=actor_sid, to_sid=wsid, task_id=tid,
                kind="credential",  # Req: F296 与重注入同形（信封门只放行 credential）
                body=f"[agora] credential {tid}\nfile: {cred_path}",
                dedup_key=f"credential:{tid}:{wsid}")
    return out


def update_verify_window(store, msg, merge_seen, tid, verify, now,
                         actor_sid, cmd, verify_ev):
    """验收登记窗体：fresh 复读＋verify 登记落库＋审计＋worker 通知同窗 （dedup 键掺登记后 updated_ms：transport 同次登记重试去重，二次登记 改命令照推）。回 msg（提交后 dispatch 归调用方）。"""
    with store.uow():
        fresh = store.get_task(tid)
        task = merge_seen(dataclasses.replace(fresh, verify=verify, updated_ms=now))
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=verify_ev, task=tid))
        out = None
        if msg is not None and task.worker_sid:
            out, _ = msg.record(
                ts_ms=now, from_sid=actor_sid, to_sid=task.worker_sid,
                task_id=tid, kind="process",
                body=f"[agora] verify 已登记: {cmd}",
                dedup_key=f"verify_registered:{tid}:{task.updated_ms}")
    return out


def cancel_skip_confirmed_window(store, msg, merge_seen, tid, actor_sid,
                                 previous, now, cancelled_ev):
    """dependency_skip 二次确认窗体：cancel_reason 改写＋cancelled 审计＋ dispatcher result 通知同窗。回 msg（提交后 dispatch 归调用方）。"""
    with store.uow():
        fresh = store.get_task(tid)
        task = merge_seen(dataclasses.replace(
            fresh, cancel_reason=f"dispatcher_confirmed:{previous}",
            updated_ms=now))
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=cancelled_ev, task=tid,
            detail={"note": f"dependency_skip_confirmed:{previous}"}))
        out = None
        if msg is not None and task.dispatcher_sid:
            out, _ = msg.record(
                ts_ms=now, from_sid=actor_sid,
                to_sid=task.dispatcher_sid, task_id=tid, kind="result",
                body=f"任务 {tid} 已由 {actor_sid} 确认为有意跳过；"
                     f"原原因 {previous}",
                dedup_key=f"skip_confirmed:{tid}:{now}")
    return out


def queue_cancel_window(store, merge_seen, tid, reason, now):
    """排队取消窗体：仅 done∧in_gate 驻留行改写 pending_cancel（竞态窗： 已被门尾结算/易主＝幂等不重复）。"""
    with store.uow():
        fresh = store.get_task(tid)
        if fresh is None or fresh.state != "done" or not fresh.gate.in_gate:
            return  # 竞态窗：已被门尾结算/易主——幂等不重复
        gate = dataclasses.replace(fresh.gate, pending_cancel=True,
                                   pending_cancel_reason=reason)
        store.upsert_task(merge_seen(dataclasses.replace(
            fresh, gate=gate, updated_ms=now)))


def settle_cancel_window(store, msg, merge_seen, cancel_task_timers, tid,
                         sid, reason, now, note):
    """单任务结算窗体：非 done 走矩阵；驻留 done（in_gate=False）直结 （F36 R2——矩阵 done 无 cancelled 出边）；event＋message＋撤牌同 UoW （§5）。竞态（已结算/刚进门内联排队）回 None（信号——幂等让位）； 命中回 (task, msgs, revoke)。"""
    with store.uow():
        fresh = store.get_task(tid)
        if fresh is None or fresh.state in FROZEN:
            return None  # 竞态：已被他方结算——幂等
        if fresh.state == "done":
            if fresh.gate.in_gate:
                # 竞态：刚进门——身处本 UoW 内联排队（uow 不可嵌套），
                # 门尾消费语义（F-4）不变
                gate = dataclasses.replace(
                    fresh.gate, pending_cancel=True,
                    pending_cancel_reason=reason)
                store.upsert_task(merge_seen(dataclasses.replace(
                    fresh, gate=gate, updated_ms=now)))
                return None
            task = dataclasses.replace(fresh, state="cancelled", updated_ms=now)
        else:
            task = task_transition(fresh, "cancelled", now_ms=now)
        if reason is not None:
            task = dataclasses.replace(task, cancel_reason=reason)
        task = merge_seen(task)
        store.upsert_task(task)
        # Req: F213 差分收官：cancelled 审计行＝调用方单写（task_cancel
        # 外层 note 事件/门尾 noop_confirmed/dependency_stopped 各自落
        # 审计——v2 _cancel_one 同构不自带事件，settle 自写会双行）
        cancel_task_timers(tid, "cancelled", now)  # Req: F145
        revoke = None
        msgs = []
        if task.worker_sid:
            revoke = store.get_credential(task.worker_sid)
            store.delete_credential(task.worker_sid)
            # Req: F212 (F200) worker 通知（from=派发方 down 边，v2 同源）：
            # 撤牌先于消息但同事务——崩溃重放由幂等守卫（fresh frozen
            # 免重结算）＋dedup 键双保险，不重复通知
            if msg is not None:
                wmsg, _ = msg.record(
                    ts_ms=now, from_sid=task.dispatcher_sid or sid,
                    to_sid=task.worker_sid, task_id=tid, kind="cancel",
                    body=f"task {tid} cancelled by {sid}",
                    dedup_key=f"cancel_notify:{tid}")
                msgs.append(wmsg)
            if msg is not None and task.dispatcher_sid:
                dmsg, _ = msg.record(
                    ts_ms=now, from_sid=sid,
                    to_sid=task.dispatcher_sid, task_id=tid, kind="result",
                    body=note, dedup_key=f"transition:{tid}:cancelled")
                msgs.append(dmsg)
        return task, msgs, revoke


def transition_window(store, msg, merge_seen, cancel_task_timers, tid, to,
                      actor, delivery_failure, body, now):
    """单跳迁移窗体：fresh 复读＋矩阵迁移＋审计＋终态自动取消 timer＋终态 result 消息同 UoW（§5）。InvalidTransition 原样上抛（调用方 _reject）； 回 (task, msg)。"""
    with store.uow():
        fresh = store.get_task(tid)
        task = merge_seen(task_transition(
            fresh, to, delivery_failure=delivery_failure, now_ms=now))
        store.upsert_task(task)
        store.append_event(Event( seq=0, ts_ms=now, actor=actor, event=to, task=tid))
        cancel_task_timers(tid, to, now)  # Req: F145 终态自动取消
        if (to in TERMINAL_NOTIFY and msg is not None and task.dispatcher_sid):
            # dedup 键掺迁移后 updated_ms：同迁移重放（gate 重试/崩溃
            # 重排窗）同键去重不重推，跨轮迁移（blocked 循环）照推
            out, _ = msg.record(
                ts_ms=now, from_sid=actor, to_sid=task.dispatcher_sid,
                task_id=tid, kind="result",
                body=body or f"任务 {tid} {to}",
                dedup_key=f"transition:{tid}:{to}:{task.updated_ms}")
        else:
            out = None
        return task, out


def bump_window(store, msg, merge_seen, tid, actor, now, blocked_ev):
    """质量连败窗体：bump_fail_streak＋blocked 审计＋dispatcher 通知同窗。 回 (task, msg)。"""
    with store.uow():
        fresh = store.get_task(tid)
        task = merge_seen(bump_fail_streak(fresh, now_ms=now))
        store.upsert_task(task)
        out = None
        if task.state == "blocked":
            store.append_event(Event(
                seq=0, ts_ms=now, actor=actor, event=blocked_ev, task=tid))
            if msg is not None and task.dispatcher_sid:
                out, _ = msg.record(
                    ts_ms=now, from_sid=actor,
                    to_sid=task.dispatcher_sid, task_id=tid, kind="result",
                    body=f"任务 {tid} blocked（质量连败 {task.fail_streak}）",
                    dedup_key=f"transition:{tid}:blocked:{task.updated_ms}")
        return task, out


def wait_clear_window(store, merge_seen, tid, now, actor_sid, cleared_ev):
    """受控等待清除窗体：waiting_on 抹空＋wait_cleared 审计。"""
    with store.uow():
        fresh = store.get_task(tid)
        store.upsert_task(merge_seen(dataclasses.replace(
            fresh, waiting_on=None, updated_ms=now)))
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=cleared_ev, task=tid))


def wait_resolve_window(store, msg, tid, wait_on, dep, actor_sid, now, resolved_ev):
    """受控等待解除窗体（依赖已终态）：wait_resolved 审计＋双消息同事务 （worker process＋dispatcher result）。回 msgs（dispatch 归调用方）。"""
    with store.uow():  # 事件＋双消息同事务
        fresh = store.get_task(tid)
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=resolved_ev, task=tid,
            detail={"dependency": wait_on,
                    "note": f"dependency_state={dep.state}"}))
        msgs = []
        if msg is not None:
            verdict = ("成功——可继续执行"
                       if dep.state in ("merged", "closed")
                       else "未成功——需处置（按裁定继续或取消）")
            text = (f"受控等待解除：任务 {tid} 等待的依赖 {wait_on}" f" 已结束（{dep.state}，{verdict}）")
            if fresh.worker_sid:
                msgs.append(msg.record(
                    ts_ms=now, from_sid=actor_sid,
                    to_sid=fresh.worker_sid, task_id=tid,
                    kind="process", body=text)[0])
            if fresh.dispatcher_sid:
                msgs.append(msg.record(
                    ts_ms=now, from_sid=actor_sid,
                    to_sid=fresh.dispatcher_sid, task_id=tid,
                    kind="result", body=text)[0])
        return msgs


def wait_set_window(store, merge_seen, tid, wait_on, now, actor_sid, set_ev):
    """受控等待登记窗体：waiting_on 写入＋wait_set 审计。"""
    with store.uow():
        fresh = store.get_task(tid)
        store.upsert_task(merge_seen(dataclasses.replace(
            fresh, waiting_on=wait_on, updated_ms=now)))
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=set_ev, task=tid,
            detail={"dependency": wait_on}))


def reverify_window(store, clock, tid, actor_sid):
    """重验窗体：reverify 审计＋F130 宽限兜底撤销（dispatcher 亲自动作＝ owner 活着，计时与兜底标记一并清零——后续 infra 驻留重新走完整宽限 周期，服务不干预）。"""
    with store.uow():
        store.append_event(Event(
            seq=0, ts_ms=clock(), actor=actor_sid, event="reverify",
            task=tid))
        # Req: F130 宽限兜底撤销：dispatcher 亲自动作＝owner 活着，计时与
        # 兜底标记一并清零（后续 infra 驻留重新走完整宽限周期，服务不干预）
        fresh = store.get_task(tid)
        if fresh is not None:
            store.upsert_task(dataclasses.replace(
                fresh,
                gate=dataclasses.replace(
                    fresh.gate, verify_infra_grace=None,
                    verify_infra_backstop=None),
                updated_ms=clock()))


def deliver_ok_window(store, msg, merge_seen, cancel_task_timers, tid, sid,
                      d, commit, reason, now):
    """外部交付确认窗体（delivered＝done→merged→closed 全链）：F105 残值 必清＋F144 不写 delivered_at＋撤牌＋双通道通知同 UoW。回 (task, msgs, revoke)。"""
    with store.uow():
        fresh = store.get_task(tid)
        nd = dataclasses.replace(d, status="delivered",
                                 local_status="not_required", error=None,
                                 conflict_files=None)  # Req: F105 残值必清
        # Req: F144 v2 external 确认不写 delivered_at（managed 专属）——
        # conflict_files=None 显式在键归 httpface 写点规则
        task = task_transition(fresh, "merged", now_ms=now)
        task = reset_fail_streak(task, now_ms=now)
        task = task_transition(task, "closed", now_ms=now + 1)
        task = dataclasses.replace(task, delivery=nd, commit=commit)
        task = merge_seen(task)
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor=sid, event="merged", task=tid,
            detail={"commit": commit, "note": "external_delivered"
                    + (f"；reason={str(reason).strip()}" if str(reason).strip()
                       else "")}))
        store.append_event(Event(seq=0, ts_ms=now + 1, actor=sid,
                                 event="closed", task=tid))
        cancel_task_timers(tid, "closed", now)  # Req: F145（merged→
        # closed 全链同 UoW——一次收口，幂等面由 pending 过滤承担）
        revoke = None
        msgs = []
        if fresh.worker_sid:
            revoke = store.get_credential(fresh.worker_sid)
            store.delete_credential(fresh.worker_sid)
        if msg is not None and task.dispatcher_sid:
            # Req: F144 closed ts=merged+1ms（merged 窗通知可落窗内）；
            # external deliver 不发 worker milestone＝v2 同款
            for ts_ms, state, text in (
                    (now, "merged", f"任务 {tid} merged @{commit[:7]} "
                     "external delivered——外部派发方确认交付"
                     "（local=not_required）"),
                    (now + 1, "closed", f"任务 {tid} 已 closed；"
                     f"commit={commit}")):
                msgs.append(msg.record(
                    ts_ms=ts_ms, from_sid=sid,
                    to_sid=task.dispatcher_sid, task_id=tid, kind="result",
                    body=text,
                    dedup_key=f"transition:{tid}:{state}:"
                    f"{task.updated_ms}")[0])
        return task, msgs, revoke


def deliver_fail_window(store, msg, merge_seen, tid, sid, d, error, reason, now):
    """外部交付失败窗体（failed/non_ff＝done→blocked F98 交付失败专用边） ＋dispatcher result 通知同窗。回 (task, msg)。"""
    with store.uow():
        fresh = store.get_task(tid)
        nd = dataclasses.replace(d, status="failed", error=error,
                                 conflict_files=None)  # Req: F105 残值必清
        task = task_transition(fresh, "blocked", delivery_failure=True,
                               now_ms=now)  # F98 交付失败专用边
        task = merge_seen(dataclasses.replace(task, delivery=nd))
        store.upsert_task(task)
        store.append_event(Event(
            seq=0, ts_ms=now, actor=sid, event="delivery_failed", task=tid,
            detail={"error": error, "note": str(reason)[:200]}))
        if msg is not None and task.dispatcher_sid:
            out, _ = msg.record(
                ts_ms=now, from_sid=sid, to_sid=task.dispatcher_sid,
                task_id=tid, kind="result",
                body=f"任务 {tid} 外部交付失败（{error}）——已 blocked"
                     "（非质量问题）；核对外部远端后重派或取消",
                dedup_key=f"transition:{tid}:blocked:{now}")
        else:
            out = None
        return task, out


def touch_seen_read_window(store, tid):
    """心跳只读窗体：行快照（绑定校验面）。"""
    with store.uow():
        return store.get_task(tid)


def touch_seen_flush_window(store, merge_seen, tid):
    """心跳落库窗体：摊销刷库（≥ 窗口才落；行缺席零写）。"""
    with store.uow():
        fresh = store.get_task(tid)
        if fresh is not None:
            store.upsert_task(merge_seen(fresh))


def reject_window(store, clock, tid, sid, reason, ev):
    """越权/参数拒审计窗体（调用点必在事务外）：行在册记 task_id、行缺席 tid 入 detail 留痕（FK：create 拒绝不带 task_id）。"""
    with store.uow():  # 审计留痕（调用点必在事务外）
        task = tid if store.get_task(tid) is not None else None
        # FK：行未入库（create 拒绝）不带 task_id，tid 入 detail 留痕
        note = {"note": str(reason)[:200]}  # 回显截断（防事件膨胀/注入）
        if task is None:
            note["task"] = tid
        store.append_event(Event(
            seq=0, ts_ms=clock(), actor=sid, event=ev, task=task,
            detail=note))
