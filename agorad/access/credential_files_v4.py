"""Req: F315 — API v4 一次性 secret 文件（签发/单次消费/清理）。

仅 stdlib、零 agorad 依赖（Role 以 str 承载，禁 import agorad.model——
分层守卫 test_architecture）。dsh/pi 路径映射留后续适配器。

布局：home 相对固定键位 .agora/credential.token 明文牌（0600）与
.agora/credential.json 一次性指针（0600），JSON={version, principal_id,
session_id, token_file, expires_at_ms}。签发 os.open(O_CREAT|O_EXCL,
0600)＋fchmod 钉死＋os.replace 原子换名——自诞生即 0600，无先建后
chmod 窗；消费指针/token 一律 O_NOFOLLOW＋常规文件校验；路径白名单＝
指针须 home 相对（禁绝对路径/../段），token_file 逐字白名单＝指针同
目录推导的 credential.token（Req: F321——.agora 与 digest 目录两形均
合法，绝对路径/../他名/跨目录拒）；成功读才删指针（单次消费），校验
拒路径不消费不删除；错误一律 SecretFileError(code)：pointer_missing/
pointer_forbidden/pointer_invalid/pointer_expired/identity_mismatch。
Req: F404——write_root_descriptor 写 .agora/root.json 恰五键 root 描述
符（0600、tmp+replace、零 token 明文），启动与 rotate_root 首效单源。
issue_secret 只限 UoW 外调用（先落盘后记账——签发铁则）。
"""
import contextlib
import dataclasses
import hashlib
import json
import os
import secrets
import stat
import time

POINTER_VERSION = 1
TOKEN_FILE = ".agora/credential.token"   # token 文件唯一键位（逐字白名单）
POINTER_FILE = ".agora/credential.json"  # 缺省指针键位
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)  # FIFO/设备 open 挂死防御（B 册）


class SecretFileError(Exception):
    """secret 文件存储/安全错（code 明确分类，调用方按 code 处置）。"""

    def __init__(self, code, message):
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclasses.dataclass(frozen=True)
class SecretIssue:
    """一次签发结果：明文 token 仅存内存面，落盘只有本文件对。"""
    token: str
    token_file: str
    pointer_file: str
    token_sha256: str


def _sha256_hex(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _safe_rel(path) -> str:
    """home 相对路径白名单：非空 str、禁绝对路径/..段/空段/反斜杠。"""
    if (not isinstance(path, str) or not path
            or os.path.isabs(path) or "\\" in path):
        raise SecretFileError("pointer_forbidden", f"路径须为 home 相对: {path!r}")
    if any(p in ("", ".", "..") for p in path.split("/")):
        raise SecretFileError("pointer_forbidden", f"路径段含禁用段: {path!r}")
    return path


def _read_regular(full, code_missing) -> bytes:
    """O_NOFOLLOW 打开＋常规文件校验＋整读（符号链接/ELOOP 拒）。"""
    try:
        fd = os.open(full, os.O_RDONLY | _NOFOLLOW | _NONBLOCK)
    except FileNotFoundError:
        raise SecretFileError(code_missing, f"文件缺席: {full}")
    except OSError:  # ELOOP＝符号链接、EPERM 等——同一 forbidden 码
        raise SecretFileError("pointer_forbidden",
                              f"非直接常规文件（O_NOFOLLOW 拒）: {full}")
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SecretFileError("pointer_forbidden", f"非常规文件: {full}")
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
    finally:
        os.close(fd)


def _atomic_write_0600(full, data: bytes):
    """原子写：临时件 O_CREAT|O_EXCL 0600＋fchmod 钉死（umask 只减不增窗）
    ＋os.replace 换名。"""
    tmp = f"{full}.tmp.{os.getpid()}.{secrets.token_hex(6)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, full)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_root_descriptor(home, view) -> None:
    """Req: F404——root descriptor 恰五键 {version:1, principal_id,
    session_id:null, role:"root", token_file}（token_file 须 home 相对，
    零 token 明文）tmp+replace 原子落盘 0600；启动与 rotate_root 单源。"""
    home = os.fspath(home)
    token_file = _safe_rel(view.token_file)
    if not isinstance(view.principal_id, str) or not view.principal_id:
        raise SecretFileError("pointer_invalid", "principal_id 须非空 str")
    agora = os.path.join(home, ".agora")
    try:
        os.makedirs(agora, exist_ok=True)
    except OSError as exc:  # .agora 被普通文件占位等——契约错误面
        raise SecretFileError("pointer_forbidden",
                              f".agora 目录不可建: {exc}") from None
    data = json.dumps({"version": POINTER_VERSION,
                       "principal_id": view.principal_id,
                       "session_id": None, "role": "root",
                       "token_file": token_file},
                      ensure_ascii=False).encode("utf-8")
    _atomic_write_0600(os.path.join(agora, "root.json"), data + b"\n")


def issue_secret(home, principal_id, session_id, role: str,
                 expires_at_ms) -> SecretIssue:
    """签发一对 secret 文件（仅限 UoW 外调用——先落盘后记账）。root 允许
    session_id=None，其他 role 必须非空 session（同 gitstore 契约）。"""
    home = os.fspath(home)
    if not isinstance(principal_id, str) or not principal_id:
        raise SecretFileError("pointer_invalid", "principal_id 须非空 str")
    if role == "root":  # root 允许 None；其余 role 必须非空 session
        ok = session_id is None or (isinstance(session_id, str)
                                    and bool(session_id))
    else:
        ok = isinstance(session_id, str) and bool(session_id)
    if not ok:
        raise SecretFileError("pointer_invalid",
                              f"role={role!r} 的 session_id 形态非法")
    if not isinstance(expires_at_ms, int) or isinstance(expires_at_ms, bool):
        raise SecretFileError("pointer_invalid", "expires_at_ms 须 int")
    agora = os.path.join(home, ".agora")
    try:
        os.makedirs(agora, exist_ok=True)
    except OSError as exc:  # .agora 被普通文件占位等——分类错误面（B 册）
        raise SecretFileError("pointer_forbidden",
                              f".agora 目录不可建: {exc}")
    try:
        os.chmod(agora, 0o700)
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    # shortcut: 两文件写非原子——pointer 后写失败孤儿化 token（服务端摘要
    # 校验 fail-closed 兜底），升级需单文件指针或目录换名
    pointer = {"version": POINTER_VERSION, "principal_id": principal_id,
               "session_id": session_id, "token_file": TOKEN_FILE,
               "expires_at_ms": expires_at_ms}
    _atomic_write_0600(os.path.join(agora, "credential.token"),
                       token.encode("utf-8"))
    _atomic_write_0600(os.path.join(agora, "credential.json"),
                       json.dumps(pointer, ensure_ascii=False,
                                  sort_keys=True).encode("utf-8"))
    return SecretIssue(token=token, token_file=TOKEN_FILE,
                       pointer_file=POINTER_FILE,
                       token_sha256=_sha256_hex(token))


def _validated_pointer(home, pointer_file, principal_id, session_id):
    """读并校验指针（形状/归属/过期/token 键位白名单）——返回
    (pointer_dict, full_path)（Req: F321：调用方按 token_file 键位取
    token）。read/consume 共用本闸，调用方不得消费。"""
    _safe_rel(pointer_file)
    full = os.path.join(home, pointer_file)
    try:
        d = json.loads(_read_regular(full, "pointer_missing").decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise SecretFileError("pointer_invalid", "指针 JSON 不可解析")
    if not isinstance(d, dict) or set(d) != {
            "version", "principal_id", "session_id", "token_file",
            "expires_at_ms"}:
        raise SecretFileError("pointer_invalid", "指针 JSON 键位形状不符")
    if (type(d["version"]) is not int or d["version"] != POINTER_VERSION
            or not isinstance(d["principal_id"], str) or not d["principal_id"]
            or not isinstance(d["token_file"], str)
            or type(d["expires_at_ms"]) is not int):
        raise SecretFileError("pointer_invalid", "指针字段类型不符")
    # Req: F321——token_file 白名单＝pointer_file 同目录推导的
    # credential.token（.agora 与 digest 目录两形均合法），逐字比较＋
    # _safe_rel 同闸：绝对路径/../他名/跨目录一律拒。
    expected_token = os.path.join(os.path.dirname(pointer_file),
                                  "credential.token")
    if d["token_file"] != expected_token:
        raise SecretFileError("pointer_forbidden",
                              f"token_file 键位越白名单: {d['token_file']!r}")
    _safe_rel(d["token_file"])
    if d["principal_id"] != principal_id or d["session_id"] != session_id:
        raise SecretFileError("identity_mismatch",
                              "指针归属 principal/session 不符")
    if d["expires_at_ms"] <= int(time.time() * 1000):
        raise SecretFileError("pointer_expired",
                              f"指针已于 {d['expires_at_ms']} 过期")
    return d, full  # 调用方勿消费（consume 自行按同值路径删指针）


def read_pointer(home, pointer_file, principal_id, session_id) -> SecretIssue:
    """非消费读取（Req: F320）：与 consume_pointer 共用同一套校验
    （常规文件/O_NOFOLLOW/形状/归属/过期/token_file 白名单），指针保留
    可重复读；Req: F321——按指针内 token_file 键位读 token 并回填。"""
    home = os.fspath(home)
    d, _ = _validated_pointer(home, pointer_file, principal_id, session_id)
    try:
        token = _read_regular(
            os.path.join(home, d["token_file"]), "pointer_missing"
        ).decode("utf-8")
    except UnicodeDecodeError:
        raise SecretFileError("pointer_invalid", "token 文件非 UTF-8")
    if not token:
        raise SecretFileError("pointer_invalid", "token 文件空")
    return SecretIssue(token=token, token_file=d["token_file"],
                       pointer_file=pointer_file,
                       token_sha256=_sha256_hex(token))


def consume_pointer(home, pointer_file, principal_id, session_id) -> SecretIssue:
    """一次性消费：read_pointer 校验读取后删指针；二次消费＝pointer_missing。"""
    home = os.fspath(home)
    issue = read_pointer(home, pointer_file, principal_id, session_id)
    try:
        os.unlink(os.path.join(home, pointer_file))  # 成功读即删——单次消费点
    except FileNotFoundError:  # 并发消费败者（TOCTOU 残窗）：契约错误面
        raise SecretFileError("pointer_missing",
                              "指针已被并发消费者删除")
    except OSError as exc:  # 权限/目录等——同 delete_secret 码，不裸抛（F316）
        raise SecretFileError("pointer_forbidden", f"指针删除失败: {exc}")
    return issue


def delete_secret(home, pointer_file, token_file):
    """幂等清理：token_file 与 _validated_pointer 同闸——pointer_file 同
    目录推导的 credential.token（Req: F321，.agora 与 digest 两形均合法），
    缺席不报。"""
    home = os.fspath(home)
    _safe_rel(pointer_file)
    if token_file != os.path.join(os.path.dirname(pointer_file),
                                  "credential.token"):
        raise SecretFileError("pointer_forbidden",
                              f"token_file 键位越白名单: {token_file!r}")
    for rel in (pointer_file, token_file):
        try:
            os.unlink(os.path.join(home, rel))
        except FileNotFoundError:
            pass
        except OSError as exc:  # 目录/权限等——契约错误面，不裸抛
            raise SecretFileError("pointer_forbidden",
                                  f"清理失败: {exc}")
