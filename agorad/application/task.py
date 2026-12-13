"""agorad.application.task — v4 TaskService（Req: F328）。

创建/读取/更新/内部 assign_for_dispatch 与 ownership 三级可见面；规则全录
docs/reqs/entries/F328.md。存储经 TaskStore Protocol 注入（真实存储同形
子集），公开写全走 OperationService（幂等 canonical＋版本 CAS）；req_id
auto 以 create_operation_id==operation_id 的既有任务为 canonical 锚点保证
重放稳定。v4 阶段 in_gate 恒 False（不虚构 gate 状态），completion_result/
waiting_on/env_active_seconds_ago 恒 None。
显式 start/cancel（Req: F330）：start 仅 assignee worker；cancel
root/owner——busy 由 WorkerBusy、门内 in_gate 由 GateState Protocol 构造
注入（均缺省 False），门内 done 置 cancel_state=queued（replace 直构）。
"""
import dataclasses
import os
import re
import secrets
import time
from typing import Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.model import (Role, TaskCreateSpec, TaskResource, TaskState,
                          can_update_field, transition_task, validate_after)

__all__ = ["GateState", "TaskProjection", "TaskService", "TaskStore",
           "WorkerBusy"]

_REQ_ID_RE = re.compile(r"F\d+")
_MODEL_RE = re.compile(r"[^/]+/[^/]+")
_HARNESSES = frozenset({"opencode", "dsh", "pi"})
_DELIVERABLES = frozenset({"managed", "external_branch", "out_of_band"})
_EXECUTION_KEYS = frozenset(
    {"model", "after", "req_id", "project_dir", "harness", "parent_task_id"})
_VERIFY_KEYS = frozenset(
    {"cmd", "review_cmd", "verify_base_exempt", "timeout_ms"})
_DELIVERY_KEYS = frozenset({"deliverable", "target_branch"})
# worker 建单显式覆盖即拒（F328 逐字清单：project_dir/target_branch/model/
# deliverable/verify_base_exempt/review_cmd/harness/group＋verify.timeout_ms；
# review_policy 无 spec 键位，创建恒缺省）
_WORKER_COVER_EXEC = frozenset({"model", "project_dir", "harness"})
_WORKER_COVER_VERIFY = frozenset({"verify_base_exempt", "review_cmd",
                                  "timeout_ms"})
# worker update 恒拒键位（own 亦拒）
_WORKER_UPDATE_DENIED = frozenset(
    {"verify", "verify.cmd", "verify.timeout_ms", "review_cmd",
     "review_policy"})
# worker update execution 子字段恒拒（F329；harness/parent_task_id/
# req_id 对所有角色恒不可变，单列于 _norm_update_value）
_WORKER_EXEC_DENY = frozenset({"model", "project_dir"})
_DEFAULT_REVIEW = {"mode": "verify_only", "policy_version": 1}
_STALE_MS = 20 * 60 * 1000  # running/reopened fresh/stalled 阈（v3 同款 20min）
_BUCKETS = {"active": frozenset({"todo", "dispatched", "running", "reopened"}),
            "attention": frozenset({"blocked", "verify_failed"}),
            "done": frozenset({"done"}), "merged": frozenset({"merged",
                                                              "closed"}),
            "cancelled": frozenset({"cancelled"})}
_TERMINAL = frozenset(s.value for s in (TaskState.MERGED, TaskState.CLOSED,
                                        TaskState.CANCELLED))  # 单源派生
_OPT_STR = ("assignee_principal_id", "project_dir", "target_branch", "model",
            "group", "harness", "req_id", "parent_task_id",
            "create_operation_id",
            "cancel_state", "cancel_reason")  # 后两个 Req: F330


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class _Fail(Exception):
    """mutate 内拒绝壳：frozen ApiError 不可穿 contextlib CM（同 identity）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class TaskStore(Protocol):
    """task 持久化最小面（真实存储同形子集，实例注入）。"""

    def uow(self): ...
    def get_task_v4(self, task_id): ...
    def tasks_v4_all(self): ...
    def put_task_v4(self, data) -> dict: ...
    def get_principal(self, principal_id): ...  # assign worker 存在闸


@runtime_checkable
class WorkerBusy(Protocol):
    """worker 忙判定注入（Req: F330）：__call__(task)->bool；缺省恒 False。"""

    def __call__(self, task) -> bool: ...


@runtime_checkable
class GateState(Protocol):
    """验证门状态注入（Req: F330）：in_gate(task_id)->bool；缺省恒 False。"""

    def in_gate(self, task_id) -> bool: ...


def data_to_resource(d: dict) -> TaskResource:
    """store dict → TaskResource（缺省补齐；after list→tuple）。"""
    kw = {k: d[k] for k in _OPT_STR if d.get(k) is not None}
    return TaskResource(
        id=d["id"], version=d["version"], state=TaskState(d["state"]),
        title=d["title"], goal=d["goal"],
        owner_principal_id=d["owner_principal_id"],
        after=tuple(d.get("after") or ()),
        review_policy=dict(d.get("review_policy") or _DEFAULT_REVIEW),
        verify=dict(d.get("verify") or {}),
        delivery=dict(d.get("delivery") or {}),
        created_at_ms=d.get("created_at_ms", 0),
        updated_at_ms=d.get("updated_at_ms", 0), **kw)


def resource_to_data(t: TaskResource) -> dict:
    """TaskResource → store dict（None 省键、version=0 待 store 派号）。"""
    d = {"id": t.id, "version": 0, "state": t.state.value, "title": t.title,
         "goal": t.goal, "owner_principal_id": t.owner_principal_id,
         "review_policy": dict(t.review_policy), "verify": dict(t.verify),
         "delivery": dict(t.delivery), "created_at_ms": t.created_at_ms,
         "updated_at_ms": t.updated_at_ms, "after": list(t.after)}
    for k in _OPT_STR:
        v = getattr(t, k)
        if v is not None:
            d[k] = v
    return d


def _reject_unknown(d, keys, name):
    if not isinstance(d, dict):
        raise _invalid(f"{name} 须对象 dict，得到 {type(d).__name__}")
    unknown = sorted(set(d) - keys)
    if unknown:
        raise _invalid(f"{name} 未知键: {unknown}")


def _opt_str(value, name):
    if value is None or isinstance(value, str):
        return value
    raise _invalid(f"{name} 须 str 或缺省")


def _norm_execution_values(value):
    """execution.model/project_dir/harness 值校验——创建/更新共用单源
    （Req: F329：update 执行面不再绕过创建面校验）。"""
    model = _opt_str(value.get("model"), "execution.model")
    if model is not None and not _MODEL_RE.fullmatch(model):
        raise _invalid("model 须 provider/model 形")
    project_dir = _opt_str(value.get("project_dir"), "execution.project_dir")
    if project_dir is not None and not os.path.isabs(project_dir):
        raise _invalid("project_dir 须绝对路径")
    harness = _opt_str(value.get("harness"), "execution.harness")
    if harness is not None and harness not in _HARNESSES:
        raise _invalid(f"harness 须 opencode/dsh/pi，得到 {harness!r}")
    return model, project_dir, harness


class TaskProjection:
    """v4 list 投影（Req: F328）：统一 classification 单源；summary/
    detail/board/diagnostic 四视图共用。终态分类恒 None。"""

    @staticmethod
    def classification(row, now_ms=None):
        s = row["state"]
        if s in _TERMINAL:
            return None
        if s == "done":
            return "queued"
        if s in ("blocked", "verify_failed"):
            return "attention"
        if s == "todo":
            return "ready"
        if s == "dispatched":
            return "dispatched"
        # running/reopened：updated 超 20min 视为 stalled（时钟注入可测）
        if now_ms is not None \
                and now_ms - (row.get("updated_at_ms") or 0) > _STALE_MS:
            return "stalled"
        return "fresh"

    @staticmethod
    def summary(row):
        return {"id": row["id"], "state": row["state"], "title": row["title"],
                "owner_principal_id": row["owner_principal_id"],
                "assignee_principal_id": row.get("assignee_principal_id"),
                "created_at_ms": row.get("created_at_ms", 0),
                "updated_at_ms": row.get("updated_at_ms", 0),
                "project_dir": row.get("project_dir"), "model": row.get("model"),
                "delivery": row.get("delivery"), "waiting_on": None}

    @staticmethod
    def detail(row, now_ms=None):
        fill = {"after": (), "review_policy": _DEFAULT_REVIEW, "verify": {},
                "delivery": {}}
        out = {}
        for f in dataclasses.fields(TaskResource):
            v = row.get(f.name)
            if v is None:
                v = fill.get(f.name, v)
            out[f.name] = list(v) if f.name == "after" else (
                dict(v) if isinstance(v, dict) else v)
        out["completion_result"] = None  # v4 无门面，不虚构
        out["classification"] = TaskProjection.classification(row, now_ms)
        return out

    @staticmethod
    def diagnostic(row, now_ms):
        return {**TaskProjection.summary(row),
                "classification": TaskProjection.classification(row, now_ms),
                "age_seconds": max(0, (now_ms
                                       - (row.get("created_at_ms") or 0))
                                   // 1000),
                "env_active_seconds_ago": None}  # v4 无 env 面

    @staticmethod
    def board_summary(rows, now_ms=None):
        buckets = {k: [] for k in _BUCKETS}
        counts = {}
        for r in sorted(rows, key=lambda r: r["id"]):
            for name, states in _BUCKETS.items():
                if r["state"] in states:
                    buckets[name].append(r["id"])
                    break
            counts[r["state"]] = counts.get(r["state"], 0) + 1
        return {"buckets": buckets, "counts": counts,
                "forest": TaskProjection.forest(rows)}

    @staticmethod
    def forest(rows):
        """parent_task_id 森林（缺父/父不在可见集→根；id 排序稳定）。"""
        nodes = {r["id"]: {"id": r["id"], "children": []}
                 for r in sorted(rows, key=lambda r: r["id"])}
        roots = []
        for r in sorted(rows, key=lambda r: r["id"]):
            p = r.get("parent_task_id")
            (roots if p not in nodes else nodes[p]["children"]).append(
                nodes[r["id"]])
        return roots


class TaskService:
    """task 创建/读取/更新/内部派发入口（公开写经 OperationService）。"""

    def __init__(self, store: TaskStore, operations: OperationService, *,
                 clock=None, worker_busy: WorkerBusy | None = None,
                 gate_state: GateState | None = None):
        self._store = store
        self._operations = operations
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._worker_busy = worker_busy or (lambda task: False)
        self._gate_state = gate_state or (lambda task_id: False)

    # ---- 共用小闸 ----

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
        if isinstance(expected_version, bool) \
                or not isinstance(expected_version, int):
            raise _invalid("expected_version 须 int（bool 拒）")
        return expected_version

    def _visibility(self, role, actor, row):
        """单任务可见闸：root 全量；dispatcher own＋after/parent 后代；
        worker assignee=self 或直接 own；否则 unauthorized。"""
        if role is Role.ROOT:
            return
        if role is Role.DISPATCHER:
            if row["owner_principal_id"] == actor \
                    or row["id"] in self._dispatch_visible(actor)[0]:
                return
        elif row.get("assignee_principal_id") == actor \
                or row["owner_principal_id"] == actor:
            return
        raise ApiError(code="unauthorized",
                       message=f"task {row['id']} 对 {actor} 不可见")

    def _dispatch_visible(self, actor):
        """dispatcher 可见 id 集：own ＋ parent/after 后代闭包。"""
        rows = self._store.tasks_v4_all()
        vis = {r["id"] for r in rows if r["owner_principal_id"] == actor}
        changed = True
        while changed:
            changed = False
            for r in rows:
                if r["id"] in vis:
                    continue
                if r.get("parent_task_id") in vis \
                        or set(r.get("after") or ()) & vis:
                    vis.add(r["id"])
                    changed = True
        return vis, rows

    # ---- 创建（Req: F328 创建规则） ----

    def create(self, actor_principal_id, actor_role, spec: TaskCreateSpec,
               operation_id) -> TaskResource:
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        if not isinstance(spec, TaskCreateSpec):
            raise _invalid("spec 须 TaskCreateSpec")
        goal = spec.goal
        if not isinstance(goal, str) or not goal.strip():
            raise _invalid("goal 须非空 str")
        title = spec.title
        if not isinstance(title, str):
            raise _invalid("title 须 str")
        if not title:
            title = goal.split("\n", 1)[0][:40]
        group = self._norm_group(spec.group)
        _reject_unknown(spec.execution, _EXECUTION_KEYS, "execution")
        _reject_unknown(spec.verify, _VERIFY_KEYS, "verify")
        _reject_unknown(spec.delivery, _DELIVERY_KEYS, "delivery")
        model, project_dir, harness = _norm_execution_values(spec.execution)
        parent_id = _opt_str(spec.execution.get("parent_task_id"),
                             "execution.parent_task_id")
        verify = self._norm_verify(spec.verify)
        delivery = self._norm_delivery(spec.delivery)
        rows = {r["id"]: data_to_resource(r)
                for r in self._store.tasks_v4_all()}
        if role is Role.WORKER:
            if not parent_id:
                raise ApiError(code="unauthorized",
                               message="worker 不可独立创建顶层任务")
            parent = rows.get(parent_id)
            if parent is None:
                raise ApiError(code="not_found",
                               message=f"父任务不存在: {parent_id}")
            for k in _WORKER_COVER_EXEC:
                if k in spec.execution:
                    raise ApiError(code="unauthorized",
                                   message=f"worker 不可显式覆盖 {k}")
            if spec.group is not None:
                raise ApiError(code="unauthorized",
                               message="worker 不可显式覆盖 group")
            if spec.delivery:
                raise ApiError(code="unauthorized",
                               message="worker 不可显式覆盖 delivery")
            for k in _WORKER_COVER_VERIFY:
                if k in spec.verify:
                    raise ApiError(code="unauthorized",
                                   message=f"worker 不可显式覆盖 verify.{k}")
            model = parent.model  # 继承：project_dir/target_branch/model/
            project_dir = parent.project_dir  # deliverable/verify_base_exempt/
            harness = parent.harness  # review_cmd/harness/group
            group = parent.group
            delivery = dict(parent.delivery) or {"deliverable": "managed"}
            inherited = parent.verify
            verify = {**{k: inherited[k]
                         for k in ("review_cmd", "verify_base_exempt")
                         if k in inherited}, **verify}
        elif parent_id and parent_id not in rows:
            raise ApiError(code="not_found",
                           message=f"父任务不存在: {parent_id}")
        req_raw = _opt_str(spec.execution.get("req_id"), "execution.req_id")
        req_id = self._resolve_req_id(req_raw, operation_id, rows.values())
        after = validate_after(None, spec.execution.get("after"), rows)
        payload = {"owner_principal_id": actor, "goal": goal, "title": title,
                   "group": group, "req_id": req_id, "after": list(after),
                   "parent_task_id": parent_id, "model": model,
                   "project_dir": project_dir, "harness": harness,
                   "verify": verify, "delivery": delivery}
        out = self._operations.execute(
            action="task_create", principal_id=actor,
            operation_id=operation_id, payload=payload, expected_version=None,
            current_version=lambda: None,
            mutate=lambda: self._create_mutate(payload, operation_id))
        return data_to_resource(out.result)

    @staticmethod
    def _norm_group(group):
        if group is None:
            return None
        if not isinstance(group, str):
            raise _invalid("group 须 str")
        g = group.strip()
        if not 1 <= len(g) <= 64:
            raise _invalid("group trim 后须 1..64 字符")
        return g

    @staticmethod
    def _norm_verify(vf):
        out = {}
        if "cmd" in vf:
            cmd = vf["cmd"]
            if not isinstance(cmd, str) or not cmd.strip():
                raise _invalid("verify.cmd 须非空 shell 串")
            out["cmd"] = cmd
        if "review_cmd" in vf:
            rc = vf["review_cmd"]
            if rc is not None \
                    and (not isinstance(rc, str) or not rc.strip()):
                raise _invalid("verify.review_cmd 须非空 str 或缺省")
            if rc is not None:
                out["review_cmd"] = rc
        if "verify_base_exempt" in vf:
            if not isinstance(vf["verify_base_exempt"], bool):
                raise _invalid("verify.verify_base_exempt 须 bool")
            out["verify_base_exempt"] = vf["verify_base_exempt"]
        if "timeout_ms" in vf:
            t = vf["timeout_ms"]
            if isinstance(t, bool) or not isinstance(t, int) or t < 1:
                raise _invalid("verify.timeout_ms 须 int ≥1（bool 拒）")
            out["timeout_ms"] = t
        return out

    @staticmethod
    def _norm_delivery(dl):
        out = {"deliverable": "managed"}
        if dl.get("deliverable") is not None:
            if dl["deliverable"] not in _DELIVERABLES:
                raise _invalid("deliverable 须 managed/external_branch/"
                               "out_of_band")
            out["deliverable"] = dl["deliverable"]
        tb = dl.get("target_branch")
        if tb is not None:
            if not isinstance(tb, str) or not tb.strip():
                raise _invalid("delivery.target_branch 须非空 str")
            out["target_branch"] = tb
        return out

    @staticmethod
    def _resolve_req_id(req_raw, operation_id, rows):
        r"""显式 ^F\d+$ 查重；auto 分配下一号并以 create_operation_id 锚点
        复用既有 req_id（重放 canonical 稳定）；坏格式 invalid_argument。"""
        if req_raw is None:
            return None
        if req_raw == "auto":
            anchor = next((r for r in rows
                           if r.create_operation_id == operation_id
                           and r.req_id), None)
            if anchor is not None:
                return anchor.req_id
            nums = [int(m.group(0)[1:]) for r in rows
                    if (m := _REQ_ID_RE.fullmatch(r.req_id or ""))]
            return f"F{max(nums, default=0) + 1}"
        if not _REQ_ID_RE.fullmatch(req_raw):
            raise _invalid(f"req_id 须 ^F\\d+$ 或 auto，得到 {req_raw!r}")
        if any(r.req_id == req_raw and r.create_operation_id != operation_id
               for r in rows):  # 排除自锚任务——同 operation 重放须可重建载荷
            raise ApiError(code="conflict",
                           message=f"req_id 已被占用: {req_raw}")
        return req_raw

    def _create_mutate(self, payload, operation_id):
        rows = self._store.tasks_v4_all()
        cand = payload["req_id"]
        if cand is not None and any(
                r.get("req_id") == cand
                and r.get("create_operation_id") != operation_id
                for r in rows):
            raise _Fail(ApiError(code="conflict",
                        message=f"req_id 已被占用: {cand}（UoW 复查；"
                                "调用方须用 auto 重试，禁止双发）"))
        new_id = "ag-" + secrets.token_hex(6)
        if self._store.get_task_v4(new_id) is not None:  # 撞既有 fail-closed
            raise _Fail(ApiError(code="conflict",
                                 message=f"task id 撞既有任务: {new_id}"))
        now = self._clock()
        d = {"id": new_id, "version": 0, "state": "todo",
             "title": payload["title"], "goal": payload["goal"],
             "owner_principal_id": payload["owner_principal_id"],
             "review_policy": dict(_DEFAULT_REVIEW),
             "verify": payload["verify"], "delivery": payload["delivery"],
             "created_at_ms": now, "updated_at_ms": now,
             "after": payload["after"],
             "create_operation_id": operation_id}
        for k in ("group", "model", "project_dir", "harness", "req_id",
                  "parent_task_id"):
            if payload.get(k) is not None:
                d[k] = payload[k]
        return self._store.put_task_v4(d)

    # ---- 读取（Req: F328 ownership 三级） ----

    def get(self, actor_principal_id, actor_role, task_id) -> TaskResource:
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        self._visibility(role, actor, row)
        return data_to_resource(row)

    def list(self, actor_principal_id, actor_role, *, view="summary",
             fields=None, repo=None) -> dict:
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        if view not in ("summary", "detail", "board", "diagnostic"):
            raise _invalid(f"未知 view: {view!r}")
        if role is Role.ROOT:
            rows = self._store.tasks_v4_all()
        elif role is Role.DISPATCHER:
            vis, rows = self._dispatch_visible(actor)
            rows = [r for r in rows if r["id"] in vis]
        else:
            rows = [r for r in self._store.tasks_v4_all()
                    if r.get("assignee_principal_id") == actor
                    or r["owner_principal_id"] == actor]
        if repo is not None:
            if not isinstance(repo, str):
                raise _invalid("repo 须 str")
            rows = [r for r in rows if r.get("project_dir") == repo]
        rows = sorted(rows, key=lambda r: r["id"])
        now = self._clock()
        build = {"summary": TaskProjection.summary,
                 "detail": lambda r: TaskProjection.detail(r, now),
                 "diagnostic": lambda r: TaskProjection.diagnostic(r, now)}
        items = [build[view](r) for r in rows] if view != "board" else \
            [TaskProjection.summary(r) for r in rows]
        if fields is not None:
            if not isinstance(fields, (list, tuple)) \
                    or not all(isinstance(f, str) for f in fields):
                raise _invalid("fields 须 str 序列")
            items = [{k: v for k, v in item.items() if k in fields}
                     for item in items]
        if view == "board":
            return {"tasks": items, "result": {"summary":
                    TaskProjection.board_summary(rows, now)}}
        return {"tasks": items}

    # ---- 更新（Req: F328 读/更新规则） ----

    def update(self, actor_principal_id, actor_role, task_id, patch,
               expected_version, operation_id) -> TaskResource:
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        self._visibility(role, actor, row)
        if not isinstance(patch, dict) or not patch:
            raise _invalid("patch 须非空 dict")
        state = TaskState(row["state"])
        applied = {}
        for name, value in patch.items():
            if not isinstance(name, str):
                raise _invalid("patch 键须 str")
            if role is Role.WORKER and name in _WORKER_UPDATE_DENIED:
                raise ApiError(code="unauthorized",
                               message=f"worker 不可更新 {name}")
            if role is Role.WORKER and name == "execution" \
                    and isinstance(value, dict) \
                    and (_WORKER_EXEC_DENY & set(value)):
                # 权限闸先于值校验（F329）：worker 覆盖 model/project_dir
                # 恒 unauthorized，即便值本身非法
                raise ApiError(code="unauthorized",
                               message="worker 不可显式覆盖 execution."
                                       "model/project_dir")
            if not can_update_field(name, state, in_gate=False):
                raise _invalid(f"字段不可更新@{state.value}: {name}")
            applied[name] = self._norm_update_value(name, value)
        if "after" in applied:  # 重跑环检测
            res = {r["id"]: data_to_resource(r)
                   for r in self._store.tasks_v4_all()}
            applied["after"] = validate_after(task_id, applied["after"], res)
        wire = {k: (list(v) if k == "after" else v)
                for k, v in applied.items()}
        out = self._operations.execute(
            action="task_update", principal_id=actor,
            operation_id=operation_id,
            payload={"task_id": task_id, "patch": wire},
            expected_version=expected_version,
            current_version=lambda: self._store.get_task_v4(task_id)
            ["version"],
            mutate=lambda: self._update_mutate(task_id, applied))
        return data_to_resource(out.result)

    def _norm_update_value(self, name, value):
        if name in ("execution", "verify", "delivery"):
            keys = {"execution": _EXECUTION_KEYS, "verify": _VERIFY_KEYS,
                    "delivery": _DELIVERY_KEYS}[name]
            _reject_unknown(value, keys, name)
            if name == "verify":
                return self._norm_verify(value)
            if name == "delivery":
                return self._norm_delivery(value)
            if "req_id" in value:  # req_id 创建面锚定，不可整体换 execution 改
                raise _invalid("req_id 不可经 execution 更新")
            for k in ("harness", "parent_task_id"):  # 恒不可变（F329）：
                if k in value:  # 出现即拒，不查值、不查存在性
                    raise _invalid(f"execution.{k} 恒不可变")
            model, project_dir, _ = _norm_execution_values(value)
            return {k: v for k, v in (("model", model),
                                      ("project_dir", project_dir))
                    if v is not None}
        if name in ("title", "goal"):
            if not isinstance(value, str):
                raise _invalid(f"{name} 须 str")
            if name == "goal" and not value.strip():
                raise _invalid("goal 须非空 str")
            return value
        if name == "group":
            if value is None:  # 仅 update 面拒显式 null（创建面缺省合法）
                raise _invalid("group 不可显式置 null")
            return self._norm_group(value)
        if name == "verify.cmd":
            if not isinstance(value, str) or not value.strip():
                raise _invalid("verify.cmd 须非空 shell 串")
            return value
        if name == "verify.timeout_ms":
            if isinstance(value, bool) or not isinstance(value, int) \
                    or value < 1:
                raise _invalid("verify.timeout_ms 须 int ≥1（bool 拒）")
            return value
        if name == "review_cmd":
            if value is not None \
                    and (not isinstance(value, str) or not value.strip()):
                raise _invalid("review_cmd 须非空 str 或 null")
            return value
        return value  # after 留待 validate_after 归一

    def _update_mutate(self, task_id, applied):
        row = self._store.get_task_v4(task_id)
        for name, value in applied.items():
            if name == "verify.cmd":
                row.setdefault("verify", {})["cmd"] = value
            elif name == "verify.timeout_ms":
                row.setdefault("verify", {})["timeout_ms"] = value
            elif name == "review_cmd":  # v3 review_cmd 的 v4 落点＝verify dict
                if value is None:
                    (row.get("verify") or {}).pop("review_cmd", None)
                else:
                    row.setdefault("verify", {})["review_cmd"] = value
            elif name == "after":
                row["after"] = list(value)
            elif name == "execution":  # store 无 execution 键：映射扁平字段
                for k in ("model", "project_dir"):
                    if value.get(k) is not None:
                        row[k] = value[k]
            else:
                row[name] = value
        row["updated_at_ms"] = self._clock()
        row["version"] = 0  # 版本由 store 派号（＝旧版本+1）
        return self._store.put_task_v4(row)

    # ---- 内部派发（Req: F328） ----

    def assign_for_dispatch(self, task_id, worker_principal_id,
                            expected_version) -> TaskResource:
        worker = self._seg(worker_principal_id, "worker_principal_id")
        self._int_version(expected_version)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        if self._store.get_principal(worker) is None:
            raise ApiError(code="not_found",
                           message=f"worker principal 不存在: {worker}")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        payload = {"task_id": task_id, "worker_principal_id": worker}
        # 语义 operation_id＝dispatch:{task_id}:{expected_version}；store
        # ident 段禁 ':'（单射不变量），落键以 '_' 派生（principal=root＋
        # action 固定，无碰撞面）。
        op_key = f"dispatch_{task_id}_{expected_version}"
        pre = self._operations.replay(action="task_dispatch",
                                      principal_id="root",
                                      operation_id=op_key, payload=payload,
                                      expected_version=expected_version)
        if pre is not None:  # 同键重放：现态已 dispatched 不算业务拒
            return data_to_resource(pre.result)
        try:
            out = self._operations.execute(
                action="task_dispatch", principal_id="root",
                operation_id=op_key, payload=payload,
                expected_version=expected_version,
                current_version=lambda: self._store.get_task_v4(task_id)
                ["version"],
                mutate=lambda: self._assign_mutate(task_id, worker))
        except _Fail as f:  # todo/blocked 闸在 mutate 内（版本闸先行）
            raise f.err from None
        return data_to_resource(out.result)

    def _assign_mutate(self, task_id, worker):
        row = self._store.get_task_v4(task_id)
        try:
            updated = transition_task(data_to_resource(row),
                                      TaskState.DISPATCHED, self._clock())
        except ApiError as err:  # 状态已在窗内漂移（CAS 失守面，fail-closed）
            raise _Fail(err) from None
        d = resource_to_data(updated)
        d["assignee_principal_id"] = worker
        return self._store.put_task_v4(d)

    # ---- 显式 start/cancel（Req: F330）----
    # 次序：权限闸→状态预读（幂等/state_conflict/busy 拒）→execute（CAS＋落账）

    def start(self, actor_principal_id, actor_role, task_id, expected_version,
              operation_id) -> TaskResource:
        """assignee worker 开工：三起始态→running；running 幂等（预读
        返回当前 resource 不增版）；其余态 state_conflict 零副作用。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        if role is not Role.WORKER \
                or row.get("assignee_principal_id") != actor:
            raise ApiError(code="unauthorized",
                           message=f"task {task_id} 仅派任 worker 可开工")
        task = data_to_resource(row)
        if task.state is TaskState.RUNNING:  # 同目标幂等：不增版零记录
            return task
        if task.state not in (TaskState.DISPATCHED, TaskState.VERIFY_FAILED,
                              TaskState.REOPENED):
            raise ApiError(code="state_conflict",
                           message=f"start 非法起始态: {task.state.value}",
                           details={"version": task.version,
                                    "from": task.state.value,
                                    "to": TaskState.RUNNING.value})
        try:
            out = self._operations.execute(
                action="task_start", principal_id=actor,
                operation_id=operation_id, payload={"task_id": task_id},
                expected_version=expected_version,
                current_version=lambda: self._store.get_task_v4(task_id)
                ["version"],
                mutate=lambda: self._start_mutate(task_id))
        except _Fail as f:  # 状态窗内漂移（CAS 失守面）：壳转真 ApiError
            raise f.err from None
        return data_to_resource(out.result)

    def _start_mutate(self, task_id):
        row = self._store.get_task_v4(task_id)
        try:  # UoW 复核目标态（窗内漂移 fail-closed，同 assign 口径）
            updated = transition_task(data_to_resource(row), TaskState.RUNNING,
                                      self._clock())
        except ApiError as err:
            raise _Fail(err) from None
        return self._store.put_task_v4(resource_to_data(updated))

    def cancel(self, actor_principal_id, actor_role, task_id, expected_version,
               operation_id, force=False,
               cancel_reason: str | None = None) -> TaskResource:
        """root/owner 取消：非终态→cancelled（busy 闸 force 可破，forced
        经 operation payload 入账）；done 门内 queued（replace 直构不走
        transition）；merged/closed 拒；cancelled/queued 幂等不增版。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        if not isinstance(force, bool):
            raise _invalid("force 须 bool")
        if cancel_reason is not None and not isinstance(cancel_reason, str):
            raise _invalid("cancel_reason 须 str 或缺省")
        if not isinstance(task_id, str) or not task_id:
            raise _invalid("task_id 须非空 str")
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise ApiError(code="not_found", message=f"task 不存在: {task_id}")
        if role is not Role.ROOT and row["owner_principal_id"] != actor:
            raise ApiError(code="unauthorized",
                           message=f"task {task_id} 仅 root/owner 可取消")
        task = data_to_resource(row)
        queued = task.state is TaskState.DONE and self._gate_state(task_id)
        if queued:  # 门内：排队面不打断 worker——busy 闸不适用，force 无关
            if task.cancel_state == "queued":  # 重复 queued 幂等不重写
                return task
        else:
            if task.state is TaskState.CANCELLED:  # 目标态幂等不增版
                return task
            if task.state in (TaskState.MERGED, TaskState.CLOSED):
                raise ApiError(code="state_conflict",
                               message=f"终态 {task.state.value} 不可取消",
                               details={"version": task.version,
                                        "from": task.state.value})
            if self._worker_busy(task) and not force:
                raise ApiError(code="state_conflict",
                               message="worker 忙，拒绝取消（可 force）",
                               details={"reason": "worker_busy"})
        # force/cancel_reason 入 canonical payload＝forced 审计账
        payload = {"task_id": task_id, "force": force,
                   "cancel_reason": cancel_reason}
        try:
            out = self._operations.execute(
                action="task_cancel", principal_id=actor,
                operation_id=operation_id, payload=payload,
                expected_version=expected_version,
                current_version=lambda: self._store.get_task_v4(task_id)
                ["version"],
                mutate=lambda: self._cancel_mutate(task_id, cancel_reason))
        except _Fail as f:  # 状态窗内漂移（CAS 失守面）：壳转真 ApiError
            raise f.err from None
        return data_to_resource(out.result)

    def _cancel_mutate(self, task_id, cancel_reason):
        row = self._store.get_task_v4(task_id)
        task = data_to_resource(row)
        now = self._clock()
        if task.state is TaskState.DONE and self._gate_state(task_id):
            # 门内不迁移：queued 直构（禁走 transition_task/_TRANSITIONS）
            if task.cancel_state == "queued":
                raise _Fail(ApiError(
                    code="state_conflict", message="cancel_state 已 queued",
                    details={"version": task.version}))
            updated = dataclasses.replace(task, cancel_state="queued",
                                          cancel_reason=cancel_reason,
                                          version=task.version + 1,
                                          updated_at_ms=now)
        else:
            try:  # UoW 复核目标态；结算清 queued 面、reason 缺席保留旧值
                updated = dataclasses.replace(
                    transition_task(task, TaskState.CANCELLED, now),
                    cancel_reason=cancel_reason
                    if cancel_reason is not None else task.cancel_reason,
                    cancel_state=None)
            except ApiError as err:
                raise _Fail(err) from None
        return self._store.put_task_v4(resource_to_data(updated))
