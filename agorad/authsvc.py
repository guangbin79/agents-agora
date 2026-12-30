"""Req: F138 — v3 auth 应用服务（opencode-agora v3 P3-T10，设计 §4 凭据模型）。

会话牌（token→sid/role）＋血统＋换号自愈绑定（bind_worker/bind_dispatcher）
＋角色矩阵，语义自 v2 core/auth.py＋core/app.py 平移。分层（§1）：仓库/oc
全 Protocol 构造注入——不 import access/storage，零 SQL（架构守卫在
test_architecture.py）。

凭据模型（§4）：credentials 表＝唯一记账权威（每 sid 一牌，sid 主键）；
secret 文件（home/credentials/*.token、.agora/root.token）不入库。签发
铁则＝secret 文件先落盘（0600，无「先建后 chmod」窗）后 DB 凭据提交
（UoW）——崩溃窗只留孤儿文件（DB 零残留），启动清扫（sweep）按牌内容
对账＋F43 终态任务文件即清。角色派生：sid=="root"→root（root 牌钉死
daemon 身份）；task_id 非空→worker；否则 dispatcher。identify 按
sha256 摘要 hmac.compare_digest 常时比较（不逐字符比对明文牌）。

血统（F16）：换号 rebind 旧 sid 入血统 FIFO 封顶 16（credential_lineage
表按 position 有序）；same_lineage＝现持牌血统含历史 sid（message_pull
血统补拉的判定面）。bind_worker/bind_dispatcher：已占 sid 拒绑（防冒充）、
血统内回席豁免（F279：前持牌人复活接席，先吊销其换牌所得牌）、
活动行复检（TOCTOU 终态冻结不覆写）、嵌套子任务 dispatcher_sid 同步覆写、
死号经 oc alive 探测（oc 不可达≠死免判）、daemon 行（dispatcher_sid=
"root"）恒不愈合。

角色矩阵（Contracts 角色声明为准）：root→任意；worker→白名单
（ToolSpec.roles）；dispatcher→通用面＋task 域单列工具须有任务行
（归属细判＝dispatcher_sid==caller 归 tasksvc._own，同 v2 分工）。
线程模型：transport 单写者装配假设（tasksvc 同款），无锁。
"""
import dataclasses
import hashlib
import hmac
import json
import os
import pathlib
import re
import secrets
import sys
import time
import typing

from agorad.application.authsvc_cases import (bind_dispatcher_window,  # Req: F451 窗上移
                                              bind_worker_window,
                                              issue_window, rebind_window,
                                              revoke_window, rotate_window,
                                              sweep_revoke_window)
from agorad.application.use_cases import append_event_now
from agorad.contracts import CATALOG, ContractError, ROLES
from agorad.domain import (ACTIVE_TASK_STATES, Credential, Event, Task,
                           epoch_ms, FROZEN_TASK_STATES)

LINEAGE_CAP = 16  # 血统封顶（gt-83185d R1）：最近 16 条曾用名，FIFO 最旧出局
ROOT_SID = "root"  # root 牌钉死 daemon 身份（ag-f80309 B 案）

# Req: F298 会话牌生命周期：回收龄（构造 gc_days 可注入供测试）
SESSION_CRED_TTL_DAYS = 30
# opencode 会话号形态——tasksvc._KILL_SID_RE 字面镜像（本模块不 import
# tasksvc；tests/test_session_cred_gc.py 互锁两侧同一组样例判定一致）
_SESSION_SID_RE = re.compile(r"ses[-_][0-9A-Za-z]+")
EV_SESSION_CRED_REVOKED = "session_cred_revoked"

# v2 may() task 域单列工具（语义保持）：dispatcher 须有任务行；归属终审归服务。
# 自 CATALOG.ownership 派生（fail-closed：新 task 域工具自动入闸）减 v2 语义
# 豁免面（行可选——task_dispatch 先建后派/message_post 含 task 缺省的 peer/
# 全局形态）。Req: F272 approval_request 出列：task 契约必填（与服务层对齐），
# 无行即无效目标。
_TASK_ROW_OPTIONAL = frozenset({"task_dispatch", "message_post"})
TASK_DOMAIN = (frozenset(n for n, s in CATALOG.items()
                         if s.ownership == "task")
               - _TASK_ROW_OPTIONAL)
# 换号自愈口径活动态（Req: F290 单源引用；终态行冻结不覆写）
_ACTIVE = ACTIVE_TASK_STATES
_NESTED_OPEN = _ACTIVE | {"todo"}  # 已建未派行＝绑定相关行：保 worker 所有权＋dispatcher 愈合（F286）
_FROZEN = FROZEN_TASK_STATES  # Req: F270 冻结集引用（血统绑定/撤牌判定）

EV_ROOT_ROTATED = "root_rotated"
EV_WORKER_REBOUND = "worker_rebound"
EV_DISPATCHER_REBIND = "dispatcher_rebind"


class AuthRepo(typing.Protocol):
    """storage 公开仓库接口（结构化；GitStore 天然满足）。"""

    def uow(self): ...
    def credentials_all(self) -> list[Credential]: ...
    def get_credential(self, sid) -> Credential | None: ...
    def put_credential(self, cred: Credential): ...
    def delete_credential(self, sid) -> bool: ...
    def credentials_dangling(self) -> dict: ...  # Req: F465 缺席牌行投影
    def get_task(self, tid) -> Task | None: ...
    def tasks_all(self) -> list[Task]: ...
    def upsert_task(self, t: Task): ...
    def append_event(self, ev: Event): ...


class OcProbe(typing.Protocol):
    """oc 注入面：bind_dispatcher 死号探测（调用必在 UoW 外）。"""

    def alive(self, sid) -> bool: ...


class AuthService:
    """牌面/血统/绑定/角色矩阵；内存索引随 DB 变更后整体重载。"""

    def __init__(self, store: AuthRepo, *, home="", clock=None, oc=None,
                 gc_days=SESSION_CRED_TTL_DAYS):
        self._store = store
        self._home = str(home)
        self._clock = clock or (lambda: epoch_ms(time.time()))
        self._oc = oc
        self._gc_days = gc_days  # Req: F298 会话牌回收龄
        self._creds: list[Credential] = []
        self._reload()

    # ---- 签发／识别／撤销 ----

    def issue(self, sid, role, task_id=None):
        """签发＝secret 文件先落盘（0600）后 DB 提交；返回 (token, path)。
        root 牌钉死 sid="root"；worker 牌须携带签发任务。"""
        if role not in ROLES:
            raise ContractError("invalid_argument",
                                f"role 须为 {'/'.join(ROLES)}（收到 {role!r}）")
        if role == "root":
            sid = ROOT_SID
        elif sid == ROOT_SID:  # 角色按 sid 派生——非 root 角色签 root sid＝提权
            raise ContractError(
                "invalid_argument",
                f"sid={ROOT_SID!r} 为 daemon 身份钉死位，仅 root 牌可签")
        self._check_name(sid)
        if role == "worker" and not task_id:
            raise ContractError("invalid_argument",
                                "worker 牌签发须携带签发任务 task_id")
        if role != "worker":
            task_id = None
        elif task_id:
            self._check_name(task_id)  # 文件名键同受形态约束（防路径穿越）
        path = (pathlib.Path(self._home) / ".agora" / "root.token"
                if role == "root" else
                pathlib.Path(self._home) / "credentials" / f"{task_id or sid}.token")
        token = secrets.token_hex(16)
        self._write_secret(path, token)  # 先落盘：此后任一步败＝孤儿文件（sweep 面）
        issue_window(self._store, self._now, sid, token, task_id)  # Req: F451
        self._reload()
        return token, str(path)

    def identify(self, token):
        """token→(sid, role) | None；sha256 摘要 hmac.compare_digest 常时比较。"""
        cred = self._find(token)
        return (cred.sid, self._role(cred)) if cred is not None else None

    def _find(self, token):
        """按牌文本常时查牌（identify 独用；非常时入口零个）。"""
        if not isinstance(token, str) or not token:
            return None
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        for cred in self._creds:
            if hmac.compare_digest(
                    digest,
                    hashlib.sha256(cred.token.encode("utf-8")).digest()):
                return cred
        return None

    @staticmethod
    def _role(cred: Credential) -> str:
        if cred.sid == ROOT_SID:
            return "root"
        return "worker" if cred.task_id else "dispatcher"

    def token_for(self, sid):
        """按 sid 查牌文本（只读面）；无牌 None。"""
        return next((c.token for c in self._creds if c.sid == sid), None)

    def task_for(self, sid):
        """按 sid 查牌面签发任务（只读面；worker 牌非空，其余 None）。

        pre: isinstance(sid, str)
        post: (__return__ is None) == (not any(c.sid == sid for c in self._creds))
        post: __return__ is None or any(c.sid == sid and c.task_id == __return__ for c in self._creds)
        """
        return next((c.task_id for c in self._creds if c.sid == sid), None)

    def same_lineage(self, current_sid, historical_sid) -> bool:
        """F16：current_sid 现持牌的血统集含 historical_sid（换号链边连续）。"""
        return any(c.sid == current_sid and historical_sid in c.lineage
                   for c in self._creds)

    def rebind(self, old_sid, new_sid):
        """按 sid 改绑牌到新会话（token 本体不变）；old_sid 入血统 FIFO 封顶
        16。返回牌文本（供重注入送达），无牌 None。"""
        token = rebind_window(self._store, self._rebind_locked, old_sid,
                              new_sid)  # Req: F451 窗体上移
        self._reload()
        return token

    def _rebind_locked(self, old_sid, new_sid):
        """rebind 存储体（身处调用方 UoW；bind_* 复合事务共用）。
        守卫：同 sid 早退（put+delete 序自灭牌）；new_sid=="root" 拒——
        v3 角色按 sid 派生，回流 daemon 身份＝提权面（v2「rebind 不得回流
        触碰 root 牌」不变量，评审环 R1 C1）。"""
        if old_sid == new_sid:
            cred = self._store.get_credential(old_sid)
            return cred.token if cred is not None else None
        if new_sid == ROOT_SID:
            return None
        old = self._store.get_credential(old_sid)
        if old is None:
            return None
        lineage = tuple([*old.lineage, old_sid])[-LINEAGE_CAP:]
        # Req: F300 改绑＝一次签发事件：刷新 created_ms（回收龄＝距上次签发/
        # 改绑）——沿用旧值会让 30 天前签发、刚改绑的活牌下轮启动即被回收。
        self._store.put_credential(dataclasses.replace(
            old, sid=new_sid, lineage=lineage, created_ms=self._now()))
        self._store.delete_credential(old_sid)
        return old.token

    def revoke_session(self, sid) -> bool:
        """按 sid 作废该会话全部牌（每 sid 一牌＝单删）。"""
        ok = revoke_window(self._store, sid)  # Req: F451 窗体上移
        self._reload()
        return ok

    def rotate_root(self, actor="root"):
        """doctor 一键轮换：旧 root 牌即废，新牌钉死 sid="root"；事件审计
        （Req: F295 actor＝操作者会话，serverv3 root 通道传入）。
        签发铁则同 issue：secret 文件先落盘后 DB 提交（崩窗＝孤儿新文件，
        sweep 对账回写 DB 权威牌）；文件写败＝零 DB 变更（旧牌续用）。"""
        token = secrets.token_hex(16)
        path = pathlib.Path(self._home) / ".agora" / "root.token"
        try:
            self._write_secret(path, token)  # 先落盘（铁则）
            rotate_window(self._store, self._now, ROOT_SID, token, actor,
                          EV_ROOT_ROTATED)  # Req: F451 窗体上移
        finally:
            self._reload()  # DB 权威先收敛内存（文件写败亦不残陈旧牌面）
        return token, str(path)

    # ---- 启动清扫（F43＋孤儿文件）----

    def sweep(self) -> int:
        """终态任务牌文件启动即清（回收前 kill -9 崩窗）＋孤儿清扫（签发
        崩窗：文件已落、DB 未提交）＋root.token 对账（轮换崩窗：DB 权威牌
        回写文件，DB 无 root 牌即除孤儿）＋超龄会话牌回收（Req: F298——
        非 worker 且会话号形态且超龄者删账本行与牌文件）。留判＝牌内容
        对账（DB 有同 token 牌）且（非任务键文件 或 任务在册非终态）。
        返回清除数（对账回写不计）。"""
        n = 0
        credsdir = pathlib.Path(self._home) / "credentials"
        root_file = pathlib.Path(self._home) / ".agora" / "root.token"
        root_cred = self._store.get_credential(ROOT_SID)
        if root_file.exists():
            try:
                on_disk = json.loads(
                    root_file.read_text(encoding="utf-8")).get("token")
            except (OSError, ValueError, AttributeError):
                on_disk = None
            if root_cred is None:
                try:
                    root_file.unlink(missing_ok=True)  # 孤儿 root 牌文件
                    n += 1
                except OSError:
                    pass
            elif on_disk != root_cred.token:
                try:  # 回写败留判下轮（R2：ELOOP/EACCES 不废整轮清扫）
                    self._write_secret(root_file, root_cred.token)  # DB 权威回写
                except OSError:
                    pass
        if credsdir.is_dir():
            tokens = {c.token for c in self._creds}
            for p in sorted(credsdir.glob("*.token")):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                except OSError:
                    continue  # 读失败≠孤儿：留判下轮，免误删活牌文件（R1 B5）
                except ValueError:
                    data = None  # 撕裂/坏 JSON＝孤儿（清）
                token = data.get("token") if isinstance(data, dict) else None
                if isinstance(token, str) and token in tokens:
                    # 非字符串牌值（撕裂/bit-rot）＝孤儿——不可哈希值防 TypeError
                    # 炸整轮清扫（R2）
                    t = self._store.get_task(p.stem)
                    if t is None or t.state not in _FROZEN:
                        continue  # 在册活任务/非任务键（dispatcher 牌）文件：留
                p.unlink(missing_ok=True)
                n += 1
        n += self._sweep_session_creds()  # Req: F298 超龄会话牌回收
        n += self._sweep_dangling_creds()  # Req: F465 缺席牌回收
        return n

    def _sweep_session_creds(self) -> int:
        """Req: F298 会话牌回收：opencode 会话牌无任务终态回收面（仅手动
        revoke），累积无界且 identify 线性扫描成本随牌数增长。启动清扫回收：
        非 worker（task_id 空）＋会话号形态（_SESSION_SID_RE 镜像）＋创建
        超龄——删账本行并清 credentials/<sid>.token 文件；恰一条审计事件
        只记条数。root／worker／非会话号身份一律不动；单项删除失败不阻断
        清扫（该牌留判下轮）。"""
        cutoff = self._now() - self._gc_days * 86_400_000
        dead = 0
        for c in self._creds:
            if (c.task_id or c.created_ms is None or c.created_ms >= cutoff
                    or not _SESSION_SID_RE.fullmatch(c.sid)):
                continue
            try:
                if sweep_revoke_window(  # Req: F451 窗体上移（unlink 窗内原位）
                        self._store, c.sid,
                        pathlib.Path(self._home) / "credentials"
                        / f"{c.sid}.token"):
                    dead += 1  # uow 已提交＋文件已清才计数（评审环 R1：半吊子不进审计）
            except Exception:
                pass  # 删除失败不阻断清扫（该牌留判下轮）
        if not dead:
            return 0
        try:
            append_event_now(self._store, self._now, ROOT_SID,
                             EV_SESSION_CRED_REVOKED, None,
                             {"count": dead})  # Req: F451 审计窗上移
        except Exception as e:
            # Req: F300 审计写入失败不中止启动（删除已提交生效）；stderr 留痕
            print(f"agorad-v3 sweep session_cred_revoked audit write failed: {e}",
                  file=sys.stderr, flush=True)
        self._reload()
        return dead

    def _sweep_dangling_creds(self) -> int:
        """Req: F465 缺席牌回收：registered row 的 secret 文件缺席（重放期
        CredentialSecretAbsentError 隐形登记）——牌值随机不可重建，回收是
        唯一可能结局；不回收＝启动水合与 sweep 互锁死锁（sweep 在 daemon
        内，daemon 起不来 sweep 永不跑）。删账本行（tombstone）；文件本缺
        席，unlink 幂等。审计同 F298 只记条数；单项失败留判下轮。"""
        dead = 0
        for sid in sorted(self._store.credentials_dangling()):
            if sid == ROOT_SID:
                continue  # root 身份锚不回收（重放已 fail-closed，护栏防同族误用）
            try:
                if sweep_revoke_window(  # Req: F451 窗体上移（unlink 窗内原位）
                        self._store, sid,
                        pathlib.Path(self._home) / "credentials"
                        / f"{sid}.token"):
                    dead += 1  # uow 已提交才计数（半吊子不进审计）
            except Exception:
                pass  # 删除失败不阻断清扫（该牌留判下轮）
        if not dead:
            return 0
        try:
            append_event_now(self._store, self._now, ROOT_SID,
                             EV_SESSION_CRED_REVOKED, None,
                             {"dangling": dead})
        except Exception as e:
            print(f"agorad-v3 sweep dangling_cred_revoked audit write failed: {e}",
                  file=sys.stderr, flush=True)
        self._reload()
        return dead

    # ---- 角色矩阵（Contracts 角色声明为准）----

    def may(self, role, tool, task_exists=False) -> bool:
        """root→任意；worker→白名单；dispatcher→通用面＋task 域单列须有
        任务行（归属细判 dispatcher_sid==caller 归 tasksvc._own）。"""
        spec = CATALOG.get(tool)
        if spec is None or role not in spec.roles:
            return False
        if role == "dispatcher" and tool in TASK_DOMAIN:
            return bool(task_exists)
        return True

    # ---- 换号自愈绑定（gt-d55b9e / F21）----

    def bind_worker(self, sid, caller):
        """worker 牌换号自愈：持牌即身份，漂移即改绑。守卫：已占 caller
        拒绑（防跨任务冒充）——Req: F279 血统回席豁免：caller 在 sid 现牌
        血统内（本席位前持牌人，reinject 改绑所记）＝复活接席，先吊销它
        换牌所得牌再改绑；血统外持牌照旧拒绑。活动行复检（TOCTOU 终态
        冻结）；嵌套子任务 dispatcher_sid 同步覆写（worker_sid 行不串）。
        返回改绑后 sid。"""
        if caller == sid:
            return sid
        if caller == ROOT_SID:
            return sid  # daemon 身份不可被自证头冒领（角色按 sid 派生，R1 C2）
        self._check_name(caller)
        tasks = self._store.tasks_all()
        if any(caller in (t.worker_sid, t.dispatcher_sid) for t in tasks):
            return sid
        if not any(t.worker_sid == sid and t.state in _ACTIVE for t in tasks):
            return sid
        if not bind_worker_window(self._store, self._now,  # Req: F451 窗体上移（事务内复检＋TOCTOU＋改绑＋嵌套波及）
                                  self._rebind_locked, tasks, sid, caller,
                                  EV_WORKER_REBOUND):
            return sid
        self._reload()
        return caller

    def bind_dispatcher(self, role, sid, task: Task | None):
        """F21 dispatcher 侧换号愈合（root 牌非链边前判）：登记 dispatcher
        已死（oc alive 探测）→ rebind＋在飞行（含 todo，F286）dispatcher_sid
        覆写。守卫：非 root 牌／活号／daemon 行（="root"）／冻结终态／
        已占 sid／oc 不可达（≠死，免判）一律不动。"""
        d = task.dispatcher_sid if task is not None else None
        if (role != "root" or not d or d == sid or d == ROOT_SID
                or sid == ROOT_SID):
            return  # daemon 行恒不愈合；治愈目标也不得是 daemon 身份（R1 C1）
        tasks = self._store.tasks_all()
        if not any(t.dispatcher_sid == d and t.state in _NESTED_OPEN
                   for t in tasks):
            return  # 冻结终态不触发改绑（todo 在飞待派行照愈，Req: F286）
        if any(sid in (t.worker_sid, t.dispatcher_sid) for t in tasks):
            return  # 已占 sid 不抢绑（镜像 bind_worker）
        self._check_name(sid)
        try:
            if self._oc is None or self._oc.alive(d):
                return  # 活号不抢／无探测面不动
        except Exception:
            return  # oc 不可达≠会话死：本轮免判
        if bind_dispatcher_window(self._store, self._now,  # Req: F451 窗体上移（事务内复检＋TOCTOU＋改绑覆写；让位零 reload）
                                  self._rebind_locked, tasks, d, sid,
                                  EV_DISPATCHER_REBIND):
            self._reload()

    # ---- 内部 ----

    def _reload(self):
        self._creds = self._store.credentials_all()

    def reload(self):
        """装配面对账（Req: F142）：tasksvc/gate 经仓库直写 credentials
        （dispatch 签牌/终态撤牌）不经本服务——transport 请求边界先刷缓存
        再 identify，防 stale-positive（已撤牌仍认）与 stale-miss（新牌不认）。"""
        self._reload()

    def _now(self):
        return self._clock()


    @staticmethod
    def _check_name(name):
        if (not isinstance(name, str) or not name or "/" in name
                or "\\" in name or not name.isprintable()):
            raise ContractError("invalid_argument",
                                f"sid/tid 形态非法（收到 {name!r}）",
                                {"name": name})

    @staticmethod
    def _write_secret(path: pathlib.Path, token):
        """原子建 0600（os.open 带模式——无「先建后 chmod」世界可读窗；
        tasksvc._write_credential 同口径）。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        data = (json.dumps({"token": token}) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)  # 不跟符号链接
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
