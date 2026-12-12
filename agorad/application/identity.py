"""agorad.application.identity — v4 credential 签发/委派/root 轮换（Req: F318）。

规则全录 docs/reqs/entries/F318.md（目录公式 s<digest>、先落盘、
只清新目录、CAS 清旧、公开写经 OperationService、_Fail 壳；
Req: F319——目录按 token_sha256 派生，与 store 版本/墓碑数解耦）。
"""
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import secrets
import time
from typing import Optional, Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.gitstore import CredentialV4
from agorad.model import worker_principal_for_task

_ID_CHARSET = re.compile(r"[0-9A-Za-z][0-9A-Za-z._:@+-]*")
_BOOTSTRAP_PID = "pr-root-bootstrap"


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
    def uow(self): ...  # Req: F319——bootstrap/worker 签发真实调用面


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
    """credential 签发/委派/轮换/撤销入口（公开写经 OperationService）。"""
    def __init__(self, store: IdentityStore, operations: OperationService, *,
                 home, clock=None):
        self._store = store
        self._operations = operations
        self._home = os.fspath(home)
        self._clock = clock or (lambda: int(time.time() * 1000))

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
        if out.effect_count == 1:
            _cleanup_dir(self._home, old_dir)  # replayed 不重删
        return CredentialView(**out.result)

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
