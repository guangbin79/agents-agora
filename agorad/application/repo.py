"""agorad.application.repo — v4 RepoService（Req: F372，P3-7 Task7）。

repo 注册表与休眠位服务：set_dormant CAS 写、get/list 内部读。路径与 ID
单源＝agorad.model.repo.normalize/repo_id（入参、任务 project_dir 并集、
存储 path 共用；worktree 不继承主仓休眠——精确 canonical 路径匹配，禁
前缀/父路径推导）。公开写走 OperationService（action=repo_set_dormant，
幂等 canonical＋版本 CAS＋UoW 内 _Fail 壳复核 path/role/version，漂移回
滚零账）。权限：仅 Role.ROOT（外层拒零 operation）。CAS：expected_version
恒必填 int bool 拒；缺记录有效 version=0。同值（在案 dormant==目标）与
缺记录 set false 均 repo 族零写零 bump（updated_at_ms 不动）但 operation
记录照常落账作审计；异值 store 派号 v+1、created_at_ms 保留、
updated_at_ms=now。get 缺记录 None（不抛 not_found、不合成默认态/时间戳）；
list＝registry ∪ 任务 project_dir 并集，每行恰 path/dormant/active_tasks
三键（registry 行用持久 dormant、task 派生行 dormant=false），active_tasks
读时按 canonical project_dir 聚合非终态任务数（终态单源
domain.FROZEN_TASK_STATES），(path,id) 升序 keyset（token=末行 path）、
limit 1..50，零写。set_dormant 结果＝五键有效态投影（缺记录无时间戳可
返——不合成，完整七键经 get）。本单不接生产/transport/catalog，不写
$AGORA_HOME/.agora/inactive-repos。规则全录 docs/reqs/entries/F372.md。
"""
import time
from dataclasses import asdict
from typing import Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.domain import FROZEN_TASK_STATES
from agorad.model import Role
from agorad.model.repo import REPO_TYPE, RepoState, normalize, repo_id

__all__ = ["RepoService", "RepoStore", "data_to_repo", "repo_to_data"]


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class _Fail(Exception):
    """mutate 内拒绝壳：frozen ApiError 不可穿 contextlib CM（同 wiki）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class RepoStore(Protocol):
    """repo 持久化最小面（真实存储同形子集，实例注入）。"""

    def uow(self): ...

    def get_repo_v4(self, rid): ...

    def repos_v4_all(self): ...

    def put_repo_v4(self, data) -> dict: ...

    def tasks_v4_all(self): ...


def repo_to_data(r: RepoState) -> dict:
    """RepoState → store dict（version=0 待 store 派号）。"""
    d = asdict(r)
    d["version"] = 0
    return d


def data_to_repo(d: dict) -> RepoState:
    """store dict → RepoState（缺键/错型折 ApiError，同 wiki 款）。"""
    try:
        return RepoState(
            id=d["id"], type=d["type"], path=d["path"],
            dormant=d["dormant"], version=d["version"],
            created_at_ms=d["created_at_ms"],
            updated_at_ms=d["updated_at_ms"])
    except (KeyError, TypeError, ValueError) as exc:  # ApiError 不在元组
        raise ApiError(code="invalid_argument",
                       message=f"repo data 形状不符: {exc}") from exc


class RepoService:
    """repo 注册读面＋root 休眠位写入口（公开写经 OperationService）。"""

    def __init__(self, store: RepoStore, operations: OperationService, *,
                 clock=None):
        self._store = store
        self._operations = operations
        self._clock = clock or (lambda: int(time.time() * 1000))

    # ---- 共用小闸（同 wiki/task 服务款）----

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
        return actor

    @staticmethod
    def _op_id(operation_id):
        if not isinstance(operation_id, str) or not operation_id \
                or ":" in operation_id:
            # ':' 禁入——store operation ident 段保留分隔符（单射不变量）
            raise _invalid("operation_id 须非空 str 且不含 ':'")
        return operation_id

    @staticmethod
    def _canonical(path) -> str:
        """路径归一单源（id 派生/存储 path/并集聚合共用 normalize）。"""
        return normalize(path)

    @staticmethod
    def _int_version(expected_version):
        if type(expected_version) is not int:
            raise _invalid("expected_version 须 int（bool 拒）")
        return expected_version

    @staticmethod
    def _bool(dormant):
        if type(dormant) is not bool:
            raise _invalid("dormant 须严格 bool")
        return dormant

    # ---- 写面（root 专属：外层判定零 operation，mutate 壳复核）----

    def set_dormant(self, actor, role, path, dormant, *,
                    expected_version, operation_id) -> dict:
        """root 专属休眠位翻转：异值 store 派号 v+1（created_at 保留、
        updated_at=now）；同值/缺记录 set false 零写零 bump 仅落审计。"""
        actor, op = self._seg(actor), self._op_id(operation_id)
        role, dormant = self._role(role), self._bool(dormant)
        canonical = self._canonical(path)
        self._int_version(expected_version)
        if role is not Role.ROOT:  # 外层拒零 operation
            raise ApiError(code="unauthorized",
                           message=f"repo_set_dormant 仅 root: {actor}")
        rid = repo_id(canonical)
        try:
            out = self._operations.execute(
                action="repo_set_dormant", principal_id=actor,
                operation_id=op,
                payload={"path": canonical, "dormant": dormant},
                expected_version=expected_version,
                current_version=lambda: self._effective_version(rid),
                mutate=lambda: self._mutate(role, canonical, dormant,
                                            expected_version))
        except _Fail as f:  # 窗内漂移（CAS 失守面）
            raise f.err from None
        return out.result

    # ---- 读面（内部读：无 actor/role，零写）----

    def get(self, path):
        """registry 记录七键 dict；缺记录 None（不抛 not_found、不合成
        默认态/时间戳）。"""
        return self._store.get_repo_v4(repo_id(self._canonical(path)))

    def list(self, page_token=None, limit=20) -> dict:
        """registry ∪ 任务 project_dir 并集投影：每行恰 path/dormant/
        active_tasks 三键；registry 行用持久 dormant、task 派生行
        dormant=false；active_tasks 按 canonical project_dir 聚合非终态
        数（终态单源 FROZEN_TASK_STATES）；(path,id) 升序 keyset
        （token=末行 path）；limit 1..50；零写。"""
        if type(limit) is not int or not 1 <= limit <= 50:
            raise _invalid("limit 须 int 1..50（bool 拒）")
        if page_token is not None:
            if not isinstance(page_token, str) or not page_token:
                raise _invalid("page_token 须非空 str（末行 path）")
            token = self._canonical(page_token)  # 入参同闸（单源归一）
        else:
            token = None
        counts, task_paths = {}, set()
        for t in self._store.tasks_v4_all():
            pd = t.get("project_dir")
            if not isinstance(pd, str) or not pd:
                continue  # 无 project_dir 任务不入并集
            try:
                c = normalize(pd)  # 任务仓并集同闸（单源 normalize）
            except ApiError:
                continue  # 毒形跳行不毒列表（task 写闸仅 isabs 非本单
                # 范围——评审 B-1：单条毒行禁永久整体失败）
            task_paths.add(c)
            if t.get("state") not in FROZEN_TASK_STATES:
                counts[c] = counts.get(c, 0) + 1
        rows = {}  # path → dormant（registry 持久值优先；归一后 path 单射）
        for rec in self._store.repos_v4_all():
            rows[rec["path"]] = rec["dormant"]
        for c in task_paths:
            rows.setdefault(c, False)  # task 派生行 dormant=false
        items = sorted(
            ({"path": p, "dormant": d, "active_tasks": counts.get(p, 0)}
             for p, d in rows.items()),
            key=lambda r: (r["path"], repo_id(r["path"])))
        if token is not None:  # keyset：严格排在 token path 之后
            items = [r for r in items if r["path"] > token]
        page = items[:limit]
        return {"items": page,
                "next_page_token":
                    page[-1]["path"] if len(items) > limit else None}

    # ---- 内部管道 ----

    def _effective_version(self, rid) -> int:
        """CAS current_version 回调：缺记录有效 version=0。"""
        rec = self._store.get_repo_v4(rid)
        return rec["version"] if rec is not None else 0

    def _mutate(self, role, canonical, dormant, expected_version) -> dict:
        """UoW 内复核：role/path/version 重读漂移闸＋零写分支（同值/
        缺记录 set false 不 put）→ 异值单次 put 派号。"""
        rid = repo_id(canonical)
        rec = self._store.get_repo_v4(rid)
        try:
            if role is not Role.ROOT:
                raise ApiError(code="unauthorized",
                               message="repo_set_dormant 仅 root")
            if normalize(canonical) != canonical:
                raise ApiError(code="invalid_argument",
                               message=f"path 须 canonical: {canonical!r}")
            effective = rec["version"] if rec is not None else 0
            if effective != expected_version:
                raise ApiError(code="version_conflict",
                               message=f"版本不等: "
                                       f"expected={expected_version} "
                                       f"current={effective}")
        except ApiError as err:
            raise _Fail(err) from None
        if rec is None and not dormant:  # 缺记录 set false＝零写
            return {"id": rid, "type": REPO_TYPE, "path": canonical,
                    "dormant": False, "version": 0}
        if rec is not None and rec["dormant"] == dormant:  # 同值零写零 bump
            return {"id": rec["id"], "type": rec["type"],
                    "path": rec["path"], "dormant": rec["dormant"],
                    "version": rec["version"]}
        now = self._clock()
        try:  # 模型不变量复核：壳化防穿 CM
            r = RepoState(id=rid, type=REPO_TYPE, path=canonical,
                          dormant=dormant, version=0,
                          created_at_ms=(rec["created_at_ms"] if rec
                                         is not None else now),
                          updated_at_ms=now)
        except ApiError as err:
            raise _Fail(err) from None
        stored = self._store.put_repo_v4(repo_to_data(r))
        return {"id": stored["id"], "type": stored["type"],
                "path": stored["path"], "dormant": stored["dormant"],
                "version": stored["version"]}
