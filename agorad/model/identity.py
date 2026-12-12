"""agorad.model.identity — 纯 principal/session 身份模型（Req: F314）。零 I/O，依赖仅 stdlib＋agorad.api。"""
from dataclasses import dataclass
from enum import Enum

from agorad.api import ApiError


class Role(Enum):
    ROOT = "root"
    DISPATCHER = "dispatcher"
    WORKER = "worker"


@dataclass(frozen=True)
class Principal:
    id: str
    role: Role


@dataclass(frozen=True)
class SessionBinding:
    """principal↔session 绑定：乐观锁版本＋活跃旗。"""

    principal_id: str
    session_id: str
    version: int
    active: bool = True


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


def worker_principal_for_task(task_id, existing_principal_id=None):
    """task 的 worker 主体 id：existing 非 None 须非空并原样返回（重派稳定）；None 则生成 pr-worker-<task_id>。"""
    if not task_id:
        raise _invalid("task_id 不能为空")
    if existing_principal_id is not None:
        if not existing_principal_id:
            raise _invalid("existing_principal_id 不能为空")
        return existing_principal_id
    return f"pr-worker-{task_id}"


def validate_bind(current_binding, target_principal_id, target_session_id,
                  expected_binding_version, *, occupying_principal_id=None,
                  occupying_principal_role=None, actor_principal_id,
                  actor_role):
    """绑定校验纯函数：非 root 仅可自绑（root 可代绑，注册表归调用方）；
    current 非 None 时 principal 不匹配/非 active→state_conflict、
    version≠expected→version_conflict；占用者非空异于 target 且非 root
    →state_conflict；同 target 且 active 幂等原样返回不递增，其余成功
    version+1、active=True（首绑仅许 expected=0、成功 version=1）。
    """
    if not target_principal_id or not target_session_id:
        raise _invalid("target principal/session 不能为空")
    if actor_role != Role.ROOT and actor_principal_id != target_principal_id:
        raise ApiError(code="unauthorized", message="非 root 仅可自绑")
    if current_binding is None:
        if expected_binding_version != 0:
            raise ApiError(code="version_conflict", message="首绑版本须为 0")
    else:
        if current_binding.principal_id != target_principal_id:
            raise ApiError(code="state_conflict", message="绑定主体不匹配")
        if current_binding.version != expected_binding_version:
            raise ApiError(code="version_conflict", message="绑定版本过期")
        if not current_binding.active:
            raise ApiError(code="state_conflict", message="绑定已失效")
    if (occupying_principal_id and occupying_principal_id != target_principal_id
            and occupying_principal_role != Role.ROOT):
        raise ApiError(code="state_conflict", message="主体已被非 root 占用")
    if (current_binding is not None and current_binding.active
            and current_binding.principal_id == target_principal_id
            and current_binding.session_id == target_session_id):
        return current_binding
    version = 1 if current_binding is None else current_binding.version + 1
    return SessionBinding(principal_id=target_principal_id,
                          session_id=target_session_id, version=version,
                          active=True)


def can_reply_approval(actor_principal_id, actor_role, owner_principal_id):
    """审批回复资格：仅 root，或 owner 本人且为 dispatcher；worker 即使 owner 也 False。"""
    return actor_role == Role.ROOT or (
        actor_principal_id == owner_principal_id
        and actor_role == Role.DISPATCHER)


def can_execute_approval(requester_principal_id, actor_principal_id):
    """审批执行资格：申请人与执行人同一主体恒拒。"""
    return requester_principal_id != actor_principal_id


def escalation_target(owner_principal_id, owner_role):
    """升级收件人：owner 缺失或 worker 升 root，否则升级给 owner 本人。"""
    if not owner_principal_id or owner_role == Role.WORKER:
        return "root"
    return owner_principal_id
