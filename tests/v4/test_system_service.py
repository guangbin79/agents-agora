"""Req: F377 — P3-11 SystemConfig/v4-system-config 固定族/SystemService 测试（TDD 先红后绿）。

模型：SystemConfig 恰五字段（id/type/version/enforce/updated_at_ms）、
type 恒 system、id 恒 system、enforce 严格 bool、version/updated_at_ms
int bool 拒、无 created_at_ms/deleted/tombstone。
store：objects/v4-system-config/<bucket>/system/<v>.json 固定 id 族——
store 派号、路径族（kind=v4_system_config）、reopen 版本接续、overlay
deepcopy、毒写入拒零 corruption、读侧闸 StorageError、方法面仅
put_system_config_v4/get_system_config_v4（无 _all/_at_version/delete）。
service：status() 固定 16 键白名单零参零写零 operation（可直作 transport
status_provider）；api_version←agorad.api.API_VERSION；
config_version/enforce/dormant_repos/view_lag 服务自产；provider 键缺供
None 禁伪造、缺键 .get 容错、未知键不透传；provider 运行时配置折
{value,source,restart_required} 三键；enforce={value,source,
restart_required:false,version} 同 config_version 计数器，source 缺记录
default/落账 system_set_enforce，缺记录不合成时间戳；view_lag 仅
type(...) is dict 才透传禁伪造 0；set_enforce 仅 root 外层拒零 operation、
on 严格 bool、CAS ev 恒必填、同值（含缺记录 set false）零写零 bump 仅
审计、异值 v+1 updated_at=now、mutate 内 _Fail 壳重读漂移回滚零账、同 op
重放首结果；Doctor 只透传 system_status（doctor["system"]==status() 且
compose 零写）；dormant_repos 仅 dormant=true 仓出现（与 RepoService 同
源）；零生产接线（catalog 无 system_set_enforce、compose 不装配）、
model/application __init__ 零登记。
"""
import dataclasses
import json
import unittest

import agorad.application
import agorad.model
from agorad.api import API_VERSION, ApiError
from agorad.application.operation import OperationService
from agorad.application.read_model import Doctor
from agorad.application.repo import RepoService
from agorad.application.system import SystemService, data_to_system, system_to_data
from agorad.gitstore import GitStore, NoActiveUnitOfWork, StorageError
from agorad.model.system import SYSTEM_ID, SYSTEM_TYPE, SystemConfig
from tests import v3_harness as harness

NOW = 1_700_000_000_000

STATUS_KEYS = {"health", "api_version", "catalog_version", "config_version",
               "enforce", "quota", "effective_config", "verify_profiles",
               "verify_hygiene_findings", "view_lag", "dormant_repos",
               "models", "storage", "env_orphans", "env_activity",
               "ghost_summary"}
PROVIDER_KEYS = ("health", "quota", "effective_config", "verify_profiles",
                 "verify_hygiene_findings", "models", "storage",
                 "env_orphans", "env_activity", "ghost_summary")


def _cfg(**kw):
    fields = {"id": SYSTEM_ID, "type": SYSTEM_TYPE, "enforce": False,
              "version": 0, "updated_at_ms": 1}
    fields.update(kw)
    return SystemConfig(**fields)


def _cfg_dict(**kw):
    d = {"id": "system", "type": "system", "enforce": False, "version": 0,
         "updated_at_ms": 1}
    d.update(kw)
    return d


def _v4_paths(state_path):
    paths = harness.GitJournalObserver(state_path).paths()
    return sorted(p for p in paths
                  if p.startswith("objects/v4-system-config/"))


class _ZeroTasks:
    """doctor compose 空投喂 fake：list 恒空页（doctor 等价性只看 system
    键透传；零写断言走真 store tx 计数）。"""

    def list(self, *a, **k):
        return {"items": [], "next_page_token": None}


class TestSystemModel(unittest.TestCase):
    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def test_five_fields_frozen_type_id_fixed(self):  # Req: F377
        self.assertTrue(SystemConfig.__dataclass_params__.frozen)
        self.assertEqual(
            [f.name for f in dataclasses.fields(SystemConfig)],
            ["id", "type", "version", "enforce", "updated_at_ms"])
        c = _cfg(enforce=True, version=3)
        self.assertEqual((c.id, c.type, c.enforce, c.version),
                         ("system", "system", True, 3))
        self.assertEqual((SYSTEM_TYPE, SYSTEM_ID), ("system", "system"))
        with self.assertRaises(AttributeError):
            c.enforce = False  # frozen 不可变

    def test_scalar_invariants_bool_int_gates(self):  # Req: F377
        bads = [("type", "system_config"), ("type", 5),
                ("id", "sys"), ("id", "systemx"), ("id", 5),
                ("enforce", 0), ("enforce", 1), ("enforce", "false"),
                ("enforce", None),
                ("version", True), ("version", -1), ("version", 1.0),
                ("updated_at_ms", True), ("updated_at_ms", "1"),
                ("updated_at_ms", 1.5)]
        for field, bad in bads:
            with self.subTest(field=field, bad=bad):
                self._code(lambda f=field, b=bad: _cfg(**{f: b}),
                           "invalid_argument")
        self.assertEqual(_cfg(version=0).version, 0)  # 0＝待 store 分派

    def test_data_roundtrip(self):  # Req: F377 — 模型→dict→模型
        d = system_to_data(_cfg(enforce=True, version=9))
        self.assertEqual(d["version"], 0)  # 恒 0＝待 store 派号
        self.assertEqual(set(system_to_data(_cfg())),
                         {"id", "type", "version", "enforce",
                          "updated_at_ms"})  # 无 created_at/deleted
        self.assertEqual(data_to_system(d), _cfg(enforce=True))


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.now = NOW
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.provider = {}
        self.system = SystemService(self.store, self.ops,
                                    lambda: dict(self.provider),
                                    clock=lambda: self.now)
        with self.store.uow():
            for pid, role in (("pr-w1", "worker"), ("pr-d1", "dispatcher"),
                              ("pr-root", "root")):
                self.store.put_principal(pid, role)

    def reopen(self) -> GitStore:
        return GitStore(self.home.state)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _no_op(self, actor, action, op):
        self.assertIsNone(self.store.get_operation(actor, action, op),
                          f"零 operation 违例: {action}/{op}")

    def _put_cfg(self, **kw):
        with self.store.uow():
            return self.store.put_system_config_v4(_cfg_dict(**kw))

    def _set_enforce(self, on, ev, op="op-1", actor="pr-root", role="root"):
        return self.system.set_enforce(actor, role, on,
                                       expected_version=ev,
                                       operation_id=op)


class TestSystemStore(_Base):
    def test_put_allocates_versions_input_untouched(self):  # Req: F377
        with self.assertRaises(NoActiveUnitOfWork):
            self.store.put_system_config_v4(_cfg_dict())
        d = _cfg_dict(enforce=True)
        with self.store.uow():
            out = self.store.put_system_config_v4(d)
        self.assertEqual(out["version"], 1)  # store 派正 int 版本
        self.assertEqual(d["version"], 0)  # 输入 dict 不被改写
        with self.store.uow():
            self.assertEqual(self.store.put_system_config_v4(
                _cfg_dict(enforce=False))["version"], 2)
        self.assertFalse(self.store.get_system_config_v4()["enforce"])

    def test_object_path_family_and_header(self):  # Req: F377 — 固定
        # id 族：objects/v4-system-config/<bucket>/system/<v>.json
        self._put_cfg(enforce=True)
        paths = _v4_paths(self.home.state)
        self.assertEqual(len(paths), 1)
        self.assertRegex(
            paths[0],
            r"^objects/v4-system-config/[0-9a-f]{2}/[0-9a-f]{2}/"
            r"system/[0-9]{20}\.json$")
        obs = harness.GitJournalObserver(self.home.state)
        blob = json.loads(obs.blob(obs.paths()[paths[0]]).decode())
        self.assertEqual((blob["kind"], blob["id"], blob["data"]["id"],
                          blob["data"]["version"], blob["data"]["enforce"]),
                         ("v4_system_config", "system", "system", 1, True))

    def test_get_latest_and_reopen_version_continues(self):  # Req: F377
        self.assertIsNone(self.store.get_system_config_v4())  # 缺席 None
        self._put_cfg(enforce=True)
        self._put_cfg(enforce=False)
        self.assertEqual(self.store.get_system_config_v4()["version"], 2)
        fresh = self.reopen()
        got = fresh.get_system_config_v4()
        self.assertEqual((got["version"], got["enforce"]), (2, False))
        with fresh.uow():  # 重开后版本接续不重号（全生命周期单调）
            self.assertEqual(fresh.put_system_config_v4(
                _cfg_dict(enforce=True))["version"], 3)

    def test_overlay_and_deep_copy(self):  # Req: F377
        self._put_cfg()
        stored_ms = self.store.get_system_config_v4()["updated_at_ms"]
        with self.store.uow():
            row = self.store.put_system_config_v4(_cfg_dict(enforce=True))
            row["enforce"] = False  # 改返回值不穿内里
        self.assertTrue(self.store.get_system_config_v4()["enforce"])
        got = self.store.get_system_config_v4()
        got["updated_at_ms"] = 99
        self.assertEqual(self.store.get_system_config_v4()["updated_at_ms"],
                         stored_ms)  # 读侧深拷贝隔离

    def test_rejects_poison_writes_without_corruption(self):  # Req: F377
        bads = [dict(_cfg_dict(), extra=1),  # 未知键
                {k: v for k, v in _cfg_dict().items() if k != "enforce"},
                _cfg_dict(type="system_config"),
                _cfg_dict(id="sys"), _cfg_dict(id="systemx"),
                _cfg_dict(enforce=1), _cfg_dict(enforce="false"),
                _cfg_dict(version=True),
                _cfg_dict(version=1),  # put 恒 version=0 待派号
                _cfg_dict(updated_at_ms=True), _cfg_dict(updated_at_ms=1.5)]
        for bad in bads:
            with (self.subTest(bad=str(sorted(bad))[:60]),
                  self.assertRaises(StorageError), self.store.uow()):
                self.store.put_system_config_v4(bad)
        self.assertEqual(_v4_paths(self.home.state), [])  # 零对象入账
        fresh = self.reopen()  # 重开零 corruption
        self.assertIsNone(fresh.get_system_config_v4())

    def test_read_side_gate(self):  # Req: F377 — 播种毒行读侧拒
        self._put_cfg(enforce=True)
        poisoned = dict(self.store.get_system_config_v4(), enforce="false")
        snap = dict(self.store._snap)
        snap["v4_system_config"] = {1: poisoned}  # 白箱播种（绕 put 闸）
        self.store._snap = snap
        with self.assertRaises(StorageError):
            self.store.get_system_config_v4()

    def test_method_surface_exact_no_delete(self):  # Req: F377 — 方法面
        # 仅 put/get，无 _all/_at_version/delete 面
        sys_methods = sorted(n for n in vars(GitStore)
                             if "system" in n and not n.startswith("_"))
        self.assertEqual(sys_methods,
                         ["get_system_config_v4", "put_system_config_v4"])
        for name in ("delete_system_config_v4", "system_config_v4_all",
                     "system_config_v4_at_version"):
            self.assertFalse(hasattr(self.store, name), name)


class TestSystemServiceStatus(_Base):
    def test_status_exact_16_keys_default_shape(self):  # Req: F377
        out = self.system.status()
        self.assertEqual(set(out), STATUS_KEYS)  # 固定 16 键白名单
        self.assertEqual(out["api_version"], API_VERSION)
        self.assertEqual(out["config_version"], 0)  # 缺记录 v0
        self.assertEqual(
            out["enforce"],
            {"value": False, "source": "default", "restart_required": False,
             "version": 0})  # 缺记录 default source，不合成时间戳
        for k in PROVIDER_KEYS:
            self.assertIsNone(out[k], k)  # 缺供 None 禁伪造
        self.assertIsNone(out["catalog_version"])
        self.assertIsNone(out["view_lag"])
        self.assertEqual(out["dormant_repos"], [])

    def test_provider_values_folded_three_keys(self):  # Req: F377 — 运行时
        # 配置折 {value,source,restart_required} 三键；catalog_version
        # 原值；未知键/毒键不透传
        self.provider.update({
            "health": {"ok": True}, "quota": {"tasks": 10},
            "effective_config": {"backend": "git"},
            "verify_profiles": {"count": 0}, "models": ["m1"],
            "storage": {"backend": "git"}, "env_orphans": [],
            "env_activity": {"tk-1": 1.0}, "ghost_summary": {"n": 0},
            "verify_hygiene_findings": [], "catalog_version":
            "cv-2026.12.15",
            "view_lag": {"commits": 2, "seconds": 5},
            "secret_poison": "x", "credential_sha256": "d" * 64,
            "root_token": "t"})
        out = self.system.status()
        for k in PROVIDER_KEYS:
            self.assertEqual(out[k],
                             {"value": self.provider[k],
                              "source": "provider",
                              "restart_required": False}, k)  # 恰三键
        self.assertEqual(out["catalog_version"], "cv-2026.12.15")  # 原值
        self.assertEqual(out["view_lag"], {"commits": 2, "seconds": 5})
        for poison in ("secret_poison", "credential_sha256", "root_token"):
            self.assertNotIn(poison, out)  # 毒键负测不出现在输出

    def test_provider_missing_and_malformed_tolerated(self):  # Req: F377
        self.provider.update({"quota": None, "models": "x",
                              "view_lag": "lag"})
        out = self.system.status()
        self.assertIsNone(out["quota"])  # 显式 None＝缺供禁伪造
        self.assertEqual(out["models"],
                         {"value": "x", "source": "provider",
                          "restart_required": False})  # 值不深究原样折
        self.assertIsNone(out["view_lag"])  # 非 dict→None 禁伪造 0
        self.assertIsNone(out["health"])  # 缺席键 .get 容错→None
        self.assertEqual(SystemService(self.store, self.ops,
                                       dict(self.provider)).status(),
                         self.system.status())  # dict 直供同形
        out = SystemService(self.store, self.ops, None).status()
        self.assertIsNone(out["storage"])  # provider 缺席全 None 容错

    def test_status_repeat_read_zero_write_zero_tx(self):  # Req: F377
        self._set_enforce(True, 0)
        self._put_cfg(enforce=False)
        obs = harness.GitJournalObserver(self.home.state)
        head, n_tx = obs.head(), len(obs.txs())
        first = self.system.status()
        second = self.system.status()  # 重复读一致
        self.assertEqual((obs.head(), len(obs.txs())), (head, n_tx))
        self.assertEqual(first, second)

    def test_status_reflects_enforce_record(self):  # Req: F377 — 计数器
        self._set_enforce(True, 0, op="op-1")
        out = self.system.status()
        self.assertEqual(out["config_version"], 1)
        self.assertEqual(
            out["enforce"],
            {"value": True, "source": "system_set_enforce",
             "restart_required": False, "version": 1})  # 同计数器
        self.assertNotIn("updated_at_ms", out["enforce"])  # 不合成时间戳

    def test_dormant_repos_same_source_visibility(self):  # Req: F377
        repos = RepoService(self.store, self.ops, clock=lambda: self.now)
        repos.set_dormant("pr-root", "root", "/repos/a", True,
                          expected_version=0, operation_id="op-1")
        repos.set_dormant("pr-root", "root", "/repos/b", False,
                          expected_version=0, operation_id="op-2")
        self.assertEqual(self.system.status()["dormant_repos"],
                         ["/repos/a"])  # 仅 dormant=true 仓出现


class TestSystemServiceEnforce(_Base):
    def test_argument_gates_zero_operation(self):  # Req: F377
        for bad in (1, 0, "true", None):
            with self.subTest(on=bad):
                self._code(lambda b=bad: self.system.set_enforce(
                    "pr-root", "root", b, expected_version=0,
                    operation_id="op-on"), "invalid_argument")
                self._no_op("pr-root", "system_set_enforce", "op-on")
        for ev in (None, True, False, "0", 1.0):
            with self.subTest(ev=ev):
                self._code(lambda e=ev: self.system.set_enforce(
                    "pr-root", "root", True, expected_version=e,
                    operation_id="op-ev"), "invalid_argument")
                self._no_op("pr-root", "system_set_enforce", "op-ev")
        for bad in ("", "a:b", 5, None):
            with self.subTest(opid=bad):
                self._code(lambda b=bad: self.system.set_enforce(
                    "pr-root", "root", True, expected_version=0,
                    operation_id=b), "invalid_argument")
        self._code(lambda: self.system.set_enforce(
            "", "root", True, expected_version=0,
            operation_id="op-actor"), "invalid_argument")  # actor 空拒
        self._code(lambda: self.system.set_enforce(
            "pr-root", "nobody", True, expected_version=0,
            operation_id="op-role"), "invalid_argument")
        self._no_op("pr-root", "system_set_enforce", "op-role")

    def test_root_only_outer_reject_zero_operation(self):  # Req: F377
        for actor, role in (("pr-d1", "dispatcher"), ("pr-w1", "worker")):
            with self.subTest(actor=actor):
                self._code(lambda a=actor, r=role: self.system.set_enforce(
                    a, r, True, expected_version=0, operation_id="op-x"),
                    "unauthorized")
                self._no_op(actor, "system_set_enforce", "op-x")
        self.assertIsNone(self.store.get_system_config_v4())  # 零写

    def test_cas_gates(self):  # Req: F377
        self._code(lambda: self._set_enforce(True, 1),  # 缺记录有效 0
                   "version_conflict")
        self._no_op("pr-root", "system_set_enforce", "op-1")
        self.assertEqual(_v4_paths(self.home.state), [])  # 冲突零账
        self._set_enforce(True, 0)
        self._code(lambda: self._set_enforce(False, 0, op="op-2"),
                   "version_conflict")  # 在案 v1：ev=0 拒
        self._no_op("pr-root", "system_set_enforce", "op-2")
        self.assertEqual(len(_v4_paths(self.home.state)), 1)  # 零新对象

    def test_set_happy_four_key_projection(self):  # Req: F377
        out = self._set_enforce(True, 0)
        self.assertEqual(set(out),
                         {"id", "type", "enforce", "version"})  # 四键投影
        self.assertEqual((out["id"], out["type"], out["enforce"],
                          out["version"]), ("system", "system", True, 1))
        got = self.store.get_system_config_v4()
        self.assertEqual((got["enforce"], got["version"],
                          got["updated_at_ms"]), (True, 1, NOW))
        self.now = NOW + 5
        out = self._set_enforce(False, 1, op="op-2")  # 异值 bump
        self.assertEqual((out["enforce"], out["version"]), (False, 2))
        got = self.store.get_system_config_v4()
        self.assertEqual(got["updated_at_ms"], NOW + 5)  # updated_at=now
        self.assertIsNotNone(self.store.get_operation(
            "pr-root", "system_set_enforce", "op-1"))  # 审计入账

    def test_same_value_and_missing_false_zero_write_audit(self):  # F377
        out = self._set_enforce(False, 0)  # 缺记录 set false＝零写
        self.assertEqual((out["enforce"], out["version"]), (False, 0))
        self.assertIsNone(self.store.get_system_config_v4())  # 零记录
        self.assertIsNotNone(self.store.get_operation(
            "pr-root", "system_set_enforce", "op-1"))  # 仅审计落账
        self.assertEqual(_v4_paths(self.home.state), [])  # 零对象
        self._set_enforce(True, 0, op="op-2")
        self.now = NOW + 5
        out = self._set_enforce(True, 1, op="op-3")  # 同值零写零 bump
        self.assertEqual((out["enforce"], out["version"]), (True, 1))
        got = self.store.get_system_config_v4()
        self.assertEqual((got["version"], got["updated_at_ms"]),
                         (1, NOW))  # updated_at 不动
        self.assertIsNotNone(self.store.get_operation(
            "pr-root", "system_set_enforce", "op-3"))  # 审计照常
        self.assertEqual(len(_v4_paths(self.home.state)), 1)  # 零新版本

    def test_replay_first_result(self):  # Req: F377
        first = self._set_enforce(True, 0)
        again = self._set_enforce(True, 0)  # 同 op 重放
        self.assertEqual(again, first)  # 首结果
        self.assertEqual(self.store.get_system_config_v4()["version"], 1)
        self.assertEqual(len(_v4_paths(self.home.state)), 1)  # 零新版本

    def test_uow_drift_rollback(self):  # Req: F377
        self._set_enforce(True, 0, op="op-0")
        calls = {"n": 0}
        real = self.store.get_system_config_v4

        def flaky():  # CAS 窗报缺记录、mutate 内重读见在案——漂移窗
            calls["n"] += 1
            return None if calls["n"] == 1 else real()

        self.store.get_system_config_v4 = flaky
        self._code(lambda: self._set_enforce(False, 0, op="op-1"),
                   "version_conflict")
        self.store.get_system_config_v4 = real
        self._no_op("pr-root", "system_set_enforce", "op-1")  # 回滚零账
        got = self.store.get_system_config_v4()
        self.assertEqual((got["version"], got["enforce"]), (1, True))
        self.assertEqual(len(_v4_paths(self.home.state)), 1)  # 零新对象


class TestDoctorEquivalenceAndBoundaries(_Base):
    def test_doctor_passthrough_zero_write(self):  # Req: F377 — Doctor 只
        # 透传 system_status：doctor["system"]==status() 且 compose 零写
        self.provider.update({"health": {"ok": True},
                              "view_lag": {"commits": 1}})
        self._set_enforce(True, 0)
        obs = harness.GitJournalObserver(self.home.state)
        head, n_tx = obs.head(), len(obs.txs())
        out = Doctor.compose(_ZeroTasks(), _ZeroTasks(),
                             self.system.status, "pr-root", "root")
        self.assertEqual(out["system"], self.system.status())
        self.assertEqual((obs.head(), len(obs.txs())), (head, n_tx))

    def test_service_surface_exact(self):  # Req: F377 — 恰两公开方法
        self.assertEqual(
            sorted(n for n in vars(SystemService) if not n.startswith("_")),
            ["set_enforce", "status"])

    def test_no_production_wiring(self):  # Req: F377 — 不接生产
        import agorad.transport.http_v4 as t4
        from agorad import compose
        from agorad.api import catalog
        specs = []

        def _collect(v):
            if isinstance(v, catalog.ActionSpec):
                specs.append(v)
            elif isinstance(v, (list, tuple)):
                for x in v:
                    _collect(x)

        for name in dir(t4):
            _collect(getattr(t4, name))
        self.assertTrue(specs)  # 传输面动作表在案
        self.assertNotIn(True, [s.resource == "system"
                                and s.action != "status" for s in specs],
                         "system 仅既有 status 读动作——set_enforce 不接生产")
        self.assertNotIn("SystemService", vars(compose))  # compose 不装配

    def test_not_registered_in_inits(self):  # Req: F377
        self.assertNotIn("SystemConfig", vars(agorad.model))
        self.assertNotIn("SYSTEM_TYPE", vars(agorad.model))
        self.assertNotIn("SystemService", vars(agorad.application))
        self.assertNotIn("system_to_data", vars(agorad.application))


if __name__ == "__main__":
    unittest.main()
