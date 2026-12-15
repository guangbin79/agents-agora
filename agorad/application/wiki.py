"""agorad.application.wiki — v4 WikiService（Req: F371，P3-6 Task6）。

版本化 wiki page 资源服务：create/replace/append/delete CAS 写、get/list
读、write_service_owned 保护段写入。路径与 ID 单源＝agorad.model.wiki.
normalize/page_id（id、存储 path、命名空间守卫共用）。公开写全走
OperationService（action=wiki_write/wiki_delete，幂等 canonical＋版本
CAS＋UoW 内 _Fail 壳复核 path/version/权限，漂移回滚零账）；角色/命名
空间判定外层拒（零 operation）。CAS：expected_version 恒必填 int bool
拒（缺席/None/非 int invalid_argument）；create 仅零版本（含 tombstone）
ev=0 合法；replace/append/delete 用当前版本（重建走 replace+ev=
tombstone 版本）；无目标态幂等特例（CAS 配即新版本）。content_sha256
服务端算（客户端不可指定，完整性指纹非第二 CAS）。tombstone＝content
""、deleted=True、hash 空串；同 op 重放首结果，已删除后新 op 再 delete
state_conflict。读全角色无 scope；list 排 tombstone、id 升序 keyset
（token=末 id wp-16hex）、prefix 归一化过滤。权限矩阵：保护段
tasks/knowledge/system 全角色禁写删（含 root，仅 write_service_owned
可入，且无 service-owned delete）；worker 写删仅 handoff/ 内；root/
dispatcher 可写公共段。本单不接生产/transport/catalog（wiki 不入
catalog），不做文件导出渲染——symlink 防护留后续渲染任务。规则全录
docs/reqs/entries/F371.md。
"""
import hashlib
import re
import time
from dataclasses import asdict
from typing import Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.model import Role
from agorad.model.wiki import PAGE_TYPE, WikiPage, normalize, page_id

__all__ = ["WikiService", "WikiStore", "data_to_wiki", "wiki_to_data"]

_PROTECTED_SEGMENTS = frozenset(("tasks", "knowledge", "system"))
_WORKER_SEGMENT = "handoff"     # worker 写删仅 handoff/ 内
_SERVICE_PRINCIPAL = "system-agorad"
_RE_TOKEN = re.compile(r"wp-[0-9a-f]{16}\Z")  # 分页 token＝末 id


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class _Fail(Exception):
    """mutate 内拒绝壳：frozen ApiError 不可穿 contextlib CM（同 task）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class WikiStore(Protocol):
    """wiki 持久化最小面（真实存储同形子集，实例注入）。"""

    def uow(self): ...
    def get_wiki_page_v4(self, page_id): ...
    def wiki_pages_v4_all(self): ...
    def put_wiki_page_v4(self, data) -> dict: ...


def _sha256(text: str) -> str:
    try:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()
    except UnicodeEncodeError:  # 孤代理：折契约错（mutate 内被 _Fail 壳接）
        raise ApiError(code="invalid_argument",
                       message="content 须可 UTF-8 编码") from None


def wiki_to_data(w: WikiPage) -> dict:
    """WikiPage → store dict（version=0 待 store 派号）。"""
    d = asdict(w)
    d["version"] = 0
    return d


def data_to_wiki(d: dict) -> WikiPage:
    """store dict → WikiPage（缺键/错型折 ApiError，同 plan 款）。"""
    try:
        return WikiPage(
            id=d["id"], type=d["type"], path=d["path"],
            content=d["content"], version=d["version"],
            content_sha256=d["content_sha256"],
            created_by_principal_id=d["created_by_principal_id"],
            created_at_ms=d["created_at_ms"],
            updated_at_ms=d["updated_at_ms"], deleted=d["deleted"])
    except (KeyError, TypeError, ValueError) as exc:  # ApiError 不在元组
        raise ApiError(code="invalid_argument",
                       message=f"wiki page data 形状不符: {exc}") from exc


class WikiService:
    """wiki page 创建/改/删/读/列入口（公开写经 OperationService）。"""

    def __init__(self, store: WikiStore, operations: OperationService, *,
                 clock=None):
        self._store = store
        self._operations = operations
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
    def _canonical(path) -> str:
        """路径归一单源（id 派生/存储 path/命名空间守卫共用 normalize）。"""
        return normalize(path)

    @staticmethod
    def _int_version(expected_version):
        if type(expected_version) is not int:
            raise _invalid("expected_version 须 int（bool 拒）")
        return expected_version

    @staticmethod
    def _guard(actor, role, canonical):
        """命名空间守卫：保护段 tasks/knowledge/system 全角色禁写删
        （含 root——仅 write_service_owned 可入）；worker 仅 handoff/ 内；
        root/dispatcher 公共段放行。"""
        first = canonical.split("/", 1)[0]
        if first in _PROTECTED_SEGMENTS:
            raise ApiError(code="unauthorized",
                           message=f"保护段 {first}/ 仅 write_service_owned"
                                   f" 可写（{actor} 禁入）")
        if role is Role.ROOT or role is Role.DISPATCHER:
            return
        if role is Role.WORKER and canonical.startswith(
                _WORKER_SEGMENT + "/"):
            return
        raise ApiError(code="unauthorized",
                       message=f"worker 仅 {_WORKER_SEGMENT}/ 内可写删: "
                               f"{canonical}")

    # ---- 写面（公开四动作：外层判定零 operation，mutate 壳复核）----

    def create(self, actor_principal_id, actor_role, path, content, *,
               expected_version, operation_id) -> dict:
        """建新页：仅 id 零版本（含 tombstone 亦占版本）时 ev=0 合法；
        hash 服务端算；content 任意 str（空串亦活页）。"""
        actor, op = self._seg(actor_principal_id), self._op_id(operation_id)
        role, canonical = self._role(actor_role), self._canonical(path)
        self._int_version(expected_version)
        if not isinstance(content, str):
            raise _invalid("content 须 str")
        if expected_version != 0:  # create 仅接受 ev=0（零版本语义）
            raise _invalid("create 仅接受 expected_version=0（零版本）")
        self._guard(actor, role, canonical)  # 外层拒零 operation
        return self._execute("wiki_write", actor, op,
                             {"mode": "create", "path": canonical,
                              "content": content}, expected_version,
                             lambda: self._latest_version(canonical),
                             lambda: self._write_mutate(actor, role,
                                                        canonical, content,
                                                        "create"))

    def replace(self, actor_principal_id, actor_role, path, content, *,
                expected_version, operation_id) -> dict:
        """整页替换＝新版本；tombstone 版本为 ev 即重建路径（版本按 id
        全生命周期单调）；缺席页 not_found 零 operation。"""
        actor, op = self._seg(actor_principal_id), self._op_id(operation_id)
        role, canonical = self._role(actor_role), self._canonical(path)
        self._int_version(expected_version)
        if not isinstance(content, str):
            raise _invalid("content 须 str")
        self._guard(actor, role, canonical)  # 守卫先于状态判定（Req: F378
        # 上移与 delete 同序）——不向未授权探测者泄露 absent/deleted 态
        if self._read_latest(canonical) is None:  # 缺席 fast-fail 零 op
            raise ApiError(code="not_found",
                           message=f"wiki page 不存在: {canonical}")
        return self._execute("wiki_write", actor, op,
                             {"mode": "replace", "path": canonical,
                              "content": content}, expected_version,
                             lambda: self._latest_version(canonical),
                             lambda: self._write_mutate(actor, role,
                                                        canonical, content,
                                                        "replace"))

    def append(self, actor_principal_id, actor_role, path, content, *,
               expected_version, operation_id) -> dict:
        """追加：原文无尾换行先补 \\n 再拼接；空 append 接受并 bump
        （诚实记账）；tombstone 不可 append（state_conflict）。"""
        actor, op = self._seg(actor_principal_id), self._op_id(operation_id)
        role, canonical = self._role(actor_role), self._canonical(path)
        self._int_version(expected_version)
        if not isinstance(content, str):
            raise _invalid("content 须 str")
        self._guard(actor, role, canonical)  # 守卫先于状态判定（Req: F378
        # 上移与 delete 同序）——不向未授权探测者泄露 absent/deleted 态
        if self._read_latest(canonical) is None:  # 缺席 fast-fail 零 op
            raise ApiError(code="not_found",
                           message=f"wiki page 不存在: {canonical}")
        return self._execute("wiki_write", actor, op,
                             {"mode": "append", "path": canonical,
                              "content": content}, expected_version,
                             lambda: self._latest_version(canonical),
                             lambda: self._write_mutate(actor, role,
                                                        canonical, content,
                                                        "append"))

    def delete(self, actor_principal_id, actor_role, path, *,
               expected_version, operation_id) -> dict:
        """当前页→下一版本 tombstone（content=""、deleted=True、hash=
        sha256("")空串摘要），不物理抹历史；同 op 重放首结果，已删除后
        新 op 再 delete state_conflict 零 operation。"""
        actor, op = self._seg(actor_principal_id), self._op_id(operation_id)
        role, canonical = self._role(actor_role), self._canonical(path)
        self._int_version(expected_version)
        payload = {"path": canonical}
        pre = self._operations.replay("wiki_delete", actor, op, payload,
                                      expected_version)
        if pre is not None:
            return pre.result  # 同 op 重放首结果（先于状态判定）
        self._guard(actor, role, canonical)  # 守卫先于状态判定——不向
        # 未授权探测者泄露 absent/deleted 态（同 create/replace/append 序）
        latest = self._read_latest(canonical)  # 缺席 fast-fail 零 operation
        if latest is None:
            raise ApiError(code="not_found",
                           message=f"wiki page 不存在: {canonical}")
        if latest["deleted"]:  # 已删除新 op 再删 conflict（外层零 operation）
            raise ApiError(code="state_conflict",
                           message=f"wiki page 已删除: {canonical}",
                           details={"version": latest["version"]})
        self._guard(actor, role, canonical)
        return self._execute("wiki_delete", actor, op, payload,
                             expected_version,
                             lambda: self._latest_version(canonical),
                             lambda: self._write_mutate(actor, role,
                                                        canonical, "", "delete"))

    # ---- 读面（全角色无 scope）----

    def get(self, actor_principal_id, actor_role, path) -> dict:
        """最新活页；tombstone/缺席→not_found（./a.md 与 a.md 同页）。"""
        self._seg(actor_principal_id)
        self._role(actor_role)
        canonical = self._canonical(path)
        latest = self._read_latest(canonical)
        if latest is None or latest["deleted"]:
            raise ApiError(code="not_found",
                           message=f"wiki page 不存在或已删除: {canonical}")
        return latest

    def list(self, actor_principal_id, actor_role, *, prefix=None,
             page_token=None, limit=20) -> dict:
        """最新活页投影：排 tombstone id、id 升序 keyset（token＝末 id
        wp-16hex）、limit 1..50、prefix 归一化过滤（目录语义＝同径或前
        缀段）。"""
        self._seg(actor_principal_id)
        self._role(actor_role)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise _invalid("limit 须 int 1..50（bool 拒）")
        if page_token is not None and (
                not isinstance(page_token, str)
                or not _RE_TOKEN.fullmatch(page_token)):
            raise _invalid("page_token 须 wp-<16hex> 形末 id 串")
        if prefix is not None:
            prefix = self._canonical(prefix)  # 归一化过滤（单源 normalize）
        rows = [r for r in self._store.wiki_pages_v4_all()
                if not r["deleted"]
                and (prefix is None or r["path"] == prefix
                     or r["path"].startswith(prefix + "/"))]
        if page_token is not None:  # keyset：严格排在 token id 之后
            rows = [r for r in rows if r["id"] > page_token]
        page = rows[:limit]
        return {"items": page,
                "next_page_token":
                    page[-1]["id"] if len(rows) > limit else None}

    # ---- write_service_owned（保护段唯一写入通道）----

    def write_service_owned(self, path, content, operation_id) -> dict:
        """服务独占写：principal=system-agorad、action=wiki_write、
        expected_version=None（无 CAS，后写胜）；路径仍过 normalize；可
        create/replace 保护段（含 tombstone 重建）；无 service-owned
        delete（本类无此方法）；不进 catalog（本单不接生产）。"""
        op = self._op_id(operation_id)
        canonical = self._canonical(path)
        if not isinstance(content, str):
            raise _invalid("content 须 str")
        return self._execute("wiki_write", _SERVICE_PRINCIPAL, op,
                             {"mode": "service_owned", "path": canonical,
                              "content": content}, None,
                             lambda: None,
                             lambda: self._write_mutate(
                                 _SERVICE_PRINCIPAL, None, canonical,
                                 content, "service_owned"))

    # ---- 内部管道 ----

    def _execute(self, action, actor, operation_id, payload,
                 expected_version, current_version, mutate) -> dict:
        """公开写统一管道：同 op 重放返首结果；mutate 内拒绝壳转真
        ApiError（事务已回滚零账）。"""
        try:
            out = self._operations.execute(
                action=action, principal_id=actor,
                operation_id=operation_id, payload=payload,
                expected_version=expected_version,
                current_version=current_version, mutate=mutate)
        except _Fail as f:  # 窗内漂移（CAS 失守面）
            raise f.err from None
        return out.result

    def _read_latest(self, canonical) -> dict | None:
        """按 canonical path 取最新版本（含 tombstone）；缺席 None。"""
        return self._store.get_wiki_page_v4(page_id(canonical))

    def _latest_version(self, canonical) -> int:
        """CAS current_version 回调：零版本记 0（含 tombstone 最新版）。"""
        latest = self._read_latest(canonical)
        return latest["version"] if latest is not None else 0

    def _write_mutate(self, actor, role, canonical, content, mode) -> dict:
        """UoW 内复核：重读 path 最新版本＋权限（service_owned 跳守卫）
        ＋状态分支，单次 put 即新版本（CAS 由 OperationService 版本闸）。"""
        latest = self._read_latest(canonical)
        if mode == "create":
            if latest is not None:  # create 仅零版本（含 tombstone 亦占）
                raise _Fail(ApiError(code="version_conflict",
                                     message=f"wiki page 已存在: {canonical}"))
        elif latest is None and mode != "service_owned":
            # 窗内漂移 fail-closed（service_owned 缺席＝create 在案）
            raise _Fail(ApiError(code="not_found",
                                 message=f"wiki page 不存在: {canonical}"))
        if role is not None:  # service_owned 跳命名空间守卫
            try:
                self._guard(actor, role, canonical)
            except ApiError as err:
                raise _Fail(err) from None
        now = self._clock()
        if mode == "append":
            if latest["deleted"]:  # tombstone 不可 append
                raise _Fail(ApiError(code="state_conflict",
                                     message=f"wiki page 已删除: {canonical}"))
            base = latest["content"]
            joined = base if not base or base.endswith("\n") else base + "\n"
            content = joined + content
        elif mode == "delete":
            if latest["deleted"]:  # 已删除新 op 再删 conflict
                raise _Fail(ApiError(code="state_conflict",
                                     message=f"wiki page 已删除: "
                                             f"{canonical}"))
            content = ""  # tombstone 形状
        deleted = mode == "delete"
        created_at = latest["created_at_ms"] if latest is not None else now
        creator = (latest["created_by_principal_id"] if latest is not None
                   else actor)  # created_at/by＝id 级不变量（跨版本保留）
        try:  # 模型不变量复核（normalize/hash 绑定等）：壳化防穿 CM
            w = WikiPage(id=page_id(canonical), type=PAGE_TYPE,
                         path=canonical, content=content, version=0,
                         content_sha256=_sha256(content), created_by_principal_id=creator,
                         created_at_ms=created_at, updated_at_ms=now,
                         deleted=deleted)
        except ApiError as err:
            raise _Fail(err) from None
        return self._store.put_wiki_page_v4(wiki_to_data(w))
