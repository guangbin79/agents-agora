"""Req: F451——messaging 八处 UoW 开窗上移 application 层（薄用例模块，
零 v4 形状，store/clock/record/lease/policy/digest 实参直传）。铁则随
F450：窗分离禁合并；record 复合写自身不开窗、须身处调用方窗内（F135）；
开关/提交时机零扰动（digest.pop 等内存面突变保持在窗内）；窗内 return/
break 以信号/内部循环原样保留。"""
import dataclasses

from agorad.domain import (
    Delivery,
    DeliveryDecision,
    DeliveryPolicy,
    receipt_transition,  # Req: F464 表驱动收口
)


def post_record(store, record, ts, from_sid, to_sid, task_id, kind, body,
                dedup_key, timer_id):
    """message_post 落库窗体：record 复合写身处窗内（F135 同事务），回 (Message, fresh)。"""
    with store.uow():
        msg, fresh = record(
            ts_ms=ts, from_sid=from_sid, to_sid=to_sid, task_id=task_id,
            kind=kind, body=body, dedup_key=dedup_key, timer_id=timer_id)
    return msg, fresh


def acquire_lease(store, lease, mid):
    """message_post 投递前抢租窗体：回 held（他人持未过期 inflight＝False 不抢交）。"""
    with store.uow():
        return lease(mid)


def dispatch_window(store, policy, lease, mid, escalate_kind):
    """dispatch 窗体：读消息＋先算决策再抢 lease（决策异常不得滞留 inflight 阻塞 pull）。消息缺席回 (None, None, None)（信号——调用方幂等 False）。"""
    with store.uow():
        msg = store.get_message(mid)
        if msg is None:
            return None, None, None
        # 先算决策再抢 lease：决策异常不得滞留 inflight 阻塞 pull（终闸
        # A 册 F-1）；escalate 类别不落 Message 行，无类别重投按唤醒通道
        # 兜底——at-least-once 不因缺类阻断
        if msg.kind == DeliveryPolicy.ESCALATE and escalate_kind is None:
            decision = DeliveryDecision(Delivery.WAKE)
        else:
            decision = policy.decision(msg.kind, escalate_kind=escalate_kind)
        held = lease(msg.id)
    return msg, decision, held


def pull_window(store, clock, sid, lineage, cursor):
    """message_pull 窗体：lineage 合并＋inflight 停止规则（break 原样—— 其后不返回、cursor 不越过）＋cursor 推进＋Outbox 抑制，回交付行集。"""
    with store.uow():
        merged = {}
        for address in (sid, *lineage):  # 地址命中当前 sid 或血统先代
            for m in store.messages_for_sid(address, cursor):
                merged[m.id] = m
        out = []
        for m in sorted(merged.values(), key=lambda m: m.id):
            r = store.get_receipt(m.id)
            if r is not None and r.status == "inflight":
                break  # 遇第一条 inflight 即停：其后不返回、cursor 不越过
            out.append(m)  # receipt=delivered 不阻断消费
        if out:
            store.upsert_cursor(sid, max(m.id for m in out))
            for m in out:  # 抑制 Outbox 重复注入（pending→delivered）
                r = store.get_receipt(m.id)
                if r is not None and r.status == "pending":
                    store.upsert_receipt(receipt_transition(  # Req: F464 表驱动收口
                        dataclasses.replace(r, last_error=None),
                        "delivered", now_ms=clock()))
        return out


def deliver_window(store, clock, msg, ok, error):
    """OC 回执落账窗体：inflight→delivered/pending（回执生命周期 §5）。"""
    with store.uow():
        r = store.get_receipt(msg.id)
        if r is not None and r.status == "inflight":
            # 败路径 last_error 写新、胜路径清 None；lease 双路径均清
            store.upsert_receipt(receipt_transition(  # Req: F464 表驱动收口
                dataclasses.replace(r, last_error=None if ok else error,
                                    lease_until_ms=None),
                "delivered" if ok else "pending", now_ms=clock()))


def expire_leases_window(store, now, force):
    """惰性租约扫窗体：过期 inflight 全数回 pending（continue 跳未过期行 原样——窗内迭代内部控制流）。"""
    with store.uow():
        for r in store.receipts_by_status("inflight"):
            if (not force and r.lease_until_ms is not None and r.lease_until_ms > now):
                continue
            store.upsert_receipt(receipt_transition(  # Req: F464 表驱动收口
                dataclasses.replace(r, lease_until_ms=None),
                "pending", now_ms=now))  # last_error 保留不清（败因留账）


def flush_pop(store, digest, to_sid, task_id):
    """digest 冲刷取件窗体：同目标缓冲窗内 pop（内存面突变时机零扰动）， 冲刷窗内已补拉送达剔除，回待投 (mid, body) 集。"""
    with store.uow():
        entries = []
        for mid, _, body in digest.pop((to_sid, task_id), []):
            r = store.get_receipt(mid)
            if r is None or r.status != "delivered":  # 冲刷窗内已补拉送达剔除
                entries.append((mid, body))
    return entries


def flush_delivered(store, mids, now):
    """digest 冲刷成功回写窗体：pending→delivered（补拉不重交）。"""
    with store.uow():
        for mid in mids:
            r = store.get_receipt(mid)
            if r is not None and r.status == "pending":
                store.upsert_receipt(receipt_transition(  # Req: F464 表驱动收口
                    dataclasses.replace(r, last_error=None),
                    "delivered", now_ms=now))
