"""Req: F376 — LedgerService 审计账本运维面（P3 运维计划 Task10）。

get/export/switch/rollback 四动词，全部复用既有 gitcutover 原语
（export_home/backup_home/switch/rollback/_write_switch_manifest——零新
cutover 算法），加入 expected_head 版本闸、审计落账与崩溃恢复：

- get 全角色只读：backend/schema_version/head 取注入 store 缓存快照，
  零写零 tx；禁 _open_store（不重开账本）。view_head provider 缺席或
  返回 None→view_lag=None（禁伪造 0）；返回投影 dict 原样透传。
- switch 自指拒（Req: F378 加固）：new_home 规范化后、replay 前
  resolve()==当前 home → invalid_argument，零 manifest/零 FS/零
  operation；rollback 不改（自指仍由原语防丢门裁决）。
- export root-only：fresh GitStore(home/state) precheck expected_head→
  backup 先于派生（bundle 为唯一不可重建件——崩窗恢复以它为锚）→
  服务自写 manifest.json→postcheck expected_head＋对账（journal 前移
  即清理 dest 零账）。dest=<out>/<operation_id>/，已存在走 replay/恢复
  不新建；bundle 缺席/校验不过＝无锚拒（零二次 backup——backup_exists
  前置不可重跑）。补落账经注入 operations.execute（export 零互换，注
  入面恒权威）。
- switch/rollback root-only＋围栏：per-home lock＋注入 store 空 UoW
  （零 tx；业务写经注入面排队）；互换前 fresh GitStore(home/state) 探
  expected_head；互换后落账一律以新 GitStore(home/state) 包临时
  OperationService（同 action/principal/canonical），禁注入旧 store 写
  新账（互换后注入面 journal 已随目录迁走）。switch 审计落账后同一围
  栏内 _write_switch_manifest 重锚 rollback 清单——只吸收本次审计 tx，
  之后任何业务 tx 照常触发防丢门阻止 rollback。
- 恢复判定序：replay miss→查完成证据→验证→采纳→补落账。switch 证据
  ＝current home SWITCH_MANIFEST 锚合法＋journal 重放可开：锚相符＝互
  换完成审计未落（补落账＋重锚）；审计 record 已在＝零写采纳（回放结
  果恒定）；锚不符且审计缺席＝业务写/异代现场，正常路径 expected_head
  闸裁决。rollback 证据＝current 无清单＋new_home 有清单＋new_home 锚
  相符＋new_home journal 含本单 switch 审计（rollback 只能发生于 switch
  完成后——switch 半备崩窗同形态由此排除）。返回结果只用 manifest＋
  路径重建，禁透传含 smoke_tasks 的原始 report。

错误映射：expected_head 不等→version_conflict；head/out/new_home/
operation_id/actor 形坏→invalid_argument；CutoverError recoverable=
True→state_conflict、False→internal；StorageError 自带 code 入册则用
（idempotency_conflict），否则 state_conflict；非 root unauthorized
（零 FS 零账）。所有拒绝零账零 FS 动作。frozen ApiError 不可穿
contextlib CM——围栏/UoW 内经 _Reject 壳中转，CM 外转真 ApiError
（operation 同款纪律）。

shortcut: 跨代旧 op_id 重试 switch 可能重执行——清单锚不含 op_id（复
用原语不改清单形态），审计缺席＋锚相符现场无法区分本单崩窗与异代半
备；采纳面按本单崩窗处置，隔代重放语义不在本单范围（F376.md 明示）。
"""
import json
import pathlib
import re
import shutil
import threading
import time

from agorad.api import ERROR_HTTP, ApiError
from agorad.application.operation import OperationService, _canonical, _Reject
from agorad.cutover import SWAPPED_SUFFIX, CutoverError, _atomic_write_bytes
from agorad.gitcutover import (
    BACKEND,
    SWITCH_MANIFEST,
    _write_switch_manifest,
    backup_home,
    export_home,
    rollback,
    switch,
)
from agorad.gitstore import JOURNAL_REF, SCHEMA_VERSION, GitStore, StorageError

__all__ = ["LedgerService"]

_ACTION_EXPORT = "ledger.export"
_ACTION_SWITCH = "ledger.switch"
_ACTION_ROLLBACK = "ledger.rollback"
_BUNDLE_NAME = "journal.bundle"   # export dest 内 bundle 固定名（恢复锚）
_MANIFEST_NAME = "manifest.json"  # export dest 内服务自写清单

_RE_SHA = re.compile(r"[0-9a-f]{40}")
_RE_SEG = re.compile(r"[0-9A-Za-z][0-9A-Za-z._:@+-]*")

_HOME_LOCKS = {}
_HOME_LOCKS_GUARD = threading.Lock()


def _home_lock(home):
    """per-home 互斥（进程内跨实例；运维动词与恢复面共用）。"""
    with _HOME_LOCKS_GUARD:
        return _HOME_LOCKS.setdefault(
            str(pathlib.Path(home).resolve()), threading.Lock())


def _invalid(message):
    return ApiError(code="invalid_argument", message=message)


def _norm_sha(value, name):
    if not isinstance(value, str) or not _RE_SHA.fullmatch(value):
        raise _invalid(f"{name} 须 40 位小写 hex sha: {value!r}")
    return value


def _norm_seg(value, name):
    """canonical 段形检（gitstore _ID_CHARSET＋_v4_seg 同口径禁 ':'）；
    export 以 operation_id 作 dest 路径段——限长防越界。"""
    if (not isinstance(value, str) or not _RE_SEG.fullmatch(value)
            or ":" in value or len(value) > 128):
        raise _invalid(f"{name} 须非空 canonical 段（白字符集、禁 ':'、"
                       f"≤128 字符）: {value!r}")
    return value


def _norm_path_str(value, name):
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"{name} 须非空 str: {value!r}")
    return value


def _read_json(path):
    try:
        return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _manifest_anchors(manifest):
    """清单锚严格定型（gitcutover 回滚门同口径）：head str＋txs int。"""
    head, txs = manifest.get("head"), manifest.get("txs")
    if not isinstance(head, str) or type(txs) is not int:
        return None
    return head, txs


def _map_cutover(exc: CutoverError):
    code = "state_conflict" if exc.recoverable else "internal"
    return ApiError(code=code, message=f"{exc.code}: {exc.message}")


def _map_storage(exc: StorageError):
    code = getattr(exc, "code", None)
    return ApiError(code=code if code in ERROR_HTTP else "state_conflict",
                    message=str(exc))


def _map_os(exc: OSError):
    """FS 家族裸逃收口（互换第一跳改名/清单落盘 ENOSPC 等）——契约：
    失败面归 state_conflict（审计已落而重锚缺失等半态＝fail-closed 留
    人工路径，错误面不再裸 500）。"""
    return ApiError(code="state_conflict", message=f"fs: {exc}")


def _write_json_private(path, payload):
    _atomic_write_bytes(path, json.dumps(payload, ensure_ascii=False,
                                         sort_keys=True,
                                         indent=1).encode("utf-8"),
                        private=True)


def _export_result(dest, manifest):
    return {"dest": str(dest), "backend": manifest["backend"],
            "head": manifest["head"], "txs": manifest["journal"]["txs"],
            "bundle": str(pathlib.Path(dest) / manifest["bundle"]),
            "counts": manifest["counts"]}


def _switch_result(home, manifest):
    """清单＋路径重建（原始 report 含 smoke_tasks——禁透传）。"""
    return {"switched_to": str(home),
            "old_home_at": str(pathlib.Path(str(home) + SWAPPED_SUFFIX)),
            "backend": BACKEND, "head": manifest["head"],
            "txs": manifest["txs"]}


def _rollback_result(home, new_home, manifest):
    return {"rolled_back_to": str(home), "v3_home_at": str(new_home),
            "backend": BACKEND, "head": manifest.get("head"),
            "txs": manifest.get("txs")}


def _fresh_at(home):
    """fresh GitStore(<home>/state)（构造即重放＝完整性门）；StorageError
    归一 CutoverError（recoverable→state_conflict 顶口映射）。"""
    try:
        return GitStore(pathlib.Path(home) / "state")
    except StorageError as exc:
        raise CutoverError("storage_open_failed",
                           f"{home}: 账本不可开: {exc}") from exc


def _drop_dest(dest):
    """失败清理：只删 operation 子目录（零越界）。"""
    shutil.rmtree(dest, ignore_errors=True)


class LedgerService:
    """get 只读面＋export/switch/rollback 审计运维面（Req: F376）。

    store/home/operations 全注入；view_head＝诊断 provider（ledger_view
    lag 投影源）；clock 毫秒（审计 created_at 与清单时间戳共用）。
    """

    def __init__(self, store, home, operations, view_head=None, clock=None):
        self._store = store
        self._home = pathlib.Path(home)
        self._operations = operations
        self._view_head = view_head
        self._clock = clock or (lambda: int(time.time() * 1000))

    @property
    def _state(self):
        return self._home / "state"

    # ---- get（全角色只读）----

    def get(self, actor, role):
        proj = self._view_head() if self._view_head is not None else None
        return {"backend": BACKEND, "schema_version": SCHEMA_VERSION,
                "head": self._store.head,  # 缓存快照——零写零 tx
                "view_lag": proj if type(proj) is dict else None}

    # ---- export（root-only）----

    def export(self, actor, role, expected_head, out, operation_id):
        self._require_root(role)
        head = _norm_sha(expected_head, "expected_head")
        op_id = _norm_seg(operation_id, "operation_id")
        principal = _norm_seg(actor, "actor")
        out = _norm_path_str(out, "out")
        dest = pathlib.Path(out) / op_id
        resolved = dest.resolve()
        home_res = self._home.resolve()
        if resolved == home_res or home_res in resolved.parents:
            raise _invalid(f"dest 不得在 home 内或等于 home: {dest}")
        payload = {"out": out}
        hit = self._operations.replay(_ACTION_EXPORT, principal, op_id,
                                      payload, head)
        if hit is not None:
            return hit.result
        with _home_lock(self._home):
            if dest.exists():
                try:  # 恢复面拒绝同须映射；禁 _drop_dest——dest 内 bundle 是锚
                    return self._export_recover(principal, op_id, payload,
                                                head, dest)
                except CutoverError as exc:
                    raise _map_cutover(exc) from exc
                except StorageError as exc:
                    raise _map_storage(exc) from exc
                except OSError as exc:
                    raise _map_os(exc) from exc
            try:
                fresh = _fresh_at(self._home)
                try:
                    if fresh.head != head:
                        raise _Reject(_version_conflict(head, fresh.head))
                    probed = fresh.head
                finally:
                    fresh.close()
                return self._operations.execute(
                    action=_ACTION_EXPORT, principal_id=principal,
                    operation_id=op_id, payload=payload,
                    expected_version=head,
                    current_version=lambda: probed,
                    mutate=lambda: self._do_export(head, dest)).result
            except CutoverError as exc:
                _drop_dest(dest)
                raise _map_cutover(exc) from exc
            except _Reject as r:
                raise r.err from None
            except StorageError as exc:
                raise _map_storage(exc) from exc
            except OSError as exc:
                raise _map_os(exc) from exc

    def _do_export(self, head, dest):
        """execute 的 mutate（注入 store UoW 内运行——本线程已被守卫换
        装：git 子进程走 gitstore 旁路，盘面原语均非禁名）。备份先于派
        生：bundle 为唯一不可重建件，崩窗恢复以它为锚。"""
        dest.mkdir(parents=True)
        try:
            backup_home(self._home, dest / _BUNDLE_NAME)
            rep = export_home(self._home, out=dest)
        except CutoverError:
            _drop_dest(dest)
            raise
        manifest = self._export_manifest(head, rep)
        _write_json_private(dest / _MANIFEST_NAME, manifest)
        probe = _fresh_at(self._home)
        try:  # postcheck＋对账：导出期间 journal 前移＝导出面陈旧
            if (probe.head != head
                    or probe.tx_count != rep["journal"]["txs"]):
                _drop_dest(dest)
                raise _Reject(ApiError(
                    code="version_conflict",
                    message=f"postcheck 不等: expected={head} "
                            f"current={probe.head!r}/{probe.tx_count}"))
        finally:
            probe.close()
        return _export_result(dest, manifest)

    def _export_manifest(self, head, rep):
        return {"backend": BACKEND, "schema_version": SCHEMA_VERSION,
                "home": str(self._home), "head": head, "bundle": _BUNDLE_NAME,
                "journal": {"head": rep["journal"]["head"],
                            "txs": rep["journal"]["txs"]},
                "counts": {"messages": rep["messages"],
                           "events": rep["events"],
                           "tasks": rep["counts"]["tasks"]}}

    def _export_recover(self, principal, op_id, payload, head, dest):
        """dest 已在（禁二次 backup）：bundle 为锚——verify_bundle 对账
        head；派生件幂等重建（删件重跑＝修复，零新 backup）→清单刷新→
        采纳既有结果→补落账（经注入面——export 零互换，注入面恒权威）。"""
        bundle = dest / _BUNDLE_NAME
        if not bundle.is_file():
            raise CutoverError("export_recover_failed",
                               f"{bundle}: bundle 缺席——无采纳锚"
                               "（dest 已在禁重跑备件）")
        fresh = _fresh_at(self._home)
        try:
            try:
                b_head = fresh.verify_bundle(bundle).get(JOURNAL_REF)
            except StorageError as exc:
                raise CutoverError("export_recover_failed",
                                   f"{bundle}: bundle 校验未过: {exc}") from exc
            if b_head != head:
                raise ApiError(code="version_conflict",
                               message=f"bundle head {b_head} 与 expected_head"
                                       f" {head} 不符")
            if fresh.head != head:
                raise _version_conflict(head, fresh.head)
        finally:
            fresh.close()
        manifest = _read_json(dest / _MANIFEST_NAME)
        if isinstance(manifest, dict) and manifest.get("head") != head:
            raise CutoverError("export_recover_failed",
                               f"{dest / _MANIFEST_NAME}: 清单 head 与 bundle"
                               " 锚不符")
        rep = export_home(self._home, out=dest)  # 派生件幂等重建
        probe = _fresh_at(self._home)
        try:  # 恢复面同款 postcheck：重建期间 journal 前移＝面陈旧
            if (probe.head != head
                    or probe.tx_count != rep["journal"]["txs"]):
                raise ApiError(
                    code="version_conflict",
                    message=f"postcheck 不等: expected={head} "
                            f"current={probe.head!r}/{probe.tx_count}")
        finally:
            probe.close()
        manifest = self._export_manifest(head, rep)
        _write_json_private(dest / _MANIFEST_NAME, manifest)
        # execute 自在 UoW CM 外转译 _Reject——此处不再接壳
        return self._operations.execute(
            action=_ACTION_EXPORT, principal_id=principal,
            operation_id=op_id, payload=payload, expected_version=head,
            current_version=lambda: head,  # 锚已对账——闸即真值
            mutate=lambda: _export_result(dest, manifest)).result

    # ---- switch（root-only＋围栏）----

    def switch(self, actor, role, expected_head, new_home, operation_id):
        self._require_root(role)
        head = _norm_sha(expected_head, "expected_head")
        op_id = _norm_seg(operation_id, "operation_id")
        principal = _norm_seg(actor, "actor")
        new_home = _norm_path_str(new_home, "new_home")
        if pathlib.Path(new_home).resolve() == self._home.resolve():
            # Req: F378 自指拒——规范化后、replay 前：零 manifest/零 FS/
            # 零 operation（互换到自身＝无意义且破坏 swapped 迁移不变量）
            raise _invalid(f"new_home 不得与当前 home 自指: {new_home}")
        payload = {"new_home": new_home}
        hit = self._operations.replay(_ACTION_SWITCH, principal, op_id,
                                      payload, head)
        if hit is not None:
            return hit.result
        with _home_lock(self._home):
            try:
                with self._store.uow():  # 空围栏：业务写排队；零 tx
                    adopted = self._switch_recover(principal, op_id, payload,
                                                   head)
                    if adopted is not None:
                        return adopted
                    fresh = _fresh_at(self._home)
                    try:
                        if fresh.head != head:
                            raise _Reject(_version_conflict(head, fresh.head))
                    finally:
                        fresh.close()
                    report = switch(self._home, new_home)
                    return self._switch_settle(principal, op_id, payload,
                                               head, report["manifest"])
            except CutoverError as exc:
                raise _map_cutover(exc) from exc
            except _Reject as r:
                raise r.err from None
            except StorageError as exc:
                raise _map_storage(exc) from exc
            except OSError as exc:
                raise _map_os(exc) from exc

    def _switch_recover(self, principal, op_id, payload, head):
        """证据面（围栏内）：current home SWITCH_MANIFEST 锚合法＋journal
        重放可开才判互换完成。审计已在＝零写采纳（canonical 不符则回正
        常路径闸裁决）；锚相符＝崩窗（补落账＋重锚）；其余＝业务写/异代
        现场——None 走正常路径。"""
        manifest = _read_json(self._home / SWITCH_MANIFEST)
        if not isinstance(manifest, dict):
            return None
        anchors = _manifest_anchors(manifest)
        if anchors is None:
            return None
        fresh = _fresh_at(self._home)
        try:
            rec = fresh.get_operation(principal, _ACTION_SWITCH, op_id)
            if rec is not None:
                if rec.payload != _canonical(payload, head):
                    return None  # 非本单重放形态——闸裁决
                return rec.result  # 审计已落：零写采纳（结果恒定回放）
            if (fresh.head, fresh.tx_count) != anchors:
                return None  # journal 已前移＝业务写/异代——闸裁决
            return self._switch_settle(principal, op_id, payload, head,
                                       manifest)
        finally:
            fresh.close()

    def _switch_settle(self, principal, op_id, payload, head, manifest):
        """互换后收尾（围栏内）：审计落账＋重锚 rollback 清单——重锚只
        吸收本次审计 tx，后续业务 tx 照常触发防丢门。"""
        fresh = GitStore(self._state)  # 新 home 账本（互换后路径易主）
        try:
            tmp = OperationService(fresh, clock=self._clock)
            try:
                out = tmp.execute(
                    action=_ACTION_SWITCH, principal_id=principal,
                    operation_id=op_id, payload=payload,
                    expected_version=head,
                    # 版本闸虚位：expected_head 已在互换前对面探过；canonical
                    # 恒等要求 expected_version 入参一致（重放判据）。
                    current_version=lambda: head,
                    mutate=lambda: _switch_result(self._home, manifest))
            except ApiError as exc:  # execute 转译面裸 ApiError——围栏 CM
                raise _Reject(exc) from None  # 内禁 frozen 直穿，接壳外转
            _write_switch_manifest(self._home, fresh.head, fresh.tx_count)
            return out.result
        finally:
            fresh.close()

    # ---- rollback（root-only＋围栏）----

    def rollback(self, actor, role, expected_head, new_home, operation_id):
        self._require_root(role)
        head = _norm_sha(expected_head, "expected_head")
        op_id = _norm_seg(operation_id, "operation_id")
        principal = _norm_seg(actor, "actor")
        new_home = _norm_path_str(new_home, "new_home")
        payload = {"new_home": new_home}
        hit = self._operations.replay(_ACTION_ROLLBACK, principal, op_id,
                                      payload, head)
        if hit is not None:
            return hit.result
        with _home_lock(self._home):
            try:
                with self._store.uow():  # 空围栏：业务写排队；零 tx
                    adopted = self._rollback_recover(principal, op_id,
                                                     payload, head, new_home)
                    if adopted is not None:
                        return adopted
                    fresh = _fresh_at(self._home)
                    try:
                        if fresh.head != head:
                            raise _Reject(_version_conflict(head, fresh.head))
                    finally:
                        fresh.close()
                    rollback(self._home, new_home)  # 防丢门在原语内
                    manifest = _read_json(pathlib.Path(new_home)
                                          / SWITCH_MANIFEST)
                    result = _rollback_result(
                        self._home, pathlib.Path(new_home),
                        manifest if isinstance(manifest, dict) else {})
                    return self._settle(principal, op_id, payload, head,
                                        _ACTION_ROLLBACK, result)
            except CutoverError as exc:
                raise _map_cutover(exc) from exc
            except _Reject as r:
                raise r.err from None
            except StorageError as exc:
                raise _map_storage(exc) from exc
            except OSError as exc:
                raise _map_os(exc) from exc

    def _rollback_recover(self, principal, op_id, payload, head, new_home):
        """证据面（围栏内）：current 无清单＋new_home 有清单（锚合法、
        与 new_home journal 相符、expected_head＝锚 head）＝rollback 互
        换已完成——采纳＋补落账。shortcut: switch 半备崩窗（清单已落、
        互换未行）与本现场 FS/journal 同形，无 op_id 锚可辨——同代同头
        重试 rollback 会误采纳（与 switch 跨代重执行同源边界，F376.md
        明示）。"""
        if (self._home / SWITCH_MANIFEST).exists():
            return None
        manifest = _read_json(pathlib.Path(new_home) / SWITCH_MANIFEST)
        if not isinstance(manifest, dict):
            return None
        anchors = _manifest_anchors(manifest)
        if anchors is None or head != anchors[0]:
            return None  # expected_head≠清单锚＝非本单崩窗——闸裁决
        nh = _fresh_at(new_home)
        try:
            if (nh.head, nh.tx_count) != anchors:
                return None  # 换出面 journal 已前移——闸裁决
        finally:
            nh.close()
        result = _rollback_result(self._home, pathlib.Path(new_home), manifest)
        return self._settle(principal, op_id, payload, head, _ACTION_ROLLBACK,
                            result)

    def _settle(self, principal, op_id, payload, head, action, result):
        """互换后落账（围栏内）：新 GitStore(home/state) 包临时
        OperationService——rollback 互换后该路径即还原旧账本；禁注入旧
        store 直写（实例隔离保持单一纪律）。"""
        fresh = GitStore(self._state)
        try:
            tmp = OperationService(fresh, clock=self._clock)
            try:
                return tmp.execute(
                    action=action, principal_id=principal,
                    operation_id=op_id, payload=payload,
                    expected_version=head,
                    current_version=lambda: head,  # 闸虚位——同 canonical 判据
                    mutate=lambda: result).result
            except ApiError as exc:  # 围栏 CM 内禁 frozen ApiError 直穿
                raise _Reject(exc) from None
        finally:
            fresh.close()

    # ---- 公共件 ----

    def _require_root(self, role):
        if role != "root":
            raise ApiError(code="unauthorized", message="仅 root 可执行")


def _version_conflict(expected, current):
    return ApiError(code="version_conflict",
                    message=f"expected_head 不等: expected={expected} "
                            f"current={current!r}")
