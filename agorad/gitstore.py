"""Req: F147 — v3 GitStore Phase 0/1：Git 记账垂直切片（spec gitstore-phase0-1）。
Req: F150 — Phase 2 timer 仓库面（spec gitstore-phase2-timers）：objects/
timers/ 同款扩族＋九仓库方法（due 键集游标/next_due/message_for_timer），
TimerService 零改动跑 Git 后端。
Req: F151 — Phase 2 凭据生命周期（spec gitstore-phase2-credentials）：
canonical 凭据对象只记 token 摘要＋外部 secret 引用（明文牌不进任何 Git
对象），secret 文件按 AuthService 路径约定留在 journal.git 之外；put 先验
外部文件后记账，get/credentials_all 水合并验摘要；删除＝下一版本 tombstone
（历史版本仍在树可审计）；AuthService 零改动跑 Git 后端。
Req: F153 — Phase 2 artifact/event 仓库面（spec gitstore-phase2-artifacts-
gate-verify）：objects/artifacts/<bucket>/<id>.json 不可变追加族（服务端
单调派号，artifact.path 不入 canonical 路径）＋insert_artifact/
artifacts_for_task（newest-first）/events_for_task（SQLite _null("")→NULL
同归一化）；GateVerifyService 零改动跑 Git 后端。
Req: F157 — Phase 3 cutover 面（spec gitstore-phase3-cutover）：bundle
谓词＋bundle 打包/校验方法（refs/agora/journal 可达对象自包含包）＋
receipts/cursors 全量投影（Storage 同形——git 导出面）。
Req: F210 — Phase 2 approvals 仓库面：objects/approvals/<bucket>/<id>/
<v>.json 版本族（同 timers 款）＋五仓库方法（upsert/get/all/by_status/
pending_for_session），ApprovalService 零改动跑 Git 后端；重放族闭合
（对象头/版本折叠/错型 fail-closed）同 F147 口径。
Req: F333 — v4 message/inbox cursor 仓库面：objects/v4-messages/<bucket>
/<seq>.json 不可变追加族（sequence 全局单流派号，独立高水位键
"v4_message" 勿复用 v3 message）＋objects/v4-mail-cursors 版本族
（cursor_version 派号递增重启保持）；契约内联校验（禁 import
agorad.model），个人 inbox 投影仅 task/direct/system 通道。
Req: F345 — v4 review 全版本快照族：objects/v4-reviews/<bucket>/<id>/
<v>.json（同 v4_task 款全版本驻留）；内联契约校验（十三键恰一、
state/mode/severity 枚举、head/base 40 位小写 hex、findings 六键
定形），写入/重放同闸 fail-closed。
Req: F361 — v4 timer 全版本快照族：objects/v4-timers/<bucket>/<id>/
<v>.json（同 v4_task 款，独立族严禁撞 v3 objects/timers）；内联契约
校验（十三键恰一、state/target_role 枚举、毫秒 int bool 拒、body
1..2000 可打印、时点可 None），put_timer_v4/get_timer_v4/timers_v4_all。
Req: F375 — v4 event 不可变追加族：objects/v4-events/<bucket>/<seq>
.json（同 v4-messages 款，sequence 全局单流派号，独立高水位键
"v4_event" 禁复用 v3 "event"）；内联契约校验（九键恰一、type 恒
event、id ev-12hex、sequence 非负 int bool 拒、JSON 往返），写入/
重放同闸 fail-closed；put_event_v4/get_event_v4/events_v4_all。
Req: F377 — v4 system 固定配置族：objects/v4-system-config/<bucket>
/system/<v>.json（id 恒 system 单记录全版本驻留，路径段 system 字面
量）；内联契约校验（五键恰一、id/type 恒 system、enforce 严格 bool、
version/updated_at_ms int bool 拒、JSON 往返），写入/重放同闸
fail-closed；方法面仅 put_system_config_v4/get_system_config_v4
（无 _all/_at_version/delete）。

裸仓 state/journal.git（HEAD 符号指向 refs/agora/journal）作不可变文本账本：
canonical 对象（tasks/messages/receipts/mail-cursors＋credentials/events/
timers 同款 bucket 扩族——get_credential/lineage pull、append_event 与
timer 版本化的持久面）＋每笔 UoW 恰一条 tx 记录与全部变更对象版本，合成
一个 commit。

UoW 语义（§4 同 storage 面）：写必须身处 uow；overlay 读己之写，外部读者
只见 HEAD；提交＝临时 GIT_INDEX_FILE 自 HEAD read-tree→逐变更 update-index
→write-tree→commit-tree(-p HEAD)→update-ref CAS（空历史首笔传零旧值断言
ref 不在——首笔也是 CAS）；CAS 败抛 CommitConflict 弃 overlay 不静默重放。
标识符（消息 id/事件 seq/tx seq/对象版本）自高水位分配，失败/CAS 弃单不
复用。外来账本（agora.db/tasks.jsonl 在而 journal 缺席）构造即拒且零动土。
启动重放校验 tx↔对象一致性（含对象头/bucket/tx 序号/operations 形状与
meta↔body 双向配对），canonical 损毁/重复 seq/缺引用对象 fail-closed（专用
错不外逃裸异常）。git 子进程圈禁本模块：谓词白名单精确（仅 plumbing，网络/
业务动词拒），UoW 守卫禁网络/业务子进程（自有 git 调用经 import 时捕获的
真 Popen 旁路）。基线发布＝单次赋值原子切换快照（读者无锁不撕裂）。
"""
import contextlib
import copy
import dataclasses
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time

from agorad.domain import (Approval, ApprovalState, Artifact, BaseProbe,
                           Credential, DeliveryReceipt, DeliveryState,
                           Event, GateState, MailCursor, Message, Task,
                           Timer, TimerState, VerifySpec,
                           dispatch_secret_key, epoch_ms)
# Req: F218——v2/SQLite 栈删除后存储错误基族随唯一后端落户本模块
# （旧家 agorad/storage.py 类定义平移：名字/继承面零变化，消费方 import 改指此处）
class StorageError(Exception):
    """存储层基错。"""


class NoActiveUnitOfWork(StorageError):
    """写操作必须身处 with st.uow()（read-decide-write 同事务，设计 §4）。"""


class UnitOfWorkViolation(StorageError):
    """写事务内危险调用（网络/子进程/文件遍历）被守卫拦截。"""

SCHEMA_VERSION = 1
EPOCH = 1
JOURNAL_REF = "refs/agora/journal"
JOURNAL_DIRNAME = "journal.git"  # Req: F156——canonical journal 目录名（字面量圈禁本模块，迁移面经此常量复用）
BACKEND = "git"  # compose 后端选择名（Req: F155——名字常量随实现走）
_MISSING = "0" * 40  # update-ref 零旧值＝断言 ref 不在（空历史首笔也 CAS）

# spec §Repository model 初始化配置（精确六键）
JOURNAL_CONFIG = {
    "core.fsync": "object,reference",
    "core.fsyncMethod": "fsync",
    "core.logAllRefUpdates": "false",
    "core.autocrlf": "false",
    "gc.auto": "0",
    "gc.autoDetach": "false",
}

# Req: F255 journal 定期 gc 阈值（写路径 gc.auto=0 保持不动——主动面走
# healthsvc tick 探缝）。依据：每笔 tx 落约 3-10 个松散对象，2 万阈 ≈ 数千
# 笔 tx 一轮 gc，收敛速度两数量级低于事故基线（2026-12-08：9 天 36 万松散
# 对象 1.7G 零 pack）；探针成本＝dirent 条目计数（零 stat、达阈早退），最坏
# O(阈值) 条目读毫秒级——count-objects 逐松散文件 stat（36 万对象秒级）故弃用。
JOURNAL_GC_LOOSE_THRESHOLD = 20000

# spec §UoW/read：精确谓词白名单——查 argv 谓词不查可执行名（bundle＝
# Req: F157 离线备份打包/校验，自包含无网络面）
ALLOWED_VERBS = frozenset({
    "hash-object", "mktree", "read-tree", "update-index", "write-tree",
    "commit-tree", "update-ref", "ls-tree", "cat-file", "rev-parse",
    "config", "symbolic-ref", "show-ref", "bundle"})

# UoW 守卫面（§4 同 storage：禁网络/子进程/文件遍历）；本模块自有 git 调用
# 走 _Popen（import 时捕获原件）旁路换装
_Popen = subprocess.Popen
_BLOCKED = (
    (socket, ("socket", "create_connection")),
    (subprocess, ("Popen", "run", "call", "check_output", "check_call")),
    (os, ("system", "popen", "walk")))

_GUARD_LOCK = threading.Lock()
_GUARD_REFS = 0
_GUARD_OWNERS = {}
_GUARD_SAVED = []


def _make_guard(original, name):
    def _violation(*args, **kwargs):
        with _GUARD_LOCK:
            guarded = threading.get_ident() in _GUARD_OWNERS
        if not guarded:
            return original(*args, **kwargs)
        raise UnitOfWorkViolation(
            f"UoW 写事务内禁 {name}（设计 §4：无网络/子进程/文件遍历）")
    return _violation


class GitVerbForbidden(StorageError):
    """白名单外 git 谓词（网络/业务动词）。"""


class ForeignLedgerError(StorageError):
    """外来账本在位而 journal 缺席——构造即拒，防 split-brain。"""


class CommitConflict(StorageError):
    """update-ref CAS 败：基线 head 已前移，overlay 已弃（不静默重放）。"""


class JournalCorruptionError(StorageError):
    """重放校验失败（canonical 损毁/重复 seq/缺引用对象）——fail-closed。"""


class CredentialSecretError(StorageError):
    """活牌外部 secret 文件缺席/牌值不符（Req: F151）——fail-closed，
    不静默空牌。"""


class IdempotencyConflict(StorageError):
    """同 operation 键不同载荷/结果（Req: F315）——幂等冲突 fail-closed。"""

    code = "idempotency_conflict"


def check_verb(verb):
    """argv 谓词白名单闸（fetch/push/clone/remote/add/commit/merge/rebase 拒）。"""
    if verb not in ALLOWED_VERBS:
        raise GitVerbForbidden(
            f"git 谓词 {verb!r} 不在白名单（仅 plumbing：{sorted(ALLOWED_VERBS)}）")


def _v(n) -> str:
    return f"{n:020d}"


def _bucket(key) -> str:
    h = hashlib.sha256(str(key).encode("utf-8")).hexdigest()
    return f"{h[:2]}/{h[2:4]}"


# canonical 路径段白字符集（引号/非 ASCII/控制符不入路径——ls-tree 转义面
# 与重放往返一致性的写入面闸；真 sid/tid 形如 ses-xxx/ag-xxxx 天然在集内）
_ID_CHARSET = re.compile(r"[0-9A-Za-z][0-9A-Za-z._:@+-]*")


def _safe(name) -> str:
    name = str(name)
    if not _ID_CHARSET.fullmatch(name):
        raise StorageError(
            f"非法 canonical 路径段（白字符集外）: {name!r}")
    return name


def _task_data(t: Task) -> dict:
    d = dataclasses.asdict(t)
    d["after"] = list(t.after)
    return d


def _task_from_data(tid: str, d: dict) -> Task:
    d = dict(d)
    d["id"] = tid
    d["after"] = tuple(d.get("after") or ())
    d["verify"] = VerifySpec(**d["verify"])
    if d["delivery"] is not None:
        d["delivery"] = DeliveryState(**d["delivery"])
    g = dict(d["gate"])
    if g.get("gate_artifact") is not None:
        g["gate_artifact"] = Artifact(**g["gate_artifact"])
    d["gate"] = GateState(**g)
    if d.get("probe") is not None:
        d["probe"] = BaseProbe(**d["probe"])
    return Task(**d)


def _timer_data(t: Timer) -> dict:
    return {"task_id": t.task_id, "target_role": t.target_role,
            "due_ms": t.due_ms, "state": t.state.value,
            "created_ms": t.created_ms, "fired_ms": t.fired_ms,
            "body": t.body, "created_by": t.created_by,
            "client_key": t.client_key}


def _timer_from_data(tid: str, d: dict) -> Timer:
    tm = Timer(id=tid, task_id=d["task_id"],
               target_role=d["target_role"], due_ms=d["due_ms"],
               state=TimerState(d["state"]), created_ms=d["created_ms"],
               fired_ms=d["fired_ms"], body=d["body"],
               created_by=d["created_by"], client_key=d["client_key"])
    # 标量错型 fail-closed（重放面）：错型 due/created 会把 TypeError 延迟到
    # 每次扫描且常驻不收敛——构造期即拒（storage 列类型同语义；bool 非本集）
    if (type(tm.due_ms) is not int
            or not (tm.created_ms is None or type(tm.created_ms) is int)
            or not (tm.fired_ms is None or type(tm.fired_ms) is int)
            or not isinstance(tm.body, str)
            or not isinstance(tm.task_id, str)
            or not isinstance(tm.target_role, str)
            or not (tm.created_by is None or isinstance(tm.created_by, str))
            or not (tm.client_key is None or isinstance(tm.client_key, str))):
        raise ValueError("timer 标量字段类型不符")
    return tm


def _approval_data(ap: Approval) -> dict:
    return {"task_id": ap.task_id, "requester_sid": ap.requester_sid,
            "backend": ap.backend, "state": ap.state.value,
            "question": ap.question, "metadata": ap.metadata,
            "native_request_id": ap.native_request_id,
            "attempted_decision": ap.attempted_decision,
            "deadline_ms": ap.deadline_ms, "orphan_reason":
            ap.orphan_reason, "created_ms": ap.created_ms,
            "resolved_ms": ap.resolved_ms}


def _approval_from_data(aid: str, d: dict) -> Approval:
    """canonical approval data → domain Approval（Req: F210）；错型
    fail-closed（重放面，SQLite 列约束同语义：枚举值合法、毫秒/时点精确
    int——bool 不冒充、str 列不可 null 形）。"""
    if not isinstance(d, dict):
        raise TypeError("data 非对象")
    try:
        ap = Approval(id=aid, task_id=d["task_id"],
                      requester_sid=d["requester_sid"], backend=d["backend"],
                      state=ApprovalState(d["state"]), question=d["question"],
                      metadata=d["metadata"],
                      native_request_id=d["native_request_id"],
                      attempted_decision=d["attempted_decision"],
                      deadline_ms=d["deadline_ms"],
                      orphan_reason=d["orphan_reason"],
                      created_ms=d["created_ms"], resolved_ms=d["resolved_ms"])
    except (TypeError, KeyError, ValueError) as exc:
        raise TypeError(f"approval 字段不符: {exc}")
    if (not isinstance(ap.task_id, str) or not isinstance(ap.backend, str)
            or not isinstance(ap.question, str)
            or not (ap.requester_sid is None
                    or isinstance(ap.requester_sid, str))
            or not (ap.metadata is None or isinstance(ap.metadata, dict))
            or not (ap.native_request_id is None
                    or isinstance(ap.native_request_id, str))
            or not (ap.attempted_decision is None
                    or isinstance(ap.attempted_decision, str))
            or not (ap.deadline_ms is None or type(ap.deadline_ms) is int)
            or not (ap.orphan_reason is None
                    or isinstance(ap.orphan_reason, str))
            or not (ap.created_ms is None or type(ap.created_ms) is int)
            or not (ap.resolved_ms is None or type(ap.resolved_ms) is int)):
        raise ValueError("approval 标量字段类型不符")
    return ap


def _artifact_from_data(d) -> Artifact:
    """canonical artifact data → domain Artifact（Req: F153）；错型
    fail-closed（重放面，SQLite 列约束同语义：bytes/rc/started/ended
    精确 int——bool 不冒充、duration_s 数值、str 列不可 null）。"""
    if not isinstance(d, dict):
        raise TypeError("data 非对象")
    try:
        art = Artifact(task_id=d["task_id"], phase=d["phase"],
                       path=d["path"], cmd=d["cmd"], rc=d["rc"],
                       failure_kind=d["failure_kind"],
                       duration_s=d["duration_s"], bytes=d["bytes"],
                       error=d["error"], started_at_ms=d["started_at_ms"],
                       ended_at_ms=d["ended_at_ms"])
    except (TypeError, KeyError) as exc:
        raise TypeError(f"artifact 字段不符: {exc}")
    if (not isinstance(art.task_id, str) or not isinstance(art.phase, str)
            or not isinstance(art.path, str) or not isinstance(art.cmd, str)
            or type(art.bytes) is not int
            or not (art.rc is None or type(art.rc) is int)
            or not (art.failure_kind is None
                    or isinstance(art.failure_kind, str))
            or not (art.duration_s is None
                    or (isinstance(art.duration_s, (int, float))
                        and not isinstance(art.duration_s, bool)))
            or not (art.error is None or isinstance(art.error, str))
            or not (art.started_at_ms is None
                    or type(art.started_at_ms) is int)
            or not (art.ended_at_ms is None or type(art.ended_at_ms) is int)):
        raise ValueError("artifact 标量字段类型不符")
    return art


_RE_SHA256 = re.compile(r"[0-9a-f]{64}")


def _sha256_hex(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ---- Req: F315——API v4 身份/operation 记录（store 内联形状，禁 import
# agorad.model——gitstore 仅 stdlib＋domain 约束；token 只记摘要不记明文）----

@dataclasses.dataclass
class CredentialV4:
    principal_id: str
    session_id: str | None   # role=root 允许 None；其他 role 必须非空
    role: str
    token_sha256: str
    version: int = 0         # store 派号；输入 0＝未分配（调用方不可指定）
    created_at_ms: int = 0
    revoked_at_ms: int | None = None


@dataclasses.dataclass
class OperationRecord:
    principal_id: str
    action: str
    operation_id: str
    payload: str
    result: dict
    version: int = 0         # 同上——store 派号
    created_at_ms: int = 0


def _v4_cred_check(rec: CredentialV4):
    """v4 credential 标量形状＋角色-会话规则（写入与重放同闸 fail-closed）。"""
    if (not isinstance(rec.principal_id, str) or not rec.principal_id
            or not isinstance(rec.role, str) or not rec.role
            or not (rec.session_id is None
                    or (isinstance(rec.session_id, str) and rec.session_id))
            or not isinstance(rec.token_sha256, str)
            or not _RE_SHA256.fullmatch(rec.token_sha256)
            or type(rec.version) is not int
            or type(rec.created_at_ms) is not int
            or not (rec.revoked_at_ms is None
                    or type(rec.revoked_at_ms) is int)):
        raise ValueError("v4 credential 标量字段类型不符")
    if rec.role != "root" and not rec.session_id:
        raise ValueError("非 root credential 须非空 session")


def _v4_cred_from_data(d) -> CredentialV4:
    """canonical v4 credential data → CredentialV4（重放面 fail-closed）。"""
    if not isinstance(d, dict):
        raise TypeError("data 非对象")
    try:
        rec = CredentialV4(principal_id=d["principal_id"],
                           session_id=d["session_id"], role=d["role"],
                           token_sha256=d["token_sha256"],
                           version=d["version"],
                           created_at_ms=d["created_at_ms"],
                           revoked_at_ms=d.get("revoked_at_ms"))
    except (TypeError, KeyError) as exc:
        raise TypeError(f"v4 credential 字段不符: {exc}")
    _v4_cred_check(rec)
    return rec


def _v4_op_from_data(d) -> OperationRecord:
    """canonical v4 operation data → OperationRecord（重放面 fail-closed）。"""
    if not isinstance(d, dict):
        raise TypeError("data 非对象")
    try:
        rec = OperationRecord(principal_id=d["principal_id"],
                              action=d["action"],
                              operation_id=d["operation_id"],
                              payload=d["payload"], result=d["result"],
                              version=d["version"],
                              created_at_ms=d["created_at_ms"])
    except (TypeError, KeyError) as exc:
        raise TypeError(f"v4 operation 字段不符: {exc}")
    if (not isinstance(rec.principal_id, str) or not rec.principal_id
            or not isinstance(rec.action, str) or not rec.action
            or not isinstance(rec.operation_id, str) or not rec.operation_id
            or not isinstance(rec.payload, str)
            or not isinstance(rec.result, dict)
            or type(rec.version) is not int
            or type(rec.created_at_ms) is not int):
        raise ValueError("v4 operation 标量字段类型不符")
    return rec


def _v4_principal_from_data(d) -> dict:
    """canonical v4 principal data → 记录 dict（只存 id/role）。"""
    if not isinstance(d, dict) or set(d) != {"principal_id", "role"}:
        raise ValueError("v4 principal 形状不符")
    if (not isinstance(d["principal_id"], str) or not d["principal_id"]
            or not isinstance(d["role"], str) or not d["role"]):
        raise ValueError("v4 principal 标量字段类型不符")
    return {"principal_id": d["principal_id"], "role": d["role"]}


def _v4_seg(name) -> str:
    """v4 canonical id 段：_safe 之外再禁 ':'（分隔符保留字符——否则
    'p:a'+'b' 与 'p'+'a:b' 同键，ident 非单射＝跨主体串号，评审 C/B 册）。"""
    seg = _safe(name)
    if ":" in seg:
        raise StorageError(f"v4 canonical id 段禁含分隔符 ':': {name!r}")
    return seg


def _v4_binding_from_data(d) -> dict:
    """canonical v4 binding data → 记录 dict（version＝业务绑定版本）。"""
    if not isinstance(d, dict) or set(d) != {"principal_id", "session_id",
                                             "version", "active"}:
        raise ValueError("v4 binding 形状不符")
    if (not isinstance(d["principal_id"], str) or not d["principal_id"]
            or not isinstance(d["session_id"], str) or not d["session_id"]
            or type(d["version"]) is not int
            or type(d["active"]) is not bool):
        raise ValueError("v4 binding 标量字段类型不符")
    return dict(d)


# ---- Req: F327——v4 task 全版本快照族（内联契约校验，禁 import
# agorad.model——gitstore 仅 stdlib；内存形状 task_id→{store_version:data}
# 全版本驻留，最新视图 max(version) 派生，历史不可变追加）----

_V4_TASK_STATES = frozenset(("todo", "dispatched", "running", "done",
                             "verify_failed", "reopened", "blocked",
                             "merged", "closed", "cancelled"))
_V4_TASK_REQUIRED = ("id", "state", "title", "goal", "owner_principal_id",
                     "version")
_V4_TASK_STR_OPTIONAL = ("assignee_principal_id", "project_dir",
                         "target_branch", "model", "group",
                         # Req: F328——harness/req_id/parent_task_id/
                         # create_operation_id 随 task 资源落 store 白名单
                         "harness", "req_id", "parent_task_id",
                         "create_operation_id",
                         # Req: F330——门内取消排队面/取消原因落 store 白名单
                         "cancel_state", "cancel_reason",
                         # Req: F357——受控等待依赖落 store 白名单
                         "waiting_on")
_V4_TASK_DICT_OPTIONAL = ("review_policy", "verify", "delivery",
                          # Req: F355——completion_result 随 task 落 store 白名单
                          "completion_result")
_V4_TASK_OPTIONAL = ("after", "created_at_ms", "updated_at_ms") + \
    _V4_TASK_STR_OPTIONAL + _V4_TASK_DICT_OPTIONAL


def _v4_task_from_data(d) -> dict:
    """canonical v4 task data → 记录 dict（写入/重放同闸 fail-closed；
    类型严格：created/updated 须 int 且 bool 拒、after 须 list[str]、
    字符串字段须 str、未知键一律拒）。"""
    if not isinstance(d, dict):
        raise TypeError("data 非对象")
    keys = set(d)
    if (not set(_V4_TASK_REQUIRED) <= keys
            or keys - set(_V4_TASK_REQUIRED) - set(_V4_TASK_OPTIONAL)):
        raise ValueError("v4 task 字段不符（必填缺席或未知键）")
    for k in ("id", "state", "title", "goal", "owner_principal_id"):
        if not isinstance(d[k], str):
            raise ValueError(f"v4 task {k} 须 str")
    if d["state"] not in _V4_TASK_STATES:
        raise ValueError(f"v4 task state 非法: {d['state']!r}")
    if type(d["version"]) is not int:
        raise ValueError("v4 task version 须 int")
    for k in ("created_at_ms", "updated_at_ms"):
        if k in d and type(d[k]) is not int:
            raise ValueError(f"v4 task {k} 须 int（bool 拒）")
    for k in _V4_TASK_STR_OPTIONAL:
        if k in d and not isinstance(d[k], str):
            raise ValueError(f"v4 task {k} 须 str")
    for k in _V4_TASK_DICT_OPTIONAL:
        if k in d and not isinstance(d[k], dict):
            raise ValueError(f"v4 task {k} 须对象 dict")
    if "after" in d and not (isinstance(d["after"], list)
                             and all(isinstance(x, str)
                                     for x in d["after"])):
        raise ValueError("v4 task after 须 list[str]（JSON 形，"
                         "tuple 由 application 负责换算）")
    return d


# ---- Req: F333——v4 message/inbox cursor（内联契约校验，禁 import
# agorad.model——gitstore 仅 stdlib＋domain；sequence 高水位独立键）----

_V4_CHANNELS = frozenset(("task", "direct", "peer", "staff", "system"))
_V4_KINDS = frozenset(("note", "question", "answer", "coord", "system",
                       "done", "verify_reject", "timer", "approval",
                       "credential", "escalate", "process", "result",
                       "cancel"))
_V4_MSG_KEYS = ("id", "sequence", "channel", "kind", "task_id", "repo",
                "from_principal_id", "to_principal_id", "body", "tag",
                "created_at_ms", "wake")
_V4_MSG_OPT_STR = ("task_id", "repo", "to_principal_id", "tag")
_V4_INBOX_CHANNELS = frozenset(("task", "direct", "system"))
_V4_CURSOR_KEYS = ("principal_id", "last_ack_sequence", "cursor_version")
_V4_TOMB_KEYS = ("message_id", "expired_at_ms", "version")


def _v4_message_from_data(d) -> dict:
    """canonical v4 message data → 记录 dict（写入/重放同闸 fail-closed；
    类型严格：bool 拒、channel/kind 枚举值合法、未知键/缺键一律拒）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_MSG_KEYS):
        raise ValueError("v4 message 字段不符（必填缺席或未知键）")
    for k in ("id", "from_principal_id"):
        if not isinstance(d[k], str) or not d[k]:
            raise ValueError(f"v4 message {k} 须非空 str")
    if not isinstance(d["body"], str):
        raise ValueError("v4 message body 须 str")
    if (d["channel"] not in _V4_CHANNELS or d["kind"] not in _V4_KINDS):
        raise ValueError(
            f"v4 message channel/kind 非法: {d['channel']!r}/{d['kind']!r}")
    for k in _V4_MSG_OPT_STR:
        if not (d[k] is None or isinstance(d[k], str)):
            raise ValueError(f"v4 message {k} 须 str|None")
    if type(d["created_at_ms"]) is not int:
        raise ValueError("v4 message created_at_ms 须 int（bool 拒）")
    if type(d["sequence"]) is not int or d["sequence"] < 0:
        raise ValueError("v4 message sequence 须非负 int（bool 拒）")
    if type(d["wake"]) is not bool:
        raise ValueError("v4 message wake 须 bool")
    return d


def _v4_cursor_from_data(d) -> dict:
    """canonical v4 inbox cursor data → 记录 dict（写入/重放同闸）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_CURSOR_KEYS):
        raise ValueError("v4 mail cursor 字段不符（形状不符）")
    if not isinstance(d["principal_id"], str) or not d["principal_id"]:
        raise ValueError("v4 mail cursor principal_id 须非空 str")
    for k in ("last_ack_sequence", "cursor_version"):
        if type(d[k]) is not int or d[k] < 0:
            raise ValueError(f"v4 mail cursor {k} 须非负 int（bool 拒）")
    return dict(d)


def _v4_tombstone_from_data(d) -> dict:
    """canonical v4 message tombstone data → 记录 dict（Req: F336 独立
    墓碑族写入/重放同闸 fail-closed）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_TOMB_KEYS):
        raise ValueError("v4 message tombstone 字段不符（形状不符）")
    if not isinstance(d["message_id"], str) or not d["message_id"]:
        raise ValueError("v4 message tombstone message_id 须非空 str")
    for k in ("expired_at_ms", "version"):
        if type(d[k]) is not int or d[k] < 0:
            raise ValueError(f"v4 message tombstone {k} 须非负 int"
                             "（bool 拒）")
    return dict(d)


# ---- Req: F339——v4 workflow run 全版本快照族（内联契约校验，禁 import
# agorad.model；run_id→{store_version:data} 全版本驻留、历史不可变追加；
# workflow_version 跨 step 固定由 application 保证，首版本 state 无额外限定）----

_V4_WF_NAMES = frozenset(("dispatch", "response", "completion", "recovery",
                          "approval", "timer"))
_V4_WF_STATES = frozenset(("pending", "running", "waiting", "succeeded",
                           "failed", "cancelled"))
_V4_WFRUN_KEYS = ("id", "name", "workflow_version", "version", "state",
                  "step", "attempt", "task_id", "created_at_ms",
                  "updated_at_ms")


def _v4_workflow_run_from_data(d) -> dict:
    """canonical v4 workflow run data → 记录 dict（写入/重放同闸
    fail-closed；十键恰一、未知键拒；name/state 枚举字符串；
    workflow_version/attempt 正 int、version int、时间 int，bool 全拒）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_WFRUN_KEYS):
        raise ValueError("v4 workflow run 字段不符（必填缺席或未知键）")
    for k in ("id", "step", "task_id"):
        if not isinstance(d[k], str):
            raise ValueError(f"v4 workflow run {k} 须 str")
    if (not isinstance(d["name"], str) or d["name"] not in _V4_WF_NAMES):
        raise ValueError(f"v4 workflow run name 非法: {d['name']!r}")
    if (not isinstance(d["state"], str)
            or d["state"] not in _V4_WF_STATES):
        raise ValueError(f"v4 workflow run state 非法: {d['state']!r}")
    for k in ("workflow_version", "attempt"):
        if type(d[k]) is not int or d[k] < 1:
            raise ValueError(f"v4 workflow run {k} 须正 int（bool 拒）")
    if type(d["version"]) is not int:
        raise ValueError("v4 workflow run version 须 int")
    for k in ("created_at_ms", "updated_at_ms"):
        if type(d[k]) is not int:
            raise ValueError(f"v4 workflow run {k} 须 int（bool 拒）")
    return d


# ---- Req: F345——v4 review 全版本快照族（内联契约校验，禁 import
# agorad.model；id→{store_version:data} 全版本驻留、历史不可变追加；
# 十三键恰一、state/mode/severity 枚举、head/base 40 位小写 hex、
# findings 六键定形）----

_V4_REVIEW_STATES = frozenset(("queued", "running", "passed", "failed",
                               "error", "cancelled", "superseded"))
_V4_REVIEW_MODES = frozenset(("verify_only", "opencode", "command",
                              "attestation"))
_V4_REVIEW_SEVERITIES = frozenset(("blocker", "high", "medium", "low"))
_V4_REVIEW_FINDING_KEYS = frozenset(("severity", "code", "message", "path",
                                     "line", "rule_id"))
_V4_REVIEW_KEYS = ("id", "task_id", "head_sha", "base_sha", "mode", "state",
                   "version", "findings", "reviewer", "evidence",
                   "policy_version", "created_at_ms", "updated_at_ms")
_RE_SHA40 = re.compile(r"[0-9a-f]{40}\Z")


def _v4_review_from_data(d) -> dict:
    """canonical v4 review data → 记录 dict（写入/重放同闸 fail-closed；
    十三键恰一、未知键拒；state/mode 枚举、head/base 40 位小写 hex、
    findings 六键定形 severity 四级、version 非负 int、policy_version
    正 int、时间 int，bool 全拒）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_REVIEW_KEYS):
        raise ValueError("v4 review 字段不符（必填缺席或未知键）")
    for k in ("id", "task_id"):
        if not isinstance(d[k], str) or not d[k]:
            raise ValueError(f"v4 review {k} 须非空 str")
    for k in ("head_sha", "base_sha"):
        if not isinstance(d[k], str) or not _RE_SHA40.fullmatch(d[k]):
            raise ValueError(f"v4 review {k} 须完整 40 位小写 hex")
    if (not isinstance(d["mode"], str)
            or d["mode"] not in _V4_REVIEW_MODES):
        raise ValueError(f"v4 review mode 非法: {d['mode']!r}")
    if (not isinstance(d["state"], str)
            or d["state"] not in _V4_REVIEW_STATES):
        raise ValueError(f"v4 review state 非法: {d['state']!r}")
    if type(d["version"]) is not int or d["version"] < 0:
        raise ValueError("v4 review version 须非负 int（bool 拒）")
    if type(d["policy_version"]) is not int or d["policy_version"] < 1:
        raise ValueError("v4 review policy_version 须正 int（bool 拒）")
    for k in ("created_at_ms", "updated_at_ms"):
        if type(d[k]) is not int:
            raise ValueError(f"v4 review {k} 须 int（bool 拒）")
    if not isinstance(d["findings"], list):
        raise ValueError("v4 review findings 须 list[dict]")
    for f in d["findings"]:
        if not isinstance(f, dict) or set(f) != _V4_REVIEW_FINDING_KEYS:
            raise ValueError("v4 review finding 键不符（恰六键）")
        if f["severity"] not in _V4_REVIEW_SEVERITIES:
            raise ValueError(f"v4 review finding severity 非法: "
                             f"{f['severity']!r}")
        for k in ("code", "message", "path", "rule_id"):
            if not isinstance(f[k], str):
                raise ValueError(f"v4 review finding {k} 须 str")
        if type(f["line"]) is not int:
            raise ValueError("v4 review finding line 须 int（bool 拒）")
    for k in ("reviewer", "evidence"):
        if not isinstance(d[k], dict):
            raise ValueError(f"v4 review {k} 须对象 dict")
    return d


# ---- Req: F361——v4 timer 全版本快照族（内联契约校验，禁 import
# agorad.model；id→{store_version:data} 全版本驻留、历史不可变追加；
# 独立族 objects/v4-timers，严禁撞 v3 objects/timers/timer_ents）----

_V4_TIMER_STATES = frozenset(("pending", "firing", "fired", "cancelled"))
_V4_TIMER_KEYS = ("id", "task_id", "target_role", "due_at_ms", "state",
                  "version", "create_operation_id",
                  "created_by_principal_id", "body", "created_at_ms",
                  "updated_at_ms", "fired_at_ms", "cancelled_at_ms")


def _v4_timer_from_data(d) -> dict:
    """canonical v4 timer data → 记录 dict（写入/重放同闸 fail-closed；
    十三键恰一、未知键拒；target_role/state 枚举、毫秒/版本 int 且
    bool 拒、时点可 None、body 1..2000 可打印非空）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_TIMER_KEYS):
        raise ValueError("v4 timer 字段不符（必填缺席或未知键）")
    for k in ("id", "task_id", "create_operation_id",
              "created_by_principal_id"):
        if not isinstance(d[k], str) or not d[k]:
            raise ValueError(f"v4 timer {k} 须非空 str")
    if d["target_role"] not in ("worker", "dispatcher"):
        raise ValueError(f"v4 timer target_role 非法: {d['target_role']!r}")
    if d["state"] not in _V4_TIMER_STATES:
        raise ValueError(f"v4 timer state 非法: {d['state']!r}")
    for k in ("due_at_ms", "version", "created_at_ms", "updated_at_ms"):
        if type(d[k]) is not int:
            raise ValueError(f"v4 timer {k} 须 int（bool 拒）")
    if d["version"] < 0:
        raise ValueError("v4 timer version 须非负 int")
    if not isinstance(d["body"], str) or not 1 <= len(d["body"]) <= 2000 \
            or not d["body"].isprintable():
        raise ValueError("v4 timer body 须 1..2000 可打印非空 str")
    for k in ("fired_at_ms", "cancelled_at_ms"):
        if not (d[k] is None or type(d[k]) is int):
            raise ValueError(f"v4 timer {k} 须 int|None（bool 拒）")
    return d


# ---- Req: F363——v4 approval 全版本快照族（内联契约校验，禁 import
# agorad.model；id→{store_version:data} 全版本驻留、历史不可变追加；
# 独立族 objects/v4-approvals，严禁撞 v3 objects/approvals/_RE_APPROVAL）----

_V4_APPROVAL_STATES = frozenset((
    "pending", "resolving", "approved", "rejected", "rejected_sibling",
    "expired", "expired_sibling", "orphaned", "cancelled", "executed"))
_V4_APPROVAL_KEYS = ("id", "task_id", "requester_principal_id", "question",
                     "state", "deadline_at_ms", "spec", "attempted_decision",
                     "resolved_at_ms", "metadata", "version",
                     "create_operation_id", "created_at_ms", "updated_at_ms")


def _v4_approval_from_data(d) -> dict:
    """canonical v4 approval data → 记录 dict（写入/重放同闸 fail-closed；
    十四键恰一、未知键拒；state 十值、attempted approved|rejected|None、
    spec None 或严格 {tool, input}、metadata dict、毫秒/版本 int 且
    bool 拒、question 1..256 可打印非空、resolved_at_ms 可 None）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_APPROVAL_KEYS):
        raise ValueError("v4 approval 字段不符（必填缺席或未知键）")
    for k in ("id", "task_id", "requester_principal_id",
              "create_operation_id"):
        if not isinstance(d[k], str) or not d[k]:
            raise ValueError(f"v4 approval {k} 须非空 str")
    if not isinstance(d["question"], str) \
            or not 1 <= len(d["question"]) <= 256 \
            or not d["question"].isprintable():
        raise ValueError("v4 approval question 须 1..256 可打印非空 str")
    if d["state"] not in _V4_APPROVAL_STATES:
        raise ValueError(f"v4 approval state 非法: {d['state']!r}")
    for k in ("deadline_at_ms", "version", "created_at_ms", "updated_at_ms"):
        if type(d[k]) is not int:
            raise ValueError(f"v4 approval {k} 须 int（bool 拒）")
    if d["version"] < 0:
        raise ValueError("v4 approval version 须非负 int")
    return _v4_approval_from_data_tail(d)


def _v4_approval_from_data_tail(d) -> dict:
    if d["state"] not in _V4_APPROVAL_STATES:
        raise ValueError(f"v4 approval state 非法: {d['state']!r}")
    for k in ("deadline_at_ms", "version", "created_at_ms", "updated_at_ms"):
        if type(d[k]) is not int:
            raise ValueError(f"v4 approval {k} 须 int（bool 拒）")
    if d["version"] < 0:
        raise ValueError("v4 approval version 须非负 int")
    sp = d["spec"]
    if sp is not None:
        if not isinstance(sp, dict) or set(sp) != {"tool", "input"}:
            raise ValueError("v4 approval spec 须 None 或严格 {tool, input}")
        if not isinstance(sp["tool"], str) or not sp["tool"]:
            raise ValueError("v4 approval spec.tool 须非空 str")
        if not isinstance(sp["input"], dict):
            raise ValueError("v4 approval spec.input 须 dict")
    if not (d["attempted_decision"] is None
            or d["attempted_decision"] in ("approved", "rejected")):
        raise ValueError("v4 approval attempted_decision 须 "
                         "approved|rejected|None")
    if not (d["resolved_at_ms"] is None or type(d["resolved_at_ms"]) is int):
        raise ValueError("v4 approval resolved_at_ms 须 int|None（bool 拒）")
    if not isinstance(d["metadata"], dict):
        raise ValueError("v4 approval metadata 须 dict")
    return d


# ---- Req: F366——v4 plan 全版本快照族＋plan application 不可变追加族
# （内联契约校验，禁 import agorad.model；plans id→{store_version:data}
# 全版本驻留、历史不可变追加，独立族 objects/v4-plans 严禁撞 v3
# objects/plans；applications 无业务版本、对象头 version 恒 1）----

_V4_PLAN_STATES = frozenset(
    ("draft", "partially_applied", "applied", "archived"))
_V4_PLAN_KEYS = ("id", "type", "version", "state", "content",
                 "created_by_principal_id", "created_at_ms",
                 "updated_at_ms", "archived_at_ms")
_V4_PLANAPP_KEYS = ("id", "type", "plan_id", "plan_version", "scope",
                    "content_hash", "task_map", "created_by_principal_id",
                    "operation_id", "created_at_ms")


def _v4_plan_from_data(d) -> dict:
    """canonical v4 plan data → 记录 dict（写入/重放同闸 fail-closed；
    九键恰一、未知键拒；type 恒 plan、state 四值、content dict（自由
    嵌套形状由 JSON 往返闸把守）、version 非负 int、时间 int，bool 全
    拒；id 前缀形归 application，store 侧只保非空 str）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_PLAN_KEYS):
        raise ValueError("v4 plan 字段不符（必填缺席或未知键）")
    if d["type"] != "plan":
        raise ValueError(f"v4 plan type 非法: {d['type']!r}")
    if not isinstance(d["id"], str) or not d["id"]:
        raise ValueError("v4 plan id 须非空 str")
    if (not isinstance(d["state"], str)
            or d["state"] not in _V4_PLAN_STATES):
        raise ValueError(f"v4 plan state 非法: {d['state']!r}")
    if type(d["version"]) is not int or d["version"] < 0:
        raise ValueError("v4 plan version 须非负 int（bool 拒）")
    if not isinstance(d["content"], dict):
        raise ValueError("v4 plan content 须 dict")
    if (not isinstance(d["created_by_principal_id"], str)
            or not d["created_by_principal_id"]):
        raise ValueError("v4 plan created_by_principal_id 须非空 str")
    for k in ("created_at_ms", "updated_at_ms"):
        if type(d[k]) is not int:
            raise ValueError(f"v4 plan {k} 须 int（bool 拒）")
    if not (d["archived_at_ms"] is None or type(d["archived_at_ms"]) is int):
        raise ValueError("v4 plan archived_at_ms 须 int|None（bool 拒）")
    return d


def _v4_plan_app_from_data(d) -> dict:
    """canonical v4 plan application data → 记录 dict（写入/重放同闸
    fail-closed；十键恰一、未知键拒；type 恒 plan_application、
    plan_version 正 int、scope 严格升序去重 list[str]、content_hash
    小写 64 hex、task_map 键非空 str ⊆ scope 且值非空 str；bool 全拒）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_PLANAPP_KEYS):
        raise ValueError("v4 plan application 字段不符（必填缺席或未知键）")
    if d["type"] != "plan_application":
        raise ValueError(f"v4 plan application type 非法: {d['type']!r}")
    for k in ("id", "plan_id", "created_by_principal_id", "operation_id"):
        if not isinstance(d[k], str) or not d[k]:
            raise ValueError(f"v4 plan application {k} 须非空 str")
    if type(d["plan_version"]) is not int or d["plan_version"] < 1:
        raise ValueError("v4 plan application plan_version 须正 int（bool 拒）")
    scope = d["scope"]
    if (not isinstance(scope, list)
            or not all(isinstance(x, str) for x in scope)
            or any(scope[i] >= scope[i + 1]
                   for i in range(len(scope) - 1))):
        raise ValueError("v4 plan application scope 须严格升序去重 list[str]")
    if (not isinstance(d["content_hash"], str)
            or not _RE_SHA256.fullmatch(d["content_hash"])):
        raise ValueError("v4 plan application content_hash 须小写 64 hex")
    if not isinstance(d["task_map"], dict):
        raise ValueError("v4 plan application task_map 须 dict")
    for k, v in d["task_map"].items():
        if not isinstance(k, str) or not k:
            raise ValueError("v4 plan application task_map 键须非空 str")
        if k not in scope:
            raise ValueError("v4 plan application task_map 键须 ⊆ scope")
        if not isinstance(v, str) or not v:
            raise ValueError("v4 plan application task_map 值须非空 str")
    if type(d["created_at_ms"]) is not int:
        raise ValueError("v4 plan application created_at_ms 须 int（bool 拒）")
    return d


# ---- Req: F371——v4 wiki page 全版本快照族（内联契约校验，禁 import
# agorad.model；id→{store_version:data} 全版本驻留、tombstone 同族全驻
# 留不折叠；独立族 objects/v4-wiki-pages，严禁撞盘面 wiki/ 命名）----

_V4_WIKI_KEYS = ("id", "type", "path", "content", "version",
                 "content_sha256", "created_by_principal_id",
                 "created_at_ms", "updated_at_ms", "deleted")


def _v4_wiki_from_data(d) -> dict:
    """canonical v4 wiki page data → 记录 dict（写入/重放/读侧同闸
    fail-closed；十键恰一、未知键拒；type 恒 wiki_page、id wp-<16hex>
    且＝sha256(path)[:16]、path 禁空段/穿越段、hash＝sha256(content)、
    version/时间戳 int bool 拒、deleted 严格 bool）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_WIKI_KEYS):
        raise ValueError("v4 wiki page 字段不符（必填缺席或未知键）")
    if d["type"] != "wiki_page":
        raise ValueError(f"v4 wiki page type 恒 'wiki_page': {d['type']!r}")
    if not isinstance(d["id"], str) \
            or not re.fullmatch(r"wp-[0-9a-f]{16}", d["id"]):
        raise ValueError("v4 wiki page id 须形如 wp-<16hex>")
    path = d["path"]
    if not isinstance(path, str) or not path \
            or any(seg in ("", "..") for seg in path.split("/")):
        raise ValueError("v4 wiki page path 禁空/空段/穿越段")
    if d["id"] != "wp-" + hashlib.sha256(
            path.encode("utf-8")).hexdigest()[:16]:
        raise ValueError("v4 wiki page id 与 path 摘要不符")
    if not isinstance(d["content"], str):
        raise ValueError("v4 wiki page content 须 str")
    if (not isinstance(d["content_sha256"], str)
            or not _RE_SHA256.fullmatch(d["content_sha256"])):
        raise ValueError("v4 wiki page content_sha256 须小写 64 hex")
    if d["content_sha256"] != hashlib.sha256(
            d["content"].encode("utf-8")).hexdigest():
        raise ValueError("v4 wiki page content_sha256 与 content 不符")
    for k in ("version", "created_at_ms", "updated_at_ms"):
        if type(d[k]) is not int:
            raise ValueError(f"v4 wiki page {k} 须 int（bool 拒）")
    if d["version"] < 0:
        raise ValueError("v4 wiki page version 须非负 int")
    if not isinstance(d["created_by_principal_id"], str) \
            or not d["created_by_principal_id"]:
        raise ValueError("v4 wiki page created_by_principal_id 须非空 str")
    if type(d["deleted"]) is not bool:
        raise ValueError("v4 wiki page deleted 须严格 bool")
    return d


# ---- Req: F372——v4 repo 注册全版本快照族（内联契约校验，禁 import
# agorad.model；id→{store_version:data} 全版本驻留；独立族
# objects/v4-repos，无 tombstone/delete 面——历史不可变追加）----

_V4_REPO_KEYS = ("id", "type", "path", "dormant", "version",
                 "created_at_ms", "updated_at_ms")


def _v4_repo_from_data(d) -> dict:
    """canonical v4 repo data → 记录 dict（写入/重放/读侧同闸
    fail-closed；七键恰一、未知键拒；type 恒 repo、id rp-<16hex> 且＝
    sha256(path)[:16]、path 须 canonical 绝对路径（isabs＋normpath 恒
    等——canonical 即词法折叠形）、dormant 严格 bool、version/时间戳
    int bool 拒）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_REPO_KEYS):
        raise ValueError("v4 repo 字段不符（必填缺席或未知键）")
    if d["type"] != "repo":
        raise ValueError(f"v4 repo type 恒 'repo': {d['type']!r}")
    if not isinstance(d["id"], str) \
            or not re.fullmatch(r"rp-[0-9a-f]{16}", d["id"]):
        raise ValueError("v4 repo id 须形如 rp-<16hex>")
    path = d["path"]
    if (not isinstance(path, str) or not path
            or any(ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f for c in path)):
        # 控制字符闸镜像 model.normalize（C0＋DEL＋C1）——写入/重放/读侧
        # 同闸 fail-closed，毒行不经 list 注册行外泄（评审 C-1）
        raise ValueError("v4 repo path 须非空 str 且禁控制字符")
    if not os.path.isabs(path):
        raise ValueError("v4 repo path 须 canonical 绝对路径")
    normed = os.path.normpath(path)
    if normed.startswith("//"):  # POSIX normpath 恰保留双斜杠开头——
        normed = normed[1:]  # 与 model.normalize 单源折叠（同仓不裂身份）
    if normed != path:
        raise ValueError("v4 repo path 须 canonical 绝对路径")
    if d["id"] != "rp-" + hashlib.sha256(
            path.encode("utf-8")).hexdigest()[:16]:
        raise ValueError("v4 repo id 与 path 摘要不符")
    if type(d["dormant"]) is not bool:
        raise ValueError("v4 repo dormant 须严格 bool")
    for k in ("version", "created_at_ms", "updated_at_ms"):
        if type(d[k]) is not int:
            raise ValueError(f"v4 repo {k} 须 int（bool 拒）")
    if d["version"] < 0:
        raise ValueError("v4 repo version 须非负 int")
    return d


def _cred_reg_from_data(d) -> dict | None:
    """canonical 凭据 data → 注册面 dict（tombstone→None）；错型/坏摘要
    形态抛错（重放面 fail-closed，Req: F151）。"""
    if not isinstance(d, dict):
        raise TypeError("data 非对象")
    if d.get("deleted") is True:
        return None
    digest, spath = d.get("token_sha256"), d.get("secret_path")
    if not isinstance(digest, str) or not _RE_SHA256.fullmatch(digest):
        raise ValueError("token_sha256 摘要形态非法")
    if not isinstance(spath, str) or not spath.endswith(".token"):
        raise ValueError("secret_path 缺席/形态非法")
    # 键位白名单（评审环 C 册 R1）：canonical 只许派生键位——绝对路径与
    # ../ 穿越一律拒（_hydrate join home 后直开，防任意文件绑定/存在性神谕）
    if not (spath == ".agora/root.token"
            or (spath.startswith("credentials/")
                and _ID_CHARSET.fullmatch(
                    spath[len("credentials/"):-len(".token")]))):
        raise ValueError("secret_path 须为派生键位（.agora/root.token 或 "
                         "credentials/<白名单键>.token）")
    tid, lineage, created = d.get("task_id"), d.get("lineage"), d.get("created_ms")
    if not (tid is None or isinstance(tid, str)):
        raise TypeError("task_id 类型不符")
    if not isinstance(lineage, list) or not all(
            isinstance(x, str) for x in lineage):
        raise TypeError("lineage 类型不符")
    if not (created is None or type(created) is int):
        raise TypeError("created_ms 类型不符")
    return {"token_sha256": digest, "secret_path": spath, "task_id": tid,
            "lineage": lineage, "created_ms": created}


# ---- Req: F375——v4 event 追加族（内联契约校验，禁 import agorad.model
# ——gitstore 仅 stdlib＋domain；sequence 高水位独立键 v4_event）----

_V4_EVENT_KEYS = ("id", "type", "sequence", "task_id",
                  "actor_principal_id", "kind", "body", "metadata",
                  "created_at_ms")
_V4_EVENT_ID_RE = re.compile(r"ev-[0-9a-f]{12}\Z")


def _v4_event_from_data(d) -> dict:
    """canonical v4 event data → 记录 dict（写入/重放同闸 fail-closed；
    类型严格：bool 拒、type 恒 event、id ev-12hex、metadata dict str 键、
    未知键/缺键一律拒）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_EVENT_KEYS):
        raise ValueError("v4 event 字段不符（必填缺席或未知键）")
    if d["type"] != "event":
        raise ValueError(f"v4 event type 恒 'event': {d['type']!r}")
    if not isinstance(d["id"], str) \
            or not _V4_EVENT_ID_RE.fullmatch(d["id"]):
        raise ValueError(f"v4 event id 须形如 ev-<12hex>: {d['id']!r}")
    for k in ("actor_principal_id", "kind", "body"):
        if not isinstance(d[k], str) or not d[k]:
            raise ValueError(f"v4 event {k} 须非空 str")
    if not (d["task_id"] is None
            or (isinstance(d["task_id"], str) and d["task_id"])):
        raise ValueError("v4 event task_id 须非空 str|None")
    if not isinstance(d["metadata"], dict):
        raise ValueError("v4 event metadata 须 dict")
    if not all(isinstance(k, str) for k in d["metadata"]):
        raise ValueError("v4 event metadata 键须 str")
    if type(d["created_at_ms"]) is not int:
        raise ValueError("v4 event created_at_ms 须 int（bool 拒）")
    if type(d["sequence"]) is not int or d["sequence"] < 0:
        raise ValueError("v4 event sequence 须非负 int（bool 拒）")
    return d


# ---- Req: F377——v4 system 固定配置族（内联契约校验，禁 import
# agorad.model；id 恒 system 单记录 {store_version:data} 全版本驻留；
# 独立族 objects/v4-system-config，无 delete/tombstone 面）----

_V4_SYSTEM_KEYS = ("id", "type", "version", "enforce", "updated_at_ms")


def _v4_system_from_data(d) -> dict:
    """canonical v4 system config data → 记录 dict（写入/重放/读侧同闸
    fail-closed；五键恰一、未知键拒；id/type 恒 system、enforce 严格
    bool、version/updated_at_ms int bool 拒）。"""
    if not isinstance(d, dict) or set(d) != set(_V4_SYSTEM_KEYS):
        raise ValueError("v4 system config 字段不符（必填缺席或未知键）")
    if d["type"] != "system":
        raise ValueError(f"v4 system config type 恒 'system': "
                         f"{d['type']!r}")
    if d["id"] != "system":
        raise ValueError(f"v4 system config id 恒 'system': {d['id']!r}")
    if type(d["enforce"]) is not bool:
        raise ValueError("v4 system config enforce 须严格 bool")
    for k in ("version", "updated_at_ms"):
        if type(d[k]) is not int:
            raise ValueError(f"v4 system config {k} 须 int（bool 拒）")
    if d["version"] < 0:
        raise ValueError("v4 system config version 须非负 int")
    return d


# canonical 路径（bucket＝sha256(id/seq) 前两字节拆两个 hex 目录）
_H = r"([0-9a-f]{2}/[0-9a-f]{2})"
_RE_TASK = re.compile(rf"^objects/tasks/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_MSG_META = re.compile(rf"^objects/messages/{_H}/(?P<id>[0-9]{{20}})/meta\.json$")
_RE_MSG_BODY = re.compile(rf"^objects/messages/{_H}/(?P<id>[0-9]{{20}})/body\.txt$")
_RE_RECEIPT = re.compile(rf"^objects/receipts/{_H}/(?P<id>[0-9]{{20}})/(?P<v>[0-9]{{20}})\.json$")
_RE_CURSOR = re.compile(rf"^objects/mail-cursors/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_CRED = re.compile(rf"^objects/credentials/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_TIMER = re.compile(rf"^objects/timers/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_APPROVAL = re.compile(
    rf"^objects/approvals/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_PRINCIPAL = re.compile(
    rf"^objects/v4-principals/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_BINDING = re.compile(
    rf"^objects/v4-bindings/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_CRED4 = re.compile(
    rf"^objects/v4-credentials/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_OP = re.compile(
    rf"^objects/v4-operations/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_TASK = re.compile(
    rf"^objects/v4-tasks/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_MESSAGE = re.compile(
    rf"^objects/v4-messages/{_H}/(?P<seq>[0-9]{{20}})\.json$")
_RE_V4_MAILCUR = re.compile(
    rf"^objects/v4-mail-cursors/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_MSGTOMB = re.compile(
    rf"^objects/v4-message-tombstones/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})"
    rf"\.json$")
_RE_V4_WFRUN = re.compile(
    rf"^objects/v4-workflow-runs/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_REVIEW = re.compile(
    rf"^objects/v4-reviews/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_TIMER_V4 = re.compile(
    rf"^objects/v4-timers/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_APPROVAL = re.compile(
    rf"^objects/v4-approvals/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_PLAN = re.compile(
    rf"^objects/v4-plans/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_PLANAPP = re.compile(
    rf"^objects/v4-plan-applications/{_H}/(?P<id>.+)\.json$")
_RE_V4_WIKI = re.compile(
    rf"^objects/v4-wiki-pages/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_REPO = re.compile(
    rf"^objects/v4-repos/{_H}/(?P<id>.+)/(?P<v>[0-9]{{20}})\.json$")
_RE_V4_EVENT = re.compile(
    rf"^objects/v4-events/{_H}/(?P<seq>[0-9]{{20}})\.json$")
_RE_V4_SYSTEM = re.compile(
    rf"^objects/v4-system-config/{_H}/system/(?P<v>[0-9]{{20}})\.json$")

# Req: F315——v4 四版本族（重放统一折叠；kind 即对象头 kind）
_V4_FAMILIES = ((_RE_V4_PRINCIPAL, "v4_principal", _v4_principal_from_data),
                (_RE_V4_BINDING, "v4_binding", _v4_binding_from_data),
                (_RE_V4_CRED4, "v4_credential", _v4_cred_from_data),
                (_RE_V4_OP, "v4_operation", _v4_op_from_data))
_RE_ARTIFACT = re.compile(rf"^objects/artifacts/{_H}/(?P<id>[0-9]{{20}})\.json$")
_RE_EVENT = re.compile(rf"^objects/events/{_H}/(?P<seq>[0-9]{{20}})\.json$")
_RE_TX = re.compile(rf"^tx/{_H}/(?P<seq>[0-9]{{20}})\.json$")


@dataclasses.dataclass
class _Write:
    """一笔待提交对象版本（message 另携字节体走 body.txt）。"""
    op: str            # tx 操作名（＝仓库方法名）
    kind: str          # 对象 kind（task/message/receipt/cursor/credential/event）
    ident: object      # id（str）或 号（int）
    version: int
    data: dict
    body: bytes | None = None
    from_version: int | None = None


def _obj_bytes(kind, ident, version, seq, data) -> bytes:
    return json.dumps(
        {"schema_version": SCHEMA_VERSION, "kind": kind, "id": ident,
         "version": version, "epoch": EPOCH, "seq": seq, "data": data},
        ensure_ascii=False, sort_keys=True).encode("utf-8")


def _empty_state():
    return {"head": None, "tasks": {}, "messages": {}, "receipts": {},
            "cursors": {}, "credentials": {}, "events": {}, "txs": {},
            "dedup": {}, "timers": {}, "timer_ents": {}, "cred_reg": {},
            "artifacts": {}, "approvals": {}, "v4_principals": {},
            "v4_bindings": {}, "v4_credentials": {}, "v4_operations": {},
            "v4_tasks": {}, "v4_messages": {}, "v4_cursors": {},
            "v4_msg_tombs": {}, "v4_workflow_runs": {}, "v4_reviews": {},
            "v4_timers": {}, "v4_approvals": {},
            "v4_plans": {}, "v4_plan_applications": {},
            "v4_wiki_pages": {}, "v4_repos": {}, "v4_events": {},
            "v4_system_config": {}}


class GitStore:
    """Git 记账后备（MessageStore/task 垂直仓库面；同构可替换 Storage）。

    跨实例内存面不自动跟随（读己之写以实例为单位；跨实例新鲜度＝重开
    重放）。journal.git 字样与 git 子进程圈禁本模块（test_architecture.py）。
    """

    def __init__(self, state_path, *, injector=None, actor="gitstore",
                 clock=None):
        self._state = os.fspath(state_path)
        self._journal = os.path.join(os.path.abspath(self._state),
                                     JOURNAL_DIRNAME)
        self._home = os.path.dirname(os.path.abspath(self._state))  # secret 文件根（Req: F151）
        self._injector = injector
        self._actor = actor
        self._clock = clock or (lambda: epoch_ms(time.time()))
        self._ov = None
        self._owner = None
        self._lock = threading.Lock()
        self._idx_n = 0
        self._snap = _empty_state()  # 已提交基线（单次赋值原子切换）
        self._hwm = {}               # 标识符高水位（message/event/tx）——弃单不复用
        self._vhwm = {}              # (kind, id) -> 已分配最高版本
        # Req: F215——提交后回调钩位（派生视图面）：UoW 提交成功后以
        # (commit sha, 本笔 changed objects 的 (path, blob) 清单) 调用；
        # 回调失败零影响主事务（记账不回头）。语义钩位非 git 钩子——
        # 执行面守卫/谓词白名单零改动
        self.on_commit = None
        self._gc_proc = None  # Req: F255——在飞 gc 句柄（单实例防重入）
        self._init_or_refuse()
        self._replay()

    @property
    def head(self):
        return self._snap["head"]

    @property
    def tx_count(self):
        """已提交 tx 数（Req: F156——迁移活性判据等只读面）。"""
        return len(self._snap["txs"])

    # ---- git 子进程（谓词白名单＋最小环境）----

    def _env(self, index=None):
        """journal git 子进程最小环境（_git 与 journal_gc 共源）。"""
        env = {"PATH": os.environ.get("PATH", ""),
               "GIT_DIR": self._journal,
               "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_AUTHOR_NAME": "agora",
               "GIT_AUTHOR_EMAIL": "agora@journal.invalid",
               "GIT_COMMITTER_NAME": "agora",
               "GIT_COMMITTER_EMAIL": "agora@journal.invalid",
               "LC_ALL": "C"}
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        return env

    def _git(self, args, *, index=None, input_bytes=None, check=True):
        check_verb(args[0])
        env = self._env(index)
        proc = _Popen(
            ["git", *args], env=env,
            stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = proc.communicate(input_bytes)
        if check and proc.returncode != 0:
            raise StorageError(
                f"git {args[0]} rc={proc.returncode}: "
                f"{err.decode('utf-8', 'replace').strip()}")
        return proc.returncode, out, err

    # ---- journal 定期 gc（Req: F255——healthsvc tick 探缝；写路径不动）----

    def journal_gc_pending(self) -> bool:
        """松散对象规模探针：objects/ 下 fan-out 子目录条目计数达阈即
        True。成本＝纯 dirent 计数（零 stat、达阈早退），最坏 O(阈值) 条
        目读（毫秒级；阈值依据见 JOURNAL_GC_LOOSE_THRESHOLD）——
        count-objects 逐松散文件 stat（36 万对象秒级）故不用。目录读故障
        ＝False（下轮重探，不毒 tick）。"""
        objdir = os.path.join(self._journal, "objects")
        try:
            tops = os.scandir(objdir)
        except OSError:
            return False
        with tops:
            count = 0
            for top in tops:
                if top.name in ("info", "pack") or not top.is_dir():
                    continue  # 非对象 fan-out 面（pack/info/杂文件）
                try:
                    entries = os.scandir(top.path)
                except OSError:
                    continue
                with entries:
                    for _ in entries:
                        count += 1
                        if count >= JOURNAL_GC_LOOSE_THRESHOLD:
                            return True  # 早退：达阈即判，不数完
        return False

    def journal_gc(self):
        """触发一轮 journal gc：git gc --quiet 后台执行（Popen 不等待不
        取回——tick 零阻塞）；在飞句柄（poll() is None）即拒＝单实例防
        重入，并发 tick 不重复触发；上轮已收尾放行新一轮，收尾即 poll()
        回收（免 zombie 子进程残留）。上轮非零退出一行 stderr 留痕（无痕
        即失察：持续败的探针重触环不可观测＝账本静默膨胀正是 F255 所防；
        留痕不阻断，下轮探针重试口径不变）。gc 谓词在账本 plumbing 白名
        单外（check_verb 不放行业务动词的同款收紧面），故不走 _git、自带
        同款最小 env 直起；外部 gc.pid 锁在飞时 git 自拒，后台无人在场。
        返回 True＝本轮已触发。"""
        if self._gc_proc is not None:
            rc = self._gc_proc.poll()
            if rc is None:
                return False  # 在飞：单实例防重入
            if rc != 0:  # 上轮败：留痕不阻断（下轮探针重试口径不变）
                print(f"agorad-v3 journal gc failed rc={rc}",
                      file=sys.stderr, flush=True)
        self._gc_proc = _Popen(
            ["git", "gc", "--quiet"], env=self._env(),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True)
        return True

    # ---- 初始化/外来账本拒建 ----

    def _init_or_refuse(self):
        fresh = not os.path.isdir(self._journal)
        if fresh:
            foreign = [n for n in ("agora.db", "tasks.jsonl")
                       if os.path.exists(os.path.join(self._state, n))]
            if foreign:
                raise ForeignLedgerError(
                    f"{self._state}: 外来账本在位 {foreign} 而 journal.git 缺席"
                    "——拒建（防 split-brain），构造零动土")
        # 骨架幂等补齐（初始化崩溃窗半建自愈：HEAD/objects/refs 恒确保）
        for sub in ("objects", "refs"):
            os.makedirs(os.path.join(self._journal, sub), exist_ok=True)
        head = os.path.join(self._journal, "HEAD")
        if not os.path.exists(head):
            with open(head, "w", encoding="utf-8") as f:
                f.write(f"ref: {JOURNAL_REF}\n")
        if fresh:
            os.chmod(self._journal, 0o700)
        cfg_path = os.path.join(self._journal, "config")
        text = ""
        if os.path.exists(cfg_path):
            with open(cfg_path, encoding="utf-8") as f:
                text = f.read()
        for key, value in JOURNAL_CONFIG.items():  # 幂等补齐（崩溃窗半配自愈）
            var = key.rsplit(".", 1)[-1]
            if f"{var} = {value}" not in text:
                self._git(("config", "--file", cfg_path, key, value))

    # ---- 启动重放＋fail-closed 校验 ----

    def _batch_blobs(self, shas):
        """git cat-file --batch 单进程批量取回（Req: F257——重放 77k 子进程
        →1，启动 ~65s 根因）。sha→bytes|None：`<oid> missing` 或非 blob 型
        →None，blob 型→载荷字节。全树 blob 驻留是本设计的已知对价（实测
        77k 条目 ≈61MB，out 缓冲仅解析窗内短暂 ~2×，返回即释放）——换打开
        期子进程数与对象数解耦。"""
        shas = list(dict.fromkeys(shas))  # 同内容树内多路径共享 blob——去重
        if not shas:
            return {}
        _, out, _ = self._git(
            ("cat-file", "--batch"),
            input_bytes=b"".join(s.encode("ascii") + b"\n" for s in shas))
        blobs, pos = {}, 0
        for sha in shas:  # 按输入序解析 `<oid> SP <type> SP <size> LF <payload> LF`
            nl = out.index(b"\n", pos)
            head = out[pos:nl].split(b" ")
            if head[-1] == b"missing":
                blobs[sha] = None
                pos = nl + 1  # missing 记录无载荷
                continue
            size = int(head[-1])
            end = nl + 1 + size
            blobs[sha] = out[nl + 1:end] if head[-2] == b"blob" else None
            pos = end + 1  # 越过载荷尾 LF（非 blob 型载荷同样整段跳过）
        return blobs

    def _replay(self):
        rc, out, _ = self._git(("rev-parse", "--verify", JOURNAL_REF),
                               check=False)
        if rc != 0:
            self._snap = _empty_state()  # ref 消失（CAS 路径重入）＝清空基线
            return
        head = out.decode().strip()
        _, out, _ = self._git(("ls-tree", "-r", "-z", head))
        entries = {}
        for chunk in out.split(b"\x00"):  # -z：路径不转义（quotePath 免疫）
            if not chunk:
                continue
            meta, _, path = chunk.partition(b"\t")
            entries[path.decode("utf-8", "surrogateescape")] = (
                meta.split()[2].decode())
        blobs = self._batch_blobs({sha for sha in entries.values()})

        def bad(path, why):
            raise JournalCorruptionError(
                f"{self._journal}: 重放校验失败 {why}（{path}）")

        def obj_of(sha, path):
            raw = blobs.get(sha) or b""  # missing/非 blob＝旧 cat-file 失败同径
            try:
                obj = json.loads(raw.decode("utf-8"))
            except (StorageError, UnicodeDecodeError, ValueError):
                bad(path, "canonical JSON 不可解析")
            if not isinstance(obj, dict):
                bad(path, "canonical JSON 非对象")
            return obj

        def checked(obj, path, kind, ident, version, bucket):
            if (obj.get("schema_version") != SCHEMA_VERSION
                    or obj.get("epoch") != EPOCH or obj.get("kind") != kind
                    or obj.get("id") != ident or obj.get("version") != version
                    or type(obj.get("seq")) is not int  # bool 非 int（R2）
                    or _bucket(ident) != bucket):
                bad(path, "对象头/路径不一致")
            return obj

        def fold_v4(table, kind, m, path, parse):
            """Req: F315 v4 版本族统一折叠（头/bucket 校验＋最新版胜出；
            dict 族无 version 字段——getattr 缺省即路径版本，跳号只升不降）。"""
            obj = checked(obj_of(sha, path), path, kind, m["id"],
                          int(m["v"]), m.group(1))
            obj_seqs.append(obj["seq"])
            try:
                ent = parse(obj["data"])
            except (TypeError, KeyError, ValueError) as exc:
                bad(path, f"{kind} 实体还原失败: {exc}")
            if getattr(ent, "version", int(m["v"])) != int(m["v"]):
                bad(path, f"{kind} data 版本与路径不符")
            cur = table.get(m["id"])
            if cur is None or int(m["v"]) > cur[0]:
                table[m["id"]] = (int(m["v"]), ent)

        tasks, receipts, cursors, creds, timer_ents, artifacts, approvals = (
            {}, {}, {}, {}, {}, {}, {})
        v4_principals, v4_bindings, v4_creds, v4_ops = {}, {}, {}, {}
        v4_tasks = {}
        v4_msgs, v4_msg_ids, v4_cursors = {}, set(), {}
        v4_msg_tombs = {}
        v4_wfruns = {}
        v4_reviews = {}
        v4_timers = {}
        v4_approvals = {}
        v4_plans = {}
        v4_plan_apps = {}
        v4_wiki = {}
        v4_repos = {}
        v4_events, v4_event_ids = {}, set()
        v4_system = {}
        metas, bodies, events, txs = {}, {}, {}, {}
        obj_seqs = []
        for path, sha in entries.items():
            m = _RE_TASK.match(path)
            if m:
                obj = checked(obj_of(sha, path), path, "task", m["id"],
                              int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _task_from_data(m["id"], obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"task 实体还原失败: {exc}")
                cur = tasks.get(m["id"])
                if cur is None or int(m["v"]) > cur[0]:
                    tasks[m["id"]] = (int(m["v"]), ent)
                continue
            m = _RE_MSG_META.match(path)
            if m:
                obj = checked(obj_of(sha, path), path, "message",
                              int(m["id"]), 1, m.group(1))
                obj_seqs.append(obj["seq"])
                metas[int(m["id"])] = obj["data"]
                continue
            m = _RE_MSG_BODY.match(path)
            if m:
                raw = blobs[sha]
                if raw is None:  # 该分支原无 try/except——外逃语义保持
                    raise StorageError(
                        f"git cat-file rc=128: missing blob {sha}")
                bodies[int(m["id"])] = raw
                continue
            m = _RE_RECEIPT.match(path)
            if m:
                obj = checked(obj_of(sha, path), path, "receipt",
                              int(m["id"]), int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                d = obj["data"]
                try:
                    ent = DeliveryReceipt(message_id=int(m["id"]), **d)
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"receipt 实体还原失败: {exc}")
                cur = receipts.get(int(m["id"]))
                if cur is None or int(m["v"]) > cur[0]:
                    receipts[int(m["id"])] = (int(m["v"]), ent)
                continue
            m = _RE_CURSOR.match(path)
            if m:
                obj = checked(obj_of(sha, path), path, "cursor", m["id"],
                              int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = MailCursor(sid=m["id"],
                                     last_read_ms=obj["data"]["last_read_ms"])
                except (KeyError, TypeError) as exc:
                    bad(path, f"cursor 实体还原失败: {exc}")
                cur = cursors.get(m["id"])
                if cur is None or int(m["v"]) > cur[0]:
                    cursors[m["id"]] = (int(m["v"]), ent)
                continue
            m = _RE_CRED.match(path)
            if m:
                obj = checked(obj_of(sha, path), path, "credential", m["id"],
                              int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:  # Req: F151——tombstone→None；错型/坏摘要 fail-closed
                    reg = _cred_reg_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"credential 实体还原失败: {exc}")
                cur = creds.get(m["id"])
                if cur is None or int(m["v"]) > cur[0]:
                    creds[m["id"]] = (int(m["v"]), reg)
                continue
            m = _RE_TIMER.match(path)
            if m:  # timer 版本族：路径唯一即 (id,version) 唯一——重版冒位
                # 由 bucket/头校验 fail-closed；此处恢复每 id 最新版本
                obj = checked(obj_of(sha, path), path, "timer", m["id"],
                              int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _timer_from_data(m["id"], obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"timer 实体还原失败: {exc}")
                cur = timer_ents.get(m["id"])
                if cur is None or int(m["v"]) > cur[0]:
                    timer_ents[m["id"]] = (int(m["v"]), ent)
                continue
            m = _RE_APPROVAL.match(path)
            if m:  # Req: F210 approvals 版本族（同 timers 款折叠）
                obj = checked(obj_of(sha, path), path, "approval", m["id"],
                              int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _approval_from_data(m["id"], obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"approval 实体还原失败: {exc}")
                cur = approvals.get(m["id"])
                if cur is None or int(m["v"]) > cur[0]:
                    approvals[m["id"]] = (int(m["v"]), ent)
                continue
            m = _RE_V4_TASK.match(path)
            if m:  # Req: F327 v4 task 全版本族（内存 id→{version:data}
                # 全版本驻留，不折叠；data id/version 与路径一致性 fail-closed）
                obj = checked(obj_of(sha, path), path, "v4_task", m["id"],
                              int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_task_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_task 实体还原失败: {exc}")
                if ent["id"] != m["id"] or ent["version"] != int(m["v"]):
                    bad(path, "v4_task data id/version 与路径不符")
                v4_tasks.setdefault(m["id"], {})[int(m["v"])] = ent
                continue
            m = _RE_V4_MESSAGE.match(path)
            if m:  # Req: F333 v4 message 不可变追加族（sequence 唯一；
                # data↔路径一致性＋id 全局唯一 fail-closed）
                obj = checked(obj_of(sha, path), path, "v4_message",
                              int(m["seq"]), 1, m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_message_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_message 实体还原失败: {exc}")
                if ent["sequence"] != int(m["seq"]):
                    bad(path, "v4_message data sequence 与路径不符")
                if ent["id"] in v4_msg_ids:
                    bad(path, f"v4_message id 重复: {ent['id']}")
                v4_msg_ids.add(ent["id"])
                v4_msgs[int(m["seq"])] = ent
                continue
            m = _RE_V4_MAILCUR.match(path)
            if m:  # Req: F333 v4 inbox cursor 版本族（同 v3 cursors 款
                # 折叠；data↔路径一致性 fail-closed）
                obj = checked(obj_of(sha, path), path, "v4_mail_cursor",
                              m["id"], int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_cursor_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_mail_cursor 实体还原失败: {exc}")
                if (ent["principal_id"] != m["id"]
                        or ent["cursor_version"] != int(m["v"])):
                    bad(path, "v4_mail_cursor data 与路径不符")
                cur = v4_cursors.get(m["id"])
                if cur is None or int(m["v"]) > cur[0]:
                    v4_cursors[m["id"]] = (int(m["v"]), ent)
                continue
            m = _RE_V4_MSGTOMB.match(path)
            if m:  # Req: F336 v4 message tombstone 版本族（latest-wins 按
                # message id 折叠；data↔路径一致性 fail-closed；objects/
                # v4-messages 不可变对象零改写）
                obj = checked(obj_of(sha, path), path,
                              "v4_message_tombstone", m["id"], int(m["v"]),
                              m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_tombstone_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_message_tombstone 实体还原失败: {exc}")
                if ent["message_id"] != m["id"] \
                        or ent["version"] != int(m["v"]):
                    bad(path, "v4_message_tombstone data 与路径不符")
                cur = v4_msg_tombs.get(m["id"])
                if cur is None or int(m["v"]) > cur[0]:
                    v4_msg_tombs[m["id"]] = (int(m["v"]), ent)
                continue
            m = _RE_V4_WFRUN.match(path)
            if m:  # Req: F339 workflow run 全版本族（同 v4_task 款，data
                # id/version 与路径一致性 fail-closed）
                obj = checked(obj_of(sha, path), path, "v4_workflow_run",
                              m["id"], int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_workflow_run_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_workflow_run 实体还原失败: {exc}")
                if ent["id"] != m["id"] or ent["version"] != int(m["v"]):
                    bad(path, "v4_workflow_run data id/version 与路径不符")
                v4_wfruns.setdefault(m["id"], {})[int(m["v"])] = ent
                continue
            m = _RE_V4_REVIEW.match(path)
            if m:  # Req: F345 review 全版本族（同 v4_task 款，data
                # id/version 与路径一致性 fail-closed）
                obj = checked(obj_of(sha, path), path, "v4_review",
                              m["id"], int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_review_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_review 实体还原失败: {exc}")
                if ent["id"] != m["id"] or ent["version"] != int(m["v"]):
                    bad(path, "v4_review data id/version 与路径不符")
                v4_reviews.setdefault(m["id"], {})[int(m["v"])] = ent
                continue
            m = _RE_TIMER_V4.match(path)
            if m:  # Req: F361 v4 timer 全版本族（同 v4_task 款，data
                # id/version 与路径一致性 fail-closed）
                obj = checked(obj_of(sha, path), path, "v4_timer",
                              m["id"], int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_timer_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_timer 实体还原失败: {exc}")
                if ent["id"] != m["id"] or ent["version"] != int(m["v"]):
                    bad(path, "v4_timer data id/version 与路径不符")
                v4_timers.setdefault(m["id"], {})[int(m["v"])] = ent
                continue
            m = _RE_V4_APPROVAL.match(path)
            if m:  # Req: F363 v4 approval 全版本族（同 v4_task 款，data
                # id/version 与路径一致性 fail-closed）
                obj = checked(obj_of(sha, path), path, "v4_approval",
                              m["id"], int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_approval_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_approval 实体还原失败: {exc}")
                if ent["id"] != m["id"] or ent["version"] != int(m["v"]):
                    bad(path, "v4_approval data id/version 与路径不符")
                v4_approvals.setdefault(m["id"], {})[int(m["v"])] = ent
                continue
            m = _RE_V4_PLAN.match(path)
            if m:  # Req: F366 v4 plan 全版本族（同 v4_task 款，data
                # id/version 与路径一致性 fail-closed）
                obj = checked(obj_of(sha, path), path, "v4_plan",
                              m["id"], int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_plan_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_plan 实体还原失败: {exc}")
                if ent["id"] != m["id"] or ent["version"] != int(m["v"]):
                    bad(path, "v4_plan data id/version 与路径不符")
                v4_plans.setdefault(m["id"], {})[int(m["v"])] = ent
                continue
            m = _RE_V4_PLANAPP.match(path)
            if m:  # Req: F366 plan application 不可变追加族（显式分支
                # 不入 _V4_FAMILIES 最新胜出折叠族；对象头 version 恒 1；
                # data id 与路径一致性 fail-closed；无 vhwm）
                obj = checked(obj_of(sha, path), path,
                              "v4_plan_application", m["id"], 1,
                              m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_plan_app_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_plan_application 实体还原失败: {exc}")
                if ent["id"] != m["id"]:
                    bad(path, "v4_plan_application data id 与路径不符")
                v4_plan_apps[m["id"]] = ent
                continue
            m = _RE_V4_WIKI.match(path)
            if m:  # Req: F371 v4 wiki page 全版本族（同 v4_task 款，data
                # id/version 与路径一致性 fail-closed；tombstone 同族全
                # 驻留不折叠——无最新胜出、无废弃回收）
                obj = checked(obj_of(sha, path), path, "v4_wiki_page",
                              m["id"], int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_wiki_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_wiki_page 实体还原失败: {exc}")
                if ent["id"] != m["id"] or ent["version"] != int(m["v"]):
                    bad(path, "v4_wiki_page data id/version 与路径不符")
                v4_wiki.setdefault(m["id"], {})[int(m["v"])] = ent
                continue
            m = _RE_V4_REPO.match(path)
            if m:  # Req: F372 v4 repo 注册全版本族（同 v4_task 款，data
                # id/version 与路径一致性 fail-closed；无 tombstone 面）
                obj = checked(obj_of(sha, path), path, "v4_repo",
                              m["id"], int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_repo_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_repo 实体还原失败: {exc}")
                if ent["id"] != m["id"] or ent["version"] != int(m["v"]):
                    bad(path, "v4_repo data id/version 与路径不符")
                v4_repos.setdefault(m["id"], {})[int(m["v"])] = ent
                continue
            m = _RE_V4_EVENT.match(path)
            if m:  # Req: F375 v4 event 不可变追加族（sequence 唯一；
                # data↔路径一致性＋id 全局唯一 fail-closed）
                obj = checked(obj_of(sha, path), path, "v4_event",
                              int(m["seq"]), 1, m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_event_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_event 实体还原失败: {exc}")
                if ent["sequence"] != int(m["seq"]):
                    bad(path, "v4_event data sequence 与路径不符")
                if ent["id"] in v4_event_ids:
                    bad(path, f"v4_event id 重复: {ent['id']}")
                v4_event_ids.add(ent["id"])
                v4_events[int(m["seq"])] = ent
                continue
            m = _RE_V4_SYSTEM.match(path)
            if m:  # Req: F377 固定 system 配置族（id 恒 system，路径段
                # system 字面量；data id/version 与路径互检 fail-closed；
                # 无 delete 面——历史不可变追加）
                obj = checked(obj_of(sha, path), path, "v4_system_config",
                              "system", int(m["v"]), m.group(1))
                obj_seqs.append(obj["seq"])
                try:
                    ent = _v4_system_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"v4_system_config 实体还原失败: {exc}")
                if ent["id"] != "system" or ent["version"] != int(m["v"]):
                    bad(path, "v4_system_config data id/version 与路径不符")
                v4_system[int(m["v"])] = ent
                continue
            v4m = next(((kind, m, parse)
                        for rex, kind, parse in _V4_FAMILIES
                        if (m := rex.match(path))), None)
            if v4m:  # Req: F315 v4 四版本族（统一折叠：头/bucket 校验＋
                # 最新版胜出＋data 版本与路径一致性）
                kind, m, parse = v4m
                fold_v4({"v4_principal": v4_principals,
                         "v4_binding": v4_bindings,
                         "v4_credential": v4_creds,
                         "v4_operation": v4_ops}[kind], kind, m, path, parse)
                continue
            m = _RE_ARTIFACT.match(path)
            if m:  # artifact 不可变追加族：路径唯一即 id 唯一——冒位重号由
                # bucket/头校验 fail-closed；每对象即一实体（无版本折叠）
                obj = checked(obj_of(sha, path), path, "artifact",
                              int(m["id"]), 1, m.group(1))
                obj_seqs.append(obj["seq"])
                try:  # Req: F153——错型 fail-closed
                    ent = _artifact_from_data(obj["data"])
                except (TypeError, KeyError, ValueError) as exc:
                    bad(path, f"artifact 实体还原失败: {exc}")
                artifacts[int(m["id"])] = ent
                continue
            m = _RE_EVENT.match(path)
            if m:
                obj = checked(obj_of(sha, path), path, "event",
                              int(m["seq"]), int(m["seq"]), m.group(1))
                obj_seqs.append(obj["seq"])
                d = obj["data"]
                try:
                    ent = Event(seq=int(m["seq"]), ts_ms=d["ts_ms"],
                                actor=d["actor"], event=d["event"],
                                task=d.get("task"), detail=d.get("detail"))
                except (KeyError, TypeError) as exc:
                    bad(path, f"event 实体还原失败: {exc}")
                events[int(m["seq"])] = ent
                continue
            m = _RE_TX.match(path)
            if m:
                obj = obj_of(sha, path)
                if (obj.get("schema_version") != SCHEMA_VERSION
                        or obj.get("epoch") != EPOCH
                        or type(obj.get("seq")) is not int
                        or obj.get("seq") != int(m["seq"])
                        or _bucket(int(m["seq"])) != m.group(1)
                        or not isinstance(obj.get("operations"), list)):
                    bad(path, "tx 头/序号/bucket/operations 与路径不符")
                if int(m["seq"]) in txs:
                    bad(path, "tx seq 重复")
                txs[int(m["seq"])] = obj
                continue
            # 非 canonical 路径：前瞻兼容忽略
        # 交叉校验：tx↔对象引用闭合＋meta↔body 双向配对
        seen_tx = set(txs)
        for seq in obj_seqs:
            if seq not in seen_tx:
                bad(f"seq={seq}", "对象引用的 tx 缺席")
        for mid in metas:
            if mid not in bodies:
                bad(f"objects/messages/*/{_v(mid)}/body.txt",
                    "消息字节体缺席")
        for mid in bodies:
            if mid not in metas:
                bad(f"objects/messages/*/{_v(mid)}/body.txt",
                    "孤儿字节体（meta 缺席）")
        for obj in txs.values():
            for op in obj["operations"]:
                path = op.get("path") if isinstance(op, dict) else None
                if not isinstance(path, str) or path not in entries:
                    bad(path if isinstance(path, str)
                        else "<非对象操作/无路径>", "tx 操作引用对象缺席")
        # 落内存（对象/消息字典本体）——坏 meta 一律 fail-closed 专用错
        messages = {}
        for mid, d in metas.items():
            try:
                messages[mid] = {
                    "msg": Message(id=mid, ts_ms=d["ts_ms"],
                                   task_id=d["task_id"], kind=d["kind"],
                                   from_sid=d["from_sid"], to_sid=d["to_sid"],
                                   body=bodies[mid],
                                   dedup_key=d.get("dedup_key"),
                                   replay_of=d.get("replay_of")),
                    "timer_id": d.get("timer_id")}
            except (KeyError, TypeError) as exc:
                bad(f"objects/messages/*/{_v(mid)}/meta.json",
                    f"message 实体还原失败: {exc}")
        dedup = {r["msg"].dedup_key: mid for mid, r in messages.items()
                 if r["msg"].dedup_key is not None}
        timers = {r["timer_id"]: mid for mid, r in messages.items()
                  if r["timer_id"] is not None}
        # Req: F151——最新版本定 live/tombstone；活牌读外部 secret 文件水合
        # 并验摘要（缺/不符 CredentialSecretError fail-closed，不静默空牌）
        cred_reg = {}
        for sid, (v, reg) in creds.items():
            if reg is None:
                continue  # tombstone 最新版＝牌缺席（历史版本仍在树可审计）
            creds[sid] = (v, self._hydrate(sid, reg))
            cred_reg[sid] = reg
        # 原子切换快照（重载场景高水位只升不降——弃单不复用）
        self._snap = {"head": head, "tasks": tasks, "messages": messages,
                      "receipts": receipts, "cursors": cursors,
                      "credentials": creds, "events": events, "txs": txs,
                      "dedup": dedup, "timers": timers,
                      "timer_ents": timer_ents, "cred_reg": cred_reg,
                      "artifacts": artifacts, "approvals": approvals,
                      "v4_principals": v4_principals,
                      "v4_bindings": v4_bindings,
                      "v4_credentials": v4_creds,
                      "v4_operations": v4_ops,
                      "v4_tasks": v4_tasks,
                      "v4_messages": v4_msgs, "v4_cursors": v4_cursors,
                      "v4_msg_tombs": v4_msg_tombs,
                      "v4_workflow_runs": v4_wfruns,
                      "v4_reviews": v4_reviews, "v4_timers": v4_timers,
                      "v4_approvals": v4_approvals,
                      "v4_plans": v4_plans,
                      "v4_plan_applications": v4_plan_apps,
                      "v4_wiki_pages": v4_wiki, "v4_repos": v4_repos,
                      "v4_events": v4_events, "v4_system_config": v4_system}
        for key, top in (("message", max(messages, default=0)),
                         ("event", max(events, default=0)),
                         ("artifact", max(artifacts, default=0)),
                         ("tx", max(txs, default=0)),
                         ("v4_message", max(v4_msgs, default=0)),
                         ("v4_event", max(v4_events, default=0))):
            self._hwm[key] = max(self._hwm.get(key, 0), top)
        for table, kind in ((tasks, "task"), (receipts, "receipt"),
                            (cursors, "cursor"), (creds, "credential"),
                            (timer_ents, "timer"), (approvals, "approval"),
                            (v4_principals, "v4_principal"),
                            (v4_bindings, "v4_binding"),
                            (v4_creds, "v4_credential"),
                            (v4_ops, "v4_operation"),
                            (v4_cursors, "v4_mail_cursor"),
                            (v4_msg_tombs, "v4_message_tombstone")):
            for ident, (v, _e) in table.items():
                k = (kind, str(ident))
                self._vhwm[k] = max(self._vhwm.get(k, 0), v)
        for tid, vers in v4_tasks.items():  # Req: F327 全版本驻留高水位
            k = ("v4_task", str(tid))
            self._vhwm[k] = max(self._vhwm.get(k, 0), max(vers))
        for rid, vers in v4_wfruns.items():  # Req: F339 全版本驻留高水位
            k = ("v4_workflow_run", str(rid))
            self._vhwm[k] = max(self._vhwm.get(k, 0), max(vers))
        for rid, vers in v4_reviews.items():  # Req: F345 全版本驻留高水位
            k = ("v4_review", str(rid))
            self._vhwm[k] = max(self._vhwm.get(k, 0), max(vers))
        for tid, vers in v4_timers.items():  # Req: F361 全版本驻留高水位
            k = ("v4_timer", str(tid))
            self._vhwm[k] = max(self._vhwm.get(k, 0), max(vers))
        for aid, vers in v4_approvals.items():  # Req: F363 全版本驻留高水位
            k = ("v4_approval", str(aid))
            self._vhwm[k] = max(self._vhwm.get(k, 0), max(vers))
        for pid, vers in v4_plans.items():  # Req: F366 全版本驻留高水位
            k = ("v4_plan", str(pid))
            self._vhwm[k] = max(self._vhwm.get(k, 0), max(vers))
        for wid, vers in v4_wiki.items():  # Req: F371 全版本驻留高水位
            k = ("v4_wiki_page", str(wid))
            self._vhwm[k] = max(self._vhwm.get(k, 0), max(vers))
        for rid, vers in v4_repos.items():  # Req: F372 全版本驻留高水位
            k = ("v4_repo", str(rid))
            self._vhwm[k] = max(self._vhwm.get(k, 0), max(vers))
        if v4_system:  # Req: F377 固定 system 配置族全版本驻留高水位
            k = ("v4_system_config", "system")
            self._vhwm[k] = max(self._vhwm.get(k, 0), max(v4_system))
        # plan application 无版本族：无 vhwm（幂等按载荷判定，不派号）

    # ---- UoW（单一写者＋守卫＋overlay）----

    @contextlib.contextmanager
    def uow(self):
        if self._ov is not None and self._owner == threading.get_ident():
            raise StorageError("UoW 不可嵌套（单一写者，设计 §4）")
        self._lock.acquire()
        try:
            if self._ov is not None:  # 锁下互斥兜底（理论不可达）
                raise StorageError("UoW 写者互斥冲突")
            self._ov = {"writes": [], "tasks": {}, "messages": {},
                        "receipts": {}, "cursors": {}, "credentials": {},
                        "events": {}, "dedup": {}, "timers": {},
                        "timer_ents": {}, "cred_reg": {}, "artifacts": {},
                        "approvals": {}, "v4_principals": {},
                        "v4_bindings": {}, "v4_credentials": {},
                        "v4_operations": {}, "v4_tasks": {},
                        "v4_messages": {}, "v4_cursors": {},
                        "v4_msg_tombs": {}, "v4_workflow_runs": {},
                        "v4_reviews": {}, "v4_timers": {},
                        "v4_approvals": {}, "v4_plans": {},
                        "v4_plan_applications": {}, "v4_wiki_pages": {},
                        "v4_repos": {}, "v4_events": {},
                        "v4_system_config": {}}
            self._owner = threading.get_ident()
            try:
                self._install_guard()
                try:
                    yield self
                    self._commit()
                finally:
                    self._restore_guard()
            finally:
                self._ov = None
                self._owner = None
        finally:
            self._lock.release()

    def _install_guard(self):
        global _GUARD_REFS
        with _GUARD_LOCK:
            me = threading.get_ident()
            _GUARD_OWNERS[me] = _GUARD_OWNERS.get(me, 0) + 1
            _GUARD_REFS += 1
            if _GUARD_REFS == 1:
                for mod, names in _BLOCKED:
                    for name in names:
                        original = getattr(mod, name)
                        _GUARD_SAVED.append((mod, name, original))
                        setattr(mod, name, _make_guard(original, name))

    def _restore_guard(self):
        global _GUARD_REFS
        with _GUARD_LOCK:
            me = threading.get_ident()
            _GUARD_OWNERS[me] -= 1
            if not _GUARD_OWNERS[me]:
                del _GUARD_OWNERS[me]
            _GUARD_REFS -= 1
            if _GUARD_REFS == 0:
                while _GUARD_SAVED:
                    setattr(*_GUARD_SAVED.pop())

    def _require_uow(self):
        if (self._ov is None
                or self._owner != threading.get_ident()):
            raise NoActiveUnitOfWork(
                "写操作必须身处 with st.uow()（设计 §4）")

    def _in_uow(self):
        return (self._ov is not None
                and self._owner == threading.get_ident())

    def _fire(self, name, phase, **context):
        if self._injector is not None:
            self._injector.fire(name, phase, **context)

    # ---- 提交（单 tx＋全部变更对象版本＝单 commit）----

    def _obj_path(self, kind, ident, version):
        if kind == "task":
            return f"objects/tasks/{_bucket(_safe(ident))}/{_safe(ident)}/{_v(version)}.json"
        if kind == "message":
            return f"objects/messages/{_bucket(ident)}/{_v(ident)}/meta.json"
        if kind == "receipt":
            return (f"objects/receipts/{_bucket(ident)}/{_v(ident)}/"
                    f"{_v(version)}.json")
        if kind == "cursor":
            return (f"objects/mail-cursors/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "credential":
            return (f"objects/credentials/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "timer":
            return (f"objects/timers/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "approval":
            return (f"objects/approvals/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_principal":
            return (f"objects/v4-principals/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_binding":
            return (f"objects/v4-bindings/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_credential":
            return (f"objects/v4-credentials/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_operation":
            return (f"objects/v4-operations/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_task":
            return (f"objects/v4-tasks/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_message":
            return f"objects/v4-messages/{_bucket(ident)}/{_v(ident)}.json"
        if kind == "v4_mail_cursor":
            return (f"objects/v4-mail-cursors/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_message_tombstone":
            return (f"objects/v4-message-tombstones/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_workflow_run":
            return (f"objects/v4-workflow-runs/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_review":
            return (f"objects/v4-reviews/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_timer":
            return (f"objects/v4-timers/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_approval":
            return (f"objects/v4-approvals/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_plan":
            return (f"objects/v4-plans/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_plan_application":
            return (f"objects/v4-plan-applications/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}.json")
        if kind == "v4_wiki_page":
            return (f"objects/v4-wiki-pages/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_repo":
            return (f"objects/v4-repos/{_bucket(_safe(ident))}/"
                    f"{_safe(ident)}/{_v(version)}.json")
        if kind == "v4_system_config":  # Req: F377 固定 id system——
            return (f"objects/v4-system-config/{_bucket(_safe(ident))}/"
                    f"system/{_v(version)}.json")  # 路径段字面量
        if kind == "v4_event":
            return f"objects/v4-events/{_bucket(ident)}/{_v(ident)}.json"
        if kind == "artifact":
            return f"objects/artifacts/{_bucket(ident)}/{_v(ident)}.json"
        return f"objects/events/{_bucket(ident)}/{_v(ident)}.json"  # event

    def _commit(self):
        ov = self._ov
        writes = ov["writes"]
        if not writes:
            return  # 只读 UoW：零提交零 tx
        old = self._snap["head"]
        tx_seq = self._alloc("tx")
        files, ops = [], []
        for w in writes:
            path = self._obj_path(w.kind, w.ident, w.version)
            files.append((path, _obj_bytes(w.kind, w.ident, w.version,
                                           tx_seq, w.data)))
            if w.body is not None:
                files.append((f"objects/messages/{_bucket(w.ident)}/"
                              f"{_v(w.ident)}/body.txt", w.body))
            op = {"op": w.op, "id": w.ident, "path": path}
            if w.from_version is not None:
                op["from_version"] = w.from_version
                op["to_version"] = w.version
            ops.append(op)
        kinds = {w.op for w in writes}
        tx = {"schema_version": SCHEMA_VERSION, "epoch": EPOCH, "seq": tx_seq,
              "kind": kinds.pop() if len(kinds) == 1 else "composite",
              "actor": self._actor, "ts_ms": self._clock(),
              "base_head": old, "operations": ops}
        files.append((f"tx/{_bucket(tx_seq)}/{_v(tx_seq)}.json",
                      json.dumps(tx, ensure_ascii=False,
                                 sort_keys=True).encode("utf-8")))
        self._idx_n += 1
        index = os.path.join(
            self._journal,
            f"index.tmp.{os.getpid()}.{id(self)}.{self._idx_n}")
        try:
            self._fire("write-object", "before", tx=tx_seq, objects=len(writes))
            self._git((("read-tree", old) if old is not None
                       else ("read-tree", "--empty")), index=index)
            for path, blob in files:
                sha = self._git(("hash-object", "-w", "--stdin"),
                                input_bytes=blob, index=index)[1].decode().strip()
                self._git(("update-index", "--add", "--cacheinfo",
                           f"100644,{sha},{path}"), index=index)
            self._fire("write-object", "after", tx=tx_seq)
            self._fire("write-tree", "before", tx=tx_seq)
            tree = self._git(("write-tree",), index=index)[1].decode().strip()
            self._fire("write-tree", "after", tx=tx_seq, tree=tree)
            cargs = ["commit-tree", "-m", f"agora tx {tx_seq} ops={len(ops)}",
                     tree]
            if old is not None:
                cargs += ["-p", old]
            self._fire("commit-tree", "before", tx=tx_seq)
            new = self._git(tuple(cargs), index=index)[1].decode().strip()
            self._fire("commit-tree", "after", tx=tx_seq, commit=new)
            self._fire("update-ref", "before", tx=tx_seq)
            rargs = ("update-ref", JOURNAL_REF, new,
                     old if old is not None else _MISSING)  # 首笔也 CAS
            rc, _, err = self._git(rargs, check=False)
            if rc != 0:
                self._replay()  # 重载基线（高水位只升不降），弃单不复用
                raise CommitConflict(
                    f"update-ref CAS 败（期望 {old}）: "
                    f"{err.decode('utf-8', 'replace').strip()}")
            self._fire("update-ref", "after", tx=tx_seq, commit=new)
            self._fire("memory-publish", "before", tx=tx_seq)
            self._publish(ov, tx_seq, new, tx)
            self._fire("memory-publish", "after", tx=tx_seq)
            if self.on_commit is not None:  # Req: F215——提交成功点引出
                try:  # 回调失败零影响主事务（不回头不重放）
                    self.on_commit(
                        new, [(p, b) for p, b in files
                              if not p.startswith("tx/")])
                except Exception:
                    pass
        finally:
            with contextlib.suppress(OSError):
                os.unlink(index)

    def _publish(self, ov, tx_seq, new, tx):
        """触达族 copy-on-write 合成新快照，单次赋值原子发布（读者不撕裂）。"""
        s = self._snap
        ns = {"head": new, "txs": {**s["txs"], tx_seq: tx}}
        for key in ("tasks", "messages", "receipts", "cursors",
                    "credentials", "events", "dedup", "timers",
                    "timer_ents", "cred_reg", "artifacts", "approvals",
                    "v4_principals", "v4_bindings", "v4_credentials",
                    "v4_operations", "v4_messages", "v4_cursors",
                    "v4_msg_tombs", "v4_plan_applications", "v4_events",
                    "v4_system_config"):
            ns[key] = {**s[key], **ov[key]} if ov[key] else s[key]
        if ov["v4_tasks"]:  # Req: F327 全版本驻留——per-task 按版本合并
            # （非最新胜出替换，否则提交后丢历史版本）
            ns["v4_tasks"] = dict(s["v4_tasks"])
            for tid, vers in ov["v4_tasks"].items():
                ns["v4_tasks"][tid] = {**s["v4_tasks"].get(tid, {}),
                                       **vers}
        else:
            ns["v4_tasks"] = s["v4_tasks"]
        if ov["v4_workflow_runs"]:  # Req: F339 同 v4_task 款按 run 合并
            ns["v4_workflow_runs"] = dict(s["v4_workflow_runs"])
            for rid, vers in ov["v4_workflow_runs"].items():
                ns["v4_workflow_runs"][rid] = {
                    **s["v4_workflow_runs"].get(rid, {}), **vers}
        else:
            ns["v4_workflow_runs"] = s["v4_workflow_runs"]
        if ov["v4_reviews"]:  # Req: F345 同 v4_task 款按 review id 合并
            ns["v4_reviews"] = dict(s["v4_reviews"])
            for rid, vers in ov["v4_reviews"].items():
                ns["v4_reviews"][rid] = {
                    **s["v4_reviews"].get(rid, {}), **vers}
        else:
            ns["v4_reviews"] = s["v4_reviews"]
        if ov["v4_timers"]:  # Req: F361 同 v4_task 款按 timer id 合并
            ns["v4_timers"] = dict(s["v4_timers"])
            for tid, vers in ov["v4_timers"].items():
                ns["v4_timers"][tid] = {
                    **s["v4_timers"].get(tid, {}), **vers}
        else:
            ns["v4_timers"] = s["v4_timers"]
        if ov["v4_approvals"]:  # Req: F363 同 v4_task 款按 approval id 合并
            ns["v4_approvals"] = dict(s["v4_approvals"])
            for aid, vers in ov["v4_approvals"].items():
                ns["v4_approvals"][aid] = {
                    **s["v4_approvals"].get(aid, {}), **vers}
        else:
            ns["v4_approvals"] = s["v4_approvals"]
        if ov["v4_plans"]:  # Req: F366 同 v4_task 款按 plan id 逐版本合并
            ns["v4_plans"] = dict(s["v4_plans"])
            for pid, vers in ov["v4_plans"].items():
                ns["v4_plans"][pid] = {
                    **s["v4_plans"].get(pid, {}), **vers}
        else:
            ns["v4_plans"] = s["v4_plans"]
        if ov["v4_wiki_pages"]:  # Req: F371 同 v4_task 款按 page id 逐
            # 版本合并（tombstone 版本亦驻留，禁最新胜出替换丢历史）
            ns["v4_wiki_pages"] = dict(s["v4_wiki_pages"])
            for wid, vers in ov["v4_wiki_pages"].items():
                ns["v4_wiki_pages"][wid] = {
                    **s["v4_wiki_pages"].get(wid, {}), **vers}
        else:
            ns["v4_wiki_pages"] = s["v4_wiki_pages"]
        if ov["v4_repos"]:  # Req: F372 同 v4_task 款按 repo id 逐版本合并
            ns["v4_repos"] = dict(s["v4_repos"])
            for rid, vers in ov["v4_repos"].items():
                ns["v4_repos"][rid] = {**s["v4_repos"].get(rid, {}), **vers}
        else:
            ns["v4_repos"] = s["v4_repos"]
        self._snap = ns

    # ---- 标识符/版本分配（高水位只升不降）----

    def _alloc(self, key):
        self._hwm[key] = self._hwm.get(key, 0) + 1
        return self._hwm[key]

    def _alloc_version(self, kind, ident, committed):
        key = (kind, str(ident))
        base = max(committed, self._vhwm.get(key, 0))
        self._vhwm[key] = base + 1
        return base + 1

    # ---- tasks（垂直面）----

    def upsert_task(self, t: Task) -> Task:
        self._require_uow()
        tid = _safe(t.id)
        cur = self._task_view(tid)
        fv = cur[0] if cur is not None else 0
        v = self._alloc_version("task", tid, fv)
        self._ov["tasks"][tid] = (v, t)
        self._ov["writes"].append(_Write(
            "upsert_task", "task", tid, v, _task_data(t), from_version=fv))
        return t

    def _task_view(self, tid):
        if self._in_uow() and tid in self._ov["tasks"]:
            return self._ov["tasks"][tid]
        return self._snap["tasks"].get(tid)

    def get_task(self, tid):
        cur = self._task_view(tid)
        return cur[1] if cur is not None else None

    def tasks_all(self):
        merged = dict(self._snap["tasks"])
        if self._in_uow():
            merged.update(self._ov["tasks"])
        return [merged[k][1] for k in sorted(merged)]

    # ---- messages（含 dedup/timer 幂等）----

    def insert_message(self, *, ts_ms, task_id, kind, from_sid, to_sid, body,
                       dedup_key=None, timer_id=None, replay_of=None):
        self._require_uow()
        ov = self._ov
        for column, key in (("dedup", dedup_key), ("timers", timer_id)):
            if key is None:
                continue
            index = ov[column] if column == "dedup" else ov["timers"]
            base = (self._snap["dedup"] if column == "dedup"
                    else self._snap["timers"])
            hit = index.get(key, base.get(key))
            if hit is not None:  # 幂等：回原消息零新建零新 tx
                return self._message_view(hit)["msg"]
        blob = body if isinstance(body, (bytes, bytearray)) else str(
            body).encode("utf-8")
        mid = self._alloc("message")
        data = {"ts_ms": ts_ms, "task_id": task_id, "kind": kind,
                "from_sid": from_sid, "to_sid": to_sid,
                "dedup_key": dedup_key, "timer_id": timer_id,
                "replay_of": replay_of}
        msg = Message(id=mid, ts_ms=ts_ms, task_id=task_id, kind=kind,
                      from_sid=from_sid, to_sid=to_sid, body=bytes(blob),
                      dedup_key=dedup_key, replay_of=replay_of)
        ov["messages"][mid] = {"msg": msg, "timer_id": timer_id}
        if dedup_key is not None:
            ov["dedup"][dedup_key] = mid
        if timer_id is not None:
            ov["timers"][timer_id] = mid
        ov["writes"].append(_Write("insert_message", "message", mid, 1,
                                   data, body=bytes(blob)))
        return msg

    def _message_view(self, mid):
        if self._in_uow() and mid in self._ov["messages"]:
            return self._ov["messages"][mid]
        return self._snap["messages"].get(mid)

    def _messages_view(self):
        merged = dict(self._snap["messages"])
        if self._in_uow():
            merged.update(self._ov["messages"])
        return merged

    def get_message(self, mid):
        rec = self._message_view(mid)
        return rec["msg"] if rec is not None else None

    def messages_for_sid(self, sid, after_id=0):
        merged = self._messages_view()
        return [merged[i]["msg"] for i in sorted(merged)
                if i > after_id and merged[i]["msg"].to_sid == sid]

    def messages_all(self):
        merged = self._messages_view()
        return [merged[i]["msg"] for i in sorted(merged)]

    # ---- receipts ----

    def upsert_receipt(self, r: DeliveryReceipt) -> DeliveryReceipt:
        self._require_uow()
        cur = self._receipt_view(r.message_id)
        fv = cur[0] if cur is not None else 0
        v = self._alloc_version("receipt", r.message_id, fv)
        self._ov["receipts"][r.message_id] = (v, r)
        self._ov["writes"].append(_Write(
            "upsert_receipt", "receipt", r.message_id, v,
            {"status": r.status, "attempts": r.attempts,
             "last_error": r.last_error, "email_status": r.email_status,
             "lease_until_ms": r.lease_until_ms, "updated_ms": r.updated_ms},
            from_version=fv))
        return r

    def _receipt_view(self, mid):
        if self._in_uow() and mid in self._ov["receipts"]:
            return self._ov["receipts"][mid]
        return self._snap["receipts"].get(mid)

    def get_receipt(self, mid):
        cur = self._receipt_view(mid)
        return cur[1] if cur is not None else None

    def receipts_by_status(self, status):
        merged = dict(self._snap["receipts"])
        if self._in_uow():
            merged.update(self._ov["receipts"])
        return [merged[k][1] for k in sorted(merged)
                if merged[k][1].status == status]

    def receipts_all(self):
        """全量回执投影（Req: F157——Storage.receipts_all 同形，排序
        message_id；git 导出/备份记账面）。"""
        merged = dict(self._snap["receipts"])
        if self._in_uow():
            merged.update(self._ov["receipts"])
        return [merged[k][1] for k in sorted(merged)]

    # ---- mail cursors（值＝last-read message id）----

    def upsert_cursor(self, sid, last_read_ms) -> MailCursor:
        self._require_uow()
        sid = _safe(sid)
        cur = self._cursor_view(sid)
        fv = cur[0] if cur is not None else 0
        v = self._alloc_version("cursor", sid, fv)
        ent = MailCursor(sid=sid, last_read_ms=last_read_ms)
        self._ov["cursors"][sid] = (v, ent)
        self._ov["writes"].append(_Write(
            "upsert_cursor", "cursor", sid, v,
            {"last_read_ms": last_read_ms}, from_version=fv))
        return ent

    def _cursor_view(self, sid):
        if self._in_uow() and sid in self._ov["cursors"]:
            return self._ov["cursors"][sid]
        return self._snap["cursors"].get(sid)

    def get_cursor(self, sid):
        cur = self._cursor_view(sid)
        return cur[1] if cur is not None else None

    def cursors_all(self):
        """全量游标投影（Req: F157——Storage.cursors_all 同形，排序 sid）。"""
        merged = dict(self._snap["cursors"])
        if self._in_uow():
            merged.update(self._ov["cursors"])
        return [merged[k][1] for k in sorted(merged)]

    # ---- credentials（Req: F151——外部 secret＋tombstone 生命周期）----

    def _secret_path(self, cred) -> str:
        """AuthService 路径约定三形态（authsvc.issue 同款；root 牌钉死
        sid="root"）：root→.agora/root.token、worker→credentials/<task_id>、
        dispatcher→credentials/<sid>。返回 home 相对键位——canonical 持久
        面机器无关（整树搬迁/备份还原后重放照常水合），打开时再 join home。"""
        if cred.sid == "root":
            return os.path.join(".agora", "root.token")
        return os.path.join("credentials", f"{cred.task_id or cred.sid}.token")

    def _read_secret_token(self, path, sid) -> str:
        full = os.path.join(self._home, path)  # 相对键位join；键位形态重放已拒
        try:  # O_NOFOLLOW 同 authsvc._write_secret 口径——不跟符号链接
            fd = os.open(full, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            token = None
        else:
            try:
                with os.fdopen(fd, encoding="utf-8") as f:
                    data = json.load(f)
                token = data["token"] if isinstance(data, dict) else None
            except (OSError, ValueError, KeyError, TypeError):
                token = None
        if not isinstance(token, str):
            raise CredentialSecretError(
                f"{sid}: 外部 secret 文件缺席/不可解析（{full}）")
        return token

    def _secret_ok(self, path, digest) -> bool:
        try:
            token = self._read_secret_token(path, "?")
        except CredentialSecretError:
            return False
        return _sha256_hex(token) == digest

    def _hydrate(self, sid, reg) -> Credential:
        """canonical 注册面 → domain Credential（读外部 secret 文件验摘要）。"""
        token = self._read_secret_token(reg["secret_path"], sid)
        if _sha256_hex(token) != reg["token_sha256"]:
            raise CredentialSecretError(
                f"{sid}: 外部 secret 牌值与 canonical 摘要不符"
                f"（{reg['secret_path']}）")
        return Credential(sid=sid, token=token, task_id=reg["task_id"],
                          lineage=tuple(reg["lineage"]),
                          created_ms=reg["created_ms"])

    def _prior_secret(self, sid, digest):
        """换号继用（authsvc.rebind 不移 secret 文件）：同摘要活牌的既录
        secret_path——token 不变时文件留在旧键位。"""
        merged = dict(self._snap["cred_reg"])
        merged.update(self._ov["cred_reg"])
        for other, reg in merged.items():
            if (other != sid and reg is not None
                    and reg["token_sha256"] == digest
                    and self._secret_ok(reg["secret_path"], digest)):
                return reg["secret_path"]
        return None

    def put_credential(self, cred: Credential) -> Credential:
        """staging 前先验外部 secret 文件（缺/不符 fail-closed 且零提交）；
        canonical 只记摘要＋secret_path（明文牌不进 Git 对象）；不写不删
        外部文件（清理权归 AuthService/TaskService sweep）。"""
        self._require_uow()
        if not isinstance(cred.token, str) or not cred.token:
            raise StorageError("credential token 缺席（fail-closed）")
        sid = _safe(cred.sid)
        if cred.task_id is not None:
            _safe(cred.task_id)  # secret 键位路径穿越纵深（同 authsvc/tasksvc）
        digest = _sha256_hex(cred.token)
        path = self._secret_path(cred)
        if not self._secret_ok(path, digest):
            prior = self._prior_secret(sid, digest)
            if prior is not None:
                path = prior
            else:
                # Req: F152——派发签牌 per-dispatch 唯一键位（tasksvc 先落盘
                # 后记账；本尊键位留作提交后 BOOT 指针回填，不入 canonical）
                cand = (None if cred.task_id is None else os.path.join(
                    "credentials",
                    dispatch_secret_key(cred.task_id, cred.token)))
                if cand is None or not self._secret_ok(cand, digest):
                    raise CredentialSecretError(
                        f"{sid}: 外部 secret 文件缺席/牌值不符"
                        f"（{os.path.join(self._home, path)}）"
                        "——签发铁则＝文件先落盘后记账")
                path = cand
        cur = self._cred_view(sid)
        fv = cur[0] if cur is not None else 0
        v = self._alloc_version("credential", sid, fv)
        reg = {"token_sha256": digest, "secret_path": path,
               "task_id": cred.task_id, "lineage": list(cred.lineage),
               "created_ms": cred.created_ms}
        self._ov["credentials"][sid] = (v, cred)
        self._ov["cred_reg"][sid] = reg
        self._ov["writes"].append(_Write(
            "put_credential", "credential", sid, v, reg, from_version=fv))
        return cred

    def delete_credential(self, sid) -> bool:
        """删除＝下一不可变版本 tombstone（显式 deleted 标记；历史版本仍
        在对象树/tx 可审计，不作物理抹除）；live 才 True、重删 False；
        外部 secret 文件不在此清理。"""
        self._require_uow()
        sid = _safe(sid)
        cur = self._cred_view(sid)
        if cur is None or cur[1] is None:
            return False
        v = self._alloc_version("credential", sid, cur[0])
        self._ov["credentials"][sid] = (v, None)
        self._ov["cred_reg"][sid] = None
        self._ov["writes"].append(_Write(
            "delete_credential", "credential", sid, v,
            {"deleted": True}, from_version=cur[0]))
        return True

    def _cred_view(self, sid):
        if self._in_uow() and sid in self._ov["credentials"]:
            return self._ov["credentials"][sid]
        return self._snap["credentials"].get(sid)

    def get_credential(self, sid):
        cur = self._cred_view(sid)
        return cur[1] if cur is not None else None

    def credentials_all(self) -> list[Credential]:
        """全量活牌投影（auth 服务内存索引装载/重载面）；tombstone 缺席。"""
        merged = dict(self._snap["credentials"])
        if self._in_uow():
            merged.update(self._ov["credentials"])
        return [merged[k][1] for k in sorted(merged)
                if merged[k][1] is not None]

    # ---- timers（Req: F150——同 SQLite Storage 语义面）----

    def upsert_timer(self, tm: Timer) -> Timer:
        """UPSERT＝下一版本写（取消是终态非删除）；迁移合法性归服务层
        timer_transition（storage 同口径不复查）。"""
        self._require_uow()
        tid = _safe(tm.id)
        cur = self._timer_view(tid)
        fv = cur[0] if cur is not None else 0
        v = self._alloc_version("timer", tid, fv)
        self._ov["timer_ents"][tid] = (v, tm)
        self._ov["writes"].append(_Write(
            "upsert_timer", "timer", tid, v, _timer_data(tm),
            from_version=fv))
        return tm

    def _timer_view(self, tid):
        if self._in_uow() and tid in self._ov["timer_ents"]:
            return self._ov["timer_ents"][tid]
        return self._snap["timer_ents"].get(tid)

    def get_timer(self, tid):
        cur = self._timer_view(tid)
        return cur[1] if cur is not None else None

    def _timers_view(self):
        merged = dict(self._snap["timer_ents"])
        if self._in_uow():
            merged.update(self._ov["timer_ents"])
        return merged

    def timers_all(self):
        merged = self._timers_view()
        return [merged[k][1] for k in sorted(merged)]

    def timers_by_status(self, status):
        merged = self._timers_view()
        return [merged[k][1] for k in sorted(merged)
                if merged[k][1].state == status]  # str 枚举＝值等价

    def timers_for_task(self, task_id):
        merged = self._timers_view()
        return sorted((merged[k][1] for k in merged
                       if merged[k][1].task_id == task_id),
                      key=lambda t: (t.created_ms or 0, t.id))

    def timer_for_key(self, task_id, client_key):
        """(task_id, client_key) 唯一索引查（至多一行；同 SQL 语义＝NULL
        不等——None 键不命中）。"""
        if client_key is None:
            return None
        merged = self._timers_view()
        for k in sorted(merged):
            tm = merged[k][1]
            if tm.task_id == task_id and tm.client_key == client_key:
                return tm
        return None

    def timers_due(self, now_ms, limit=32, after_due=None, after_id=None):
        """到期待发批：pending 且 due<=now，(due,id) 升序每批 ≤limit；
        after 键集游标翻页（越过的行不重出——防门控行队头阻塞）。"""
        merged = self._timers_view()
        rows = [v[1] for v in merged.values()
                if v[1].state == TimerState.PENDING
                and v[1].due_ms <= now_ms]
        rows.sort(key=lambda t: (t.due_ms, t.id))
        if after_due is not None:
            if after_id is None:  # 同 SQL NULL 语义：仅 due 严格大于
                rows = [t for t in rows if t.due_ms > after_due]
            else:
                rows = [t for t in rows
                        if (t.due_ms, t.id) > (after_due, after_id)]
        return rows[:limit]

    def next_due_ms(self):
        """最早 pending due（提前醒计算）；无 pending→None。"""
        merged = self._timers_view()
        return min((v[1].due_ms for v in merged.values()
                    if v[1].state == TimerState.PENDING), default=None)

    def message_for_timer(self, timer_id):
        """按 timer_id 对账：消息 timer 索引（重放后与 UoW overlay 内均
        可见——崩窗补记 fired 的判据面）。"""
        mid = (self._ov["timers"].get(timer_id)
               if self._in_uow() else None)
        if mid is None:
            mid = self._snap["timers"].get(timer_id)
        if mid is None:
            return None
        rec = self._message_view(mid)
        return rec["msg"] if rec is not None else None

    # ---- approvals（Req: F210——同 timers 语义面）----

    def upsert_approval(self, ap: Approval) -> Approval:
        """UPSERT＝下一版本写（迁移合法性归服务层 approval_transition，
        storage 同口径不复查）。"""
        self._require_uow()
        aid = _safe(ap.id)
        cur = self._approval_view(aid)
        fv = cur[0] if cur is not None else 0
        v = self._alloc_version("approval", aid, fv)
        self._ov["approvals"][aid] = (v, ap)
        self._ov["writes"].append(_Write(
            "upsert_approval", "approval", aid, v, _approval_data(ap),
            from_version=fv))
        return ap

    def _approval_view(self, aid):
        if self._in_uow() and aid in self._ov["approvals"]:
            return self._ov["approvals"][aid]
        return self._snap["approvals"].get(aid)

    def get_approval(self, aid):
        cur = self._approval_view(aid)
        return cur[1] if cur is not None else None

    def _approvals_view(self):
        merged = dict(self._snap["approvals"])
        if self._in_uow():
            merged.update(self._ov["approvals"])
        return merged

    def approvals_all(self):
        merged = self._approvals_view()
        return [merged[k][1] for k in sorted(merged)]

    def approvals_by_status(self, status):
        merged = self._approvals_view()
        return [merged[k][1] for k in sorted(merged)
                if merged[k][1].state == status]  # str 枚举＝值等价

    def approvals_pending_for_session(self, sid):
        """requester_sid 会话 pending 面（孤儿/连带扫描；同 SQLite
        (session_id,status) 索引语义——id 升序）。"""
        merged = self._approvals_view()
        return [merged[k][1] for k in sorted(merged)
                if merged[k][1].requester_sid == sid
                and merged[k][1].state == ApprovalState.PENDING]

    # ---- v4 身份/operation（Req: F315——token 只记摘要；版本 store 派号）----

    def _v4_view(self, ov_key, ident):
        """overlay 读己之写，否则已提交基线（空状态/缺键→None）。"""
        if self._in_uow() and ident in self._ov[ov_key]:
            return self._ov[ov_key][ident]
        return self._snap[ov_key].get(ident)

    def _v4_put(self, ov_key, kind, op, ident, data) -> dict:
        """v4 dict 族统一记账：overlay 写＋store 对象版本派号＋_Write 追加
        （业务字段已由调用方校验——fail-closed 重放同闸）。"""
        cur = self._v4_view(ov_key, ident)
        fv = cur[0] if cur is not None else 0
        v = self._alloc_version(kind, ident, fv)
        self._ov[ov_key][ident] = (v, data)
        self._ov["writes"].append(_Write(op, kind, ident, v, data,
                                         from_version=fv))
        return dict(data)

    def put_principal(self, principal_id, role) -> dict:
        self._require_uow()
        pid = _v4_seg(principal_id)  # ':' 保留分隔符——同 credential/operation
        if not isinstance(role, str) or not role:
            raise StorageError("role 须非空 str")
        return self._v4_put("v4_principals", "v4_principal", "put_principal",
                            pid, {"principal_id": pid, "role": role})

    def get_principal(self, principal_id):
        cur = self._v4_view("v4_principals", principal_id)
        return dict(cur[1]) if cur is not None else None

    def put_session_binding(self, principal_id, session_id, version,
                            active=True) -> dict:
        """version＝业务绑定版本（校验后原样记账）；store 内部对象版本独立
        分配——弃单/CAS 跳号不视为错误。"""
        self._require_uow()
        pid = _v4_seg(principal_id)  # ':' 保留分隔符——同 credential/operation
        if not isinstance(session_id, str) or not session_id:
            raise StorageError("session_id 须非空 str")
        if type(version) is not int or version < 1:
            raise StorageError("binding 业务 version 须正 int")
        if type(active) is not bool:
            raise StorageError("active 须 bool")
        return self._v4_put(
            "v4_bindings", "v4_binding", "put_session_binding", pid,
            {"principal_id": pid, "session_id": session_id,
             "version": version, "active": active})

    def get_session_binding(self, principal_id):
        cur = self._v4_view("v4_bindings", principal_id)
        return dict(cur[1]) if cur is not None else None

    @staticmethod
    def _v4_cred_ident(principal_id, session_id) -> str:
        # None session 恒用定值 "-" 占位（store 自选哨兵、无路径元字符；
        # _safe 白字符集首字符须字母数字，"-" 不入集故不套 _safe）
        tail = _v4_seg(session_id) if session_id is not None else "-"
        return f"{_v4_seg(principal_id)}:{tail}"

    def put_credential_v4(self, rec: CredentialV4) -> CredentialV4:
        """v4 牌记账（明文牌不进任何 Git 对象）；版本由 store 派号（输入
        0＝未分配，非 0 拒）；root 允许 session_id=None，其他 role 必须
        非空 session（写入/重放同闸）。"""
        self._require_uow()
        if not isinstance(rec, CredentialV4) or rec.version != 0:
            raise StorageError("record 须 CredentialV4 且 version=0"
                               "（版本由 store 分配，输入 0＝未分配）")
        try:  # 写入边界同闸（ValueError 属重放面 fail-closed 错型）
            _v4_cred_check(rec)
        except ValueError as exc:
            raise StorageError(str(exc))
        ident = self._v4_cred_ident(rec.principal_id, rec.session_id)
        cur = self._v4_view("v4_credentials", ident)
        fv = cur[0] if cur is not None else 0
        v = self._alloc_version("v4_credential", ident, fv)
        ent = dataclasses.replace(rec, version=v)
        self._ov["v4_credentials"][ident] = (v, ent)
        self._ov["writes"].append(_Write(
            "put_credential_v4", "v4_credential", ident, v,
            dataclasses.asdict(ent), from_version=fv))
        return ent

    def credential_for_session(self, principal_id, session_id):
        cur = self._v4_view(
            "v4_credentials", self._v4_cred_ident(principal_id, session_id))
        if cur is None or cur[1].revoked_at_ms is not None:
            return None  # revoked 行不返（墓碑版本仍在树可审计）
        return cur[1]

    def delete_credential_v4(self, principal_id, session_id,
                             revoked_at_ms) -> bool:
        """撤销＝下一版本 revoked_at_ms 墓碑（不抹历史）；live 才 True、
        重删/缺席 False（幂等）。"""
        self._require_uow()
        if type(revoked_at_ms) is not int:
            raise StorageError("revoked_at_ms 须 int")
        ident = self._v4_cred_ident(principal_id, session_id)
        cur = self._v4_view("v4_credentials", ident)
        if cur is None or cur[1].revoked_at_ms is not None:
            return False
        v = self._alloc_version("v4_credential", ident, cur[0])
        ent = dataclasses.replace(cur[1], version=v,
                                  revoked_at_ms=revoked_at_ms)
        self._ov["v4_credentials"][ident] = (v, ent)
        self._ov["writes"].append(_Write(
            "delete_credential_v4", "v4_credential", ident, v,
            dataclasses.asdict(ent), from_version=cur[0]))
        return True

    def put_operation(self, rec: OperationRecord) -> OperationRecord:
        """幂等记账：同键同 payload/result 返原（零新版本零新 tx）；不同
        载荷/结果抛 idempotency_conflict；版本 store 派号（输入 0）。"""
        self._require_uow()
        if (not isinstance(rec, OperationRecord) or rec.version != 0
                or not isinstance(rec.principal_id, str)
                or not rec.principal_id
                or not isinstance(rec.action, str) or not rec.action
                or not isinstance(rec.operation_id, str)
                or not rec.operation_id
                or not isinstance(rec.payload, str)
                or not isinstance(rec.result, dict)
                or type(rec.created_at_ms) is not int):
            raise StorageError("record 须 OperationRecord 且 version=0、"
                               "标量字段类型合法（版本由 store 分配）")
        ident = (f"{_v4_seg(rec.principal_id)}:{_v4_seg(rec.action)}:"
                 f"{_v4_seg(rec.operation_id)}")
        try:  # 幂等判据跨重放稳定：result 须 JSON 往返不变（tuple→list、
            # 非 str 键等序列化漂移拒于写入边界——评审 B 册）
            if json.loads(json.dumps(rec.result, ensure_ascii=False,
                                     sort_keys=True)) != rec.result:
                raise ValueError
        except (TypeError, ValueError):
            raise StorageError("operation result 须 JSON 往返不变")
        cur = self._v4_view("v4_operations", ident)
        if cur is not None:
            if (cur[1].payload != rec.payload
                    or cur[1].result != rec.result):
                raise IdempotencyConflict(
                    f"operation {ident} 已在案且载荷/结果不同")
            return cur[1]  # 幂等返原
        v = self._alloc_version("v4_operation", ident, 0)
        ent = dataclasses.replace(rec, version=v)
        self._ov["v4_operations"][ident] = (v, ent)
        self._ov["writes"].append(_Write(
            "put_operation", "v4_operation", ident, v,
            dataclasses.asdict(ent), from_version=0))
        return ent

    def get_operation(self, principal_id, action, operation_id):
        """读 UoW overlay（提交前自见）——崩窗重试收敛的判据面。"""
        ident = (f"{_v4_seg(principal_id)}:{_v4_seg(action)}:"
                 f"{_v4_seg(operation_id)}")
        cur = self._v4_view("v4_operations", ident)
        return cur[1] if cur is not None else None

    def _v4_all_view(self, ov_key):
        """全键 merged 视图：已提交基线∪UoW overlay（读己之写）。"""
        merged = dict(self._snap[ov_key])
        if self._in_uow():
            merged.update(self._ov[ov_key])
        return merged

    def credential_v4_for_token(self, token_sha256):
        """按摘要找 live credential（Req: F320）：revoked 不返、无命中
        None；同摘要命中多个 live 抛 StorageError（禁按版本/插入序猜）。"""
        if not isinstance(token_sha256, str) \
                or not _RE_SHA256.fullmatch(token_sha256):
            raise StorageError("token_sha256 须 64 位 hex 摘要")
        hits = [rec for _, rec in self._v4_all_view("v4_credentials").values()
                if rec.revoked_at_ms is None
                and rec.token_sha256 == token_sha256]
        if len(hits) > 1:
            raise StorageError(
                f"同摘要命中多个 live credential: {token_sha256[:16]}…")
        return hits[0] if hits else None

    def session_binding_for_session(self, session_id):
        """按 session 找 active binding（Req: F320）：无命中 None；同
        session 多个 active 抛 StorageError（违反唯一占用，禁猜）。"""
        if not isinstance(session_id, str) or not session_id:
            raise StorageError("session_id 须非空 str")
        hits = [dict(b) for _, b in self._v4_all_view("v4_bindings").values()
                if b["active"] and b["session_id"] == session_id]
        if len(hits) > 1:
            raise StorageError(
                f"同 session 命中多个 active binding: {session_id!r}")
        return hits[0] if hits else None

    def credentials_v4_all(self):
        """全量 v4 credential 只读投影（Req: F323）：含墓碑（revoked_at_ms
        在案可审计），ident 排序稳定；零 UoW 依赖（基线∪overlay 读）。"""
        return [rec for _, (_, rec) in
                sorted(self._v4_all_view("v4_credentials").items(),
                       key=lambda kv: kv[0])]

    def session_bindings_all(self):
        """全量 session binding 只读投影（Req: F323）：ident 排序稳定。"""
        return [dict(b) for _, (_, b) in
                sorted(self._v4_all_view("v4_bindings").items(),
                       key=lambda kv: kv[0])]

    # ---- Req: F327——v4 task 全版本快照面（历史不可变追加）----

    def _v4_task_versions_view(self, tid):
        """committed∪overlay 按 store_version 合并（overlay 同版本优先）。"""
        merged = dict(self._snap["v4_tasks"].get(tid, {}))
        if self._in_uow():
            merged.update(self._ov["v4_tasks"].get(tid, {}))
        return merged

    def put_task_v4(self, data) -> dict:
        """v4 task 快照入账：版本由 store 派号（输入须完整 dict 且
        version=0＝待分配、非 0 拒；弃单/CAS 跳号可接受不重号）；契约
        内联校验（写入/重放同闸 fail-closed），历史版本不可变追加。"""
        self._require_uow()
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 0):
            raise StorageError("data 须完整 dict 且 version=0"
                               "（版本由 store 分配，非 0 拒）")
        try:  # 深拷贝与契约同闸（不可深拷贝值拒为专用错）；嵌套 dict
            # 内容须 JSON 往返不变（同 put_operation 口径：set/混合键→
            # 提交期裸 TypeError、tuple/int 键→重放形状漂移）
            stored = copy.deepcopy(data)
            _v4_task_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")  # 同 _obj_bytes
            if json.loads(raw) != stored:
                raise ValueError("v4 task data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        tid = _v4_seg(stored["id"])
        cur = self._v4_task_versions_view(tid)
        fv = max(cur, default=0)
        v = self._alloc_version("v4_task", tid, fv)
        stored["version"] = v
        self._ov["v4_tasks"].setdefault(tid, {})[v] = stored
        self._ov["writes"].append(_Write("put_task_v4", "v4_task", tid, v,
                                         stored, from_version=fv))
        return copy.deepcopy(stored)

    def get_task_v4(self, task_id):
        """最新版本快照（max(version) 派生），深拷贝；缺席 None。"""
        vers = self._v4_task_versions_view(task_id)
        if not vers:
            return None
        return copy.deepcopy(vers[max(vers)])

    def tasks_v4_all(self):
        """每 task 最新版本只读投影（id 排序，深拷贝；基线∪overlay）。"""
        merged = dict(self._snap["v4_tasks"])
        if self._in_uow():
            for tid, vers in self._ov["v4_tasks"].items():
                merged[tid] = {**merged.get(tid, {}), **vers}
        return [copy.deepcopy(vers[max(vers)])
                for _, vers in sorted(merged.items())]

    def task_v4_versions(self, task_id):
        """历史索引投影（version/state/updated_at_ms，store 版本升序；
        committed∪overlay 去重合并）。"""
        vers = self._v4_task_versions_view(task_id)
        return [{"version": v, "state": vers[v]["state"],
                 "updated_at_ms": vers[v].get("updated_at_ms")}
                for v in sorted(vers)]

    def task_v4_at_version(self, task_id, version):
        """精确历史快照（深拷贝）；版本/任务缺席 None（version 须 int，
        bool 拒）。"""
        if type(version) is not int:
            return None
        ent = self._v4_task_versions_view(task_id).get(version)
        return copy.deepcopy(ent) if ent is not None else None

    # ---- Req: F339——v4 workflow run 全版本快照面（同 v4_task 款）----

    def _v4_wfrun_versions_view(self, rid):
        """committed∪overlay 按 store_version 合并（overlay 同版本优先）。"""
        merged = dict(self._snap["v4_workflow_runs"].get(rid, {}))
        if self._in_uow():
            merged.update(self._ov["v4_workflow_runs"].get(rid, {}))
        return merged

    def put_workflow_run(self, data) -> dict:
        """v4 workflow run 快照入账：id 由 application 生成（前缀校验归
        application）、version=0＝待分配（非 0/错型拒），store 派正 int
        版本覆盖输出；契约内联校验（写入/重放同闸 fail-closed），历史
        不可变追加，弃单/CAS 跳号可接受、同 run 不重号。"""
        self._require_uow()
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 0):
            raise StorageError("data 须完整 dict 且 version=0"
                               "（版本由 store 分配，非 0 拒）")
        try:  # 深拷贝与契约同闸＋JSON 往返不变（同 put_task_v4 口径）
            stored = copy.deepcopy(data)
            _v4_workflow_run_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")  # 同 _obj_bytes
            if json.loads(raw) != stored:
                raise ValueError("v4 workflow run data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        rid = _v4_seg(stored["id"])
        cur = self._v4_wfrun_versions_view(rid)
        fv = max(cur, default=0)
        v = self._alloc_version("v4_workflow_run", rid, fv)
        stored["version"] = v
        self._ov["v4_workflow_runs"].setdefault(rid, {})[v] = stored
        self._ov["writes"].append(_Write("put_workflow_run",
                                         "v4_workflow_run", rid, v,
                                         stored, from_version=fv))
        return copy.deepcopy(stored)

    def get_workflow_run(self, run_id):
        """最新版本快照（max(version)，深拷贝）；缺席 None。"""
        vers = self._v4_wfrun_versions_view(run_id)
        if not vers:
            return None
        return copy.deepcopy(vers[max(vers)])

    def workflow_runs_all(self):
        """每 run 最新版本投影（id 排序，深拷贝）。"""
        merged = dict(self._snap["v4_workflow_runs"])
        if self._in_uow():
            for rid, vers in self._ov["v4_workflow_runs"].items():
                merged[rid] = {**merged.get(rid, {}), **vers}
        return [copy.deepcopy(vers[max(vers)])
                for _, vers in sorted(merged.items())]

    def workflow_run_versions(self, run_id):
        """历史索引投影（version/state/step/attempt/updated_at_ms 升序）。"""
        vers = self._v4_wfrun_versions_view(run_id)
        return [{"version": v, "state": vers[v]["state"],
                 "step": vers[v]["step"], "attempt": vers[v]["attempt"],
                 "updated_at_ms": vers[v].get("updated_at_ms")}
                for v in sorted(vers)]

    def workflow_run_at_version(self, run_id, version):
        """精确历史快照（深拷贝）；缺席/非 int 版本（bool 拒）None。"""
        if type(version) is not int:
            return None
        ent = self._v4_wfrun_versions_view(run_id).get(version)
        return copy.deepcopy(ent) if ent is not None else None

    # ---- Req: F345——v4 review 全版本快照面（同 v4_task 款）----

    def _v4_review_versions_view(self, rid):
        """committed∪overlay 按 store_version 合并（overlay 同版本优先）。"""
        merged = dict(self._snap["v4_reviews"].get(rid, {}))
        if self._in_uow():
            merged.update(self._ov["v4_reviews"].get(rid, {}))
        return merged

    def put_review_v4(self, data) -> dict:
        """v4 review 快照入账：id 由 application 生成（rv- 前缀归
        application）、version=0＝待分配（非 0/错型拒），store 派正 int
        版本覆盖输出；契约内联校验（写入/重放同闸 fail-closed），历史
        不可变追加，弃单/CAS 跳号可接受、同 review 不重号。"""
        self._require_uow()
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 0):
            raise StorageError("data 须完整 dict 且 version=0"
                               "（版本由 store 分配，非 0 拒）")
        try:  # 深拷贝与契约同闸＋JSON 往返不变（同 put_task_v4 口径）
            stored = copy.deepcopy(data)
            _v4_review_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")  # 同 _obj_bytes
            if json.loads(raw) != stored:
                raise ValueError("v4 review data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        rid = _v4_seg(stored["id"])
        cur = self._v4_review_versions_view(rid)
        fv = max(cur, default=0)
        v = self._alloc_version("v4_review", rid, fv)
        stored["version"] = v
        self._ov["v4_reviews"].setdefault(rid, {})[v] = stored
        self._ov["writes"].append(_Write("put_review_v4", "v4_review", rid,
                                         v, stored, from_version=fv))
        return copy.deepcopy(stored)

    def get_review_v4(self, review_id):
        """最新版本快照（max(version)，深拷贝）；缺席 None。"""
        vers = self._v4_review_versions_view(review_id)
        if not vers:
            return None
        return copy.deepcopy(vers[max(vers)])

    def reviews_v4_all(self):
        """每 review 最新版本投影（id 排序，深拷贝）。"""
        merged = dict(self._snap["v4_reviews"])
        if self._in_uow():
            for rid, vers in self._ov["v4_reviews"].items():
                merged[rid] = {**merged.get(rid, {}), **vers}
        return [copy.deepcopy(vers[max(vers)])
                for _, vers in sorted(merged.items())]

    def review_v4_versions(self, review_id):
        """历史索引投影（version/state/updated_at_ms 升序）。"""
        vers = self._v4_review_versions_view(review_id)
        return [{"version": v, "state": vers[v]["state"],
                 "updated_at_ms": vers[v].get("updated_at_ms")}
                for v in sorted(vers)]


    # ---- Req: F361——v4 timer 全版本快照面（同 v4_task 款）----

    def _v4_timer_versions_view(self, tid):
        """committed∪overlay 按 store_version 合并（overlay 同版本优先）。"""
        merged = dict(self._snap["v4_timers"].get(tid, {}))
        if self._in_uow():
            merged.update(self._ov["v4_timers"].get(tid, {}))
        return merged

    def put_timer_v4(self, data) -> dict:
        """v4 timer 快照入账：id 由 application 生成（tm-<hex> 前缀校验归
        application；store 侧 _v4_seg 禁 ':'）、version=0＝待分配（非 0/
        错型拒），store 派正 int 版本覆盖输出；契约内联校验（写入/重放
        同闸 fail-closed），历史不可变追加，弃单/CAS 跳号可接受、同
        timer 不重号。"""
        self._require_uow()
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 0):
            raise StorageError("data 须完整 dict 且 version=0"
                               "（版本由 store 分配，非 0 拒）")
        try:  # 深拷贝与契约同闸＋JSON 往返不变（同 put_task_v4 口径）
            stored = copy.deepcopy(data)
            _v4_timer_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")  # 同 _obj_bytes
            if json.loads(raw) != stored:
                raise ValueError("v4 timer data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        tid = _v4_seg(stored["id"])
        cur = self._v4_timer_versions_view(tid)
        fv = max(cur, default=0)
        v = self._alloc_version("v4_timer", tid, fv)
        stored["version"] = v
        self._ov["v4_timers"].setdefault(tid, {})[v] = stored
        self._ov["writes"].append(_Write("put_timer_v4", "v4_timer", tid, v,
                                         stored, from_version=fv))
        return copy.deepcopy(stored)

    def get_timer_v4(self, timer_id):
        """最新版本快照（max(version)，深拷贝）；缺席 None。"""
        vers = self._v4_timer_versions_view(timer_id)
        if not vers:
            return None
        return copy.deepcopy(vers[max(vers)])

    def timers_v4_all(self):
        """每 timer 最新版本投影（id 排序，深拷贝）。"""
        merged = dict(self._snap["v4_timers"])
        if self._in_uow():
            for tid, vers in self._ov["v4_timers"].items():
                merged[tid] = {**merged.get(tid, {}), **vers}
        return [copy.deepcopy(vers[max(vers)])
                for _, vers in sorted(merged.items())]

    # ---- Req: F363——v4 approval 全版本快照面（同 v4_task 款）----

    def _v4_approval_versions_view(self, aid):
        """committed∪overlay 按 store_version 合并（overlay 同版本优先）。"""
        merged = dict(self._snap["v4_approvals"].get(aid, {}))
        if self._in_uow():
            merged.update(self._ov["v4_approvals"].get(aid, {}))
        return merged

    def put_approval_v4(self, data) -> dict:
        """v4 approval 快照入账：id 由 application 生成（ap-<hex> 前缀校验
        归 application；store 侧 _v4_seg 禁 ':'）、version=0＝待分配（非 0/
        错型拒），store 派正 int 版本覆盖输出；契约内联校验（写入/重放
        同闸 fail-closed），历史不可变追加，弃单/CAS 跳号可接受、同
        approval 不重号。"""
        self._require_uow()
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 0):
            raise StorageError("data 须完整 dict 且 version=0"
                               "（版本由 store 分配，非 0 拒）")
        try:  # 深拷贝与契约同闸＋JSON 往返不变（同 put_task_v4 口径）
            stored = copy.deepcopy(data)
            _v4_approval_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")  # 同 _obj_bytes
            if json.loads(raw) != stored:
                raise ValueError("v4 approval data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        aid = _v4_seg(stored["id"])
        cur = self._v4_approval_versions_view(aid)
        fv = max(cur, default=0)
        v = self._alloc_version("v4_approval", aid, fv)
        stored["version"] = v
        self._ov["v4_approvals"].setdefault(aid, {})[v] = stored
        self._ov["writes"].append(_Write("put_approval_v4", "v4_approval",
                                         aid, v, stored, from_version=fv))
        return copy.deepcopy(stored)

    def get_approval_v4(self, approval_id):
        """最新版本快照（max(version)，深拷贝）；缺席 None。"""
        vers = self._v4_approval_versions_view(approval_id)
        if not vers:
            return None
        return copy.deepcopy(vers[max(vers)])

    def approvals_v4_all(self):
        """每 approval 最新版本投影（id 排序，深拷贝）。"""
        merged = dict(self._snap["v4_approvals"])
        if self._in_uow():
            for aid, vers in self._ov["v4_approvals"].items():
                merged[aid] = {**merged.get(aid, {}), **vers}
        return [copy.deepcopy(vers[max(vers)])
                for _, vers in sorted(merged.items())]

    # ---- Req: F366——v4 plan 全版本快照面＋application 不可变面（同
    # v4_task 款；application 无版本族，幂等按载荷判定不派号）----

    def _v4_plan_versions_view(self, pid):
        """committed∪overlay 按 store_version 合并（overlay 同版本优先）。"""
        merged = dict(self._snap["v4_plans"].get(pid, {}))
        if self._in_uow():
            merged.update(self._ov["v4_plans"].get(pid, {}))
        return merged

    def _v4_plan_apps_view(self):
        """committed∪overlay 简单合并（无版本族）。"""
        merged = dict(self._snap["v4_plan_applications"])
        if self._in_uow():
            merged.update(self._ov["v4_plan_applications"])
        return merged

    def put_plan_v4(self, data) -> dict:
        """v4 plan 快照入账：id 由 application 生成（pl-<16hex> 前缀校
        验归 application；store 侧 _v4_seg 禁 ':'）、version=0＝待分配
        （非 0/错型拒），store 派正 int 版本覆盖输出；契约内联校验（写
        入/重放同闸 fail-closed），历史不可变追加，弃单/CAS 跳号可接
        受、同 plan 不重号；业务 version 与对象版本一致（create/update/
        archive 各恰一 put，apply 零 put）。"""
        self._require_uow()
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 0):
            raise StorageError("data 须完整 dict 且 version=0"
                               "（版本由 store 分配，非 0 拒）")
        try:  # 深拷贝与契约同闸＋JSON 往返不变（同 put_task_v4 口径）
            stored = copy.deepcopy(data)
            _v4_plan_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")  # 同 _obj_bytes
            if json.loads(raw) != stored:
                raise ValueError("v4 plan data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        pid = _v4_seg(stored["id"])
        fv = max(self._v4_plan_versions_view(pid), default=0)
        v = self._alloc_version("v4_plan", pid, 0)
        stored["version"] = v
        self._ov["v4_plans"].setdefault(pid, {})[v] = stored
        self._ov["writes"].append(_Write("put_plan_v4", "v4_plan", pid, v,
                                         stored, from_version=fv))
        return copy.deepcopy(stored)

    def get_plan_v4(self, plan_id):
        """最新版本快照（max(version)，深拷贝）；缺席 None。"""
        vers = self._v4_plan_versions_view(plan_id)
        if not vers:
            return None
        return copy.deepcopy(vers[max(vers)])

    def plans_v4_all(self):
        """每 plan 最新版本投影（id 排序，深拷贝）。"""
        merged = dict(self._snap["v4_plans"])
        if self._in_uow():
            for pid, vers in self._ov["v4_plans"].items():
                merged[pid] = {**merged.get(pid, {}), **vers}
        return [copy.deepcopy(vers[max(vers)])
                for _, vers in sorted(merged.items())]

    def plan_v4_versions(self, plan_id):
        """历史索引投影（version/state/updated_at_ms 升序）。"""
        vers = self._v4_plan_versions_view(plan_id)
        return [{"version": v, "state": vers[v]["state"],
                 "updated_at_ms": vers[v].get("updated_at_ms")}
                for v in sorted(vers)]

    def plan_v4_at_version(self, plan_id, version):
        """精确历史快照（深拷贝）；缺席/非 int 版本（bool 拒）None。"""
        if type(version) is not int:
            return None
        ent = self._v4_plan_versions_view(plan_id).get(version)
        return copy.deepcopy(ent) if ent is not None else None

    def put_plan_application_v4(self, data) -> dict:
        """v4 plan application 入账（不可变追加族）：对象头 version 恒
        1；同 id 同载荷幂等返原、异载荷 StorageError 禁静默覆盖；契约
        内联校验（写入/重放同闸 fail-closed）＋JSON 往返闸。"""
        self._require_uow()
        try:  # 深拷贝与契约同闸＋JSON 往返不变（同 put_task_v4 口径）
            stored = copy.deepcopy(data)
            _v4_plan_app_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")
            if json.loads(raw) != stored:
                raise ValueError(
                    "v4 plan application data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        aid = _v4_seg(stored["id"])
        cur = self._v4_plan_apps_view().get(aid)
        if cur is not None:  # 幂等：同载荷返原，异载荷拒（禁静默覆盖）
            if cur == stored:
                return copy.deepcopy(cur)
            raise StorageError(
                f"v4 plan application id 已存在且载荷不同: {aid}")
        self._ov["v4_plan_applications"][aid] = stored
        self._ov["writes"].append(_Write("put_plan_application_v4",
                                         "v4_plan_application", aid, 1,
                                         stored))
        return copy.deepcopy(stored)

    def plan_applications_v4_all(self):
        """全部 application 投影（(created_at_ms,id) 升序，深拷贝）。"""
        apps = self._v4_plan_apps_view()
        return [copy.deepcopy(apps[k]) for k in
                sorted(apps, key=lambda k: (apps[k]["created_at_ms"], k))]

    # ---- Req: F371——v4 wiki page 全版本快照面（同 v4_task 款；tombstone
    # 同族全驻留不折叠；读侧同闸 fail-closed：hash/id/digest 复验不符
    # StorageError——put 闸单源 _v4_wiki_from_data）----

    def _v4_wiki_versions_view(self, wid):
        """committed∪overlay 按 store_version 合并（overlay 同版本优先）。"""
        merged = dict(self._snap["v4_wiki_pages"].get(wid, {}))
        if self._in_uow():
            merged.update(self._ov["v4_wiki_pages"].get(wid, {}))
        return merged

    def _v4_wiki_checked(self, ent) -> dict:
        """读侧同闸：契约复验（含 content_sha256＝sha256(content)）不符
        抛 StorageError（播种毒行 fail-closed），过闸深拷贝。"""
        try:
            _v4_wiki_from_data(ent)
        except ValueError as exc:
            raise StorageError(f"v4 wiki page 读侧校验不符: {exc}") from None
        return copy.deepcopy(ent)

    def put_wiki_page_v4(self, data) -> dict:
        """v4 wiki page 快照入账：id 由 application 派生（wp-<16hex> 与
        path 摘要绑定校验在契约内联）、version=0＝待分配（非 0/错型拒），
        store 派正 int 版本覆盖输出；契约内联校验（写入/重放同闸
        fail-closed），历史不可变追加（tombstone 亦驻留），弃单/CAS 跳
        号可接受、同 page 不重号。"""
        self._require_uow()
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 0):
            raise StorageError("data 须完整 dict 且 version=0"
                               "（版本由 store 分配，非 0 拒）")
        try:  # 深拷贝与契约同闸＋JSON 往返不变（同 put_task_v4 口径）
            stored = copy.deepcopy(data)
            _v4_wiki_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")  # 同 _obj_bytes
            if json.loads(raw) != stored:
                raise ValueError("v4 wiki page data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        wid = _v4_seg(stored["id"])
        cur = self._v4_wiki_versions_view(wid)
        fv = max(cur, default=0)
        v = self._alloc_version("v4_wiki_page", wid, fv)
        stored["version"] = v
        self._ov["v4_wiki_pages"].setdefault(wid, {})[v] = stored
        self._ov["writes"].append(_Write("put_wiki_page_v4", "v4_wiki_page",
                                         wid, v, stored, from_version=fv))
        return copy.deepcopy(stored)

    def get_wiki_page_v4(self, page_id):
        """最新版本快照（max(version) 含 tombstone，读侧同闸＋深拷贝）；
        缺席 None。"""
        vers = self._v4_wiki_versions_view(page_id)
        if not vers:
            return None
        return self._v4_wiki_checked(vers[max(vers)])

    def wiki_pages_v4_all(self):
        """每 page 最新版本投影（含 tombstone 供 service 过滤，id 排序，
        读侧同闸＋深拷贝）。"""
        merged = dict(self._snap["v4_wiki_pages"])
        if self._in_uow():
            for wid, vers in self._ov["v4_wiki_pages"].items():
                merged[wid] = {**merged.get(wid, {}), **vers}
        return [self._v4_wiki_checked(merged[wid][max(merged[wid])])
                for wid in sorted(merged)]

    def wiki_page_v4_versions(self, page_id):
        """历史索引投影（version/deleted/updated_at_ms 升序；tombstone
        版本在列——全驻留不折叠）。"""
        vers = self._v4_wiki_versions_view(page_id)
        return [{"version": v, "deleted": vers[v]["deleted"],
                 "updated_at_ms": vers[v]["updated_at_ms"]}
                for v in sorted(vers)]

    def wiki_page_v4_at_version(self, page_id, version):
        """精确历史快照（读侧同闸＋深拷贝）；缺席/非 int 版本（bool 拒）
        None。"""
        if type(version) is not int:
            return None
        ent = self._v4_wiki_versions_view(page_id).get(version)
        return self._v4_wiki_checked(ent) if ent is not None else None

    # ---- Req: F372——v4 repo 注册全版本快照面（同 v4_wiki 款；无
    # tombstone/delete 面——历史不可变追加；读侧同闸 fail-closed：
    # 契约复验不符 StorageError——put 闸单源 _v4_repo_from_data）----

    def _v4_repo_versions_view(self, rid):
        """committed∪overlay 按 store_version 合并（overlay 同版本优先）。"""
        merged = dict(self._snap["v4_repos"].get(rid, {}))
        if self._in_uow():
            merged.update(self._ov["v4_repos"].get(rid, {}))
        return merged

    def _v4_repo_checked(self, ent) -> dict:
        """读侧同闸：契约复验不符抛 StorageError（播种毒行 fail-closed），
        过闸深拷贝。"""
        try:
            _v4_repo_from_data(ent)
        except ValueError as exc:
            raise StorageError(f"v4 repo 读侧校验不符: {exc}") from None
        return copy.deepcopy(ent)

    def put_repo_v4(self, data) -> dict:
        """v4 repo 快照入账：id 由 application 派生（rp-<16hex> 与 path
        摘要绑定校验在契约内联）、version=0＝待分配（非 0/错型拒），store
        派正 int 版本覆盖输出；契约内联校验（写入/重放同闸 fail-closed），
        历史不可变追加，弃单/CAS 跳号可接受、同 repo 不重号。"""
        self._require_uow()
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 0):
            raise StorageError("data 须完整 dict 且 version=0"
                               "（版本由 store 分配，非 0 拒）")
        try:  # 深拷贝与契约同闸＋JSON 往返不变（同 put_wiki_page_v4 口径）
            stored = copy.deepcopy(data)
            _v4_repo_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")  # 同 _obj_bytes
            if json.loads(raw) != stored:
                raise ValueError("v4 repo data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        rid = _v4_seg(stored["id"])
        cur = self._v4_repo_versions_view(rid)
        fv = max(cur, default=0)
        v = self._alloc_version("v4_repo", rid, fv)
        stored["version"] = v
        self._ov["v4_repos"].setdefault(rid, {})[v] = stored
        self._ov["writes"].append(_Write("put_repo_v4", "v4_repo",
                                         rid, v, stored, from_version=fv))
        return copy.deepcopy(stored)

    def get_repo_v4(self, repo_id):
        """最新版本快照（max(version)，读侧同闸＋深拷贝）；缺席 None。"""
        vers = self._v4_repo_versions_view(repo_id)
        if not vers:
            return None
        return self._v4_repo_checked(vers[max(vers)])

    def repos_v4_all(self):
        """每 repo 最新版本投影（id 排序，读侧同闸＋深拷贝）。"""
        merged = dict(self._snap["v4_repos"])
        if self._in_uow():
            for rid, vers in self._ov["v4_repos"].items():
                merged[rid] = {**merged.get(rid, {}), **vers}
        return [self._v4_repo_checked(merged[rid][max(merged[rid])])
                for rid in sorted(merged)]

    def repo_v4_versions(self, repo_id):
        """历史索引投影（version/dormant/updated_at_ms 升序）。"""
        vers = self._v4_repo_versions_view(repo_id)
        return [{"version": v, "dormant": vers[v]["dormant"],
                 "updated_at_ms": vers[v]["updated_at_ms"]}
                for v in sorted(vers)]

    def repo_v4_at_version(self, repo_id, version):
        """精确历史快照（读侧同闸＋深拷贝）；缺席/非 int 版本（bool 拒）
        None。"""
        if type(version) is not int:
            return None
        ent = self._v4_repo_versions_view(repo_id).get(version)
        return self._v4_repo_checked(ent) if ent is not None else None

    # ---- Req: F377——v4 system 固定配置面（id 恒 system 单记录；无
    # tombstone/delete 面——历史不可变追加；读侧同闸 fail-closed：
    # 契约复验不符 StorageError——put 闸单源 _v4_system_from_data）----

    def _v4_system_versions_view(self):
        """committed∪overlay 全版本视图（overlay 同版本优先）。"""
        merged = dict(self._snap["v4_system_config"])
        if self._in_uow():
            merged.update(self._ov["v4_system_config"])
        return merged

    def _v4_system_checked(self, ent) -> dict:
        """读侧同闸：契约复验不符抛 StorageError（播种毒行 fail-closed），
        过闸深拷贝。"""
        try:
            _v4_system_from_data(ent)
        except ValueError as exc:
            raise StorageError(f"v4 system config 读侧校验不符: "
                               f"{exc}") from None
        return copy.deepcopy(ent)

    def put_system_config_v4(self, data) -> dict:
        """v4 system config 入账：id 恒 system（契约内联校验）、
        version=0＝待分配（非 0/错型拒），store 派正 int 版本覆盖输出；
        契约内联校验（写入/重放同闸 fail-closed），历史不可变追加，弃单/
        CAS 跳号可接受、全生命周期不重号。"""
        self._require_uow()
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 0):
            raise StorageError("data 须完整 dict 且 version=0"
                               "（版本由 store 分配，非 0 拒）")
        try:  # 深拷贝与契约同闸＋JSON 往返不变（同 put_repo_v4 口径）
            stored = copy.deepcopy(data)
            _v4_system_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")  # 同 _obj_bytes
            if json.loads(raw) != stored:
                raise ValueError("v4 system config data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        cur = self._v4_system_versions_view()
        fv = max(cur, default=0)
        v = self._alloc_version("v4_system_config", "system", fv)
        stored["version"] = v
        self._ov["v4_system_config"][v] = stored
        self._ov["writes"].append(_Write("put_system_config_v4",
                                         "v4_system_config", "system", v,
                                         stored, from_version=fv))
        return copy.deepcopy(stored)

    def get_system_config_v4(self):
        """最新版本快照（max(version)，读侧同闸＋深拷贝）；缺席 None。"""
        vers = self._v4_system_versions_view()
        if not vers:
            return None
        return self._v4_system_checked(vers[max(vers)])

    # ---- Req: F375——v4 event 不可变追加面（sequence 高水位独立键
    # "v4_event"，对象路径 objects/v4-events，禁复用 v3 objects/events
    # 与 "event" 键）----

    def _v4_events_view(self):
        merged = dict(self._snap["v4_events"])
        if self._in_uow():
            merged.update(self._ov["v4_events"])
        return merged

    def put_event_v4(self, data) -> dict:
        """v4 事件入账（不可变追加族）：sequence 输入须 0＝待分配，store
        以独立高水位 "v4_event" 分配全局递增正 int 并覆盖输出（弃单/
        CAS 跳号不复用）；同 id 同载荷（除 sequence）幂等返原、异载荷
        拒；契约内联校验（写入/重放同闸 fail-closed）。"""
        self._require_uow()
        try:  # 深拷贝与契约同闸（非 dict/错型一并拒）＋JSON 往返不变
            stored = copy.deepcopy(data)
            _v4_event_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")
            if json.loads(raw) != stored:
                raise ValueError("v4 event data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        if stored["sequence"] != 0:
            raise StorageError("sequence 须 0＝待分配（store 派号，非 0 拒）")
        merged = self._v4_events_view()
        prior = next((merged[s] for s in sorted(merged)
                      if merged[s]["id"] == stored["id"]), None)
        if prior is not None:
            if ({k: v for k, v in prior.items() if k != "sequence"} !=
                    {k: v for k, v in stored.items() if k != "sequence"}):
                raise StorageError(
                    f"v4 event id {stored['id']} 已在案且载荷不同")
            return copy.deepcopy(prior)  # 幂等返原（零新 sequence 零新 tx）
        seq = self._alloc("v4_event")
        stored["sequence"] = seq
        self._ov["v4_events"][seq] = stored
        self._ov["writes"].append(_Write("put_event_v4", "v4_event",
                                         seq, 1, stored))
        return copy.deepcopy(stored)

    def get_event_v4(self, event_id):
        """按 id 取事件深拷贝（id 不透明；sequence 升序扫描首命中）；
        缺席/非 str→None。"""
        if not isinstance(event_id, str) or not event_id:
            return None
        merged = self._v4_events_view()
        for seq in sorted(merged):
            if merged[seq]["id"] == event_id:
                return copy.deepcopy(merged[seq])
        return None

    def events_v4_all(self):
        """全部 v4 事件深拷贝（sequence 升序——回放保留顺序）。"""
        merged = self._v4_events_view()
        return [copy.deepcopy(merged[s]) for s in sorted(merged)]

    # ---- Req: F333——v4 message/inbox cursor 仓库面（sequence 高水位
    # 独立键 "v4_message"；对象路径 objects/v4-messages、
    # objects/v4-mail-cursors，禁复用旧 objects/messages、mail-cursors）----

    def _v4_messages_view(self):
        merged = dict(self._snap["v4_messages"])
        if self._in_uow():
            merged.update(self._ov["v4_messages"])
        return merged

    def _v4_cursor_view(self, pid):
        if self._in_uow() and pid in self._ov["v4_cursors"]:
            return self._ov["v4_cursors"][pid]
        return self._snap["v4_cursors"].get(pid)

    def put_message_v4(self, data) -> dict:
        """v4 消息入账（不可变追加族）：sequence 输入须 0＝待分配，store
        以独立高水位 "v4_message" 分配全局递增正 int 并覆盖输出（弃单/
        CAS 跳号不复用）；同 id 同载荷幂等返原、异载荷拒；契约内联校验
        （写入/重放同闸 fail-closed）。"""
        self._require_uow()
        try:  # 深拷贝与契约同闸（非 dict/错型一并拒）＋JSON 往返不变
            stored = copy.deepcopy(data)
            _v4_message_from_data(stored)
            raw = json.dumps(stored, ensure_ascii=False,
                             sort_keys=True).encode("utf-8")
            if json.loads(raw) != stored:
                raise ValueError("v4 message data 须 JSON 往返不变")
        except (TypeError, ValueError) as exc:
            raise StorageError(str(exc))
        if stored["sequence"] != 0:
            raise StorageError("sequence 须 0＝待分配（store 派号，非 0 拒）")
        merged = self._v4_messages_view()
        prior = next((merged[s] for s in sorted(merged)
                      if merged[s]["id"] == stored["id"]), None)
        if prior is not None:
            if ({k: v for k, v in prior.items() if k != "sequence"} !=
                    {k: v for k, v in stored.items() if k != "sequence"}):
                raise StorageError(
                    f"v4 message id {stored['id']} 已在案且载荷不同")
            return copy.deepcopy(prior)  # 幂等返原（零新 sequence 零新 tx）
        seq = self._alloc("v4_message")
        stored["sequence"] = seq
        self._ov["v4_messages"][seq] = stored
        self._ov["writes"].append(_Write("put_message_v4", "v4_message",
                                         seq, 1, stored))
        return copy.deepcopy(stored)

    def get_message_v4(self, message_id):
        """按 id 取消息深拷贝（id 不透明；sequence 升序扫描首命中）；
        缺席/非 str→None。Req: F336 墓碑合并视图：墓碑后追加
        expired_at_ms 键（原文对象零改写，合并发生在读取投影面）。"""
        if not isinstance(message_id, str) or not message_id:
            return None
        merged = self._v4_messages_view()
        for seq in sorted(merged):
            if merged[seq]["id"] == message_id:
                return self._merge_tombs([merged[seq]])[0]
        return None

    def messages_v4_all(self):
        """全部 v4 消息深拷贝（sequence 升序——回放保留顺序；Req: F336
        合并视图含 expired_at_ms 仅墓碑后才有；已过期行不过滤——维护与
        ack 已提交面判断必须能看见）。"""
        merged = self._v4_messages_view()
        return self._merge_tombs(merged[s] for s in sorted(merged))

    def messages_v4_for_principal(self, principal_id, after_sequence=0):
        """个人 inbox 投影（Req: F333）：仅 to_principal_id=principal 且
        channel∈task/direct/system 且 sequence>after，sequence 升序深
        拷贝；peer/staff 通道不进个人 inbox。Req: F336 合并视图同
        messages_v4_all（不过滤）。"""
        if not isinstance(principal_id, str) or not principal_id:
            return []
        if type(after_sequence) is not int:
            raise StorageError("after_sequence 须 int（bool 拒）")
        merged = self._v4_messages_view()
        return self._merge_tombs(
            merged[s] for s in sorted(merged)
            if s > after_sequence
            and merged[s]["to_principal_id"] == principal_id
            and merged[s]["channel"] in _V4_INBOX_CHANNELS)

    # ---- Req: F336——v4 message tombstone 独立对象族（kind=
    # v4_message_tombstone；对象路径 objects/v4-message-tombstones，禁
    # 改写 objects/v4-messages 不可变对象或复用同 id 新 sequence）----

    def _v4_msg_tombs_view(self):
        merged = dict(self._snap["v4_msg_tombs"])
        if self._in_uow():
            merged.update(self._ov["v4_msg_tombs"])
        return merged

    def _merge_tombs(self, rows):
        """读取投影面：原文深拷贝＋当前墓碑合并（expired_at_ms 键仅墓
        碑后才有）；get/list 的过期过滤在 application 层，store 不过滤。"""
        tombs = self._v4_msg_tombs_view()
        out = []
        for row in rows:
            r = copy.deepcopy(row)
            cur = tombs.get(r["id"])
            if cur is not None:
                r["expired_at_ms"] = cur[1]["expired_at_ms"]
            out.append(r)
        return out

    def put_message_tombstone_v4(self, message_id, expired_at_ms) -> dict:
        """墓碑入账（Req: F336）：message_id 须非空 str（':' 为 store
        ident 段保留分隔符禁入）；expired_at_ms 须非负 int（bool 拒）；
        版本 store 派号（同 id 递增、弃单不复用）；同 id 同 expired_at_ms
        幂等返原（零新版本零新 tx），不同值追加新版本（历史留树可审计，
        latest-wins 按 message id 折叠）。"""
        self._require_uow()
        if not isinstance(message_id, str) or not message_id:
            raise StorageError("message_id 须非空 str")
        mid = _v4_seg(message_id)
        if type(expired_at_ms) is not int or expired_at_ms < 0:
            raise StorageError("expired_at_ms 须非负 int（bool 拒）")
        cur = self._v4_msg_tombs_view().get(mid)
        if cur is not None and cur[1]["expired_at_ms"] == expired_at_ms:
            return dict(cur[1])  # 幂等返原
        fv = cur[0] if cur is not None else 0
        v = self._alloc_version("v4_message_tombstone", mid, fv)
        ent = {"message_id": mid, "expired_at_ms": expired_at_ms,
               "version": v}
        self._ov["v4_msg_tombs"][mid] = (v, ent)
        self._ov["writes"].append(_Write("put_message_tombstone_v4",
                                         "v4_message_tombstone", mid, v,
                                         ent, from_version=fv))
        return dict(ent)

    def get_message_tombstone_v4(self, message_id):
        """当前墓碑（latest-wins）深拷贝；缺席/非 str→None（raw 查找——
        键即写入时的原样 id，同 _merge_tombs 口径，非规范 id 恒缺席）。"""
        if not isinstance(message_id, str) or not message_id:
            return None
        cur = self._v4_msg_tombs_view().get(message_id)
        return dict(cur[1]) if cur is not None else None

    def message_tombstones_v4_all(self) -> dict:
        """全墓碑投影（message_id→ent，id 排序，深拷贝）。"""
        merged = self._v4_msg_tombs_view()
        return {k: dict(v[1]) for k, v in sorted(merged.items())}

    def get_inbox_cursor(self, principal_id):
        """inbox cursor 投影（恒 dict——InboxCursor 类型转换归模型/
        application，GitStore 不得返回该类型）；无记录全 0 缺省。"""
        if not isinstance(principal_id, str) or not principal_id:
            raise StorageError("principal_id 须非空 str")
        cur = self._v4_cursor_view(principal_id)
        if cur is None:
            return {"principal_id": principal_id, "last_ack_sequence": 0,
                    "cursor_version": 0}
        return dict(cur[1])

    def upsert_inbox_cursor(self, principal_id, last_ack_sequence) -> dict:
        """cursor 入账：last_ack_sequence 须 int（bool 拒）且 >= 旧值
        （单调不回退）；cursor_version 由 store 派号递增（重启经重放
        保持）；principal 段同 v4 registry 口径（_v4_seg 禁 ':'）。"""
        self._require_uow()
        if not isinstance(principal_id, str) or not principal_id:
            raise StorageError("principal_id 须非空 str")
        pid = _v4_seg(principal_id)
        if type(last_ack_sequence) is not int or last_ack_sequence < 0:
            raise StorageError("last_ack_sequence 须非负 int（bool 拒）")
        cur = self._v4_cursor_view(pid)
        fv = cur[0] if cur is not None else 0
        old = cur[1]["last_ack_sequence"] if cur is not None else 0
        if last_ack_sequence < old:
            raise StorageError(
                f"last_ack_sequence 不可回退: {last_ack_sequence} < {old}")
        v = self._alloc_version("v4_mail_cursor", pid, fv)
        ent = {"principal_id": pid, "last_ack_sequence": last_ack_sequence,
               "cursor_version": v}
        self._ov["v4_cursors"][pid] = (v, ent)
        self._ov["writes"].append(_Write("upsert_inbox_cursor",
                                         "v4_mail_cursor", pid, v, ent,
                                         from_version=fv))
        return dict(ent)

    # ---- events（seq 全局单流派号）----

    def append_event(self, ev: Event) -> Event:
        self._require_uow()
        seq = ev.seq or self._alloc("event")
        if self._event_view(seq) is not None:
            raise StorageError(f"event seq={seq} 已在案（单调不复用）")
        self._hwm["event"] = max(self._hwm.get("event", 0), seq)
        ent = dataclasses.replace(ev, seq=seq)
        self._ov["events"][seq] = ent
        self._ov["writes"].append(_Write(
            "append_event", "event", seq, seq,
            {"ts_ms": ev.ts_ms, "actor": ev.actor, "event": ev.event,
             "task": ev.task, "detail": ev.detail}))
        return ent

    def _event_view(self, seq):
        if self._in_uow() and seq in self._ov["events"]:
            return self._ov["events"][seq]
        return self._snap["events"].get(seq)

    def events_all(self):
        merged = dict(self._snap["events"])
        if self._in_uow():
            merged.update(self._ov["events"])
        return [merged[k] for k in sorted(merged)]

    def events_for_task(self, tid):
        """按任务事件流（全局 seq 升序）；task 归一化同 SQLite：_null("")
        →NULL 且 SQL NULL 不等任何参数——空/None tid 恒空集，空 task
        事件不可按任务命中。"""
        merged = dict(self._snap["events"])
        if self._in_uow():
            merged.update(self._ov["events"])
        if not tid:
            return []
        return [merged[k] for k in sorted(merged)
                if merged[k].task == tid]

    # ---- artifacts（Req: F153——不可变追加族，同 SQLite 语义面）----

    def insert_artifact(self, a: Artifact):
        """不可变追加（永不物理删除/更新）；服务端单调派号——artifact.path
        不入 canonical 路径（不编码不可信路径片段）；SQLite 同形无返回值；
        合法性（task 存在性等 FK 面）归服务层，storage 同口径不复查。"""
        self._require_uow()
        aid = self._alloc("artifact")
        self._ov["artifacts"][aid] = a
        self._ov["writes"].append(_Write(
            "insert_artifact", "artifact", aid, 1, dataclasses.asdict(a)))
        return None

    def artifacts_for_task(self, tid):
        """newest-first（id 降序，SQLite ORDER BY id DESC 同形）。"""
        merged = dict(self._snap["artifacts"])
        if self._in_uow():
            merged.update(self._ov["artifacts"])
        return [merged[k] for k in sorted(merged, reverse=True)
                if merged[k].task_id == tid]

    # ---- 存储生命周期兼容面（Req: F155——V3Stack.close 同形收口）----

    def close(self):
        """无持久句柄——幂等 no-op（每笔 UoW 落账即收口，无连接可关）。
        已知与 SQLite 的有意差异（评审环 B4）：close 后迟到写者仍可成功
        提交（无 closed 拒写面）——数据不丢，跨实例交叉由 CAS 防损。"""
        return None

    def checkpoint_truncate(self):
        """SQLite checkpoint 兼容面：durability 由每笔提交 fsync 保证——
        验证性 no-op，零 SQLite 件；账本有历史（重放基线 head 在案）而
        refs/agora/journal 解析失败＝失联失察，fail-closed 不静默放行。"""
        if self._snap["head"] is None:
            return None
        rc, _, _ = self._git(("rev-parse", "--verify", JOURNAL_REF),
                             check=False)
        if rc != 0:
            raise StorageError(
                f"{self._journal}: 账本有历史而 {JOURNAL_REF} 未解析"
                "——checkpoint 拒绝静默放行（fail-closed）")
        return None

    # ---- 只读派生面（Req: F215——LedgerView 对账/差量重放/view_lag 源；
    # 谓词白名单零新增：ls-tree/cat-file 既有圈禁内）----

    def tree_paths(self, commitish=None):
        """ls-tree -r 递归投影 path→blob sha；commitish 缺省＝当前 head
        （空历史＝空 dict）；不可解析（非 commit/不在历史）raise
        StorageError——调用方按 checkpoint 损坏处置。"""
        if commitish is None:
            commitish = self._snap["head"]
            if commitish is None:
                return {}
        rc, out, err = self._git(("ls-tree", "-r", "-z", commitish),
                                 check=False)
        if rc != 0:
            raise StorageError(
                f"git ls-tree rc={rc}: "
                f"{err.decode('utf-8', 'replace').strip()}")
        entries = {}
        for chunk in out.split(b"\x00"):
            if not chunk:
                continue
            meta, _, path = chunk.partition(b"\t")
            entries[path.decode("utf-8", "surrogateescape")] = (
                meta.split()[2].decode())
        return entries

    def blob_bytes(self, sha) -> bytes:
        """cat-file blob（Req: F215——view 差量重放取 canonical 对象字节）。"""
        return self._git(("cat-file", "blob", sha))[1]

    def commit_tx_stamp(self, sha):
        """commit → (tx 序号, committer 秒)（Req: F215 view_lag 只读面：
        commit 消息携带 tx 序号——序号差＝落后 commit 数）；缺席/非
        commit/不可解析＝None（诊断面判读，不 fail-closed）。"""
        rc, out, _ = self._git(("cat-file", "commit", sha), check=False)
        if rc != 0:
            return None
        text = out.decode("utf-8", "replace")
        tx = re.search(r"^agora tx (\d+) ops=\d+$", text, re.MULTILINE)
        stamp = re.search(r"^committer [^<>]* <[^<>]*> (\d{10}) [+-]\d{4}$",
                          text, re.MULTILINE)
        if not tx or not stamp:
            return None
        return int(tx.group(1)), int(stamp.group(1))

    def commit_parent(self, sha):
        """commit → 首父 sha（首笔＝None）（Req: F227 时序面历史链步进，
        只读）；缺席/非 commit＝None（commit_tx_stamp 同口径，不 fail-closed）。"""
        rc, out, _ = self._git(("cat-file", "commit", sha), check=False)
        if rc != 0:
            return None
        m = re.search(r"^parent ([0-9a-f]{40})$",
                      out.decode("utf-8", "replace"), re.MULTILINE)
        return m.group(1) if m else None

    def tree_dir(self, commitish, path):
        """ls-tree 单目录投影：path→blob sha（Req: F227 时序面逐 commit 清点
        对象版本目录——路径缺席＝空 dict；verb 白名单零新增）。path 尾斜杠
        归一（缺则补——无尾斜杠 ls-tree 返回目录自身 tree 条目而非内容，
        契约恒「目录内容」）。不可解析 raise StorageError（tree_paths 同口径）。"""
        if path and not path.endswith("/"):
            path += "/"
        rc, out, err = self._git(("ls-tree", "-z", commitish, path),
                                 check=False)
        if rc != 0:
            raise StorageError(
                f"git ls-tree rc={rc}: "
                f"{err.decode('utf-8', 'replace').strip()}")
        entries = {}
        for chunk in out.split(b"\x00"):
            if not chunk:
                continue
            meta, _, full = chunk.partition(b"\t")
            entries[full.decode("utf-8", "surrogateescape")] = (
                meta.split()[2].decode())
        return entries

    # ---- canonical journal bundle（Req: F157——离线备份打包/校验面）----

    def bundle_journal(self, dest):
        """journal 可达对象自包含打包：refs/agora/journal 全历史（无
        prerequisites）——仅 ref 可达 Git 对象入包，外部 secret 文件与
        home 内无关件天然排除（明文牌不进任何 canonical 对象）。"""
        self._git(("bundle", "create", os.fspath(dest), JOURNAL_REF))

    def verify_bundle(self, path):
        """bundle 校验＋ref/head 读回：git bundle verify 过（对象/前提
        完整）后 list-heads 解析 {ref: head}；坏件/未过校验 raise
        StorageError（调用方清理残件）。"""
        self._git(("bundle", "verify", os.fspath(path)))
        _, out, _ = self._git(("bundle", "list-heads", os.fspath(path)))
        heads = {}
        for line in out.decode("utf-8", "replace").splitlines():
            sha, _, ref = line.partition(" ")
            if sha and ref:
                heads[ref] = sha
        return heads
