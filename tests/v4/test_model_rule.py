"""Req: F432 — 模型规则测试：装载/落定/工作流接线/system.status 报出面。

A1 首次派发与重派（recovery）落定模型＝配置缺省项，注入新规则后＝新值；
A2 缺文件＝代码现值（DEFAULT_RULE）；A3 system.status 经
effective_config.model_rule 报规则、可用名单取自桩 oc、不可达缺供 None、
provider 在供原值优先；装载坏文件 fail-fast。install.sh 种子生成与已有
不覆盖由 tests/test_install.sh 承接（A5）。
"""
import json
import unittest

from agorad.access.model_rule import DEFAULT_RULE, load, resolve
from agorad.access.oc import OcUnavailable
from agorad.application import OperationService
from agorad.application.system import SystemService
from agorad.application.task import TaskService
from agorad.compose_v4 import V4Stack
from agorad.gitstore import GitStore
from agorad.model import worker_principal_for_task
from agorad.workflows import WorkflowRegistry
from agorad.workflows.dispatch import DISPATCH_BOOT, DispatchWorkflow
from agorad.workflows.recovery import RecoveryWorkflow
from tests import v3_harness as harness

NOW = 1_700_000_000_000
WORKER = "pr-worker-ag-t1"
OLD = "sess-old"


class FakeGitx:
    def __init__(self):
        self.calls = []

    def build_env(self, project_dir, tid, branch=None):
        self.calls.append(("build_env", project_dir, tid))
        return f"/envs/{tid}-env"

    def head(self, env):
        return "9" * 40


class FakeSessions:
    def __init__(self):
        self.calls = []
        self.alive_map = {}

    def create(self, env, boot, model, harness):
        self.calls.append(("create", env, boot, model, harness))
        return f"sess-{len(self.calls)}"

    def alive(self, sid):
        return self.alive_map.get(sid, True)


class FakeIdentity:
    """dispatch/recovery 两面共用的最小 identity 鸭子面。"""

    def __init__(self):
        self.current = {}

    class _View:
        def __init__(self, pointer):
            self.pointer_file = pointer

    def current_session(self, principal_id):
        return self.current.get(principal_id)

    def create_worker_identity(self, task_id, session_id):
        return self._View(f"/ptr/{task_id}/{session_id}.pointer")

    def bind_pointer(self, principal_id, session_id, pointer_file):
        self.current[principal_id] = session_id
        return {"bound": True}

    def redispatch_worker_identity(self, task_id, new_session_id):
        self.current[worker_principal_for_task(task_id)] = new_session_id
        return {"credential": self._View(
                    f"/ptr/{task_id}/{new_session_id}.pointer"),
                "binding": {"session_id": new_session_id, "active": True}}


class FakeNotify:
    def __init__(self):
        self.calls = []

    def __call__(self, task_id, session_id):
        self.calls.append(("wake", task_id, session_id))


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW)
        self.sessions = FakeSessions()
        self.identity, self.notify = FakeIdentity(), FakeNotify()
        with self.store.uow():
            for pid, role in (("pr-root", "root"), (WORKER, "worker")):
                self.store.put_principal(pid, role)

    def new_task(self, tid="ag-t1", state="todo", **extra):
        d = {"id": tid, "version": 0, "state": state, "title": "t",
             "goal": "g", "owner_principal_id": "pr-root",
             "project_dir": str(self.home.path),
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        if state == "running":
            d["assignee_principal_id"] = WORKER
        d.update(extra)
        with self.store.uow():
            self.store.put_task_v4(d)
        return self.tasks.get("pr-root", "root", tid)


class TestLoaderAndResolve(unittest.TestCase):  # A2＋坏文件 fail-fast
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)

    def test_missing_file_yields_code_defaults(self):
        rule = load(self.home.path)
        self.assertEqual(rule, DEFAULT_RULE)
        self.assertIsNot(rule, DEFAULT_RULE)  # 深拷贝：改写不污染常量
        self.home.path.joinpath(".agora").mkdir(exist_ok=True)
        p = self.home.path.joinpath(".agora", "model-rule.json")
        sel = json.loads(json.dumps(DEFAULT_RULE))["selection"]
        no_oc = {"selection": {"dsh": sel["dsh"]}, "providers": {}}
        no_complex = {"selection": {"opencode": sel["opencode"].copy(),
                                    "dsh": sel["dsh"]},
                      "providers": {}}
        del no_complex["selection"]["opencode"]["complex"]
        bad_shape = json.loads(json.dumps(DEFAULT_RULE))
        bad_shape["selection"]["opencode"]["default"] = "no-slash"
        for bad in ("{not json", '{"selection": "x"}', '{"selection": {}}',
                    json.dumps(no_oc), json.dumps(no_complex),
                    json.dumps(bad_shape)):
            p.write_text(bad, encoding="utf-8")
            with self.assertRaises(ValueError):  # 坏文件 fail-fast（F-1 轮）
                load(self.home.path)

    def test_resolve_shared_function(self):
        rule = DEFAULT_RULE
        self.assertEqual(resolve("prov/m", "opencode", rule), "prov/m")
        self.assertEqual(resolve(None, None, rule),
                         "zai-coding-plan/glm-5.3-flash")
        self.assertEqual(resolve(None, "opencode", rule),
                         "zai-coding-plan/glm-5.3-flash")
        self.assertIsNone(resolve(None, "dsh", rule))  # 容器缺省归适配器
        self.assertIsNone(resolve(None, "pi", rule))
        self.assertIsNone(resolve(None, "opencode", None))  # 未装配零改动


class TestDispatchAndRecovery(_Base):  # A1：首派与重派落定缺省档
    def dispatch(self, tid="ag-t1"):
        wf = DispatchWorkflow(
            WorkflowRegistry(self.store, clock=lambda: NOW),
            self.tasks, self.ops, gitx=FakeGitx(), sessions=self.sessions,
            identity=self.identity, notify=self.notify,
            model_rule=self.rule, clock=lambda: NOW)
        return wf.start(tid, "pr-root", "root", 1, f"op-{tid}")

    def recovery(self, tid="ag-t1"):
        wf = RecoveryWorkflow(
            WorkflowRegistry(self.store, clock=lambda: NOW),
            self.tasks, self.ops, gitx=FakeGitx(),
            sessions=self.sessions, identity=self.identity,
            notify=self.notify, model_rule=self.rule, clock=lambda: NOW)
        ver = self.tasks.get("pr-root", "root", tid).version
        return wf.recover(tid, "confirmed_dead", ver, f"op-rec-{tid}")

    def setUp_rule(self, rule):
        self.rule = rule
        self.identity = FakeIdentity()
        self.sessions = FakeSessions()

    def test_first_dispatch_resolves_rule_default(self):
        self.setUp_rule(DEFAULT_RULE)
        self.new_task()
        self.dispatch()
        self.assertEqual(self.sessions.calls[0],
                         ("create", "/envs/ag-t1-env", DISPATCH_BOOT,
                          "zai-coding-plan/glm-5.3-flash", "opencode"))
        # 显式 model 透传；容器宿主（dsh）不落定＝适配器兜底（本单不消费）
        self.setUp_rule(DEFAULT_RULE)
        self.new_task(tid="ag-e1", model="prov/m")
        self.new_task(tid="ag-e2", harness="dsh")
        self.dispatch("ag-e1")
        self.dispatch("ag-e2")
        self.assertEqual(self.sessions.calls[0][3], "prov/m")
        self.assertIsNone(self.sessions.calls[1][3])

    def test_redispatch_resolves_rule_default_and_new_value(self):
        self.setUp_rule(DEFAULT_RULE)
        self.new_task(state="running")
        self.identity.current[WORKER] = OLD
        self.sessions.alive_map[OLD] = False
        self.recovery()
        self.assertEqual(self.sessions.calls[0][3],
                         "zai-coding-plan/glm-5.3-flash")  # 重派同规
        rule = json.loads(json.dumps(DEFAULT_RULE))
        rule["selection"]["opencode"]["default"] = "new/prov"
        self.setUp_rule(rule)
        self.identity.current[WORKER] = OLD
        self.sessions.alive_map[OLD] = False
        self.new_task(tid="ag-t2", state="running")
        self.recovery("ag-t2")
        self.assertEqual(self.sessions.calls[0][3], "new/prov")  # 改后＝新值


class _Face:
    """oc 鸭子面：models() 可桩化（A3 可用名单面）。"""

    def __init__(self, models="list"):
        self._models = models

    def models(self):
        if self._models is None:
            raise OcUnavailable("unreachable")
        if self._models == "drift":  # B-F2 形状漂移替身
            raise AttributeError("'str' object has no attribute 'get'")
        return self._models


class _Host:
    def verify_env(self, task_id, effect_id=None, **kw):
        return "passed"


class TestComposeAndStatus(_Base):  # 组装根装载＋system.status 报出面（A3）
    def stack(self, face=None):
        return V4Stack(self.home.path, host=_Host(),
                       oc=face if face is not None else _Face([]),
                       clock=lambda: NOW)

    def test_stack_loads_and_wires_rule(self):
        s = self.stack()
        self.assertEqual(s.model_rule, DEFAULT_RULE)
        self.assertIs(s.dispatch._model_rule, s.model_rule)
        self.assertIs(s.recovery._model_rule, s.model_rule)
        status = s.system_service.status()
        self.assertEqual(
            status["effective_config"],
            {"value": {"model_rule": DEFAULT_RULE},
             "source": "model_rule", "restart_required": True})
        self.assertEqual(status["models"],
                         {"value": [], "source": "provider",
                          "restart_required": False})
        # A1 改配置后＝新值（新栈重读操作者文件）
        self.home.path.joinpath(".agora").mkdir(exist_ok=True)
        rule = json.loads(json.dumps(DEFAULT_RULE))
        rule["selection"]["opencode"]["default"] = "new/prov"
        self.home.path.joinpath(".agora", "model-rule.json").write_text(
            json.dumps(rule), encoding="utf-8")
        self.assertEqual(self.stack().model_rule["selection"]["opencode"]
                         ["default"], "new/prov")
        # oc 不可达/形状漂移＝缺供禁伪造（F-2 轮：捕获宽度放宽）
        self.assertIsNone(self.stack(_Face(None)).system_service
                          .status()["models"])
        self.assertIsNone(self.stack(_Face("drift")).system_service
                          .status()["models"])

    def test_provider_raw_still_wins(self):
        svc = SystemService(self.store, self.ops,
                            {"effective_config": {"k": "v"},
                             "models": ["raw/m"]}, clock=lambda: NOW,
                            model_rule=DEFAULT_RULE,
                            models_provider=lambda: ["oc/m"])
        s = svc.status()
        self.assertEqual(s["effective_config"],
                         {"value": {"k": "v"}, "source": "provider",
                          "restart_required": False})
        self.assertEqual(s["models"],
                         {"value": ["raw/m"], "source": "provider",
                          "restart_required": False})


if __name__ == "__main__":
    unittest.main()
