"""Req: F451——compose 业务窗上移 application 层（PeerBoard/Recover 四窗；
窗机制 _LockedUow/SerialRepo 迁 gitstore，V3Stack 审计窗复用
append_event_now；零 v4 形状，repo/clock/msg 实参直传）。铁则随 F450：窗
分离禁合并；record 身处窗内；开关/提交时机零扰动；让位以信号回传调用方。"""
import dataclasses

from agorad.domain import REBUILDABLE_TASK_STATES, Event

REINJECTABLE = REBUILDABLE_TASK_STATES  # Req: F265 单源常量（含续修态）


def gate_latch_reset_window(repo, tid, now):
    """启动残闩清扫窗体（评审环 A-F1）：in_gate 残闩清零＋gate_latch_reset 审计行；done 行随后重排重闩，终态行免永久 gate_busy。"""
    with repo.uow():
        fresh = repo.get_task(tid)
        if fresh is not None and fresh.gate.in_gate:
            repo.upsert_task(dataclasses.replace(
                fresh, updated_ms=now,
                gate=dataclasses.replace(fresh.gate,
                                         in_gate=False)))
            repo.append_event(Event(
                seq=0, ts_ms=now, actor="agorad",
                event="gate_latch_reset", task=tid))


def worker_revived_window(repo, tid, old, gen, now):
    """复活认回窗体：worker 世代刷新（worker_revived 审计）——零 create 零改绑（席位不动）。"""
    with repo.uow():
        fresh = repo.get_task(tid)
        if (fresh is not None
                and fresh.worker_sid == old
                and fresh.state in REINJECTABLE):
            repo.upsert_task(dataclasses.replace(
                fresh, worker_gen=gen, updated_ms=now))
            repo.append_event(Event(
                seq=0, ts_ms=now, actor="agorad",
                event="worker_revived", task=tid,
                detail={"worker": old, "gen": gen}))


def reinject_cas_window(repo, nested_open, tid, old, wsid, gen, now):
    """reinject 改绑 CAS 窗体：窗内复读易主/出飞即让位（评审环 A-F4—— 让位非失败，False 会令 tick 对合法重派误升级 reinject-fail）＋嵌套 dispatcher 波及＋reinjected 审计。回 False＝让位（调用方 return None， 跳过 rebind/凭据送达），True＝落账继续。"""
    with repo.uow():
        fresh = repo.get_task(tid)
        if (fresh is None or fresh.state not in REINJECTABLE
                or fresh.worker_sid != old):
            return False  # 评审环 A-F4：create 窗内易主＝让位（CAS）非
            # 失败——False 会令 tick 对合法重派误升级 reinject-fail
            # （孤儿会话无 oc delete 面，交会话 GC——B-F5/C2 在案）
        repo.upsert_task(dataclasses.replace(
            fresh, worker_sid=wsid, worker_gen=gen, updated_ms=now))
        for c in repo.tasks_all():
            if c.dispatcher_sid == old and c.state in nested_open:
                repo.upsert_task(dataclasses.replace(
                    c, dispatcher_sid=wsid, updated_ms=now))
                repo.append_event(Event(
                    seq=0, ts_ms=now, actor="agorad",
                    event="dispatcher_rebind", task=c.id,
                    detail={"from": old, "to": wsid}))
        repo.append_event(Event(
            seq=0, ts_ms=now, actor="agorad", event="reinjected",
            task=tid, detail={"worker": wsid}))
    return True


def credential_fallback_window(repo, msg, clock, tid, wsid, text):
    """凭据直投失败落库兜底窗体：credential 消息窗内复合落（record 自身 不开窗），pull 自愈兜底。"""
    with repo.uow():
        msg.record(
            ts_ms=clock(), from_sid="agorad",
            to_sid=wsid, task_id=tid, kind="credential",
            body=text,
            dedup_key=f"credential:{tid}:{wsid}")
