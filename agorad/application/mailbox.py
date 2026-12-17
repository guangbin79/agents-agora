"""agorad.application.mailbox — v4 MailboxService（Req: F334/F335/F365）。

四通道（task/direct/peer/staff）create/get/list 与单任务路由：规则全录
docs/reqs/entries/F334.md。存储经 MailboxStore Protocol 注入（真实存储
同形子集），公开写全走 OperationService（幂等 canonical）；canonical
payload 只含调用方原始参数（7 键定形）——派生 msg id（msg-<hex>）、
to_principal、peer repo、created_at_ms 全在 mutate 内，避免换号/rebind
幂等漂移。通道 ACL：task＝链边 owner/assignee 互发＋root 任意任务＋同
group 跨链仅 note/question；direct＝root/dispatcher 互发（携 task_id 须
绑 task.owner）；peer＝worker 同仓广播（repo 由在任 assignee task 推导）；
staff＝root/dispatcher 显式 repo 广播；system channel 与系统 kind 用户
一律 unauthorized。get/list scope：root 全量；dispatcher 任务 own＋
parent/after 后代闭包＋direct to/from self＋staff；worker 任务 assignee/
直接 own＋direct to/from self＋同仓 peer；scope 外不返回（get 恒 None
不漏存在性）。pull/ack（Req: F335，规则全录 F335.md）：pull＝个人 inbox
纯只读投影（零写零 operation）；ack＝单调游标 CAS（目标态快路径零写、
UoW 内权威版本复核后 upsert_inbox_cursor＋operation 同事务提交）。
peer collision（Req: F365，advisory 非闸）：claim 落账后同 mutate 只读
扫描同仓他人 claim 同 path（作者 task 非终态且 assignee 未变）——命中
仅在返回值附 outcome.collision（untrusted author_env 经作者 task 最新
succeeded dispatch run 的 build_env effect 记录取 env 指针），绝不回滚
已写 claim；同 op 重放经 operation 幂等恒返首 collision 不漂移。
"""
import secrets
import time
from typing import Protocol, runtime_checkable

from agorad.access.effect_runner import EFFECT_ACTION, EFFECT_PRINCIPAL
from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.model import (Channel, MessageKind, Role, TaskState)

__all__ = ["MailboxService", "MailboxStore"]

_RETENTION_ACTOR = "pr-root-bootstrap"  # OperationService principal 固定
_RETENTION_KEEP = 200                   # 每 (repo, channel) 最新保留条数
_RETENTION_MS = 2_592_000_000           # 30 天过期窗（毫秒）
_RETENTION_CHANNELS = frozenset(("peer", "staff"))
# task 终态（枚举值引用——防冻结三态字面量副本，tests 守卫 F270）
_TASK_TERMINAL = frozenset({TaskState.MERGED.value, TaskState.CLOSED.value,
                            TaskState.CANCELLED.value})
# dispatch 单步工作流：build_env 效果恒落 start/attempt=1/idx=1 位
# （同 access/completion_gate 口径——env 指针记录位）
_BUILD_ENV_OID_TAIL = "-start-1-1"

_PARAM_KEYS = frozenset({"channel", "kind", "body", "tag", "task_id",
                         "to_principal_id", "repo"})
_TAGS = frozenset({"claim", "fail", "fact"})
_KINDS = {  # 各通道用户可发 kind；其余（含系统 kind）一律 unauthorized
    Channel.TASK: frozenset({MessageKind.NOTE, MessageKind.QUESTION,
                             MessageKind.ANSWER}),
    Channel.DIRECT: frozenset({MessageKind.NOTE, MessageKind.QUESTION,
                               MessageKind.ANSWER, MessageKind.COORD}),
    Channel.PEER: frozenset({MessageKind.NOTE}),
    Channel.STAFF: frozenset({MessageKind.NOTE}),
}
_BODY_LIMIT = {Channel.TASK: 2000, Channel.DIRECT: 2000,
               Channel.PEER: 500, Channel.STAFF: 500}


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class _Fail(Exception):
    """mutate 内拒绝壳：frozen ApiError 不可穿 contextlib CM（同 task）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class MailboxStore(Protocol):
    """mailbox 持久化最小面（真实存储同形子集，实例注入）。"""

    def uow(self): ...
    def get_message_v4(self, message_id): ...
    def messages_v4_all(self): ...
    def put_message_v4(self, data) -> dict: ...
    def messages_v4_for_principal(self, principal_id,
                                  after_sequence=0): ...
    def get_inbox_cursor(self, principal_id): ...
    def upsert_inbox_cursor(self, principal_id,
                            last_ack_sequence) -> dict: ...
    def get_task_v4(self, task_id): ...
    def tasks_v4_all(self): ...
    def get_principal(self, principal_id): ...
    def put_message_tombstone_v4(self, message_id, expired_at_ms): ...
    def message_tombstones_v4_all(self): ...
    # Req: F365 collision author_env 解析（真实存储同形子集）
    def get_operation(self, principal_id, action, operation_id): ...
    def workflow_runs_all(self): ...


class MailboxService:
    """mailbox create/get/list（写经 OperationService，读零 operation）。"""

    def __init__(self, store: MailboxStore, operations: OperationService, *,
                 clock=None):
        self._store = store
        self._operations = operations
        self._clock = clock or (lambda: int(time.time() * 1000))

    # ---- 共用小闸（同 task service 口径） ----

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
    def _utf8(value, name):
        """孤代理 str 入库会在 store 层抛 StorageError 裸穿——信任边界
        提前拒为 invalid_argument。"""
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise _invalid(f"{name} 含不可编码字符") from None

    # ---- 创建（写经 OperationService，payload 只含调用方原始参数） ----

    def create(self, actor_principal_id, actor_role, params, operation_id):
        actor = self._seg(actor_principal_id)
        role = self._role(actor_role)
        self._op_id(operation_id)
        payload = self._validate(role, params)
        try:
            out = self._operations.execute(
                action="mailbox_create", principal_id=actor,
                operation_id=operation_id, payload=payload,
                expected_version=None, current_version=lambda: None,
                mutate=lambda: self._create_mutate(actor, role, payload))
        except _Fail as f:  # 已出 CM：事务回滚毕，转真 ApiError
            raise f.err from None
        return out.result

    def _validate(self, role, params):
        """纯参数闸（零 store 依赖）：错误类型/权限在 execute 前拒绝＝
        零副作用；store 相关 ACL（路由/推导）在 mutate 内复核。"""
        if not isinstance(params, dict):
            raise _invalid("params 须对象 dict")
        if "from_principal_id" in params:
            raise _invalid("from_principal_id 不可由调用方指定"
                           "（恒取 actor）")
        unknown = sorted(set(params) - _PARAM_KEYS,
                         key=repr)  # key=repr：混合型非 str 键不裸 TypeError
        if unknown:
            raise _invalid(f"params 未知键: {unknown}")
        channel = params.get("channel")
        if not isinstance(channel, str) or not channel:
            raise _invalid("channel 须非空 str")
        try:
            ch = Channel(channel)
        except ValueError:
            raise _invalid(f"未知 channel: {channel!r}（可选: "
                           f"{'|'.join(c.value for c in Channel)}）") from None
        if ch is Channel.SYSTEM:
            raise ApiError(code="unauthorized",
                           message="system channel 用户不可写")
        kind = params.get("kind")
        if not isinstance(kind, str) or not kind:
            raise _invalid("kind 须非空 str")
        try:
            kd = MessageKind(kind)
        except ValueError:
            raise _invalid(f"未知 kind: {kind!r}（可选: "
                           f"{'|'.join(k.value for k in MessageKind)}）") from None
        if kd not in _KINDS[ch]:
            opts = '|'.join(sorted(k.value for k in _KINDS[ch]))
            raise ApiError(code="unauthorized",
                           message=f"{ch.value} channel 不接受 kind "
                                   f"{kind!r}（系统 kind 伪造即拒；"
                                   f"可选: {opts}）")
        body = params.get("body")
        if not isinstance(body, str) or not body:
            raise _invalid("body 须非空 str")
        if len(body) > _BODY_LIMIT[ch]:
            raise _invalid(f"{ch.value} body 至多 {_BODY_LIMIT[ch]} 字符")
        self._utf8(body, "body")
        tag = params.get("tag")
        if tag is not None and (not isinstance(tag, str)
                                or tag not in _TAGS):
            raise _invalid("tag 须 claim/fail/fact 或缺省")
        tid = params.get("task_id")
        to = params.get("to_principal_id")
        repo = params.get("repo")
        for name, v in (("task_id", tid), ("to_principal_id", to),
                        ("repo", repo)):
            if v is not None and not isinstance(v, str):
                raise _invalid(f"{name} 须 str 或缺省")
        if ch is Channel.TASK:
            if to is not None or repo is not None:
                raise _invalid("task channel 不接受 to_principal_id/repo"
                               "（系统按目标 task 推导）")
            if not isinstance(tid, str) or not tid:
                raise _invalid("task channel 须 task_id")
        elif ch is Channel.DIRECT:
            if role is Role.WORKER:
                raise ApiError(code="unauthorized",
                               message="worker 禁 direct channel")
            if repo is not None:
                raise _invalid("direct channel 不接受 repo")
            if not isinstance(to, str) or not to:
                raise _invalid("direct channel 须 to_principal_id")
        elif ch is Channel.PEER:
            if role is not Role.WORKER:
                raise ApiError(code="unauthorized",
                               message="peer channel 仅 worker")
            for name in ("repo", "task_id", "to_principal_id"):
                if params.get(name) is not None:
                    raise _invalid(f"peer channel 不接受 {name}"
                                   "（repo 由在任 task 推导）")
            if tag is None:
                raise _invalid("peer channel 须 tag（claim/fail/fact）")
        else:  # STAFF
            if role is Role.WORKER:
                raise ApiError(code="unauthorized",
                               message="staff channel 仅 root/dispatcher")
            if params.get("task_id") is not None \
                    or params.get("to_principal_id") is not None:
                raise _invalid("staff channel 不接受 task_id/"
                               "to_principal_id")
            if not isinstance(repo, str) or not repo:
                raise _invalid("staff channel 须非空 repo")
            self._utf8(repo, "repo")
        # 7 键定形 canonical（缺席记 None）＝幂等判据，派生值不入
        return {"channel": ch.value, "kind": kd.value, "body": body,
                "tag": tag, "task_id": tid, "to_principal_id": to,
                "repo": repo}

    def _create_mutate(self, actor, role, payload):
        ch = Channel(payload["channel"])
        tid = payload["task_id"]
        to = None
        repo = payload["repo"]
        if ch is Channel.TASK:
            to = self._route_task(actor, role, MessageKind(payload["kind"]),
                                  tid)
        elif ch is Channel.DIRECT:
            to = payload["to_principal_id"]
            target = self._store.get_principal(to)
            if target is None:
                raise _Fail(ApiError(code="not_found",
                                     message=f"principal 不存在: {to}"))
            if target.get("role") not in ("root", "dispatcher"):
                raise _Fail(ApiError(code="unauthorized",
                                     message="direct 目标须 root/dispatcher"))
            if tid is not None:
                row = self._store.get_task_v4(tid)
                if row is None:
                    raise _Fail(ApiError(code="not_found",
                                         message=f"task 不存在: {tid}"))
                if row["owner_principal_id"] != to:
                    raise _Fail(ApiError(
                        code="unauthorized",
                        message="direct 携 task_id 时目标须等于 task.owner"))
        elif ch is Channel.PEER:
            repo, author = self._peer_repo(actor)
            tid = author["id"]  # peer 持久 task_id＝作者 task（Req: F365）
        new_id = "msg-" + secrets.token_hex(6)
        if self._store.get_message_v4(new_id) is not None:  # 撞既有 fail-closed
            raise _Fail(ApiError(code="conflict",
                                 message=f"message id 撞既有消息: {new_id}"))
        row = self._store.put_message_v4({
            "id": new_id, "sequence": 0, "channel": ch.value,
            "kind": payload["kind"], "task_id": tid, "repo": repo,
            "from_principal_id": actor, "to_principal_id": to,
            "body": payload["body"], "tag": payload["tag"],
            "created_at_ms": self._clock(),
            "wake": ch in (Channel.TASK, Channel.DIRECT)})
        if ch is Channel.PEER and payload["tag"] == "claim":
            # Req: F365 collision＝advisory 可选扫描：put 已成功，扫描/env
            # 解析异常只省略 outcome，绝不回滚已写 claim（不得拒写）。
            collision = self._collision_outcome(row, repo)
            if collision is not None:
                return {**row, "outcome": {"collision": collision}}
        return row

    def _route_task(self, actor, role, kind, task_id):
        """task 通道单任务路由：链边互发→root 任意任务→同 group 跨链。"""
        row = self._store.get_task_v4(task_id)
        if row is None:
            raise _Fail(ApiError(code="not_found",
                                 message=f"task 不存在: {task_id}"))
        owner = row["owner_principal_id"]
        assignee = row.get("assignee_principal_id")
        if actor == assignee:
            return owner
        if actor == owner:
            if not assignee:
                raise _Fail(ApiError(
                    code="state_conflict",
                    message=f"task {task_id} 无 assignee 可路由"))
            return assignee
        if role is Role.ROOT:  # root 任意任务：assignee 优先否则 owner
            return assignee or owner
        group = row.get("group")  # 第三方：仅同 group 成员跨链
        if not group or not self._in_group(actor, group):
            raise _Fail(ApiError(
                code="unauthorized",
                message=f"task {task_id} 对 {actor} 非链边且非同 group 成员"))
        if kind is MessageKind.ANSWER:
            raise _Fail(ApiError(code="unauthorized",
                                 message="group 跨链仅 note/question"))
        if role is Role.WORKER:
            return owner
        if not assignee:
            raise _Fail(ApiError(
                code="state_conflict",
                message=f"task {task_id} 无 assignee 可路由"))
        return assignee

    def _in_group(self, actor, group):
        """group 成员判定：任一任务中 actor 为 owner 或 assignee 且该任务
        group 与目标 group 相同（目标 group 非空由调用方保证）。"""
        return any(r.get("group") == group
                   and (r["owner_principal_id"] == actor
                        or r.get("assignee_principal_id") == actor)
                   for r in self._store.tasks_v4_all())

    def _peer_repo(self, actor):
        """peer repo 推导：在任 assignee task 的 project_dir（取最新在任），
        同时返回作者 task 行（持久 task_id 用）；无在任或皆空 →
        state_conflict。"""
        cands = [r for r in self._store.tasks_v4_all()
                 if r.get("assignee_principal_id") == actor
                 and r.get("project_dir")]
        if not cands:
            raise _Fail(ApiError(
                code="state_conflict",
                message=f"worker {actor} 无在任 task 或 project_dir 为空，"
                        "peer repo 不可推导"))
        author = max(cands, key=lambda r: (r.get("created_at_ms", 0),
                                           r["id"]))
        return author["project_dir"], author

    @staticmethod
    def _claim_path(body):
        """claim path 提取：body 首个空白 token 含 / 或 . 才视为路径，
        否则 None（tag 显式落库，无 v3 前缀兼容层）。"""
        tokens = str(body).split()
        if not tokens:
            return None
        first = tokens[0]
        return first if ("/" in first or "." in first) else None

    def _collision_outcome(self, row, repo):
        """落账后只读扫描（可选面）：同仓 peer/claim、他人 task（同
        principal 自斥——含同 worker 跨 task 自撞）、作者 task 非终态
        且当前 assignee==from、path 逐字相等——多命中取 sequence 最新
        （messages_v4_all 升序，末命中即最新）。任一异常仅省略 outcome
        （advisory 不得拒写）。"""
        try:
            path = self._claim_path(row["body"])
            if path is None:  # no-path 不撞
                return None
            hit = None
            for m in self._store.messages_v4_all():
                if (m["channel"] != "peer" or m["tag"] != "claim"
                        or m["task_id"] == row["task_id"]
                        or m["from_principal_id"] == row["from_principal_id"]
                        or m.get("repo") != repo
                        or self._claim_path(m["body"]) != path):
                    continue
                author = self._store.get_task_v4(m["task_id"])
                if (author is None
                        or author["state"] in _TASK_TERMINAL
                        or author.get("assignee_principal_id")
                        != m["from_principal_id"]):
                    continue  # 缺席/终态/已改派不撞
                hit = m
            if hit is None:
                return None
            return {"with_task_id": hit["task_id"], "path": path,
                    "author_env": self._author_env(hit["task_id"]),
                    "untrusted": True}
        except Exception:  # advisory：扫描/env 解析异常省略 outcome
            return None

    def _author_env(self, task_id):
        """作者 env 指针（untrusted 不作权威）：作者 task 最新 succeeded
        dispatch run 的 <run_id>-start-1-1 dispatch_effect result.env；
        记录缺席/env 非 str → None——不验存在、不读内容。"""
        runs = [r for r in self._store.workflow_runs_all()
                if r["task_id"] == task_id and r["name"] == "dispatch"
                and r["state"] == "succeeded"]
        if not runs:
            return None
        latest = max(runs, key=lambda r: (r["updated_at_ms"], r["id"]))
        rec = self._store.get_operation(
            EFFECT_PRINCIPAL, EFFECT_ACTION,
            latest["id"] + _BUILD_ENV_OID_TAIL)
        if rec is None:
            return None
        env = ((rec.result or {}).get("result") or {}).get("env")
        return env if isinstance(env, str) and env else None

    # ---- 读取（scope 三级，只读零 operation） ----

    def get(self, actor_principal_id, actor_role, message_id):
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        row = self._store.get_message_v4(message_id)
        if row is None or not self._visible(actor, role, row):
            return None  # 缺席与 scope 外同形——不漏存在性
        if "expired_at_ms" in row:  # Req: F336 过期过滤在 application 层
            return None
        return row

    def list(self, actor_principal_id, actor_role, *, channel=None,
             task_id=None, repo=None, kind=None, tag=None,
             from_principal_id=None, to_principal_id=None,
             page_token=None, limit=20, latest=False):
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise _invalid("limit 须 int 1..50（bool 拒）")
        if type(latest) is not bool:  # Req: F402——latest 尾窗读（bool 严检）
            raise _invalid("latest 须 bool 或缺省")
        if latest and page_token is not None:
            raise _invalid("latest=true 与 page_token 互斥")
        if page_token is not None and (type(page_token) is not int
                                       or page_token < 0):
            raise _invalid("page_token 须 sequence 整数 ≥0（bool 拒）")
        for name, v, enum in (("channel", channel, Channel),
                              ("kind", kind, MessageKind)):
            if v is None:
                continue
            if not isinstance(v, str):
                raise _invalid(f"{name} 须 str 或缺省")
            try:
                enum(v)
            except ValueError:
                raise _invalid(f"未知 {name}: {v!r}（可选: "
                               f"{'|'.join(e.value for e in enum)}）") from None
        for name, v in (("task_id", task_id), ("repo", repo), ("tag", tag),
                        ("from_principal_id", from_principal_id),
                        ("to_principal_id", to_principal_id)):
            if v is not None and not isinstance(v, str):
                raise _invalid(f"{name} 须 str 或缺省")
        flt = {"channel": channel, "task_id": task_id, "repo": repo,
               "kind": kind, "tag": tag,
               "from_principal_id": from_principal_id,
               "to_principal_id": to_principal_id}
        # scope 集每调用一次（行不变量，同 TaskService.list 口径），
        # 先廉价精确过滤再 scope，滤除行不触任务表扫描
        task_vis = (self._dispatch_visible(actor)
                    if role is Role.DISPATCHER else None)
        peer_repos = self._peer_repos(actor) if role is Role.WORKER else None
        rows = [r for r in self._store.messages_v4_all()
                if "expired_at_ms" not in r  # Req: F336 应用层过期过滤
                and all(v is None or r.get(k) == v for k, v in flt.items())
                and self._visible(actor, role, r, task_vis=task_vis,
                                  peer_repos=peer_repos)]
        rest = [r for r in rows if r["sequence"] > (page_token or 0)]
        if latest:  # Req: F402——尾窗升序、游标恒 null（读后无续页）
            return {"items": rest[-limit:], "next_page_token": None}
        page = rest[:limit]
        return {"items": page,
                "next_page_token": page[-1]["sequence"]
                if len(rest) > limit else None}

    def _visible(self, actor, role, row, *, task_vis=None, peer_repos=None):
        """scope：root 全量；dispatcher 任务闭包＋direct 自身＋staff；
        worker 任务 assignee/直接 own＋direct 自身＋同仓 peer；system＝
        root 全量＋显式 recipient（to_principal_id）可见（Req: F357）；
        peer/staff 对无份角色不出列。task_vis/peer_repos＝list 的行不变
        量预计算集（缺省惰性单行，get 路径）。"""
        if role is Role.ROOT:
            return True
        ch = row["channel"]
        if ch == "direct":
            return actor in (row["from_principal_id"],
                             row["to_principal_id"])
        if ch == "staff":
            return role is Role.DISPATCHER
        if ch == "task":
            tid = row.get("task_id")
            if role is Role.DISPATCHER:
                vis = task_vis if task_vis is not None \
                    else self._dispatch_visible(actor)
                return tid in vis
            t = self._store.get_task_v4(tid)
            return t is not None and (
                t.get("assignee_principal_id") == actor
                or t["owner_principal_id"] == actor)
        if ch == "peer":
            repos = peer_repos if peer_repos is not None \
                else self._peer_repos(actor)
            return role is Role.WORKER and row.get("repo") in repos
        if ch == "system":  # Req: F357——root 全量＋显式 recipient 可见
            return actor == row.get("to_principal_id")
        return False

    def _dispatch_visible(self, actor):
        """dispatcher 任务可见集：own ＋ parent/after 后代闭包（同 task）。"""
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
        return vis

    def _peer_repos(self, actor):
        """worker 同仓 peer scope：在任 assignee task 的非空 project_dir 集。"""
        return {r["project_dir"] for r in self._store.tasks_v4_all()
                if r.get("assignee_principal_id") == actor
                and r.get("project_dir")}

    # ---- pull/ack（Req: F335——纯只读投影＋单调游标 CAS） ----

    def pull(self, actor_principal_id, actor_role, *, limit=50):
        """个人 inbox 只读投影：task/direct/system to=self 且
        sequence>last_ack_sequence，升序取前 limit 条；零写零 operation
        （消息与 cursor 两路投影，不承诺并发写下同帧一致）。has_more＝
        还有未确认后续消息；duplicate_possible＝items 非空（at-least-once）。"""
        self._role(actor_role)  # 仅校验：pull 有意角色无关（任意角色仅 self）
        actor = self._seg(actor_principal_id)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise _invalid("limit 须 int 1..50（bool 拒）")
        cur = self._store.get_inbox_cursor(actor)
        rest = self._store.messages_v4_for_principal(
            actor, cur["last_ack_sequence"])
        page = rest[:limit]
        return {"items": page,
                "inbox": {"last_ack_sequence": cur["last_ack_sequence"],
                          "cursor_version": cur["cursor_version"]},
                "has_more": len(rest) > len(page),
                "duplicate_possible": bool(page)}

    def ack(self, actor_principal_id, actor_role, through_sequence,
            expected_cursor_version, operation_id):
        """单调 ack：through 只认已提交 sequence（未来/跳号空洞拒）；
        目标态快路径（last_ack>=through）在 execute 前返回当前游标
        reentered=True（不校验旧 expected、不增版本、不写 operation）；
        否则 expected_cursor_version 经 OperationService 版本闸（UoW 内
        权威复核）后 upsert_inbox_cursor＋operation 同事务提交。"""
        actor = self._seg(actor_principal_id)
        if ":" in actor:  # store ident 段保留分隔符（同 _op_id 口径）：写路径提前拒
            raise _invalid("principal_id 不得含保留分隔符 ':'")
        self._role(actor_role)
        self._op_id(operation_id)
        if type(through_sequence) is not int or through_sequence < 0:
            raise _invalid("through_sequence 须 int ≥0（bool 拒）")
        if type(expected_cursor_version) is not int \
                or expected_cursor_version < 0:
            raise _invalid("expected_cursor_version 须 int ≥0（bool 拒）")
        seqs = {m["sequence"] for m in self._store.messages_v4_all()}
        top = max(seqs, default=0)
        # 0＝游标原点恒合法；1..top 非在案号即弃单空洞（永不复用，拒绝无害）
        if through_sequence > top or (through_sequence != 0
                                      and through_sequence not in seqs):
            raise _invalid(f"through_sequence 越过已提交面: "
                           f"{through_sequence}（max={top}）")
        cur = self._store.get_inbox_cursor(actor)
        if cur["last_ack_sequence"] >= through_sequence:  # 目标态快路径
            return {"last_ack_sequence": cur["last_ack_sequence"],
                    "cursor_version": cur["cursor_version"],
                    "reentered": True}
        try:
            out = self._operations.execute(
                action="mailbox_ack", principal_id=actor,
                operation_id=operation_id,
                payload={"through_sequence": through_sequence},
                expected_version=expected_cursor_version,
                current_version=lambda: self._store.get_inbox_cursor(
                    actor)["cursor_version"],
                mutate=lambda: self._ack_mutate(actor, through_sequence))
        except _Fail as f:  # 已出 CM：事务回滚毕，转真 ApiError
            raise f.err from None
        return out.result

    def _ack_mutate(self, actor, through_sequence):
        cur = self._store.upsert_inbox_cursor(actor, through_sequence)
        return {"last_ack_sequence": cur["last_ack_sequence"],
                "cursor_version": cur["cursor_version"],
                "reentered": False}

    # ---- 保留维护（Req: F336——仅服务层，不暴露 HTTP/MCP） ----

    def maintain_retention(self, now_ms, operation_id):
        """peer/staff 保留策略（Req: F336）：created_at_ms<now-30天 或
        超出 (repo, channel) 最新 200 条的最旧记录过期——过期以
        expired_at_ms 墓碑写独立对象族 objects/v4-message-tombstones
        （原消息不可变对象与 sequence 零改写）；task/direct/system 永不
        过期不计数；已过期项跳过（二次维护零新增墓碑）。全部写经
        OperationService（principal 固定 pr-root-bootstrap，canonical
        payload 只含调用方 now_ms——过期集在 mutate 内派生避免幂等漂移，
        重放/冲突路径零扫描）。
        expired＝本次新增墓碑数；kept＝当前未过期消息总数。"""
        if type(now_ms) is not int or now_ms < 0:
            raise _invalid("now_ms 须 int ≥0（bool 拒）")
        self._op_id(operation_id)
        try:
            out = self._operations.execute(
                action="mailbox_retention",
                principal_id=_RETENTION_ACTOR,
                operation_id=operation_id, payload={"now_ms": now_ms},
                expected_version=None, current_version=lambda: None,
                mutate=lambda: self._retention_mutate(
                    self._retention_expire_set(now_ms), now_ms))
        except _Fail as f:  # 已出 CM：事务回滚毕，转真 ApiError
            raise f.err from None
        return out.result

    def _retention_expire_set(self, now_ms):
        """过期集派生（纯读，mutate 内调用——重放/冲突路径零扫描）：
        peer/staff 且未墓碑的行，按 30 天窗＋每 (repo, channel) 最新
        200 条外淘汰；同 (created_at_ms, sequence) 稳定排序。
        task/direct/system 不入候选。"""
        dead = set(self._store.message_tombstones_v4_all())
        groups = {}
        for r in self._store.messages_v4_all():
            if r["channel"] in _RETENTION_CHANNELS and r["id"] not in dead:
                groups.setdefault((r.get("repo"), r["channel"]),
                                  []).append(r)
        expire = set()
        for grp in groups.values():
            grp.sort(key=lambda r: (r["created_at_ms"], r["sequence"]))
            expire.update(r["id"] for r in grp
                          if r["created_at_ms"] < now_ms - _RETENTION_MS)
            excess = len(grp) - _RETENTION_KEEP
            if excess > 0:
                expire.update(r["id"] for r in grp[:excess])
        return expire

    def _retention_mutate(self, expire, now_ms):
        for mid in sorted(expire):
            self._store.put_message_tombstone_v4(mid, now_ms)
        dead = set(self._store.message_tombstones_v4_all())
        kept = sum(1 for r in self._store.messages_v4_all()
                   if r["id"] not in dead)
        return {"expired": len(expire), "kept": kept}
