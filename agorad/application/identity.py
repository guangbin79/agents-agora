"""agorad.application.identity — v4 credential 签发/委派/root 轮换（Req: F318）。

规则全录 docs/reqs/entries/F321.md（bind/heartbeat/redispatch、digest
pointer 兼容）与 F318.md（目录公式 s<digest>、先落盘、只清新目录、
CAS 清旧、公开写经 OperationService、_Fail 壳；Req: F319——目录按
token_sha256 派生，与 store 版本/墓碑数解耦）。
"""
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import secrets
import sys
import time
from typing import Optional, Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.access.credential_files_v4 import (SecretFileError,
                                               consume_pointer, read_pointer,
                                               write_root_descriptor)
from agorad.access.effect_runner import (RecoverableEffectError,
                                         UnrecoverableEffectError)
from agorad.application.operation import OperationService
from agorad.gitstore import CredentialV4
from agorad.model import (Role, SessionBinding, validate_bind,
                          worker_principal_for_task)

_ID_CHARSET = re.compile(r"[0-9A-Za-z][0-9A-Za-z._:@+-]*")
_BOOTSTRAP_PID = "pr-root-bootstrap"
_HEARTBEAT_MERGE_MS = 5_000  # last_contact 合并窗（Req: F321）


class _LivenessWait(ApiError):
    """换绑探活可等拒绝（目标 session 不 alive）——ApiError 子类作结构
    判别子：bind_pointer 转 Recoverable（run waiting，F382 评审环 R3），
    免 message 子串匹配的脆弱耦合；公开面 code 仍 state_conflict。"""


class _Fail(Exception):
    """mutate 内拒绝壳：CM 内抛本壳（事务回滚），CM 外转真 ApiError。"""
    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class IdentityStore(Protocol):
    """credential 持久化最小面（真实存储同形子集，实例注入）。"""
    def put_principal(self, principal_id, role) -> dict: ...
    def get_principal(self, principal_id): ...
    def put_credential_v4(self, rec: CredentialV4) -> CredentialV4: ...
    def credential_for_session(self, principal_id, session_id): ...
    def delete_credential_v4(self, principal_id, session_id,
                             revoked_at_ms) -> bool: ...
    def credential_v4_for_token(self, token_sha256): ...  # Req: F320
    def get_session_binding(self, principal_id): ...      # Req: F320
    def put_session_binding(self, principal_id, session_id, version,
                            active=True): ...             # Req: F321
    def session_binding_for_session(self, session_id): ...  # Req: F321
    def credentials_v4_all(self): ...                     # Req: F323
    def session_bindings_all(self): ...                   # Req: F323
    def uow(self): ...  # Req: F319——bootstrap/worker 签发真实调用面


@runtime_checkable
class SessionGateway(Protocol):
    """session 探活最小面（Req: F321）：换绑闸唯一活源；缺席（None 注入）
    禁换绑。"""
    def alive(self, session_id) -> bool: ...


@dataclasses.dataclass(frozen=True)
class CredentialView:
    """签发结果投影：零 token 字段，JSON 不含 token 明文。"""

    principal_id: str
    session_id: Optional[str]
    role: str
    version: int
    created_at_ms: int
    pointer_file: str
    token_file: str


def _v4_seg(name) -> str:
    seg = str(name)
    if not _ID_CHARSET.fullmatch(seg) or ":" in seg:
        raise ApiError(code="invalid_argument",
                       message=f"非法 id 段: {name!r}（白字符集外或含 ':'）")
    return seg


def _sess_seg(session_id) -> str:
    if session_id is None:
        return "root"
    sess = _v4_seg(session_id)
    if sess == "root":  # None session 哨兵段
        raise ApiError(code="invalid_argument",
                       message=f"session_id {session_id!r} 撞哨兵段")
    return sess


def _named_session(session_id):
    """bind/redispatch 目标 session 闸：须具名 str（None 是 root 牌哨兵
    值——_sess_seg 对 None 不抛，显式拒防裸 StorageError 下漏）。"""
    if not isinstance(session_id, str):
        raise ApiError(code="invalid_argument",
                       message=f"session_id 须非空 str: {session_id!r}")
    return _sess_seg(session_id)


def _paths(principal_id, session_id, digest16) -> tuple:
    # $HOME/bootstrap/<principal>/<session-or-root>/s<token_sha256[:16]>
    # （Req: F319——摘要派生，与 store 版本/墓碑数解耦；home 相对）
    pid = _v4_seg(principal_id)
    d = f"bootstrap/{pid}/{_sess_seg(session_id)}/s{digest16}"
    return d, f"{d}/credential.json", f"{d}/credential.token"


def _write_secret(home, dir_rel, pointer_file, token_file, token,
                  principal_id, session_id, expires_at_ms) -> None:
    """先落盘（token 先 pointer 后）再 journal；O_EXCL 0600；零 token 外泄。"""
    os.makedirs(os.path.join(home, dir_rel), exist_ok=True)
    pointer = json.dumps({"version": 1, "principal_id": principal_id,
                          "session_id": session_id, "token_file": token_file,
                          "expires_at_ms": expires_at_ms}, sort_keys=True,
                         ensure_ascii=False).encode()
    for rel, data in ((token_file, token.encode("utf-8")),
                      (pointer_file, pointer)):
        fd = os.open(os.path.join(home, rel),
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)


def _cleanup_dir(home, dir_rel):
    # best-effort 清签发目录＋新建空父级（OSError 抑制——绝不触旧 live）
    for rel in (f"{dir_rel}/credential.json", f"{dir_rel}/credential.token"):
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(home, rel))
    d = os.path.join(home, dir_rel)
    for p in (d, os.path.dirname(d), os.path.dirname(os.path.dirname(d))):
        with contextlib.suppress(OSError):
            os.rmdir(p)


class IdentityService:
    """credential 签发/委派/轮换/撤销/绑定入口（公开写经 OperationService）。"""
    def __init__(self, store: IdentityStore, operations: OperationService, *,
                 home, clock=None, sessions: Optional[SessionGateway] = None):
        self._store = store
        self._operations = operations
        self._home = os.fspath(home)
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._sessions = sessions  # Req: F321——探活闸；None 禁换绑
        # shortcut: _contacts 按 principal 只增无淘汰——长驻进程随 task 数
        # 慢涨（每条仅一个 int）；需要上界时换 LRU，勿破坏 last_contact 读值
        self._contacts = {}  # last_contact 易失面（Req: F321，零持久化）

    def _cur_ver(self, principal_id, session_id=None):
        """CAS 面版本（缺席 None——OperationService 版本闸跳过）。"""
        live = self._store.credential_for_session(principal_id, session_id)
        return live.version if live is not None else None

    def authenticate(self, token, session_id) -> Optional[dict]:
        """bearer 认证（Req: F320）：token 非空 str→sha256→store 按
        摘要找 live credential；root 不钉 session；非 root 还须
        credential.session==传入 session 且 binding.session==传入 session
        且 active，否则 None。成功恰五键、零 token 明文；失败一律 None
        （不区分原因，防探测）。"""
        if not isinstance(token, str) or not token:
            return None
        rec = self._store.credential_v4_for_token(
            hashlib.sha256(token.encode("utf-8")).hexdigest())
        if rec is None:
            return None
        if rec.role != "root":
            binding = self._store.get_session_binding(rec.principal_id)
            if (rec.session_id != session_id or binding is None
                    or binding["session_id"] != session_id
                    or binding["active"] is not True):
                return None
        return {"principal_id": rec.principal_id, "role": rec.role,
                "session_id": rec.session_id, "version": rec.version,
                "created_at_ms": rec.created_at_ms}

    # ---- 绑定 / 心跳（Req: F321） ----

    @staticmethod
    def _role_enum(role):
        """Role 枚举转换：str→Role，未知值 invalid_argument（fail-closed）。"""
        if isinstance(role, Role):
            return role
        try:
            return Role(role)
        except ValueError:
            raise ApiError(code="invalid_argument",
                           message=f"未知 role: {role!r}") from None

    @staticmethod
    def _binding_model(d):
        """store dict→SessionBinding 纯模型（validate_bind 入参形）。"""
        return SessionBinding(**d) if d is not None else None

    def _validate_bind(self, pid, session_id, expected, actor, actor_role):
        """validate_bind 组装：current/occupying 现读＋占用者 Role 转换
        （占用者缺席按非 root 处理——fail-closed 拒）。"""
        current = self._store.get_session_binding(pid)
        occupying = self._store.session_binding_for_session(session_id)
        occ_role = None
        if occupying is not None and occupying["principal_id"] != pid:
            row = self._store.get_principal(occupying["principal_id"])
            occ_role = self._role_enum(row["role"]) if row is not None else None
        return validate_bind(
            self._binding_model(current), pid, session_id, expected,
            occupying_principal_id=(occupying["principal_id"]
                                    if occupying is not None else None),
            occupying_principal_role=occ_role,
            actor_principal_id=actor, actor_role=actor_role)

    def _liveness_gate(self, current, session_id):
        """换绑探活闸（Req: F321）：有 current 即换绑面——目标须 alive、
        旧号（异于目标时）须不 alive；sessions=None 一律 state_conflict。
        首绑（current 缺席）零探活。"""
        if current is None:
            return
        if self._sessions is None:
            raise ApiError(code="state_conflict",
                           message="探活不可用（sessions 未注入），禁换绑")
        if not self._sessions.alive(session_id):
            raise _LivenessWait(
                code="state_conflict",
                message=f"目标 session 不 alive: {session_id!r}")
        old = current["session_id"]
        if old != session_id and self._sessions.alive(old):
            raise ApiError(code="state_conflict",
                           message=f"旧 session 仍 alive: {old!r}")

    def _bind_mutate(self, pid, session_id, expected, actor, actor_role,
                     token_sha256):
        """UoW 内复核＋落账：先活性＋摘要复核（Req: F322——bind 预检的
        CAS 面是 binding 版本，与 revoke 的 credential 版本不同面，预检后
        execute 前并发 revoke/重签可插窗成死绑定；摘要复核兼防重签后
        「只查存在性」漏判）；再重新 validate（current/occupying 现读）；
        换绑 delete 旧 credential＋put binding 同 UoW（旧 token 失效）；
        同目标 active 幂等不重写。记账面 pointer_consumed 恒 False——
        消费在提交后进行，重放不读文件。validate 的 ApiError 经 _Fail 壳
        穿 UoW CM（frozen 异常不可过 CM，同 _issue）。"""
        live = self._store.credential_for_session(pid, session_id)
        if live is None or live.token_sha256 != token_sha256:
            raise _Fail(ApiError(code="state_conflict",
                                 message="credential 已撤销或摘要不符"
                                         "（指针保留）"))
        try:
            binding = self._validate_bind(pid, session_id, expected, actor,
                                          actor_role)
        except ApiError as err:
            raise _Fail(err) from None
        current = self._store.get_session_binding(pid)
        if current is None or binding.version != current["version"]:
            self._store.put_session_binding(pid, session_id, binding.version)
        if current is not None and current["session_id"] != session_id:
            self._store.delete_credential_v4(pid, current["session_id"],
                                             self._clock())
        return {"principal_id": pid, "session_id": session_id,
                "version": binding.version, "active": True,
                "pointer_consumed": False}

    def _binding_version_or_zero(self, pid):
        """CAS 面：binding 缺席映射 0（版本闸以 int 比较，None 伤首绑）。"""
        cur = self._store.get_session_binding(pid)
        return cur["version"] if cur is not None else 0

    def bind(self, principal_id, session_id, expected_binding_version,
             pointer_file, actor_principal_id, actor_role,
             operation_id, *, pointer_digest=None) -> dict:
        """session 绑定（Req: F321）：replay 幂等探针→read_pointer 摘要
        对账（无 live credential/摘要不符 state_conflict 指针保留）→
        授权（非 root 仅自绑）→探活闸→CAS＋validate→提交后 consume。
        UoW mutate 内重做活性＋摘要复核（Req: F322——预检与 execute 不同
        CAS 面，并发 revoke 竞窗拒于提交前）。
        返回 {principal_id,session_id,version,active,pointer_consumed}；
        消费失败不回滚（False），重放返记账面结果（True 态由指针缺席
        自证）。expected_version 逐字透传（canonical 跨重启稳定）。
        pointer_digest＝内部缝（仅 bind_pointer，Req: F382 评审环 R1）：
        指针缺席且该 16 hex 与 live credential 摘要前缀对账成立，文件
        证明由摘要等价替代（join 面消费先于外层提交的崩窗恢复）；公开
        session.bind 不传，恒须文件。"""
        pid = _v4_seg(principal_id)
        _named_session(session_id)  # None/非 str/哨兵段拒
        if type(expected_binding_version) is not int:
            raise ApiError(code="invalid_argument",
                           message="expected_binding_version 须 int")
        actor = _v4_seg(actor_principal_id)
        actor_role = self._role_enum(actor_role)
        if actor_role != Role.ROOT and actor != pid:
            raise ApiError(code="unauthorized", message="非 root 仅可自绑")
        payload = {"principal_id": pid, "session_id": session_id,
                   "pointer_file": pointer_file}
        pre = self._operations.replay(
            action="bind_session", principal_id=actor,
            operation_id=operation_id, payload=payload,
            expected_version=expected_binding_version)
        if pre is not None:  # 已消费 pointer 的同 operation 重放，不读文件
            return dict(pre.result)
        missing_pointer = False
        try:
            issue = read_pointer(self._home, pointer_file, pid, session_id)
        except SecretFileError as err:
            if err.code != "pointer_missing" or pointer_digest is None:
                raise  # 伪造/越权/过期/坏形不恢复——原样外泄（指针保留）
            missing_pointer = True  # 崩窗候选——digest 对账在统一 live 读后
        live = self._store.credential_for_session(pid, session_id)
        if live is None:
            raise ApiError(code="state_conflict",
                           message="无 live credential 可对账（指针保留）")
        if missing_pointer:  # R2 单读：对账与 digest_ref 同源，零 TOCTOU 窗
            if pointer_digest != live.token_sha256[:16]:
                raise ApiError(code="state_conflict",
                               message="指针缺席且摘要对账不符（指针保留）")
            issue = None  # 摘要对账成立：消费崩窗恢复（bind_pointer 缝）
        elif live.token_sha256 != issue.token_sha256:
            raise ApiError(code="state_conflict",
                           message="pointer token 与 live credential "
                                   "摘要不符（指针保留）")
        digest_ref = live.token_sha256 if issue is None \
            else issue.token_sha256
        self._liveness_gate(self._store.get_session_binding(pid), session_id)
        self._validate_bind(pid, session_id, expected_binding_version,
                            actor, actor_role)
        try:
            out = self._operations.execute(
                action="bind_session", principal_id=actor,
                operation_id=operation_id, payload=payload,
                expected_version=expected_binding_version,
                current_version=lambda: self._binding_version_or_zero(pid),
                mutate=lambda: self._bind_mutate(pid, session_id,
                                                 expected_binding_version,
                                                 actor, actor_role,
                                                 digest_ref))
        except _Fail as f:  # mutate 内业务拒绝壳出 CM 后转真 ApiError
            raise f.err from None
        result = dict(out.result)
        try:
            consume_pointer(self._home, pointer_file, pid, session_id)
            result["pointer_consumed"] = True
        except SecretFileError:
            result["pointer_consumed"] = False  # 绑定已提交，不回滚
        return result

    def heartbeat(self, token, session_id):
        """bearer 认证通过才记 principal 的 last_contact（易失内存面）：
        5 秒合并、零 operation 记录、零 task 进度写；认证失败 None。"""
        auth = self.authenticate(token, session_id)
        if auth is None:
            return None
        pid = auth["principal_id"]
        now = self._clock()
        last = self._contacts.get(pid)
        if last is None or now - last >= _HEARTBEAT_MERGE_MS:
            self._contacts[pid] = now
        return self._contacts[pid]

    def last_contact(self, principal_id):
        """读 last_contact（易失）：缺席 None。"""
        return self._contacts.get(principal_id)

    # ---- v4 元数据查询（Req: F323——scope 过滤在服务，零 token 零摘要） ----

    @staticmethod
    def _credential_meta(rec: CredentialV4) -> dict:
        return {"principal_id": rec.principal_id,
                "session_id": rec.session_id, "role": rec.role,
                "version": rec.version, "created_at_ms": rec.created_at_ms,
                "revoked_at_ms": rec.revoked_at_ms}

    def _scope_gate(self, actor_principal_id, actor_role, principal_id):
        """非 root 仅自身资源；越权 unauthorized（root 全能力放行）。"""
        if actor_role != "root" and actor_principal_id != principal_id:
            raise ApiError(code="unauthorized",
                           message="非 root 仅可查自身资源")
        return _v4_seg(principal_id)

    def _scoped_rows(self, rows, actor_principal_id, actor_role,
                     principal_id):
        """列表 scope 过滤：非 root 强制自身；root 可选 principal 过滤。"""
        if actor_role == "root":
            pid = _v4_seg(principal_id) if principal_id is not None else None
        else:
            pid = _v4_seg(actor_principal_id)
            if principal_id is not None and principal_id != pid:
                raise ApiError(code="unauthorized",
                               message="非 root 仅可查自身资源")
        return ([r for r in rows if r["principal_id"] == pid]
                if pid is not None else rows)

    def get_credential(self, actor_principal_id, actor_role, principal_id,
                       session_id) -> dict:
        pid = self._scope_gate(actor_principal_id, actor_role, principal_id)
        _sess_seg(session_id)  # 形状闸（None=root 牌合法）
        for rec in self._store.credentials_v4_all():
            if (rec.principal_id == pid
                    and rec.session_id == session_id):
                return self._credential_meta(rec)
        raise ApiError(code="not_found",
                       message=f"credential 不存在: {pid}/{session_id}")

    def list_credentials(self, actor_principal_id, actor_role,
                         principal_id=None) -> dict:
        rows = [self._credential_meta(rec)
                for rec in self._store.credentials_v4_all()]
        return {"credentials": self._scoped_rows(rows, actor_principal_id,
                                                 actor_role, principal_id)}

    def get_binding(self, actor_principal_id, actor_role,
                    principal_id) -> dict:
        pid = self._scope_gate(actor_principal_id, actor_role, principal_id)
        row = self._store.get_session_binding(pid)
        if row is None:
            raise ApiError(code="not_found",
                           message=f"binding 不存在: {pid}")
        return dict(row)

    def list_bindings(self, actor_principal_id, actor_role,
                      principal_id=None) -> dict:
        rows = self._scoped_rows(self._store.session_bindings_all(),
                                 actor_principal_id, actor_role,
                                 principal_id)
        return {"bindings": rows}

    def _view(self, rec: CredentialV4, pointer_file, token_file):
        return CredentialView(principal_id=rec.principal_id,
                              session_id=rec.session_id, role=rec.role,
                              version=rec.version, created_at_ms=rec.created_at_ms,
                              pointer_file=pointer_file, token_file=token_file)

    def _stage(self, pid, session_id):
        _v4_seg(pid)
        _sess_seg(session_id)  # 段校验先闸（先闸后触存储）
        now = self._clock()
        token = secrets.token_urlsafe(32)  # 先 token+sha，后按 sha 选目录
        sha = hashlib.sha256(token.encode("utf-8")).hexdigest()
        dir_rel, pfile, tfile = _paths(pid, session_id, sha[:16])
        _write_secret(self._home, dir_rel, pfile, tfile, token, pid,
                      session_id, now + 3_600_000)
        return dir_rel, pfile, tfile, sha, now

    def _guard(self, dir_rel, run):
        # execute 外壳：抛错/replay 只清新目录，绝不动旧 live secret
        try:
            out = run()
        except BaseException as exc:
            _cleanup_dir(self._home, dir_rel)
            raise (exc.err if isinstance(exc, _Fail) else exc) from None
        if getattr(out, "replayed", False):
            _cleanup_dir(self._home, dir_rel)  # 重放零新 secret
        return out

    # ---- 签发（issue_dispatcher / issue_root 共同尾部） ----

    def _issue(self, action, actor_pid, principal_id, session_id,
               operation_id, *, gen_prefix, new_role, expect_role, live_msg):
        actor_pid = _v4_seg(actor_pid)  # operation 键＝签发者（生成 pid 不稳定）
        generated = principal_id is None
        if generated:
            principal_id = f"{gen_prefix}{secrets.token_hex(8)}"
        pid = _v4_seg(principal_id)
        payload = {"principal_id": None if generated else principal_id,
                   "session_id": session_id}  # 原始实参——重放 canonical 稳定
        dir_rel, pfile, tfile, sha, now = self._stage(pid, session_id)

        def mutate():
            row = self._store.get_principal(pid)
            if generated:  # None 生成新主体（生成 id 撞既有 fail-closed）
                if row is not None:
                    raise _Fail(ApiError(code="state_conflict",
                                     message="principal 已存在"))
                self._store.put_principal(pid, new_role)
                role = new_role
            elif row is None:  # 委派既有 principal
                raise _Fail(ApiError(code="state_conflict",
                                         message="principal 不存在，不可委派"))
            else:
                role = row["role"]
                if ((expect_role is not None and role != expect_role)
                        or (expect_role is None and role == "root")):
                    raise _Fail(ApiError(
                    code="state_conflict",
                    message=f"principal role={role!r} 与 {action} 不符"))
            if self._store.credential_for_session(pid, session_id) is not None:
                raise _Fail(ApiError(code="state_conflict", message=live_msg))
            rec = self._store.put_credential_v4(CredentialV4(
                principal_id=pid, session_id=session_id, role=role,
                token_sha256=sha, created_at_ms=now))
            return dataclasses.asdict(self._view(rec, pfile, tfile))

        out = self._guard(dir_rel, lambda: self._operations.execute(
            action=action, principal_id=actor_pid, operation_id=operation_id,
            payload=payload, expected_version=None,  # 新签发零 CAS
            current_version=lambda: None, mutate=mutate))
        return CredentialView(**out.result)

    def issue_dispatcher(self, actor_principal_id, actor_role, principal_id,
                         session_id, operation_id) -> CredentialView:
        """None 生成 pr-dispatcher-<hex>；给定委派既有非 root principal。"""
        if actor_role != "root":
            raise ApiError(code="unauthorized", message="仅 root 可执行")
        return self._issue(
            "issue_dispatcher", actor_principal_id, principal_id, session_id,
            operation_id, gen_prefix="pr-dispatcher-", new_role="dispatcher",
            expect_role=None,
            live_msg="已有 live 同(principal,session) credential")

    def issue_root(self, actor_principal_id, actor_role, principal_id,
                   operation_id) -> CredentialView:
        """root 牌 session 恒 None；已有 live 冲突指向 rotate_root。"""
        if actor_role != "root":
            raise ApiError(code="unauthorized", message="仅 root 可执行")
        return self._issue(
            "issue_root", actor_principal_id, principal_id, None,
            operation_id, gen_prefix="pr-root-", new_role="root",
            expect_role=None if principal_id is None else "root",
            live_msg="已有 live root credential——请用 rotate_root 轮换")

    # ---- 组合根内部专用（公开 HTTP 不得调用） ----

    def bootstrap_root(self) -> CredentialView:
        """固定 pr-root-bootstrap；已有 live 原样返回 view（零重签）。"""
        live = self._store.credential_for_session(_BOOTSTRAP_PID, None)
        if live is not None:
            _, pfile, tfile = _paths(_BOOTSTRAP_PID, None,
                                     live.token_sha256[:16])  # 摘要精确展示
            return self._view(live, pfile, tfile)
        dir_rel, pfile, tfile, sha, now = self._stage(_BOOTSTRAP_PID, None)

        def run():
            with self._store.uow():
                if self._store.get_principal(_BOOTSTRAP_PID) is None:
                    self._store.put_principal(_BOOTSTRAP_PID, "root")
                return self._store.put_credential_v4(CredentialV4(
                    principal_id=_BOOTSTRAP_PID, session_id=None,
                    role="root", token_sha256=sha,
                    created_at_ms=now))

        rec = self._guard(dir_rel, run)
        return self._view(rec, pfile, tfile)

    # ---- 轮换 / 撤销 ----

    def rotate_root(self, actor_principal_id, actor_role,
                    operation_id) -> CredentialView:
        """仅轮换调用者 root principal：CAS 旧版本，UoW 内 delete→put；
        effect_count==1 才清旧目录，replayed 不重删。"""
        if actor_role != "root":
            raise ApiError(code="unauthorized", message="仅 root 可执行")
        pid = _v4_seg(actor_principal_id)
        old = self._store.credential_for_session(pid, None)
        if old is None:
            raise ApiError(code="state_conflict",
                           message="无 live root credential 可轮换")
        old_dir = _paths(pid, None, old.token_sha256[:16])[0]  # 摘要精确清旧
        new_dir, pfile, tfile, sha, now = self._stage(pid, None)

        def mutate():
            live = self._store.credential_for_session(pid, None)
            if live is None or live.version != old.version:  # UoW 内复核
                raise _Fail(ApiError(code="version_conflict",
                                     message="root credential 版本已漂移"))
            self._store.delete_credential_v4(pid, None, self._clock())
            rec = self._store.put_credential_v4(CredentialV4(
                principal_id=pid, session_id=None, role="root",
                token_sha256=sha, created_at_ms=now))
            return dataclasses.asdict(self._view(rec, pfile, tfile))

        out = self._guard(new_dir, lambda: self._operations.execute(
            action="rotate_root", principal_id=pid,
            operation_id=operation_id, payload={"principal_id": pid},
            expected_version=old.version,
            current_version=lambda: self._cur_ver(pid), mutate=mutate))
        view = CredentialView(**out.result)
        if out.effect_count == 1:
            _cleanup_dir(self._home, old_dir)  # replayed 不重删
            try:  # Req: F404——重写在凭据提交之后：失败不回滚已提交凭据，
                # stderr 可观测，重启经 write_root_descriptor 自愈
                # （崩溃窗与自愈路径录 F404.md）
                write_root_descriptor(self._home, view)
            except (SecretFileError, OSError) as exc:
                print(f"agorad-v4 rotate_root: root.json 刷新失败"
                      f"（新凭据已生效，重启自愈）: {exc}",
                      file=sys.stderr, flush=True)
        return view

    def revoke_session(self, principal_id, session_id, actor_principal_id,
                       actor_role, operation_id) -> dict:
        """root 或本人；live 才 True、缺席/已撤 False；CAS 旧版本。"""
        pid = _v4_seg(principal_id)
        _paths(pid, session_id, 0)  # 形状/保留段同闸（None=root 牌合法）
        if actor_role != "root" and actor_principal_id != principal_id:
            raise ApiError(code="unauthorized", message="仅 root 或本人可撤销")
        old = self._store.credential_for_session(pid, session_id)

        def mutate():
            if self._store.credential_for_session(pid, session_id) is None:
                return {"revoked": False}
            self._store.delete_credential_v4(pid, session_id, self._clock())
            return {"revoked": True}

        out = self._operations.execute(
            action="revoke_session", principal_id=pid,
            operation_id=operation_id,
            payload={"principal_id": pid, "session_id": session_id},
            expected_version=old.version if old is not None else None,
            current_version=lambda: self._cur_ver(pid, session_id),
            mutate=mutate)
        if old is not None and out.effect_count == 1 \
                and out.result.get("revoked"):
            # 预读 None 而 UoW 内现 live 的并发角：不猜路径、跳过清理
            # （宁留孤儿、不误删）；此处 CAS 保证旧记录未漂移，摘要精确。
            _cleanup_dir(self._home,
                         _paths(pid, session_id, old.token_sha256[:16])[0])
        return dict(out.result)

    # ---- P2 内部挂钩（公开 HTTP 不得调用） ----

    def current_session(self, principal_id) -> Optional[str]:
        """当前 active binding 的 session id（无绑定/未 active→None）——
        只读零 operation（Req: F342 恢复面探旧号；F341 bind 闸鸭子面）。"""
        binding = self._store.get_session_binding(principal_id)
        if binding is None or binding.get("active") is not True:
            return None
        return binding.get("session_id")

    def bind_pointer(self, principal_id, session_id, pointer_file) -> dict:
        """dispatch bind 效果缝合口（Req: F382，effect_runner F341 鸭子面
        bind_pointer(pid, sid, pointer)）：worker 自名义 pointer 自证绑定。
        expected_version CAS＝现 binding 版本（None→0，_binding_version_
        or_zero 单源）；operation_id 派生 pointer 摘要段（s<sha16> 目录
        名）——同 pointer 单一 operation 键，revoke/重签生新 pointer 即
        新键（确定性裸键会随 pointer_file/expected 漂移死锁，B 册 R1
        同戒）。effect UoW 面两适配（F382 评审环 R1/R2）：①语义拒绝统一
        转 effect 错误型——frozen ApiError 不可穿 effect 的裸 store UoW
        CM（F317，实测 FrozenInstanceError）；SecretFileError 同壳
        （plain 但 _mutate 只认 Unrecoverable，否则 500 循环楔死）。
        分类：version_conflict 与换绑探活可等拒绝（_LivenessWait 结构
        判别子，R3 免 message 子串耦合）→Recoverable（重派生/可等
        收敛，run waiting，F341 口径）；其余（摘要不符/
        失效/占用/idempotency/坏形/过期等指针专属永久事实）→
        Unrecoverable(code=api code)——_mutate 落账重放零重执行，run
        failed＋task blocked（blocked 可重派新 pointer 收敛，不楔 500
        循环）。②pointer 缺席恢复：bind 的消费在 join 面先于外层
        effect 提交，commit 失败/崩溃窗「指针已消费零记录」经
        pointer_digest 与 live credential 对账补齐（仅内部缝开放；公开
        session.bind 不传，恒须文件证明）。"""
        try:
            pid = _v4_seg(principal_id)
            _named_session(session_id)
            if not isinstance(pointer_file, str) or not pointer_file:
                raise ApiError(code="invalid_argument",
                               message="pointer_file 须非空 str")
            digest = os.path.basename(os.path.dirname(pointer_file))
            version = self._binding_version_or_zero(pid)
            return self.bind(pid, session_id, version, pointer_file, pid,
                             "worker", f"bind-pointer-{digest}",
                             pointer_digest=digest[1:] if
                             digest.startswith("s") else None)
        except ApiError as err:  # frozen 不可穿裸 UoW CM——plain 壳外泄
            if err.code == "version_conflict" or isinstance(
                    err, _LivenessWait):  # 可等/重派生——run waiting（R3
                # 结构判别：子类免 message 子串脆弱耦合）
                raise RecoverableEffectError(str(err)) from None
            raise UnrecoverableEffectError(str(err),
                                           code=err.code) from None
        except SecretFileError as err:  # 过期/坏形/伪造——指针专属永久事实
            raise UnrecoverableEffectError(str(err),
                                           code=err.code) from None

    def create_worker_identity(self, task_id, session_id) -> CredentialView:
        """worker_principal_for_task 稳定 id；新 session 新 secret 路径。"""
        pid = _v4_seg(worker_principal_for_task(task_id))
        dir_rel, pfile, tfile, sha, now = self._stage(pid, session_id)

        def run():
            with self._store.uow():
                if self._store.get_principal(pid) is None:
                    self._store.put_principal(pid, "worker")
                if self._store.credential_for_session(pid, session_id) is not None:
                    raise _Fail(ApiError(
                        code="state_conflict",
                        message="已有 live 同(principal,session) credential"))
                return self._store.put_credential_v4(CredentialV4(
                    principal_id=pid, session_id=session_id, role="worker",
                    token_sha256=sha, created_at_ms=now))

        rec = self._guard(dir_rel, run)
        return self._view(rec, pfile, tfile)

    def redispatch_worker_identity(self, task_id, new_session_id) -> dict:
        """同 task 复用 worker principal 的重派入口（Req: F321）：同
        new_session 已 active 绑定幂等返回（不读 pointer）；live 在则
        复用 view，缺席才 create_worker_identity（原 state_conflict 语义
        不变）；随后 bind 新 session（换绑经探活闸、旧 token 同 UoW
        撤销）。返回 {credential: CredentialView, binding: dict} 无 token。
        内部 bind 以 worker 自身名义记账，operation_id 用一次性随机值——
        确定性 id 会在 revoke 重签/回派旧 session 等序列下 canonical 漂移
        （pointer_file/expected_version 变）引发 idempotency_conflict 死锁
        （B 册 R1）；重试幂等由「同 session active 绑定 early-return」与
        live+binding 状态承担，未提交失败零 operation 残留。"""
        pid = _v4_seg(worker_principal_for_task(task_id))
        _named_session(new_session_id)
        live = self._store.credential_for_session(pid, new_session_id)
        binding = self._store.get_session_binding(pid)
        if (live is not None and binding is not None and binding["active"]
                and binding["session_id"] == new_session_id):
            return {"credential": self._view(live, *_paths(
                        pid, new_session_id, live.token_sha256[:16])[1:]),
                    "binding": dict(binding)}  # 幂等：不读 pointer
        if live is None:
            credential = self.create_worker_identity(task_id, new_session_id)
        else:  # live 在而未绑：复用现 view（不重签）
            credential = self._view(live, *_paths(
                pid, new_session_id, live.token_sha256[:16])[1:])
        row = self._store.get_principal(pid)
        if row is None:
            raise ApiError(code="state_conflict", message="principal 不存在")
        current = self._store.get_session_binding(pid)
        self.bind(pid, new_session_id,
                  current["version"] if current is not None else 0,
                  credential.pointer_file, pid, row["role"],
                  f"redispatch-{secrets.token_hex(8)}")
        return {"credential": credential,
                "binding": self._store.get_session_binding(pid)}
