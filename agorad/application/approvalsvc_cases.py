"""Req: F451——approvalsvc 十处 UoW 开窗上移 application 层（薄用例模块，
零 v4 形状，store/clock/for_key/same_payload/row/reply_body/ask_body/
state_body/cascade 实参直传）。铁则随 F450：窗分离禁合并；record／_cascade
须身处调用方窗内；开关/提交时机零扰动；窗内 return/continue 以让位信号
回传调用方，ContractError 保持窗内抛＝回滚语义原样。"""
import dataclasses

from agorad.contracts import ContractError
from agorad.domain import FROZEN_TASK_STATES, ApprovalState, Event, approval_transition

TASK_TERMINAL = FROZEN_TASK_STATES  # Req: F270 单源引用（终态审批停摆）


def create_window(store, msg, max_pending, for_key, same_payload, reply_body,
                  ask_body, row, auto, approval, aid, task, actor_sid, key,
                  ba, reason, timeout, spec, now, created_ev, auto_ev):
    """approval_request 窗体：终态闸＋未派发闸＋幂等命中＋上限复核＋事件 ＋插入＋通知消息同 uow（read-decide-write 原子）。幂等命中回 (row, None, None)（信号——调用方直返，零新行/零事件）；落账回 (None, approval, msg)。ContractError 窗内抛＝回滚语义原样。"""
    with store.uow():
        # 评审环 R2 同款：终态闸＋uow 内复读任务行防「读后任务恰终态」
        # 竞窗；幂等命中先于上限判定（8 满时同键同载荷重试仍返原行）
        live = store.get_task(task.id)
        if live is None or live.state in TASK_TERMINAL:
            raise ContractError(
                "conflict",
                f"{task.id}: 任务已终态"
                f"（{live.state if live else '?'}）——不再受理 approval")
        if not live.dispatcher_sid:  # OCR round2：未派发任务无收件人
            raise ContractError(
                "conflict",
                f"{task.id}: 任务未派发——无 dispatcher 可收审批请求")
        if key is not None:
            hit = for_key(task.id, key)
            if hit is not None:
                if not same_payload(hit, ba, reason, timeout, spec):
                    raise ContractError(
                        "conflict",
                        f"approval_key {key!r} 已用于本任务他 approval"
                        f"（{hit.id}）且载荷不同——同键载荷须一致")
                return row(hit), None, None  # 幂等命中：零新行/零事件
        if not auto:  # F236 auto 已在 uow 外判定——此处仅消费结果
            pending = len(store.approvals_pending_for_session(actor_sid))
            if pending >= max_pending:
                raise ContractError(
                    "conflict",
                    f"{actor_sid}: pending approval {pending}>="
                    f"{max_pending}——先结案或等决议")
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=created_ev,
            task=task.id,
            detail={"approval": aid, "business_action": ba,
                    "deadline_ms": approval.deadline_ms}))
        if auto:
            approval = dataclasses.replace(
                approval, state=ApprovalState.APPROVED,
                attempted_decision="approved")
            store.append_event(Event(
                seq=0, ts_ms=now, actor="agorad", event=auto_ev,
                task=task.id, detail={"approval": aid, "note": "untracked-rm"}))
        store.upsert_approval(approval)
        if auto:  # 复用 approved 通知面：批文回流 worker（零等待）
            out, _ = msg.record(
                ts_ms=now, from_sid="agorad", to_sid=actor_sid,
                task_id=task.id, kind="approval",
                body=reply_body(approval, None),
                dedup_key=f"approval:{aid}")
        else:
            out, _ = msg.record(
                ts_ms=now, from_sid="agorad", to_sid=live.dispatcher_sid,
                task_id=task.id, kind="approval",
                body=ask_body(approval, reason),
                dedup_key=f"approval-ask:{aid}")
        return None, approval, out


def reply_window(store, clock, approval_id, terminal):
    """approval_reply 事务1窗体（pending→resolving 记欲写终态）。已终态 幂等重放回应答 dict（信号——调用方直返，跳过 after/结算）；其余回 None 继续；ContractError 窗内抛＝回滚语义原样。"""
    with store.uow():  # 事务1：pending→resolving（记欲写终态）
        fresh = store.get_approval(approval_id)
        if fresh is None:
            raise ContractError("not_found", f"approval {approval_id} 不存在")
        if fresh.state is terminal:
            return {"approval": fresh.id, "status": fresh.state.value}
        if fresh.state is not ApprovalState.PENDING:
            raise ContractError(
                "conflict",
                f"approval {approval_id} 已 {fresh.state.value}"
                "——终态无出边，不伪造再决",
                {"approval": approval_id, "status": fresh.state.value})
        moved = approval_transition( fresh, ApprovalState.RESOLVING, now_ms=clock())
        store.upsert_approval(dataclasses.replace(
            moved, attempted_decision=terminal.value))
    return None


def settle_window(store, msg, reply_body, cascade, approval_id, terminal,
                  reason, actor_sid, now, decided_ev):
    """事务2窗体（resolving→终态＋消息＋事件；reply 与 reconcile 共用—— 恰一路径落账，dedup 兜底不双投）。竞态/重入回 None（幂等让位）； 命中回 (msg, sibling_msgs)（提交后 dispatch 归调用方）。"""
    with store.uow():
        fresh = store.get_approval(approval_id)
        if (fresh is None or fresh.state is not ApprovalState.RESOLVING):
            return None  # 竞态/重入：已结算或已回 pending——幂等让位
        settled = approval_transition(fresh, terminal, now_ms=now)
        store.upsert_approval(settled)
        out, _ = msg.record(
            ts_ms=now, from_sid="agorad", to_sid=fresh.requester_sid,
            task_id=fresh.task_id, kind="approval",
            body=reply_body(settled, reason),
            dedup_key=f"approval:{settled.id}")
        siblings, sibling_msgs = (
            cascade(fresh.requester_sid, settled.id, now, actor_sid)
            if terminal is ApprovalState.REJECTED else ([], []))
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=decided_ev,
            task=fresh.task_id,
            detail={"approval": settled.id, "decision": terminal.value,
                    "siblings": [s.id for s in siblings]}))
    return out, sibling_msgs


def execute_window(store, msg, approval_id, actor_sid, row, now, executed_ev):
    """代执行写回窗体（pending→executed＋记档＋事件＋outcome 回流）。竞窗 让位回让位 dict（信号——调用方直返零写改零消息）；命中回 (done, msg)。"""
    with store.uow():
        fresh = store.get_approval(approval_id)
        if fresh is None or fresh.state is not ApprovalState.PENDING:
            return ({**row, "status": (fresh.state.value if fresh
                                       else row["status"])}, None)  # 竞窗让位
        done = dataclasses.replace(
            approval_transition(fresh, ApprovalState.EXECUTED, now_ms=now),
            metadata={**(fresh.metadata or {}), "executed_by": actor_sid,
                      "executed_ms": now})
        store.upsert_approval(done)
        out, _ = msg.record(
            ts_ms=now, from_sid="agorad", to_sid=fresh.requester_sid,
            task_id=fresh.task_id, kind="approval",
            body=f"[agora] approval {fresh.id} executed by {actor_sid}\n"
                 f"business_action: {fresh.question}",
            dedup_key=f"approval:{fresh.id}")
        store.append_event(Event(
            seq=0, ts_ms=now, actor=actor_sid, event=executed_ev,
            task=fresh.task_id,
            detail={"approval": fresh.id, "executed_by": actor_sid}))
    return done, out


def reconcile_settle_window(store, now, ap_id, terminal, reconciled_ev):
    """resolving 对账窗体（attempted_decision 在案）：仅补 reconciled 审计行，结算走 _settle。竞窗让位回 False（调用方跳结算不计数）。"""
    with store.uow():
        fresh = store.get_approval(ap_id)
        if (fresh is None or fresh.state is not ApprovalState.RESOLVING):
            return False
        store.append_event(Event(
            seq=0, ts_ms=now, actor="agorad", event=reconciled_ev,
            task=fresh.task_id,
            detail={"approval": fresh.id, "action": terminal.value}))
    return True


def reconcile_pending_window(store, now, ap_id, reconciled_ev):
    """resolving 对账窗体（decision 缺席）：回 pending 可重试＋审计行。 竞窗让位回 False（调用方跳计数）。"""
    with store.uow():
        fresh = store.get_approval(ap_id)
        if (fresh is None or fresh.state is not ApprovalState.RESOLVING):
            return False
        store.upsert_approval(approval_transition(
            fresh, ApprovalState.PENDING, now_ms=now))
        store.append_event(Event(
            seq=0, ts_ms=now, actor="agorad", event=reconciled_ev,
            task=fresh.task_id,
            detail={"approval": fresh.id, "action": "pending"}))
    return True


def orphan_window(store, msg, state_body, ap_id, reason, now, orphaned_ev):
    """孤儿自动记档窗体（pending→orphaned＋消息＋事件）。竞窗让位回 None；命中回 (fresh, msg)——mail/dispatch 归调用方（提交后）。"""
    with store.uow():
        fresh = store.get_approval(ap_id)
        if fresh is None or fresh.state is not ApprovalState.PENDING:
            return None  # 竞窗已终态：幂等让位
        done = approval_transition(fresh, ApprovalState.ORPHANED,
                                   now_ms=now, orphan_reason=reason)
        store.upsert_approval(done)
        out, _ = msg.record(
            ts_ms=now, from_sid="agorad", to_sid=fresh.requester_sid,
            task_id=fresh.task_id, kind="approval",
            body=state_body(done, reason),
            dedup_key=f"approval:{fresh.id}")
        store.append_event(Event(
            seq=0, ts_ms=now, actor="agorad", event=orphaned_ev,
            task=fresh.task_id,
            detail={"approval": fresh.id, "reason": reason}))
    return fresh, out


def expiry_window(store, msg, state_body, ap_id, now, expired_ev):
    """过期窗体（pending 过 deadline→expired＋同 session 连带 expired_sibling；对称 reject 连带）。竞窗让位回 None（信号——调用方 continue）；命中回 (fresh, primary, sib_msgs, count)——dispatch/mail 归调用方（提交后），count 含连带笔数。"""
    with store.uow():
        fresh = store.get_approval(ap_id)
        if (fresh is None or fresh.state is not ApprovalState.PENDING
                or fresh.deadline_ms is None
                or fresh.deadline_ms > now):
            return None  # 竞窗：已终态/连带已记——幂等让位
        done = approval_transition(fresh, ApprovalState.EXPIRED, now_ms=now)
        store.upsert_approval(done)
        primary, _ = msg.record(
            ts_ms=now, from_sid="agorad",
            to_sid=fresh.requester_sid, task_id=fresh.task_id,
            kind="approval", body=state_body(done),
            dedup_key=f"approval:{fresh.id}")
        store.append_event(Event(
            seq=0, ts_ms=now, actor="agorad", event=expired_ev,
            task=fresh.task_id, detail={"approval": fresh.id}))
        siblings = []
        sib_msgs = []
        for sib in store.approvals_pending_for_session( fresh.requester_sid):
            if sib.id == fresh.id:
                continue
            sib_done = approval_transition(
                sib, ApprovalState.EXPIRED_SIBLING, now_ms=now)
            store.upsert_approval(sib_done)
            m, _ = msg.record(
                ts_ms=now, from_sid="agorad",
                to_sid=fresh.requester_sid, task_id=sib.task_id,
                kind="approval", body=state_body(sib_done),
                dedup_key=f"approval:{sib.id}")
            sib_msgs.append(m)
            store.append_event(Event(
                seq=0, ts_ms=now, actor="agorad", event=expired_ev,
                task=sib.task_id,
                detail={"approval": sib.id, "sibling_of": fresh.id}))
            siblings.append(sib.id)
        count = 1 + len(siblings)
    return fresh, primary, sib_msgs, count


def stale_window(store, now, ap_id, stale_ev):
    """未决拍人窗体（metadata["stale_nagged"]=1 持久标记＋审计）。竞窗 让位回 None（信号——调用方 continue）；命中回 fresh（mail 归调用方）。"""
    with store.uow():
        fresh = store.get_approval(ap_id)
        if (fresh is None or fresh.state is not ApprovalState.PENDING
                or (fresh.metadata or {}).get("stale_nagged")):
            return None  # 竞窗：已终态/已拍——幂等让位
        store.upsert_approval(dataclasses.replace(
            fresh, metadata={**(fresh.metadata or {}),
                             "stale_nagged": 1}))
        store.append_event(Event(
            seq=0, ts_ms=now, actor="agorad", event=stale_ev,
            task=fresh.task_id, detail={"approval": fresh.id}))
    return fresh
