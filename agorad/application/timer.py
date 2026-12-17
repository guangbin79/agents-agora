"""agorad.application.timer — v4 TimerService（Req: F361，P2C-1 Task1）。

create/get/list/cancel 与 pending 计数上限/幂等重放/keyset 分页；firing
边只定义不执行（firing workflow 与 auto-cancel 归 Task2）；scope 经
TaskService.visible_task_ids 复用（root 全量哨兵/dispatcher own＋
parent/after 闭包/worker assignee 或直接 own），不复制闭包算法；公开写
全走 OperationService（幂等 canonical＋版本 CAS）；due_at_ms 仅首次
mutate 计算一次（重放不重算、不因时钟推进失效）；overdue 为派生过滤
（state∈pending/firing 且 due_at_ms<=now），不改 state；page_token 三段
"<due_at_ms>:<id>:<sampled_at_ms>"（Req: F362——token 在手 overdue 谓词
用采样钟，跨页一致不漏项；其余过滤恒 live）。规则全录
docs/reqs/entries/F361.md、F362.md。
"""
import dataclasses
import re
import secrets
import time
from typing import Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.domain import FROZEN_TASK_STATES
from agorad.model import Role
from agorad.model.timer import Timer, TimerState, transition_timer

__all__ = ["TimerService", "TimerStore", "data_to_timer", "timer_to_data"]

_PENDING_CAP = 16                    # per-task pending timer 上限（UoW 内）
_SPAN_MS = 30 * 24 * 60 * 60 * 1000  # after 上限与 due ±30 天窗（ms）
_TIMER_STATES = ("pending", "firing", "fired", "cancelled")


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class _Fail(Exception):
    """mutate 内拒绝壳：frozen ApiError 不可穿 contextlib CM（同 task）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class TimerStore(Protocol):
    """timer 持久化最小面（真实存储同形子集，实例注入）。"""

    def uow(self): ...
    def get_timer_v4(self, timer_id): ...
    def timers_v4_all(self): ...
    def put_timer_v4(self, data) -> dict: ...
    def get_task_v4(self, task_id): ...


def timer_to_data(t: Timer) -> dict:
    """Timer → store dict（version=0 待 store 派号；state 取 value）。"""
    d = dataclasses.asdict(t)
    d["state"] = t.state.value
    d["version"] = 0
    return d


def data_to_timer(d: dict) -> Timer:
    """store dict → Timer。"""
    return Timer(
        id=d["id"], task_id=d["task_id"], target_role=d["target_role"],
        due_at_ms=d["due_at_ms"], state=TimerState(d["state"]),
        version=d["version"], create_operation_id=d["create_operation_id"],
        created_by_principal_id=d["created_by_principal_id"],
        body=d["body"], created_at_ms=d["created_at_ms"],
        updated_at_ms=d["updated_at_ms"],
        fired_at_ms=d.get("fired_at_ms"),
        cancelled_at_ms=d.get("cancelled_at_ms"))


def _is_overdue(row, now):
    """派生 overdue：state∈pending/firing 且 due_at_ms<=now（不改 state）。"""
    return row["state"] in ("pending", "firing") and row["due_at_ms"] <= now


class TimerService:
    """timer 创建/读取/列表/取消入口（公开写经 OperationService）。"""

    def __init__(self, store: TimerStore, operations: OperationService, *,
                 tasks, clock=None):
        """tasks＝TaskService 注入（scope 复用 visible_task_ids 单源）。"""
        self._store = store
        self._operations = operations
        self._tasks = tasks
        self._clock = clock or (lambda: int(time.time() * 1000))

    # ---- 共用小闸（同 task 服务款）----

    @staticmethod
    def _role(role):
        if isinstance(role, Role):
            return role
        try:
            return Role(role)
        except ValueError:
            raise _invalid(f"未知 role: {role!r}") from None

    @staticmethod
    def _seg(principal_id, name="principal_id"):
        if not isinstance(principal_id, str) or not principal_id:
            raise _invalid(f"{name} 须非空 str")
        return principal_id

    @staticmethod
    def _op_id(operation_id):
        if not isinstance(operation_id, str) or not operation_id \
                or ":" in operation_id:
            # ':' 禁入——store operation ident 段保留分隔符（单射不变量）
            raise _invalid("operation_id 须非空 str 且不含 ':'")
        return operation_id

    @staticmethod
    def _int_version(expected_version):
        if type(expected_version) is not int:
            raise _invalid("expected_version 须 int（bool 拒）")
        return expected_version

    # ---- 创建（Req: F361 create 规则）----

    def create(self, actor_principal_id, actor_role, task_id, target, *,
               after_ms=None, due_at_ms=None, body, operation_id) -> dict:
        """建 pending timer：互斥/类型/bool 检查在 execute 前（零
        operation）；±30d 时钟窗口与权限/cap 复核在首次 mutate（重放不
        重算 due、不计 cap）；creator 存 actor principal 不存 session。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        if target not in ("worker", "dispatcher"):
            raise _invalid(f"target 须 worker|dispatcher: {target!r}")
        if (after_ms is None) == (due_at_ms is None):
            raise _invalid("after_ms/due_at_ms 恰传其一")
        if after_ms is not None:
            if type(after_ms) is not int or after_ms <= 0:
                raise _invalid("after_ms 须正 int（bool 拒）")
            if after_ms > _SPAN_MS:
                raise _invalid("after_ms 不得超过 30 天")
        if due_at_ms is not None and type(due_at_ms) is not int:
            raise _invalid("due_at_ms 须 int（bool 拒）")
        if not isinstance(body, str) or not 1 <= len(body) <= 2000 \
                or not body.isprintable():
            raise _invalid("body 须 1..2000 可打印非空 str")
        task = self._store.get_task_v4(task_id)
        if task is None:
            raise ApiError(code="not_found",
                           message=f"task 不存在: {task_id}")
        self._create_perm(actor, role, task)  # 预读权限闸（mutate 内复核）
        payload = {"task_id": task_id, "target": target,
                   "after_ms": after_ms, "due_at_ms": due_at_ms,
                   "body": body}
        try:
            out = self._operations.execute(
                action="timer_create", principal_id=actor,
                operation_id=operation_id, payload=payload,
                expected_version=None, current_version=lambda: None,
                mutate=lambda: self._create_mutate(actor, role, task_id,
                                                   target, after_ms, due_at_ms,
                                                   body, operation_id))
        except _Fail as f:  # mutate 内拒绝：壳转真 ApiError（事务已回滚）
            raise f.err from None
        return out.result


    @staticmethod
    def _create_perm(actor, role, task):
        """create 权限：root／task owner dispatcher／worker assignee 或
        直接 own。"""
        if role is Role.ROOT:
            return
        if role is Role.DISPATCHER:
            if task["owner_principal_id"] == actor:
                return
        elif task.get("assignee_principal_id") == actor \
                or task["owner_principal_id"] == actor:
            return
        raise ApiError(code="unauthorized",
                       message=f"task {task['id']} 对 {actor} 不可建 timer")

    def _create_mutate(self, actor, role, task_id, target, after_ms,
                       due_at_ms, body, operation_id):
        task = self._store.get_task_v4(task_id)
        if task is None or task["state"] in FROZEN_TASK_STATES:
            raise _Fail(ApiError(
                code="state_conflict",
                message=f"task {task_id} 终态/缺席——不可建 timer"))
        try:  # UoW 复核权限（窗内漂移 fail-closed）
            self._create_perm(actor, role, task)
        except ApiError as err:
            raise _Fail(err) from None
        pending = sum(1 for r in self._store.timers_v4_all()
                      if r["task_id"] == task_id and r["state"] == "pending")
        if pending >= _PENDING_CAP:
            raise _Fail(ApiError(
                code="state_conflict",
                message=f"task {task_id} pending timer 已满 "
                        f"{_PENDING_CAP}——先取消后建"))
        now = self._clock()
        due = now + after_ms if due_at_ms is None else due_at_ms
        if not now - _SPAN_MS <= due <= now + _SPAN_MS:  # ±30d 仅首算一次
            raise _Fail(ApiError(code="invalid_argument",
                                 message="due_at 须位于 now±30 天"))
        new_id = "tm-" + secrets.token_hex(6)
        if self._store.get_timer_v4(new_id) is not None:  # 撞既有 fail-closed
            raise _Fail(ApiError(code="conflict",
                                 message=f"timer id 撞既有: {new_id}"))
        t = Timer(id=new_id, task_id=task_id, target_role=target,
                  due_at_ms=due, state=TimerState.PENDING, version=0,
                  create_operation_id=operation_id,
                  created_by_principal_id=actor, body=body,
                  created_at_ms=now, updated_at_ms=now,
                  fired_at_ms=None, cancelled_at_ms=None)
        return self._store.put_timer_v4(timer_to_data(t))

    # ---- 读取（Req: F361 get/list 与 scope 三级）----

    def get(self, actor_principal_id, actor_role, timer_id) -> dict | None:
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        if not isinstance(timer_id, str) or not timer_id:
            raise _invalid("timer_id 须非空 str")
        row = self._store.get_timer_v4(timer_id)
        if row is None:
            return None  # 缺席同形 null
        vis = self._tasks.visible_task_ids(actor, role)
        if vis is not None and row["task_id"] not in vis:
            return None  # foreign 同形 null
        return row

    def list(self, actor_principal_id, actor_role, *, task_id=None,
             state=None, overdue=None, page_token=None, limit=20) -> dict:
        """scope 过滤→task_id/state/overdue 过滤→(due,id) 升序→keyset
        分页（page_token/next 同形三段 "<due_at_ms>:<id>:<sampled_at_ms>"
        ，keyset 仍比较 (due,id) 二元；token 在手 overdue 谓词用采样钟
        ——跨页一致，修复 F361 移钟漏项；其余过滤恒 live，live list 非
        快照），过滤后分页不饥饿；默认含全部历史，本单不设 recent。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        if task_id is not None and (not isinstance(task_id, str)
                                    or not task_id):
            raise _invalid("task_id 须非空 str 或缺省")
        if state is not None and state not in _TIMER_STATES:
            raise _invalid(f"state 非法: {state!r}（可选: "
                           f"{'|'.join(_TIMER_STATES)}）")
        if overdue is not None and type(overdue) is not bool:
            raise _invalid("overdue 须 bool 或缺省（int 0/1 拒）")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise _invalid("limit 须 int 1..50（bool 拒）")
        start = self._parse_token(page_token)
        vis = self._tasks.visible_task_ids(actor, role)
        if vis is not None and task_id is not None and task_id not in vis:
            return {"items": [], "next_page_token": None}  # foreign 空页
        # 采样钟：首调用取当前钟；token 在手沿 token 第三段（跨页一致）
        now = start[2] if start is not None else self._clock()
        rows = [r for r in self._store.timers_v4_all()
                if (vis is None or r["task_id"] in vis)
                and (task_id is None or r["task_id"] == task_id)
                and (state is None or r["state"] == state)
                and (overdue is None or _is_overdue(r, now) == overdue)]
        rows.sort(key=lambda r: (r["due_at_ms"], r["id"]))
        if start is not None:  # keyset：严格排在 token (due,id) 之后
            rows = [r for r in rows if (r["due_at_ms"], r["id"]) > start[:2]]
        page = rows[:limit]
        return {"items": page,
                "next_page_token": (f"{page[-1]['due_at_ms']}:"
                                    f"{page[-1]['id']}:{now}"
                                    if len(rows) > limit else None)}

    @staticmethod
    def _parse_token(page_token):
        if page_token is None:
            return None
        if not isinstance(page_token, str):
            raise _invalid('page_token 须 "<due_at_ms>:<id>:<sampled_at_ms>"'
                           " 三段组串")
        due, sep, rest = page_token.partition(":")
        tid, sep2, sampled = rest.rpartition(":")
        # 自家产 token 宽松收（负 due 可在册）；长度上界免依赖 CPython
        # int 位限（版本可变），非 ASCII/超长数字串一律拒
        if (not sep or not sep2 or not tid or ":" in tid
                or not re.fullmatch(r"-?[0-9]{1,18}", due)
                or not re.fullmatch(r"[0-9]{1,18}", sampled)):
            raise _invalid('page_token 须 "<due_at_ms>:<id>:<sampled_at_ms>"'
                           " 三段组串")
        return (int(due), tid, int(sampled))

    # ---- 取消（Req: F361 cancel 三分支与幂等/conflict 面）----

    def cancel(self, actor_principal_id, actor_role, timer_id,
               expected_version, operation_id) -> dict:
        """pending→cancelled：execute 前完成参数/权限读取——cancelled 直接
        返当前资源（零 operation 零写，版本等值不校验）；firing/fired→
        state_conflict 零 operation；pending 才 timer_cancel（payload 含
        timer_id，expected_version CAS）。task 终态不禁止（auto-cancel
        归 Task2）。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(timer_id, str) or not timer_id:
            raise _invalid("timer_id 须非空 str")
        row = self._store.get_timer_v4(timer_id)
        if row is None:
            raise ApiError(code="not_found",
                           message=f"timer 不存在: {timer_id}")
        self._cancel_perm(actor, role, row)
        if row["state"] == "cancelled":  # 目标态幂等：零 operation 零写
            return row
        if row["state"] in ("firing", "fired"):
            raise ApiError(code="state_conflict",
                           message=f"timer {timer_id} 非法起始态: "
                                   f"{row['state']}——仅 pending 可取消",
                           details={"version": row["version"],
                                    "from": row["state"]})
        try:
            out = self._operations.execute(
                action="timer_cancel", principal_id=actor,
                operation_id=operation_id, payload={"timer_id": timer_id},
                expected_version=expected_version,
                current_version=lambda: self._store.get_timer_v4(timer_id)
                ["version"],
                mutate=lambda: self._cancel_mutate(actor, role, timer_id))
        except _Fail as f:  # 窗内漂移（CAS 失守面）：壳转真 ApiError
            raise f.err from None
        return out.result

    def _cancel_perm(self, actor, role, row):
        """cancel 权限三分支：root／task 当前 owner dispatcher／creator
        （creator 分支不要求仍是 assignee/在 task scope——换 session/
        rebind/被改派后仍可取消自建 timer）。"""
        if role is Role.ROOT:
            return
        if role is Role.DISPATCHER:
            task = self._store.get_task_v4(row["task_id"])
            if task is not None and task["owner_principal_id"] == actor:
                return
        if row["created_by_principal_id"] == actor:
            return
        raise ApiError(code="unauthorized",
                       message=f"timer {row['id']} 仅 root/task owner/"
                               f"creator 可取消")

    def _cancel_mutate(self, actor, role, timer_id):
        row = self._store.get_timer_v4(timer_id)
        if row["state"] != "pending":  # 窗内漂移 fail-closed 回滚零账
            raise _Fail(ApiError(
                code="state_conflict",
                message=f"timer {timer_id} 窗内漂移: {row['state']}"
                        "——回滚零账可重试"))
        try:  # UoW 复核当前 task owner/creator（_cancel_perm 内重读 task）
            self._cancel_perm(actor, role, row)
        except ApiError as err:
            raise _Fail(err) from None
        try:  # 模型不变量复核（store 播种异形 id 等）：壳转真错回滚零账
            t = transition_timer(data_to_timer(row), TimerState.CANCELLED,
                                 self._clock())
        except ApiError as err:
            raise _Fail(err) from None
        return self._store.put_timer_v4(timer_to_data(t))
