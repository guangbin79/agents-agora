"""agorad.application.plan — Plan/PlanApplication 转换纯函数（Req:
F366）。仅 plan_to_data/data_to_plan/application_to_data/data_to_
application 四个转换；PlanService validation/apply 归后续任务（P3
Task2/3），不在本模块占位，也不在 model/application __init__ 登记。
"""
import dataclasses

from agorad.api import ApiError
from agorad.model.plan import Plan, PlanApplication, PlanState

__all__ = ["application_to_data", "data_to_application", "data_to_plan",
           "plan_to_data"]


def plan_to_data(p: Plan) -> dict:
    """Plan → store dict（version=0 待 store 派号；state 取 value）。"""
    d = dataclasses.asdict(p)
    d["state"] = p.state.value
    d["version"] = 0
    return d


def data_to_plan(d: dict) -> Plan:
    """store dict → Plan（缺键/错型/未知 state 值一律折 ApiError——
    错误单源，Task2/3 服务面按 ApiError 映射 4xx）。"""
    try:
        return Plan(
            id=d["id"], type=d["type"], version=d["version"],
            state=PlanState(d["state"]), content=d["content"],
            created_by_principal_id=d["created_by_principal_id"],
            created_at_ms=d["created_at_ms"],
            updated_at_ms=d["updated_at_ms"],
            archived_at_ms=d["archived_at_ms"])
    except (KeyError, TypeError, ValueError) as exc:  # ApiError 不在元组
        raise ApiError(code="invalid_argument",
                       message=f"plan data 形状不符: {exc}") from exc


def application_to_data(a: PlanApplication) -> dict:
    """PlanApplication → store dict（对象头 version 恒 1 归 store，data
    无 version 键）。"""
    return dataclasses.asdict(a)


def data_to_application(d: dict) -> PlanApplication:
    """store dict → PlanApplication（缺键/错型折 ApiError 同单源闸）。"""
    try:
        return PlanApplication(
            id=d["id"], type=d["type"], plan_id=d["plan_id"],
            plan_version=d["plan_version"], scope=list(d["scope"]),
            content_hash=d["content_hash"], task_map=dict(d["task_map"]),
            created_by_principal_id=d["created_by_principal_id"],
            operation_id=d["operation_id"],
            created_at_ms=d["created_at_ms"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError(code="invalid_argument",
                       message=f"plan application data 形状不符: "
                               f"{exc}") from exc
