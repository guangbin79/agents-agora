"""agorad.application.event — v4 EventService（Req: F375，P3-9 Task9）。

append-only 事件服务：list/report/record_internal。scope 经
TaskService.visible_task_ids 单源复用（root None＝全量哨兵；tasks=None
非 root state_conflict），task_id=None 事件非 root 不可见。list 纯读零
写：task/actor/kind 过滤在 scope 后、cursor（sequence keyset）切片后
limit 1..50，next_cursor＝末条 sequence 且仅当有余量。公开写全走
OperationService：report 仅机器 kind（gate_deny|auth_denied|
plugin_error，kind 闸先于文本闸），actor 恒取认证 principal（canonical
payload 不含 actor）；携 task_id 时外层预检（零 operation）＋mutate 内
_Fail 复核（not_found/unauthorized，TOCTOU 回滚零账）。限流
acquire(principal_id, kind)->bool 仅在 mutate 内其余复核全过后 put 前
调用（replay 零消耗），拒经 _Fail 回滚零事件零 operation，错误码复用
unavailable；默认 ProcessRateLimiter＝process-local deque 滑窗 60/min
per (principal, kind)，重启重置非持久 quota。文本卫生（外层 validate
零 operation）：body/metadata 字符串放行 \t\n\r，其余 C0＋DEL＋C1 拒
invalid_argument，孤代理 UTF-8 encode 闸；metadata dict str 键；非
JSON 值归 canonical 兜底。record_internal：action=event_record_
internal、principal＝业务 actor，跳过机器 kind 白名单与限流，文本闸照
走；operation_id 服务自持，禁在其他服务 mutate 内嵌套调用（store UoW
不可嵌套天然拒绝）。不接生产，零新依赖。规则全录
docs/reqs/entries/F375.md。
"""
import collections
import dataclasses
import re
import secrets
import time
from typing import Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.model import Role
from agorad.model.event import EVENT_TYPE, MACHINE_KINDS, EventRecord

__all__ = ["EventService", "ProcessRateLimiter", "RateLimiter"]

_PARAM_KEYS = frozenset(("kind", "body", "task_id", "metadata"))
_LIMIT_MAX = 50
_RATE_LIMIT = 60
_RATE_WINDOW_MS = 60_000
_TEXT_EXTRA = "\t\n\r"  # 控制字符白名单：其余 C0＋DEL＋C1 拒
_DEPTH_MAX = 32         # metadata 嵌套深度闸（远低于 asdict/json 爆栈带）
# principal/operation_id 字符集＝store _v4_seg 前置同款（':' 另拒）——
# 服务层先拒使错误恒 400 类（raw StorageError 是 500 类逃逸）
_SEG_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._@+-]*\Z")


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class _Fail(Exception):
    """mutate 内拒绝壳：frozen ApiError 不可穿 contextlib CM（同 task）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class RateLimiter(Protocol):
    """report 限流最小面：True＝放行。"""

    def acquire(self, principal_id, kind) -> bool: ...


class ProcessRateLimiter:
    """默认限流：process-local deque 滑窗 60/min per (principal, kind)；
    内存态重启重置（非持久 quota）。"""

    def __init__(self, limit=_RATE_LIMIT, window_ms=_RATE_WINDOW_MS,
                 clock=None):
        self._limit = limit
        self._window_ms = window_ms
        self._hits = {}
        self._clock = clock or (lambda: int(time.time() * 1000))

    def acquire(self, principal_id, kind) -> bool:
        hits = self._hits.setdefault((principal_id, kind),
                                     collections.deque())
        now = self._clock()
        while hits and now - hits[0] >= self._window_ms:
            hits.popleft()  # 滑窗：最老出窗
        if len(hits) >= self._limit:
            return False
        hits.append(now)
        return True


class EventService:
    """事件读取/机器上报/内部记录入口（公开写经 OperationService）。"""

    def __init__(self, store, operations: OperationService, tasks=None,
                 rate_limiter: RateLimiter | None = None, clock=None):
        """store＝GitStore 同形子集（put_event_v4/get_event_v4/
        events_v4_all/get_task_v4/uow）；tasks＝TaskService 注入（scope
        单源，None 时非 root 需 scope 的调用 state_conflict）；
        rate_limiter 缺省 ProcessRateLimiter。"""
        self._store = store
        self._operations = operations
        self._tasks = tasks
        self._rate = rate_limiter if rate_limiter is not None \
            else ProcessRateLimiter()
        self._clock = clock or (lambda: int(time.time() * 1000))

    # ---- 共用小闸（同 task/timer 服务款）----

    @staticmethod
    def _role(role):
        if isinstance(role, Role):
            return role
        try:
            return Role(role)
        except ValueError:
            raise _invalid(f"未知 role: {role!r}") from None

    @staticmethod
    def _seg(actor, name="actor"):
        if not isinstance(actor, str) or not actor:
            raise _invalid(f"{name} 须非空 str")
        if not _SEG_RE.fullmatch(actor):
            raise _invalid(f"{name} 含非法字符（store 白字符集外）")
        return actor

    @staticmethod
    def _op_id(operation_id):
        if not isinstance(operation_id, str) or not operation_id \
                or ":" in operation_id:
            # ':' 禁入——store operation ident 段保留分隔符（单射不变量）
            raise _invalid("operation_id 须非空 str 且不含 ':'")
        if not _SEG_RE.fullmatch(operation_id):
            raise _invalid("operation_id 含非法字符（store 白字符集外）")
        return operation_id

    def _scope(self, actor, role):
        """可见 task id 集单源透传：None＝root 全量哨兵；tasks=None 时
        非 root state_conflict（scope 无单源可复用）。"""
        if self._tasks is None:
            if role is not Role.ROOT:
                raise ApiError(
                    code="state_conflict",
                    message="tasks 注入缺席——非 root 无 scope 单源")
            return None
        return self._tasks.visible_task_ids(actor, role)

    @staticmethod
    def _perm(actor, vis, task_id):
        if vis is None or task_id in vis:
            return
        raise ApiError(
            code="unauthorized",
            message=f"task {task_id} 对 {actor} 不在可见 scope")

    # ---- 文本卫生闸（body/metadata 字符串放行 \t\n\r，孤代理拒）----

    @staticmethod
    def _check_text(value, name) -> str:
        if not isinstance(value, str) or not value:
            raise _invalid(f"{name} 须非空 str")
        if not all(c.isprintable() or c in _TEXT_EXTRA for c in value):
            raise _invalid(f"{name} 含禁用字符（仅放行 \\t\\n\\r，"
                           "其余不可打印字符含 C0/DEL/C1 拒）")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise _invalid(f"{name} 须可 UTF-8 编码（孤代理拒）") from None
        return value

    @classmethod
    def _check_metadata(cls, metadata):
        """None 放行；dict str 键＋字符串递归卫生＋深度闸；非 JSON 值
        （set 等）不在此拒——归 OperationService canonical 兜底（零
        operation）。"""
        if metadata is None:
            return None
        if not isinstance(metadata, dict):
            raise _invalid("metadata 须 dict")
        for key, value in metadata.items():
            if not isinstance(key, str):
                raise _invalid("metadata 键须 str")
            cls._check_text(key, "metadata 键")
            cls._walk_text(value, "metadata 值", 1)
        return metadata

    @classmethod
    def _walk_text(cls, value, name, depth):
        if depth > _DEPTH_MAX:
            raise _invalid(f"{name} 嵌套过深（>{_DEPTH_MAX} 层拒）")
        if isinstance(value, str):
            cls._check_text(value, name)
        elif type(value) is dict:
            for k, v in value.items():
                if not isinstance(k, str):
                    raise _invalid(f"{name} 嵌套 dict 键须 str")
                cls._check_text(k, f"{name} 嵌套 dict 键")
                cls._walk_text(v, f"{name}.{k}", depth + 1)
        elif type(value) is list:
            for i, v in enumerate(value):
                cls._walk_text(v, f"{name}[{i}]", depth + 1)

    # ---- list（Req: F375 三级 scope＋过滤＋keyset 分页；零写）----

    def list(self, actor_principal_id, actor_role, *, task_id=None,
             actor=None, kind=None, cursor=None, limit=20) -> dict:
        """scope 过滤→task/actor/kind 过滤→sequence>cursor→升序 limit
        1..50；next_cursor＝末条 sequence 且仅当有余量。task_id=None
        事件对非 root 不可见（scope 过滤天然排除）。"""
        actor_principal_id = self._seg(actor_principal_id,
                                       name="actor_principal_id")
        role = self._role(actor_role)
        for name, val in (("task_id", task_id), ("actor", actor),
                          ("kind", kind)):
            if val is not None and (not isinstance(val, str) or not val):
                raise _invalid(f"{name} 须非空 str 或缺省")
        if cursor is not None and (type(cursor) is not int or cursor < 0):
            raise _invalid("cursor 须非负 int（bool 拒）")
        if type(limit) is not int or not 1 <= limit <= _LIMIT_MAX:
            raise _invalid(f"limit 须 int 1..{_LIMIT_MAX}（bool 拒）")
        vis = self._scope(actor_principal_id, role)
        after = cursor if cursor is not None else 0
        rows = [r for r in self._store.events_v4_all()
                if (vis is None or r["task_id"] in vis)
                and (task_id is None or r["task_id"] == task_id)
                and (actor is None or r["actor_principal_id"] == actor)
                and (kind is None or r["kind"] == kind)
                and r["sequence"] > after]
        page = rows[:limit]  # events_v4_all 恒 sequence 升序
        return {"items": page,
                "next_cursor": (page[-1]["sequence"]
                                if len(rows) > limit else None)}

    # ---- report（Req: F375 机器上报：actor 防伪＋机器 kind＋限流）----

    @staticmethod
    def _validate_params(params):
        """外层参数闸：未知键/actor 键拒；kind 闸先于文本闸；全部零
        operation。返回 (kind, body, task_id, metadata)。"""
        if not isinstance(params, dict):
            raise _invalid("params 须 dict")
        unknown = set(params) - _PARAM_KEYS
        if unknown:
            raise _invalid(f"params 含未知键: {sorted(unknown, key=repr)}"
                           "（actor 恒取认证 principal，不接受传入）")
        kind = params.get("kind")
        if not isinstance(kind, str) or kind not in MACHINE_KINDS:
            # kind 闸先于文本闸；str 先行拒 unhashable 错型裸逃
            raise _invalid(f"kind 须机器 kind {sorted(MACHINE_KINDS)}"
                           f": {kind!r}")
        body = EventService._check_text(params.get("body"), "body")
        task_id = params.get("task_id")
        if task_id is not None and (not isinstance(task_id, str)
                                    or not task_id):
            raise _invalid("task_id 须非空 str 或缺省")
        metadata = EventService._check_metadata(params.get("metadata"))
        return kind, body, task_id, metadata

    def report(self, actor, role, params, operation_id) -> dict:
        """机器事件上报：actor 恒取认证 principal；携 task_id 时外层预
        检（零 operation）＋mutate 内 _Fail 复核（TOCTOU 回滚零账）；
        限流在 mutate 内复核全过后 put 前消耗（replay 零消耗）。"""
        actor = self._seg(actor)
        role = self._role(role)
        self._op_id(operation_id)
        kind, body, task_id, metadata = self._validate_params(params)
        if task_id is not None:  # 预检仅快路径收敛——权威复核在 mutate
            if self._store.get_task_v4(task_id) is None:
                raise ApiError(code="not_found",
                               message=f"task 不存在: {task_id}")
            self._perm(actor, self._scope(actor, role), task_id)
        payload = {"kind": kind, "body": body, "task_id": task_id,
                   "metadata": metadata}  # canonical 不含 actor/派生字段
        try:
            out = self._operations.execute(
                action="event_report", principal_id=actor,
                operation_id=operation_id, payload=payload,
                expected_version=None, current_version=lambda: None,
                mutate=lambda: self._mutate(actor, role, kind, body,
                                            task_id, metadata, machine=True))
        except _Fail as f:  # mutate 内拒绝：壳转真 ApiError（已回滚零账）
            raise f.err from None
        return out.result

    # ---- record_internal（Req: F375 内部记录：豁免白名单/限流）----

    def record_internal(self, actor, kind, body, *, task_id=None,
                        metadata=None) -> dict:
        """内部事件记录：principal＝业务 actor；跳过机器 kind 白名单与
        限流，文本卫生闸照走；operation_id 服务自持（独立 operation），
        禁在其他服务 mutate 内嵌套调用（store UoW 不可嵌套拒绝）。"""
        actor = self._seg(actor)
        kind = self._check_text(kind, "kind")
        body = self._check_text(body, "body")
        if task_id is not None and (not isinstance(task_id, str)
                                    or not task_id):
            raise _invalid("task_id 须非空 str 或缺省")
        self._check_metadata(metadata)
        payload = {"kind": kind, "body": body, "task_id": task_id,
                   "metadata": metadata}  # canonical 只含调用方参数
        try:
            out = self._operations.execute(
                action="event_record_internal", principal_id=actor,
                operation_id="evint-" + secrets.token_hex(12),  # 自持独立
                payload=payload, expected_version=None,
                current_version=lambda: None,
                mutate=lambda: self._mutate(actor, None, kind, body,
                                            task_id, metadata,
                                            machine=False))
        except _Fail as f:
            raise f.err from None
        return out.result

    def _mutate(self, actor, role, kind, body, task_id, metadata,
                machine) -> dict:
        """UoW 内复核（窗内漂移 fail-closed 回滚零账）→限流（仅机器
        report 面，复核全过后 put 前）→落账（sequence/id/时点派生）。"""
        if task_id is not None:
            try:
                if self._store.get_task_v4(task_id) is None:
                    raise ApiError(code="not_found",
                                   message=f"task 不存在: {task_id}")
                if machine:  # scope 闸归 report 面（internal 无 role）
                    self._perm(actor, self._scope(actor, role), task_id)
            except ApiError as err:
                raise _Fail(err) from None
        if machine and not self._rate.acquire(actor, kind):
            raise _Fail(ApiError(
                code="unavailable",
                message=f"event report 限流（{_RATE_LIMIT}/min per"
                        " principal+kind）"))
        try:  # 模型不变量复核（外层已闸，防御播种异形）：回滚零账
            rec = EventRecord(id="ev-" + secrets.token_hex(6),
                              type=EVENT_TYPE, sequence=0, task_id=task_id,
                              actor_principal_id=actor, kind=kind, body=body,
                              metadata=metadata if metadata is not None
                              else {},
                              created_at_ms=self._clock())
        except ApiError as err:
            raise _Fail(err) from None
        return self._store.put_event_v4(dataclasses.asdict(rec))
