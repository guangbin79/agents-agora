"""Req: F450——serverv3 五处直开窗的 application 层收口（薄用例模块）。

事务编排放置面：UoW 开窗唯一允许新增的层（结构守卫 tests/test_architecture.py
——传输/分发面零直开窗）。零 v4 形状（无 OperationService/Protocol 注入），
V3Stack 实参直传。铁则：各窗分离禁合并（GitStore UoW 不可嵌套，外窗包住会
自开窗的下游调用即炸）；messaging.record 自身不开窗，须身处窗内（F135 复合
落库同事务语义）；开/关/提交时机与迁移前逐点一致（零扰动）。
"""
from agorad.domain import Event


def record_noop_question(stack, sid, to, tid, body):
    """F174 no-op 申报 question 消息：窗内复合落库（message＋receipt＋event
    同事务），返回 Message 供回执；投递归调用方（提交后语义不变）。"""
    with stack.repo.uow():
        msg, _ = stack.messaging.record(
            ts_ms=stack.clock(), from_sid=sid, to_sid=to,
            task_id=tid, kind="question", body=str(body))
    return msg


def append_event_now(stack, actor, event, task, detail):
    """单审计事件行：独立窗一落一提交（一调用一窗，各窗永不合并）。"""
    with stack.repo.uow():
        stack.repo.append_event(Event(
            seq=0, ts_ms=stack.clock(), actor=actor, event=event,
            task=task, detail=detail))
