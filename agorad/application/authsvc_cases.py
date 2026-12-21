"""Req: F451——authsvc 八处 UoW 开窗上移 application 层（薄用例模块，
零 v4 形状，store/clock/_rebind_locked 实参直传）。铁则随 F450：窗分离
禁合并；开关/提交时机零扰动（牌文件 unlink 保持在窗内）；窗内 return 以
让位信号回传调用方（复检让位＝调用方零 reload 早退）。"""
import dataclasses

from agorad.domain import ACTIVE_TASK_STATES, Credential, Event

ACTIVE = ACTIVE_TASK_STATES  # Req: F290 单源引用（在飞六态）
NESTED_OPEN = ACTIVE | {"todo"}  # 已建未派行＝绑定相关行（F286）


def issue_window(store, clock, sid, token, task_id):
    """issue 落库窗体：credential 行入库（clock 窗内读，时点不变）。"""
    with store.uow():
        store.put_credential(Credential(
            sid=sid, token=token, task_id=task_id,
            created_ms=clock()))


def rebind_window(store, rebind_locked, old_sid, new_sid):
    """rebind 存储体窗：_rebind_locked 身处窗内（bind_* 复合事务共用）， 回牌文本（供重注入送达），无牌 None。"""
    with store.uow():
        return rebind_locked(old_sid, new_sid)


def revoke_window(store, sid):
    """revoke_session 窗体：按 sid 作废该会话全部牌（每 sid 一牌＝单删）， 回是否删中。"""
    with store.uow():
        return store.delete_credential(sid)


def rotate_window(store, clock, sid, token, actor, rotated_ev):
    """rotate_root 落库窗体：旧 root 牌即废＋新牌钉死 sid（daemon 身份）＋ 事件审计（clock 窗内读，两次读点与迁移前一致）。"""
    with store.uow():
        revoked = store.delete_credential(sid)
        store.put_credential(Credential( sid=sid, token=token, created_ms=clock()))
        store.append_event(Event(
            seq=0, ts_ms=clock(), actor=actor,
            event=rotated_ev, detail={"revoked": revoked}))


def sweep_revoke_window(store, sid, token_file):
    """超龄会话牌回收窗体：删账本行＋牌文件 unlink（窗内原位——半吊子 不计数），回是否删中。"""
    with store.uow():
        if store.delete_credential(sid):
            token_file.unlink(missing_ok=True)
            return True
        return False


def bind_worker_window(store, clock, rebind_locked, tasks, sid, caller, rebound_ev):
    """bind_worker 窗体：事务内复检（caller 持牌/血统回席）＋活动行 TOCTOU 复检＋改绑＋嵌套所有权波及。回 False＝窗内复检让位（调用方零 reload 早退），True＝完成改绑（调用方 reload 后回 caller）。"""
    with store.uow():
        if store.get_credential(caller) is not None:
            seat = store.get_credential(sid)
            if seat is None or caller not in seat.lineage:
                return False  # 事务内复检：caller 已持牌（快照后并发/无任务行
                # 的 fresh dispatcher）——每 sid 一牌，改绑＝覆写他人牌，拒；
                # Req: F279 血统内（上两行未拒）＝前持牌人回席，先吊销
                # 其换牌所得牌再落下方改绑，防冒充语义对血统外不变
            store.delete_credential(caller)
        fresh = [store.get_task(t.id) for t in tasks if t.worker_sid == sid]
        if not any(t is not None and t.state in ACTIVE for t in fresh):
            return False  # 快照后门线程已结案：零活动行不改绑（TOCTOU）
        rebind_locked(sid, caller)
        now = clock()
        for t in fresh:
            if t is None or t.state not in ACTIVE:
                continue  # 改绑窗内结案：终态行冻结不覆写
            store.upsert_task(dataclasses.replace(
                t, worker_sid=caller, worker_gen=None,  # Req: F231
                # 换号自愈不知新会话世代——行留旧世代＝下轮世代比对假
                # 阳性误杀活 rebound worker；清证据＝免判回落慢通道
                updated_ms=now))
            store.append_event(Event(
                seq=0, ts_ms=now, actor=sid, event=rebound_ev, task=t.id,
                detail={"from": sid, "to": caller}))
        for t in tasks:  # R2 波及：嵌套所有权随父换号（dispatcher 字段不串 worker 行）
            if t.dispatcher_sid != sid or t.state not in NESTED_OPEN:
                continue
            c = store.get_task(t.id)
            if c is None or c.state not in NESTED_OPEN:
                continue  # 同上：终态行冻结（TOCTOU 复检）
            store.upsert_task(dataclasses.replace(
                c, dispatcher_sid=caller, updated_ms=now))
            store.append_event(Event(
                seq=0, ts_ms=now, actor=sid, event=rebound_ev, task=c.id,
                detail={"from": sid, "to": caller}))
        return True


def bind_dispatcher_window(store, clock, rebind_locked, tasks, d, sid, rebind_ev):
    """bind_dispatcher 窗体：事务内复检（sid 已持牌／活动行／凭据已搬走） ＋改绑＋dispatcher_sid 覆写。回 False＝窗内复检让位（调用方零 reload 早退），True＝完成愈合。"""
    with store.uow():
        if store.get_credential(sid) is not None:
            return False  # 事务内复检：sid 已持牌——改绑＝覆写他人牌，拒（R1 B4）
        fresh = [store.get_task(t.id) for t in tasks if t.dispatcher_sid == d]
        if not any(t is not None and t.state in NESTED_OPEN for t in fresh):
            return False  # 探活窗内已全数结案：无消费方不换牌（TOCTOU 复检）
        if rebind_locked(d, sid) is None:
            return False  # 事务内复检：凭据已先被并发愈合者搬走——其 uow 已连行改绑，
            # 本事务零覆写（评审环 B-W2：忽略 None＝行绑无凭据 sid，链卡死）
        now = clock()
        for t in fresh:
            if (t is None or t.state not in NESTED_OPEN or t.dispatcher_sid != d):
                continue  # 终态行冻结＋快照过期行（已易主）不覆写（TOCTOU 复检）
            store.upsert_task(dataclasses.replace(
                t, dispatcher_sid=sid, updated_ms=now))
            store.append_event(Event(
                seq=0, ts_ms=now, actor=sid, event=rebind_ev, task=t.id,
                detail={"from": d, "to": sid}))
        return True
