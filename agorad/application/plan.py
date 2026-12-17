"""agorad.application.plan — Plan 转换/校验/服务（Req: F366/F367/F368）。

F366 四转换纯函数不变；F367 三公开纯 helper（validate_plan_content
＝schema/DAG/normalize 唯一单源、validate_only、plan_content_hash）与
PlanService create/get/list/update/archive；F368 增 apply（原子幂等，
identity=(plan_id,plan_version,content_hash)＋确定性 Kahn＋strict
after 闭包，task 经 PlanTasks.create_in_uow 同一 plan_apply UoW 内建）
与 update 重放顺序修复（replay 先于 archived 拒）。公开写全走
OperationService：幂等 canonical＋版本 CAS＋UoW 内 _Fail 壳复核权限/
state/version，漂移回滚零账。store/tasks Protocol 注入禁具体类。规则
全录 docs/reqs/entries/F367.md 与 F368.md。
"""
import copy
import dataclasses
import hashlib
import heapq
import json
import re
import secrets
import time
from typing import Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.model import Role, TaskCreateSpec
from agorad.model.plan import Plan, PlanApplication, PlanState, derive_plan_state

__all__ = ["PlanService", "PlanStore", "application_to_data",
           "data_to_application", "data_to_plan", "plan_content_hash",
           "plan_to_data", "validate_only", "validate_plan_content"]

_TOP_KEYS = ("tasks", "goals", "relations", "regress", "notes")
_TASK_KEYS = frozenset(("label", "goal", "title", "execution", "verify",
                        "delivery", "group"))
_TASK_PATHS_KEYS = _TASK_KEYS | {"paths"}  # paths 可选（Req: F401 波次分类）
_REL_KEYS = {"after": frozenset(("type", "from", "to")),
             "serial": frozenset(("type", "tasks")),
             "independent": frozenset(("type", "tasks"))}
_REL_REASON = frozenset(("reason",))  # reason 可选（Req: F401）
_RE_LABEL = re.compile(r"[A-Za-z0-9_-]+\Z")
_RE_PLAN_TOKEN = re.compile(r"pl-[0-9a-f]{16}\Z")  # 分页 token＝末 id


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class _Fail(Exception):
    """mutate 内拒绝壳：frozen ApiError 不可穿 contextlib CM（同 task）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class PlanStore(Protocol):
    """plan 持久化最小面（真实存储同形子集，实例注入）。"""

    def uow(self): ...
    def get_plan_v4(self, plan_id): ...
    def plans_v4_all(self): ...
    def put_plan_v4(self, data) -> dict: ...
    def plan_applications_v4_all(self): ...
    def put_plan_application_v4(self, data) -> dict: ...


@runtime_checkable
class PlanTasks(Protocol):
    """task 面注入（Req: F368 真实签名）：apply 经 create_in_uow 在
    同一 plan_apply UoW 内建 task（嵌套调用不开新 UoW、不写
    OperationRecord）；prepare_create 为创建载荷纯校验单源。"""

    def prepare_create(self, actor, role, spec, operation_id) -> dict: ...
    def create_in_uow(self, actor, role, spec, operation_id): ...


# ---- F366 转换纯函数（原样保留）----


def plan_to_data(p: Plan) -> dict:
    """Plan → store dict（version=0 待 store 派号；state 取 value）。"""
    d = dataclasses.asdict(p)
    d["state"] = p.state.value
    d["version"] = 0
    return d


def data_to_plan(d: dict) -> Plan:
    """store dict → Plan（缺键/错型/未知 state 值一律折 ApiError）。"""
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
    """PlanApplication → store dict（对象头 version 恒 1 归 store）。"""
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


# ---- F367 纯 helper：content schema/DAG/normalize/only/hash ----


def _label(value, seen, ns):
    """label 闸：[A-Za-z0-9_-]+ 且 ns 命名空间内唯一。"""
    if not isinstance(value, str) or not _RE_LABEL.fullmatch(value):
        raise _invalid(f"{ns} label 非法: {value!r}")
    if value in seen:
        raise _invalid(f"{ns} label 重复: {value}")
    seen.add(value)


def _str_key(it, key):
    if not isinstance(it[key], str):
        raise _invalid(f"{key} 须 str: {it[key]!r}")


def _tasks(items):
    seen = set()
    out = []
    for it in items:
        keys = set(it) if isinstance(it, dict) else None
        if keys is None or not (_TASK_KEYS <= keys <= _TASK_PATHS_KEYS):
            raise _invalid("tasks item 恰七键 label/goal/title/execution/"
                           "verify/delivery/group（＋可选 paths）")
        _label(it["label"], seen, "task")
        for key in ("goal", "title", "group"):
            _str_key(it, key)  # 自由 str，不与 goals label 交叉解析
        for key in ("execution", "verify", "delivery"):
            if not isinstance(it[key], dict):
                raise _invalid(f"tasks.{it['label']}.{key} 须 dict"
                               "（逐任务深校验归 apply）")
        if "paths" in it and (not isinstance(it["paths"], list)
                              or not all(isinstance(x, str)
                                         for x in it["paths"])):
            raise _invalid(f"tasks.{it['label']}.paths 须 list[str]")
        out.append(copy.deepcopy(it))
    return out


def _goals(items):
    seen = set()
    out = []
    for it in items:
        if not isinstance(it, dict) or set(it) != {"label", "text"}:
            raise _invalid("goals item 恰两键 label/text")
        _label(it["label"], seen, "goal")
        _str_key(it, "text")
        out.append(copy.deepcopy(it))
    return out


def _acyclic(edges):
    """after 边环检测（Kahn）；serial/independent 不建边不参与环。"""
    indeg, adj = {}, {}
    for f, t in edges:
        adj.setdefault(f, []).append(t)
        indeg[t] = indeg.get(t, 0) + 1
        indeg.setdefault(f, indeg.get(f, 0))
    stack = [n for n, d in indeg.items() if d == 0]
    seen = 0
    while stack:
        n = stack.pop()
        seen += 1
        for m in adj.get(n, ()):
            indeg[m] -= 1
            if indeg[m] == 0:
                stack.append(m)
    if seen != len(indeg):
        raise _invalid("after 边成环")


def _relations(items, labels):
    edges, out = [], []
    for it in items:
        if not isinstance(it, dict):
            raise _invalid("relations item 须 dict")
        rtype = it.get("type")
        if not isinstance(rtype, str) or rtype not in _REL_KEYS:
            # 先 type 闸：JSON 可产 []/{}/1 等，dict membership 不可哈希
            # 值会裸 TypeError 穿 invalid_argument 单源（评审环 B 册）
            raise _invalid(f"relation type 非法: {rtype!r}"
                           f"（可选: {'|'.join(_REL_KEYS)}）")
        keys = set(it)
        if not (_REL_KEYS[rtype] <= keys <= _REL_KEYS[rtype] | _REL_REASON):
            raise _invalid(f"{rtype} 恰键 {sorted(_REL_KEYS[rtype])}"
                           "（＋可选 reason）")
        if "reason" in it and not isinstance(it["reason"], str):
            raise _invalid(f"{rtype}.reason 须 str: {it['reason']!r}")
        if rtype == "after":
            for ref in (it["from"], it["to"]):
                if not isinstance(ref, str) or ref not in labels:
                    raise _invalid(f"after 引用未知 task: {ref!r}")
            if it["from"] == it["to"]:
                raise _invalid("after from/to 须互异")
            edge = (it["from"], it["to"])
            if edge in edges:
                raise _invalid(f"after 重复边: {edge[0]}->{edge[1]}")
            edges.append(edge)
        else:  # serial/independent：至少 2 互异已知 label，与 after
            # 矛盾不额外拒；序列内次序保留（次序语义）
            seq = it["tasks"]
            if (not isinstance(seq, list)
                    or not all(isinstance(x, str) for x in seq)):
                raise _invalid(f"{rtype}.tasks 须 list[str]")
            if len(set(seq)) != len(seq) or len(seq) < 2:
                raise _invalid(f"{rtype}.tasks 须至少 2 个互异 label")
            for ref in seq:
                if ref not in labels:
                    raise _invalid(f"{rtype} 引用未知 task: {ref!r}")
        out.append({k: (list(v) if isinstance(v, list) else v)
                    for k, v in it.items()})
    _acyclic(edges)
    return out


def _regress(items, labels):
    seen, out = set(), []
    for it in items:
        if not isinstance(it, dict) or set(it) != {"label", "task"}:
            raise _invalid("regress item 恰两键 label/task")
        _label(it["label"], seen, "regress")
        if not isinstance(it["task"], str) or it["task"] not in labels:
            raise _invalid(f"regress.task 引用未知 task: {it['task']!r}")
        out.append(copy.deepcopy(it))
    return out


def _notes(items):
    out = []
    for it in items:
        if not isinstance(it, dict) or set(it) != {"type", "text"}:
            raise _invalid("notes item 恰两键 type/text")
        if not isinstance(it["type"], str) or not it["type"]:
            raise _invalid(f"notes.type 须非空 str: {it['type']!r}")
        _str_key(it, "text")
        out.append(copy.deepcopy(it))
    return out


def validate_plan_content(content) -> dict:
    """content 校验＋normalize（Req: F367 唯一单源：hash/apply 共用）。
    恰五键且均 list；label 三命名空间各自唯一且 [A-Za-z0-9_-]+；引用
    全解析到 task label；after 自环/重复边/环拒；返回 normalized（顶
    层五列表规范化排序，深拷贝与输入隔离）。"""
    try:
        return _validate_plan_content(content)
    except RecursionError as exc:  # 深嵌套 deepcopy/dumps 栈耗尽折单源
        raise _invalid(f"content 嵌套过深: {exc}") from exc


def _validate_plan_content(content) -> dict:
    if not isinstance(content, dict):
        raise _invalid("content 须 dict")
    if set(content) != set(_TOP_KEYS):
        raise _invalid("content 恰五键 tasks/goals/relations/regress/notes")
    for key in _TOP_KEYS:
        if not isinstance(content[key], list):
            raise _invalid(f"content.{key} 须 list")
    tasks = _tasks(content["tasks"])
    labels = {t["label"] for t in tasks}
    normalized = {
        "tasks": sorted(tasks, key=lambda t: t["label"]),
        "goals": sorted(_goals(content["goals"]), key=lambda g: g["label"]),
        "relations": sorted(_relations(content["relations"], labels),
                            key=lambda r: json.dumps(r, sort_keys=True,
                                                     ensure_ascii=False)),
        "regress": sorted(_regress(content["regress"], labels),
                          key=lambda r: r["label"]),
        "notes": sorted(_notes(content["notes"]),
                        key=lambda n: (n["type"], n["text"])),
    }
    try:  # JSON 往返预闸（store 同闸前置）：dumps 容 tuple 折 array，
        # 故加 loads 比对；set/NaN 直接拒
        raw = json.dumps(normalized, ensure_ascii=False, allow_nan=False)
        if json.loads(raw) != normalized:
            raise ValueError("content 须 JSON 往返不变")
    except (TypeError, ValueError) as exc:
        raise _invalid(f"content 含非 JSON 值: {exc}") from exc
    return normalized


def validate_only(content, only) -> list:
    """only 校验：规范化排序去重、非空、label 均存在，返回 sorted
    labels；依赖闭包/已 apply 豁免判断归 Task3。"""
    labels = {t["label"] for t in validate_plan_content(content)["tasks"]}
    if not isinstance(only, list) or not only:
        raise _invalid("only 须非空 list[str]")
    for ref in only:
        if not isinstance(ref, str):
            raise _invalid(f"only 须 list[str]: {ref!r}")
        if ref not in labels:
            raise _invalid(f"only 引用未知 task: {ref!r}")
    return sorted(set(only))


def plan_content_hash(content, scope) -> str:
    """content hash（单源）：normalize＋sorted scope canonical 序列化
    取 sha256，小写 64 hex。"""
    if (not isinstance(scope, list)
            or not all(isinstance(x, str) for x in scope)):
        raise _invalid("scope 须 list[str]")
    payload = json.dumps({"content": validate_plan_content(content),
                          "scope": sorted(scope)},
                         sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---- F368 纯 helper：合并前驱/strict 闭包/确定性 Kahn ----


def _pred_map(normalized) -> dict:
    """每 label 合并前驱：relations.after 入边 ∪ execution.after 引用
    （同源 union 去重）；合并入度 >1、execution.after 非 str/未知
    label/自引用直接 invalid_argument（Req: F368 零 operation 拒）。
    返回 label → 唯一前驱 label（无前驱缺席）。"""
    labels = {t["label"] for t in normalized["tasks"]}
    pred = {}
    for r in normalized["relations"]:
        if r["type"] == "after":
            pred.setdefault(r["to"], set()).add(r["from"])
    for t in normalized["tasks"]:
        ref = t["execution"].get("after")
        if ref is None:
            continue
        if not isinstance(ref, str):
            raise _invalid(f"tasks.{t['label']}.execution.after 须 str "
                           f"label 引用: {ref!r}")
        if ref not in labels:
            raise _invalid(f"tasks.{t['label']}.execution.after 引用未知 "
                           f"task: {ref!r}")
        if ref == t["label"]:
            raise _invalid(f"tasks.{t['label']}.execution.after 自引用")
        pred.setdefault(t["label"], set()).add(ref)
    out = {}
    for label, ps in pred.items():
        if len(ps) > 1:
            raise _invalid(f"{label} 合并 after 入度 >1: {sorted(ps)}")
        out[label] = next(iter(ps))
    return out


def _closure_guard(scope, pred) -> None:
    """strict after 闭包：scope 必须含全部 after 祖先（无已 apply
    豁免）；祖先链入环经 visited 终止后折闭包违反（fail-closed）。"""
    seen = set()
    stack = list(scope)
    while stack:
        p = pred.get(stack.pop())
        if p is not None and p not in seen:
            seen.add(p)
            stack.append(p)
    missing = sorted(seen - set(scope))
    if missing:
        raise _invalid(f"scope 缺 after 祖先（strict 闭包）: {missing}")


def _topo_order(scope, pred) -> list:
    """确定性 Kahn：scope 子图 ready 按 label 排序出队（heapq）；子图
    成环 invalid_argument。闭包闸已保证前驱 ∈ scope。"""
    succ = {l: [] for l in scope}
    indeg = {l: 0 for l in scope}
    for l in scope:
        p = pred.get(l)
        if p is not None:
            succ[p].append(l)
            indeg[l] += 1
    heap = [l for l in scope if indeg[l] == 0]
    heapq.heapify(heap)
    out = []
    while heap:
        l = heapq.heappop(heap)
        out.append(l)
        for m in succ[l]:
            indeg[m] -= 1
            if indeg[m] == 0:
                heapq.heappush(heap, m)
    if len(out) != len(scope):
        raise _invalid("scope 子图 after 成环")
    return out


# ---- F367/F368 PlanService：create/get/list/update/archive/apply ----


class PlanService:
    """plan 入口（公开写经 OperationService；apply 归 Task3）。存储
    state 仅 draft/archived：create/update 写 draft、archive 写
    archived；读态派生（0 映射 draft/非空真子集 partially_applied/
    全覆盖 applied，archived 短路）。"""

    def __init__(self, store: PlanStore, operations: OperationService, *,
                 tasks: PlanTasks = None, clock=None):
        self._store = store
        self._operations = operations
        self._tasks = tasks  # Task3 apply 首行断言非 None；本单只收不调
        self._clock = clock or (lambda: int(time.time() * 1000))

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

    def _execute(self, action, actor, operation_id, payload,
                 expected_version, current_version, mutate) -> dict:
        """公开写统一管道：同 op 重放返首结果；mutate 内拒绝壳转真
        ApiError（事务已回滚）。"""
        try:
            out = self._operations.execute(
                action=action, principal_id=actor,
                operation_id=operation_id, payload=payload,
                expected_version=expected_version,
                current_version=current_version, mutate=mutate)
        except _Fail as f:  # 窗内漂移（CAS 失守面）
            raise f.err from None
        return out.result

    @staticmethod
    def _new_plan_id():
        return "pl-" + secrets.token_hex(8)

    def _write_perm(self, actor, role, row):
        """写权限：root／owner dispatcher（create 传 row=None——creator
        即 actor）；worker/foreign dispatcher 拒。"""
        if role is Role.ROOT:
            return
        if role is Role.DISPATCHER and (
                row is None or row["created_by_principal_id"] == actor):
            return
        raise ApiError(code="unauthorized",
                       message="plan 仅 root/owner dispatcher 可操作")

    def _derived(self, row):
        """读态派生：archived 短路；否则当前 version 的 application
        task_map 键并集对照 task label 集。"""
        if row["state"] == PlanState.ARCHIVED.value:
            return {**row, "state": PlanState.ARCHIVED.value}
        tasks = row["content"].get("tasks")
        if not isinstance(tasks, list):
            # store 契约 content 仅查 dict（JSON 往返闸把守自由嵌套）：
            # 播种毒行走同款 fail-closed 折 ApiError（评审环 B 册 F-2）
            raise ApiError(code="invalid_argument",
                           message=f"plan {row['id']} 存储行 content "
                                   "形状不符")
        labels = {t["label"] for t in tasks if isinstance(t, dict)
                  and isinstance(t.get("label"), str)}
        mapped = set()
        for a in self._store.plan_applications_v4_all():
            if a["plan_id"] == row["id"] \
                    and a["plan_version"] == row["version"]:
                mapped.update(a["task_map"])
        return {**row, "state": derive_plan_state(labels, mapped).value}

    def create(self, actor_principal_id, actor_role, content,
               operation_id) -> dict:
        """建 draft plan：id 服务生成 pl-<16hex> 撞既有 fail-closed。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        validate_plan_content(content)  # 预读全量校验（零 operation）
        self._write_perm(actor, role, None)
        return self._execute(
            "plan_create", actor, operation_id, {"content": content},
            None, lambda: None,
            lambda: self._create_mutate(actor, role, content))

    def _create_mutate(self, actor, role, content):
        try:  # UoW 内重跑拒绝亦壳化（frozen ApiError 禁穿 CM，同 task）
            self._write_perm(actor, role, None)
            normalized = validate_plan_content(content)
        except ApiError as err:
            raise _Fail(err) from None
        new_id = self._new_plan_id()
        if self._store.get_plan_v4(new_id) is not None:  # 撞既有 fail-closed
            raise _Fail(ApiError(code="conflict",
                                 message=f"plan id 撞既有: {new_id}")) from None
        try:  # 模型不变量复核（clock 注入漂移等）：壳化防穿 CM
            now = self._clock()
            p = Plan(id=new_id, type="plan", version=0,
                     state=PlanState.DRAFT, content=normalized,
                     created_by_principal_id=actor, created_at_ms=now,
                     updated_at_ms=now, archived_at_ms=None)
        except ApiError as err:
            raise _Fail(err) from None
        return self._store.put_plan_v4(plan_to_data(p))

    def get(self, actor_principal_id, actor_role, plan_id, *,
            with_application=False) -> dict | None:
        """缺席/foreign dispatcher/worker 同形 null；owner/root 返派生。
        with_application（Req: F401 plan.get 专用）：当前 version 存在
        application 时附 application 读面（task_map/applied_at/operation_
        id）。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._seg(plan_id, "plan_id")
        row = self._store.get_plan_v4(plan_id)
        if row is None or not self._can_read(actor, role, row):
            return None
        row = self._derived(row)
        if with_application:
            app = self._application_view(plan_id, row["version"])
            if app is not None:
                row["application"] = app
        return row

    def _application_view(self, plan_id, version):
        """当前 version 的 application 读面（Req: F401）：label→task_id
        真源是 PlanApplication——task_map＝同 (plan_id,version) 各
        application 首写者胜并集（与 apply reuse 同口径），applied_at/
        operation_id 取最新一条（(created_at_ms,id) 序）。无 → None。"""
        apps = sorted((a for a in self._store.plan_applications_v4_all()
                       if a["plan_id"] == plan_id
                       and a["plan_version"] == version),
                      key=lambda a: (a["created_at_ms"], a["id"]))
        if not apps:
            return None
        task_map = {}
        for a in apps:
            for k, v in a["task_map"].items():
                task_map.setdefault(k, v)
        last = apps[-1]
        return {"task_map": task_map, "applied_at": last["created_at_ms"],
                "operation_id": last["operation_id"]}

    def _can_read(self, actor, role, row):
        if role is Role.ROOT:
            return True
        return role is Role.DISPATCHER \
            and row["created_by_principal_id"] == actor

    def list(self, actor_principal_id, actor_role, page_token=None,
             limit=20) -> dict:
        """root 全量/dispatcher 仅 own/worker 空页；id 升序 keyset 分页
        （page_token＝末 id，limit 1..50）；items state 为派生态。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise _invalid("limit 须 int 1..50（bool 拒）")
        if page_token is not None and (
                not isinstance(page_token, str)
                or not _RE_PLAN_TOKEN.fullmatch(page_token)):
            raise _invalid("page_token 须 pl-<16hex> 形末 id 串")
        if role is Role.WORKER:
            return {"items": [], "next_page_token": None}
        rows = self._store.plans_v4_all()
        if role is Role.DISPATCHER:
            rows = [r for r in rows
                    if r["created_by_principal_id"] == actor]
        if page_token is not None:  # keyset：严格排在 token id 之后
            rows = [r for r in rows if r["id"] > page_token]
        page = rows[:limit]
        return {"items": [self._derived(r) for r in page],
                "next_page_token":
                    page[-1]["id"] if len(rows) > limit else None}

    def update(self, actor_principal_id, actor_role, plan_id, patch,
               expected_version, operation_id) -> dict:
        """sparse merge 逐键整体替换→全量校验预读＋UoW 重跑；内容变
        化新 version 存 draft；逻辑无变化零 operation 零写零 bump；
        archived 拒；stale 走 OperationService version_conflict。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        self._seg(plan_id, "plan_id")
        if not isinstance(patch, dict) or not patch:
            raise _invalid("patch 须非空 dict")
        unknown = set(patch) - set(_TOP_KEYS)
        if unknown:
            raise _invalid(f"patch 未知顶层键: {sorted(unknown)}")
        row = self._store.get_plan_v4(plan_id)
        if row is None:
            raise ApiError(code="not_found",
                           message=f"plan 不存在: {plan_id}")
        self._write_perm(actor, role, row)
        # F368 重放顺序修复：replay 先于 archived 拒/无变化短路——归档
        # 后同 op 重放仍返首结果（canonical 与下方 execute 完全一致）
        probe = self._operations.replay(
            "plan_update", actor, operation_id,
            {"plan_id": plan_id, "patch": patch}, expected_version)
        if probe is not None:
            return probe.result
        if row["state"] == PlanState.ARCHIVED.value:
            raise ApiError(code="state_conflict",
                           message=f"plan {plan_id} 已 archived——update 拒")
        merged = validate_plan_content({**row["content"], **patch})
        if merged == row["content"]:  # 逻辑无变化：零 operation 零写
            return self._derived(row)
        return self._execute(
            "plan_update", actor, operation_id,
            {"plan_id": plan_id, "patch": patch}, expected_version,
            lambda: self._store.get_plan_v4(plan_id)["version"],
            lambda: self._update_mutate(actor, role, plan_id, patch,
                                        expected_version))

    def _update_mutate(self, actor, role, plan_id, patch, expected_version):
        cur = self._store.get_plan_v4(plan_id)  # mutate 权威读
        if cur is None:
            raise _Fail(ApiError(code="not_found",
                                 message=f"plan 不存在: {plan_id}")) from None
        self._recheck(actor, role, cur, expected_version)
        try:  # UoW 内重跑拒绝亦壳化（frozen ApiError 禁穿 CM，同 create；
            # 漂移注入面下 mutate 权威读 content 可异于预读——Round 2 ocr）
            merged = validate_plan_content({**cur["content"], **patch})
            p = Plan(id=plan_id, type="plan", version=0,
                     state=PlanState.DRAFT, content=merged,
                     created_by_principal_id=cur["created_by_principal_id"],
                     created_at_ms=cur["created_at_ms"],
                     updated_at_ms=self._clock(), archived_at_ms=None)
        except ApiError as err:
            raise _Fail(err) from None
        return self._store.put_plan_v4(plan_to_data(p))

    def _recheck(self, actor, role, cur, expected_version):
        """UoW 内复核 version/权限/state：漂移 fail-closed 回滚零账。"""
        if cur["version"] != expected_version:  # 版本复核漂移零账
            raise _Fail(ApiError(
                code="version_conflict",
                message=f"版本漂移: expected={expected_version} "
                        f"current={cur['version']}")) from None
        try:
            self._write_perm(actor, role, cur)
            if cur["state"] == PlanState.ARCHIVED.value:
                raise ApiError(code="state_conflict",
                               message=f"plan {cur['id']} 窗内漂移 "
                                       "archived——回滚零账")
        except ApiError as err:
            raise _Fail(err) from None

    def archive(self, actor_principal_id, actor_role, plan_id,
                expected_version, operation_id) -> dict:
        """已 archived 幂等返当前资源（零 operation 零写零 bump，版本
        不校验）；draft→plan_archive bump 写 archived+archived_at_ms。"""
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        self._seg(plan_id, "plan_id")
        row = self._store.get_plan_v4(plan_id)
        if row is None:
            raise ApiError(code="not_found",
                           message=f"plan 不存在: {plan_id}")
        self._write_perm(actor, role, row)
        if row["state"] == PlanState.ARCHIVED.value:  # 幂等：零 operation 零写
            return self._derived(row)
        return self._execute(
            "plan_archive", actor, operation_id, {"plan_id": plan_id},
            expected_version,
            lambda: self._store.get_plan_v4(plan_id)["version"],
            lambda: self._archive_mutate(actor, role, plan_id,
                                         expected_version))

    def _archive_mutate(self, actor, role, plan_id, expected_version):
        cur = self._store.get_plan_v4(plan_id)  # mutate 权威读
        if cur is None:
            raise _Fail(ApiError(code="not_found",
                                 message=f"plan 不存在: {plan_id}")) from None
        self._recheck(actor, role, cur, expected_version)
        try:  # 模型不变量复核（store 播种异形 id 等）：壳化防穿 CM
            now = self._clock()
            p = Plan(id=plan_id, type="plan", version=0,
                     state=PlanState.ARCHIVED, content=cur["content"],
                     created_by_principal_id=cur["created_by_principal_id"],
                     created_at_ms=cur["created_at_ms"], updated_at_ms=now,
                     archived_at_ms=now)
        except ApiError as err:
            raise _Fail(err) from None
        return self._store.put_plan_v4(plan_to_data(p))

    @staticmethod
    def _new_app_id():
        return "pa-" + secrets.token_hex(8)

    def _apply_precheck(self, row, only):
        """预读派生 scope/hash 并预检闭包/入度/环（全零 operation 拒面）。"""
        normalized = validate_plan_content(row["content"])
        if only is None:
            scope = sorted({t["label"] for t in normalized["tasks"]})
        else:
            scope = validate_only(row["content"], only)
        if not scope:
            raise _invalid("scope 须非空（plan 无 task 或 only 空）")
        content_hash = plan_content_hash(row["content"], scope)
        pred = _pred_map(normalized)
        _closure_guard(scope, pred)
        _topo_order(scope, pred)  # 环预检（mutate 内按权威读重算）
        return scope, content_hash

    def apply(self, actor_principal_id, actor_role, plan_id,
              expected_version, operation_id, only=None) -> dict:
        """原子幂等应用（Req: F368）：返 {plan,application,already_
        applied}；归档后同 op 重放仍返首结果；不写 plan 不 bump。"""
        if self._tasks is None:  # 首行断言（F367 收口，F368 兑现）
            raise ApiError(code="state_conflict",
                           message="task 面未注入——apply 不可用")
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        self._int_version(expected_version)
        self._seg(plan_id, "plan_id")
        row = self._store.get_plan_v4(plan_id)
        if row is None:
            raise ApiError(code="not_found",
                           message=f"plan 不存在: {plan_id}")
        self._write_perm(actor, role, row)
        scope, content_hash = self._apply_precheck(row, only)
        payload = {"plan_id": plan_id, "plan_version": expected_version,
                   "scope": scope, "content_hash": content_hash}
        probe = self._operations.replay("plan_apply", actor, operation_id,
                                        payload, expected_version)
        if probe is not None:  # 归档/漂移后同 op 重放仍返首结果
            return probe.result
        if row["state"] == PlanState.ARCHIVED.value:
            raise ApiError(code="state_conflict",
                           message=f"plan {plan_id} 已 archived——apply 拒")
        if row["version"] != expected_version:
            raise ApiError(code="version_conflict",
                           message=f"版本漂移: expected={expected_version} "
                                   f"current={row['version']}")
        return self._execute(
            "plan_apply", actor, operation_id, payload, expected_version,
            lambda: self._store.get_plan_v4(plan_id)["version"],
            lambda: self._apply_mutate(actor, role, plan_id,
                                       expected_version, operation_id,
                                       scope, content_hash))

    def _apply_mutate(self, actor, role, plan_id, expected_version,
                      operation_id, scope, content_hash):
        cur = self._store.get_plan_v4(plan_id)  # mutate 权威读
        if cur is None:
            raise _Fail(ApiError(code="not_found",
                                 message=f"plan 不存在: {plan_id}")) from None
        self._recheck(actor, role, cur, expected_version)
        try:  # UoW 内重跑 content/scope/hash/闭包/入度（漂移 fail-closed）
            normalized = validate_plan_content(cur["content"])
            if validate_only(cur["content"], scope) != scope:
                raise ApiError(code="conflict", message="scope 窗内漂移")
            if plan_content_hash(cur["content"], scope) != content_hash:
                raise ApiError(code="conflict", message="content 窗内漂移")
            pred = _pred_map(normalized)
            _closure_guard(scope, pred)
            order = _topo_order(scope, pred)
        except ApiError as err:
            raise _Fail(err) from None
        apps = self._store.plan_applications_v4_all()
        key = (plan_id, expected_version, content_hash)
        ident = [a for a in apps if (a["plan_id"], a["plan_version"],
                                     a["content_hash"]) == key]
        if ident:  # 新 op 同 identity：零新 task 返 existing（末条）
            return {"plan": self._derived(cur), "application": ident[-1],
                    "already_applied": True}
        reuse = {}
        for a in apps:  # (created_at_ms,id) 升序：同 label 首写者胜
            if (a["plan_id"], a["plan_version"]) == key[:2]:
                for k, v in a["task_map"].items():
                    reuse.setdefault(k, v)
        tm = self._apply_tasks(actor, role, operation_id, normalized,
                               scope, pred, order, reuse)
        app = self._apply_record(actor, plan_id, expected_version,
                                 operation_id, scope, content_hash, tm)
        # 先落账再派生：读态须含本次 application
        return {"plan": self._derived(cur), "application": app,
                "already_applied": False}

    def _apply_tasks(self, actor, role, operation_id, normalized, scope,
                     pred, order, reuse):
        """缺失 label 按确定性拓扑序 create_in_uow（同 plan_apply UoW，
        create_operation_id=f"{operation_id}:{label}"——':' 对两侧皆
        非法字符故 (op,label) 单射，评审环 R1-F4）；复用 label 跳过；
        任一失败 _Fail 全回滚，重试全量恰一次。"""
        missing = {l for l in scope if l not in reuse}
        by_label = {t["label"]: t for t in normalized["tasks"]}
        built = {}
        for label in order:
            if label not in missing:
                continue
            item = by_label[label]
            execution = dict(item["execution"])
            p = pred.get(label)
            if p is not None:  # 闭包闸保证 p∈scope：复用∪本 UoW 已建解析
                execution["after"] = [reuse.get(p) or built[p]]
            else:
                execution.pop("after", None)  # label 引用不落 spec
            spec = TaskCreateSpec(goal=item["goal"], title=item["title"],
                                  execution=execution,
                                  verify=dict(item["verify"]),
                                  delivery=dict(item["delivery"]),
                                  group=item["group"])
            try:
                res = self._tasks.create_in_uow(actor, role, spec,
                                                f"{operation_id}:{label}")
            except ApiError as err:  # 直抛 ApiError 接为 _Fail 回滚
                raise _Fail(err) from None
            built[label] = res.id
        return {**{k: v for k, v in reuse.items() if k in scope}, **built}

    def _apply_record(self, actor, plan_id, plan_version, operation_id,
                      scope, content_hash, task_map):
        """PlanApplication 落账（同 UoW）；pa-id 撞既有 fail-closed。"""
        try:
            pa_id = self._new_app_id()
            if any(a["id"] == pa_id
                   for a in self._store.plan_applications_v4_all()):
                raise ApiError(code="conflict",
                               message=f"plan application id 撞既有: {pa_id}")
            app = PlanApplication(id=pa_id, type="plan_application",
                                  plan_id=plan_id, plan_version=plan_version,
                                  scope=list(scope), content_hash=content_hash,
                                  task_map=task_map,
                                  created_by_principal_id=actor,
                                  operation_id=operation_id,
                                  created_at_ms=self._clock())
            return self._store.put_plan_application_v4(
                application_to_data(app))
        except ApiError as err:
            raise _Fail(err) from None
