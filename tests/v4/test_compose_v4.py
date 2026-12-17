"""Req: F379 — V4Stack 生产装配栈组合根测试。

全属性装配（恰 25 属性）＋实例共享（同一 identity/sessions 适配器进
七处；Timer/Approval tasks=tsvc；TaskService 接 gate_state/completion/
ancestry/root principal）；http_app 终态恰 69 动作（F382 task.dispatch）；status_provider 两
层透传（http 面可覆盖、SystemService runtime 恒 None 禁伪造）；构造期
零线程/零监听/零 flock/零 registry 再动；缺 home/坏旋钮/artifact_
keep<=0 在开 journal 前拒；SessionAdapter 四位置参→关键字对位（title
不吞 model）；health_tick 三锚（alive→零 recover、dead→恰一 run、
未 bind→零 recover；版本入 op id；单任务 ApiError 竞态跳过不炸整
轮）；start() 仅 bootstrap_root＋started 旗。
"""

import json
import os
import pathlib
import signal
import subprocess
import threading
import time
import unittest
from unittest import mock

from agorad.access import worker_home
from agorad.api import ApiError
from agorad.compose_v4 import (
    ROOT_PRINCIPAL_ID,
    SessionAdapter,
    V4Stack,
    _ApprovalIdentityFace,
    _OffGuard,
    _Spawns,
    _WorkerHomeIdentityFace,
    _WorkerHomeSessions,
    gate_max_concurrent_from_env,
)
from agorad.model import TaskCreateSpec, WorkflowName, worker_principal_for_task
from agorad.workflows.registry import SYSTEM_PRINCIPAL
from tests import v3_harness as harness

NOW = 1_700_000_000_000

# V4Stack 属性清单（goal 断言锚：恰此 25 项全装配）
STACK_ATTRS = (
    "store",
    "operations",
    "identity",
    "tasks",
    "mailbox",
    "review",
    "registry",
    "dispatch",
    "response",
    "completion",
    "recovery",
    "timer_service",
    "timer_workflow",
    "approval_service",
    "approval_workflow",
    "plan_service",
    "wiki_service",
    "repo_service",
    "artifact_service",
    "event_service",
    "ledger_service",
    "system_service",
    "workflow_service",
    "http_app",
    "gate_resources",
)


class FakeFace:
    """HarnessRouter 同形替身（经 oc 缝注入）：create 全参记录——title
    槽是否吞 model 即 SessionAdapter 错位探针。"""

    def __init__(self, alive_map=None):
        self.calls = []
        self.alive_map = dict(alive_map or {})

    def create(self, env, boot, title=None, model=None, harness=None):
        self.calls.append(
            {
                "env": env,
                "boot": boot,
                "title": title,
                "model": model,
                "harness": harness,
            }
        )
        return "sess-new-1"

    def alive(self, sid):
        self.calls.append({"alive": sid})
        return self.alive_map.get(sid, True)

    def inject(self, sid, text):
        self.calls.append({"inject": (sid, text)})
        return True

    def session(self, sid):
        return {"sid": sid}

    def messages(self, sid):
        return []


class FakeGitx:
    """gitx 鸭子面最小替身：build_env/is_ancestor 记录即可。"""

    def __init__(self):
        self.envs = []

    def build_env(self, project_dir, tid, branch=None):
        self.envs.append((project_dir, tid))
        return f"/envs/{tid}"

    def is_ancestor(self, repo_dir, base, commit):
        return True


class FakeHost:
    """gate 宿主替身（构造期零调用——效果面归 Task2 ProductionCompletionHost）。"""

    def __init__(self):
        self.calls = []

    def verify_env(self, task_id, effect_id=None, **kw):
        self.calls.append(("verify_env", task_id))
        return "passed"


class _StackBase(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.face = FakeFace()
        self.gitx = FakeGitx()
        self.host = FakeHost()
        self.threads_before = threading.active_count()
        # 近真实钟（identity pointer 过期闸用真实钟——test_identity_bind 同款）
        # 旋钮钉缺席（密闭）：门端/生产 env 可能携带 AGORA_GATE_MAX_CONCURRENT
        with mock.patch.dict(os.environ):
            os.environ.pop("AGORA_GATE_MAX_CONCURRENT", None)
            self.stack = V4Stack(
                self.home.path, host=self.host, oc=self.face, gitx=self.gitx
            )
        self.stack.start()

    def _running_task(self, tid="ag-t1", model=None, bind_sid=None, alive_map=None):
        """running 任务＋可选 session 绑定（face 探活表同步）；返回
        (task, scan 时行版本)——版本入 health op id 断言。"""
        pid = worker_principal_for_task(tid)
        with self.stack.store.uow():
            self.stack.store.put_principal(pid, "worker")
        proj = pathlib.Path(self.home.path) / f"proj-{tid}"
        proj.mkdir(exist_ok=True)
        execution = {"project_dir": str(proj)}
        if model:
            execution["model"] = model
        t = self.stack.tasks.create(
            ROOT_PRINCIPAL_ID,
            "root",
            TaskCreateSpec(goal="g", title="T", execution=execution),
            f"op-{tid}",
        )
        self.stack.tasks.assign_for_dispatch(t.id, pid, t.version)
        self.stack.tasks.start(pid, "worker", t.id, t.version + 1, f"op-{tid}-s")
        if bind_sid:
            if alive_map:
                self.face.alive_map.update(alive_map)
            with self.stack.store.uow():
                self.stack.store.put_session_binding(pid, bind_sid, 1, active=True)
        return t, self.stack.store.get_task_v4(t.id)["version"]

    def _recovery_runs(self):
        return [
            r
            for r in self.stack.store.workflow_runs_all()
            if r["name"] == WorkflowName.RECOVERY.value
        ]


class TestAssembly(_StackBase):
    def test_all_attributes_assembled(self):  # Req: F379
        for name in STACK_ATTRS:
            self.assertIsNotNone(getattr(self.stack, name), name)
        self.assertFalse(
            V4Stack(
                self.home.path, host=self.host, oc=self.face, clock=lambda: NOW
            ).started
        )

    def test_instances_shared(self):  # Req: F379——同一 identity/sessions 进七处
        s = self.stack
        adapter = s.identity._sessions
        for consumer in (
            s.dispatch,
            s.recovery,
            s.response,
            s.timer_workflow,
            s.approval_workflow,
            s.review,
        ):
            self.assertIs(consumer._sessions, adapter, type(consumer))
        # Req: F409——dispatch/recovery 的 bind 面走 worker-home 包装（委托
        # 同一 identity，单实例共享不变）；response/timer 仍直喂。
        for consumer in (s.dispatch, s.recovery):
            self.assertIsInstance(consumer._identity, _WorkerHomeIdentityFace,
                                  type(consumer))
            self.assertIs(consumer._identity._identity, s.identity, type(consumer))
        for consumer in (s.response, s.timer_workflow):
            self.assertIs(consumer._identity, s.identity, type(consumer))
        # approval 走 identity face（Protocol 注记「真实注入适配归装配侧」）：
        # face 委托同一 identity——current_session 直通、orphan 判定可跑
        face = s.approval_workflow._identity
        self.assertIsInstance(face, _ApprovalIdentityFace)
        self.assertIs(face._identity, s.identity)
        self.assertIs(face._store, s.store)
        # Timer/Approval 服务必须 tasks=tsvc
        self.assertIs(s.timer_service._tasks, s.tasks)
        self.assertIs(s.approval_service._tasks, s.tasks)
        # TaskService 接 gate_state/completion delegate/ancestry/root principal
        self.assertIs(s.tasks._completion, s.completion)
        self.assertFalse(s.tasks._gate_state("ag-none"))  # gate.in_gate 面
        self.assertEqual(s.tasks._ancestry, self.gitx.is_ancestor)
        self.assertEqual(s.tasks._root_principal_id, ROOT_PRINCIPAL_ID)
        # gate host 注入缝：completion._gate 即 tasks._gate_state 的宿主
        self.assertIs(s.completion._gate._host, self.host)
        self.assertEqual(s.completion._gate.in_gate, s.tasks._gate_state)
        # http_app 注入面（抽查关键三）
        self.assertIs(s.http_app._service, s.identity)
        self.assertIs(s.http_app._system, s.system_service)
        self.assertIs(s.http_app._response, s.response)
        # identity 写走 join 代理（effect uow 缝），业务服务仍共享裸 store
        self.assertIsNot(s.identity._store, s.store)
        self.assertIs(s.identity._store._store, s.store)
        # artifact root＝<home>/state/gate-artifacts；keep 透传
        self.assertEqual(
            s.artifact_service._root, pathlib.Path(s.home) / "state" / "gate-artifacts"
        )
        self.assertEqual(s.artifact_service._keep, 50)
        self.assertEqual(s.gate_resources.max_concurrent, 1)

    def test_catalog_69_with_task_dispatch(self):  # Req: F379/F382
        doc = self.stack.http_app.catalog_document()
        self.assertEqual(doc["catalog_version"], 69)

    def test_start_minimal_bootstrap_only(self):  # Req: F379
        s = self.stack
        self.assertTrue(s.started)
        # 零线程/零 flock：构造后无线程增量、gate 锁目录未动土
        self.assertEqual(threading.active_count(), self.threads_before)
        self.assertFalse((pathlib.Path(s.home) / ".agora" / "gate").exists())
        # bootstrap 恰一次：唯一 live root credential；幂等重放零重签
        cred = s.store.credential_for_session(ROOT_PRINCIPAL_ID, None)
        self.assertIsNotNone(cred)
        s.start()
        self.assertEqual(
            s.store.credential_for_session(ROOT_PRINCIPAL_ID, None).version,
            cred.version,
        )
        # start 禁再动 registry：active 版本表零变化
        before = dict(s.registry._active)
        s.start()
        self.assertEqual(s.registry._active, before)
        self.assertEqual(
            set(before),
            {
                WorkflowName.DISPATCH,
                WorkflowName.RECOVERY,
                WorkflowName.RESPONSE,
                WorkflowName.COMPLETION,
            },
        )

    def test_status_provider_two_layers(self):  # Req: F379
        s = self.stack
        # 缺省：http 面落 system.status；SystemService runtime 恒 None 禁伪造
        self.assertEqual(s.http_app.status_provider, s.system_service.status)
        self.assertIsNone(s.system_service._status_provider)

        # 显式注入：只透传 http 面，SystemService 仍 None
        def mark():
            return {"x": 1}

        s2 = V4Stack(
            self.home.path,
            host=self.host,
            oc=self.face,
            clock=lambda: NOW,
            status_provider=mark,
        )
        self.assertIs(s2.http_app.status_provider, mark)
        self.assertIsNone(s2.system_service._status_provider)

    def test_double_construction_same_home(self):  # Req: F379——装配幂等烟测
        s2 = V4Stack(
            self.home.path,
            host=self.host,
            oc=self.face,
            gitx=self.gitx,
            clock=lambda: NOW,
        )
        self.assertEqual(s2.http_app.catalog_document()["catalog_version"], 69)


class TestFailFast(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.host = FakeHost()

    def _reject(self, **kw):
        with self.assertRaises(ValueError):
            V4Stack(kw.pop("home", self.home.path), host=self.host, **kw)
        # 开 journal 前拒：state 目录零动土（无 journal.git）
        self.assertNotIn("journal.git", os.listdir(self.home.state))

    def test_missing_home(self):  # Req: F379
        for bad in ("", "   ", None):
            with self.assertRaises(ValueError):
                V4Stack(bad, host=self.host)

    def test_bad_knob_rejected_before_journal(self):  # Req: F379
        for raw in ("0", "-1", "abc", "1.5"):
            with mock.patch.dict(os.environ, {"AGORA_GATE_MAX_CONCURRENT": raw}):
                self._reject()
        # 合法域照常
        with mock.patch.dict(os.environ, {"AGORA_GATE_MAX_CONCURRENT": "3"}):
            s = V4Stack(self.home.path, host=self.host, clock=lambda: NOW)
            self.assertEqual(s.gate_resources.max_concurrent, 3)

    def test_bad_artifact_keep(self):  # Req: F379
        for bad in (0, -1, True, 1.5, "3"):
            self._reject(artifact_keep=bad)

    def test_knob_unit(self):  # Req: F379
        with mock.patch.dict(os.environ):  # 缺省＝变量缺席（门端 env 钉密闭）
            os.environ.pop("AGORA_GATE_MAX_CONCURRENT", None)
            self.assertEqual(gate_max_concurrent_from_env(), 1)
        with mock.patch.dict(os.environ, {"AGORA_GATE_MAX_CONCURRENT": "7"}):
            self.assertEqual(gate_max_concurrent_from_env(), 7)
        with mock.patch.dict(os.environ, {"AGORA_GATE_MAX_CONCURRENT": "x"}):
            with self.assertRaises(ValueError) as ctx:
                gate_max_concurrent_from_env()
            self.assertIn("AGORA_GATE_MAX_CONCURRENT", str(ctx.exception))


class TestSessionAdapter(unittest.TestCase):
    def test_create_kwarg_alignment(self):  # Req: F379——title 不吞 model
        face = FakeFace()
        adapter = SessionAdapter(face)
        adapter.create("/env", "boot-text", "prov/m", "dsh")
        self.assertEqual(
            face.calls,
            [
                {
                    "env": "/env",
                    "boot": "boot-text",
                    "title": None,
                    "model": "prov/m",
                    "harness": "dsh",
                }
            ],
        )
        adapter.create("/env2", "b2")  # 缺省 None 不错位
        self.assertIsNone(face.calls[1]["title"])
        self.assertIsNone(face.calls[1]["model"])
        # alive/inject/session/messages 直通
        face.alive_map = {"sess-x": False}
        self.assertFalse(adapter.alive("sess-x"))
        self.assertTrue(adapter.inject("sess-x", "hi"))
        self.assertEqual(adapter.session("sess-x"), {"sid": "sess-x"})
        self.assertEqual(adapter.messages("sess-x"), [])


class TestHealthTick(_StackBase):
    def test_alive_binding_skips_recover(self):  # Req: F379
        t, ver = self._running_task(bind_sid="sess-old", alive_map={"sess-old": True})
        out = self.stack.health_tick()
        self.assertEqual(out["recovered"], [])
        self.assertEqual(self._recovery_runs(), [])
        self.assertIsNone(
            self.stack.store.get_operation(
                SYSTEM_PRINCIPAL, "recovery_start", f"health-{t.id}-v{ver}"
            )
        )

    def test_dead_binding_recovers_exactly_once(self):  # Req: F379
        t, ver = self._running_task(
            model="prov/m", bind_sid="sess-old", alive_map={"sess-old": False}
        )
        out = self.stack.health_tick()
        self.assertEqual(out["recovered"], [t.id])
        runs = self._recovery_runs()
        self.assertEqual(len(runs), 1)  # 恰一 run
        # 版本入 op id：health-<tid>-v<scan 时版本>
        op = self.stack.store.get_operation(
            SYSTEM_PRINCIPAL, "recovery_start", f"health-{t.id}-v{ver}"
        )
        self.assertIsNotNone(op)
        # SessionAdapter 对位：model 走关键字，title 槽零污染
        creates = [c for c in self.face.calls if "boot" in c]
        self.assertEqual(len(creates), 1)
        self.assertEqual(
            (creates[0]["title"], creates[0]["model"], creates[0]["harness"]),
            (None, "prov/m", None),
        )
        # 恢复后新号 alive：二轮 tick 零新增 run
        self.stack.health_tick()
        self.assertEqual(len(self._recovery_runs()), 1)

    def test_unbound_task_skips_recover(self):  # Req: F379
        self._running_task()  # 无绑定：current_session→None
        out = self.stack.health_tick()
        self.assertEqual(out["recovered"], [])
        self.assertEqual(self._recovery_runs(), [])

    def test_non_running_rows_ignored(self):  # Req: F379——只扫 running 行
        t, _ = self._running_task()
        row = self.stack.store.get_task_v4(t.id)
        self.stack.tasks.cancel(
            ROOT_PRINCIPAL_ID, "root", t.id, row["version"], "op-cancel"
        )
        out = self.stack.health_tick()
        self.assertEqual(out["recovered"], [])

    def test_api_error_race_skips_single_task(self):  # Req: F379
        t1, _ = self._running_task(
            tid="ag-r1", bind_sid="sess-old", alive_map={"sess-old": False}
        )
        t2, _ = self._running_task(
            tid="ag-r2", bind_sid="sess-old", alive_map={"sess-old": False}
        )
        err = ApiError(code="state_conflict", message="窗口内终态化")
        with mock.patch.object(
            self.stack.recovery, "recover", side_effect=[err, {"task": t2, "run": None}]
        ):
            out = self.stack.health_tick()  # 不炸整轮
        # task id 随机——扫描序不定：恰一任务吃了 ApiError、另一任务照常恢复
        self.assertEqual(set(out["skipped"]) | set(out["recovered"]), {t1.id, t2.id})
        self.assertFalse(set(out["skipped"]) & set(out["recovered"]))

    def test_unrecoverable_effect_isolated_per_task(self):  # Req: F379
        """running＋死绑定＋project_dir 失踪→recover 抛 UnrecoverableEffect
        （非 ApiError）——逐任务隔离跳过，tick 存活、timer/approval 照常
        驱动（评审环 B 册 F1 锚：except ApiError 过窄即整轮炸）。"""
        t, _ = self._running_task(bind_sid="sess-old", alive_map={"sess-old": False})
        row = self.stack.store.get_task_v4(t.id)
        with self.stack.store.uow():  # project_dir 置为盘上不存在路径
            d = dict(row)
            d["project_dir"] = "/nonexistent-abs/xyz"
            d["version"] = 0  # store 分配版本
            self.stack.store.put_task_v4(d)
        out1 = self.stack.health_tick()
        self.assertEqual(out1["skipped"], [t.id])
        self.assertEqual(out1["recovered"], [])
        self.assertIn("timer", out1)  # tick 存活：timer/approval 照常驱动
        out2 = self.stack.health_tick()  # 次轮不再毒化
        self.assertEqual(out2["skipped"], [t.id])

    def test_orphan_approval_sweep_with_real_identity(self):  # Req: F379
        """pending approval＋requester 主体缺席→orphan 判定走 identity
        face（get_principal/has_live_credential）——session_deleted 收口，
        sweep 不再 AttributeError（评审环 B/C 册 W2 锚：真实 Identity
        Service 无此二方法，直喂即每轮 tick 炸）。"""
        t, _ = self._running_task()  # 非 terminal 任务：orphan 判定进身份面
        with self.stack.store.uow():
            self.stack.store.put_approval_v4(
                {
                    "id": "ap-0f6071a2b3c4d5e6",
                    "task_id": t.id,
                    "requester_principal_id": "pr-ghost",
                    "question": "q?",
                    "state": "pending",
                    "deadline_at_ms": NOW + 3_600_000,
                    "spec": None,
                    "attempted_decision": None,
                    "resolved_at_ms": None,
                    "metadata": {},
                    "version": 0,
                    "create_operation_id": "op-orphan",
                    "created_at_ms": NOW,
                    "updated_at_ms": NOW,
                }
            )
        out = self.stack.health_tick()
        self.assertIn("approval", out)
        self.assertIn("orphaned", out["approval"])  # 判定收口而非 AttributeError
        self.assertEqual(
            self.stack.store.get_approval_v4("ap-0f6071a2b3c4d5e6")["state"], "orphaned"
        )


class StagedFace(FakeFace):
    """dsh/pi 容器 adapter 同效替身：create 时 prepare 暂存 home（Req: F409
    ——compose 包装面单测只依赖「prepare 已建暂存基座」这一 adapter 行为）。"""

    def __init__(self, home, alive_map=None):
        super().__init__(alive_map)
        self._home = str(home)

    def create(self, env, boot, title=None, model=None, harness=None):
        worker_home.prepare(self._home, env)
        return super().create(env, boot, title=title, model=model, harness=harness)


class TestWorkerHomeFaces(unittest.TestCase):
    """Req: F409 组合根缝：sessions 面登记 sid→env＋清扫；identity 面在
    bind 成功后补拷 worker 牌进暂存 home（内存映射缺失回退注册行）。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        _svc = pathlib.Path(self.home.path) / ".agora" / "service.json"
        _svc.write_text(json.dumps({
            "backend": "v4", "api_version": 4, "url": "http://127.0.0.1:9",
            "port": 9, "pid": 1, "version": "t", "started_at_ms": 0}) + "\n",
            encoding="utf-8")
        self.gitx = FakeGitx()
        self.gitx.env_on_disk = os.path.isdir  # 真 gitx 同语义判据（F71）
        self.host = FakeHost()
        self.threads_before = threading.active_count()
        self.face = StagedFace(self.home.path)
        with mock.patch.dict(os.environ):
            os.environ.pop("AGORA_GATE_MAX_CONCURRENT", None)
            self.stack = V4Stack(
                self.home.path, host=self.host, oc=self.face, gitx=self.gitx
            )
        self.stack.start()

    def _stage(self, env_name="env-t1"):
        env = pathlib.Path(self.home.path) / env_name
        env.mkdir(exist_ok=True)
        return env, self.stack.sessions.create(str(env), "boot")

    def test_sessions_face_records_sweeps_delegates(self):
        env1, sid1 = self._stage("env-a")
        self.assertEqual(sid1, "sess-new-1")
        self.assertIsInstance(self.stack.sessions, _WorkerHomeSessions)
        self.assertEqual(self.stack.sessions.env_of(sid1), os.path.realpath(env1))
        self.assertEqual(
            worker_home.session_env(self.home.path, sid1), os.path.realpath(env1)
        )
        self.assertEqual(self.stack.sessions.alive(sid1), True)  # __getattr__ 直通
        env2, _ = self._stage("env-b")
        import shutil

        shutil.rmtree(env2)
        self.stack.sessions.create(str(env1), "boot-2")  # 任一 create 触发清扫
        self.assertFalse(worker_home.staged_dir(self.home.path, env2).exists())
        self.assertTrue(worker_home.staged_dir(self.home.path, env1).exists())
        self.assertEqual(self.stack.sessions.env_of(sid1), os.path.realpath(env1))
        self.assertEqual(
            worker_home.session_env(self.home.path, sid1), os.path.realpath(env1)
        )

    def test_bind_stages_worker_token(self):
        env, sid = self._stage()
        tid = "ag-wh1"
        pid = worker_principal_for_task(tid)
        view = self.stack.identity.create_worker_identity(tid, sid)
        wrapper = self.stack.dispatch._identity
        self.assertIsInstance(wrapper, _WorkerHomeIdentityFace)
        wrapper.bind_pointer(pid, sid, view.pointer_file)
        tokens = list(
            worker_home.staged_dir(self.home.path, env)
            .glob(f"bootstrap/{pid}/{sid}/s*/credential.token")
        )
        self.assertEqual(len(tokens), 1)
        self.assertEqual(oct(os.stat(tokens[0]).st_mode & 0o777), "0o600")
        self.assertEqual(
            tokens[0].read_bytes(),
            (pathlib.Path(self.home.path) / view.token_file).read_bytes(),
        )
        self.assertFalse((tokens[0].parent / "credential.json").exists())

    def test_bind_stages_token_via_registry_fallback(self):
        env, sid = self._stage()
        tid = "ag-wh2"
        pid = worker_principal_for_task(tid)
        view = self.stack.identity.create_worker_identity(tid, sid)
        # 模拟 daemon 重启：全新 stack（内存映射空）、同 home——注册行回退缝
        with mock.patch.dict(os.environ):
            os.environ.pop("AGORA_GATE_MAX_CONCURRENT", None)
            s2 = V4Stack(self.home.path, host=self.host, oc=self.face, gitx=self.gitx)
        s2.start()
        self.assertIsNone(s2.sessions.env_of(sid))
        s2.dispatch._identity.bind_pointer(pid, sid, view.pointer_file)
        tokens = list(
            worker_home.staged_dir(self.home.path, env)
            .glob(f"bootstrap/{pid}/{sid}/s*/credential.token")
        )
        self.assertEqual(len(tokens), 1)
        self.assertEqual(oct(os.stat(tokens[0]).st_mode & 0o777), "0o600")

    def test_redispatch_stages_worker_token(self):
        env, sid = self._stage()
        tid = "ag-wh3"
        pid = worker_principal_for_task(tid)
        with self.stack.store.uow():
            self.stack.store.put_principal(pid, "worker")
        out = self.stack.dispatch._identity.redispatch_worker_identity(tid, sid)
        self.assertEqual(out["credential"].principal_id, pid)
        tokens = list(
            worker_home.staged_dir(self.home.path, env)
            .glob(f"bootstrap/{pid}/{sid}/s*/credential.token")
        )
        self.assertEqual(len(tokens), 1)
        self.assertEqual(oct(os.stat(tokens[0]).st_mode & 0o777), "0o600")

    def test_bind_without_staged_dir_is_noop(self):
        # oc 会话（未 prepare 暂存基座）：bind 成功、补拷 no-op 不炸
        tid = "ag-wh4"
        pid = worker_principal_for_task(tid)
        sid = "sess-plain-1"
        view = self.stack.identity.create_worker_identity(tid, sid)
        self.stack.dispatch._identity.bind_pointer(pid, sid, view.pointer_file)
        self.assertFalse(
            (pathlib.Path(self.home.path) / ".agora" / "worker-home").exists()
        )


class _SpawningFace:
    """OffGuard 收杀钉替身（Req: F418）：spawn 即起 sleep 30 子进程组——
    入簿 pgid 断言预算到期全组收杀；不入簿第二子＝docker 子进程的类似物
    （同 face 线程所出、不经 tracker——killpg 不得牵连）。"""

    def __init__(self, tracker):
        self._tracker = tracker
        self.tracked = None
        self.untracked = None

    def spawn(self):
        self.tracked = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self._tracker.add(self.tracked.pid)  # start_new_session＝pid 即 pgid
        self.untracked = subprocess.Popen(["sleep", "30"])  # 不入簿
        time.sleep(1.0)  # helper 占住 join 窗——预算补丁 0.3 到期必中
        return "sess-new-1"


class TestOffGuardKill(unittest.TestCase):
    """Req: F418——预算到期先收杀 helper 子进程组再抛；300s 预算须覆盖
    dsh create 固有链（探针 15＋握手 180＋应答 30≈240s，F411 W-1）。"""

    def test_expiry_kills_booked_group_spares_loose_child(self):  # Req: F418
        spawns = _Spawns()
        face = _SpawningFace(spawns)
        guard = _OffGuard(face, spawns)
        self.assertEqual(_OffGuard._JOIN_TIMEOUT, 300.0)  # 慢宿主不再被切
        with mock.patch.object(_OffGuard, "_JOIN_TIMEOUT", 0.3), \
                self.assertRaises(RuntimeError) as cm:
            guard.spawn()
        self.assertIn("off-guard", str(cm.exception))
        self.assertIn("已终止其子进程", str(cm.exception))
        self.addCleanup(self._reap, face)  # 不入簿者生产代码不收杀——测试自清
        deadline = time.monotonic() + 2.0  # 两秒内绝迹（SIGKILL→僵尸→收尸余量）
        while face.tracked.poll() is None:
            self.assertLess(time.monotonic(), deadline, "入簿子进程未被收杀")
            time.sleep(0.05)
        self.assertEqual(face.tracked.returncode, -signal.SIGKILL)
        with self.assertRaises(ProcessLookupError):  # 组已空＝无残留
            os.killpg(face.tracked.pid, 0)
        self.assertIsNone(face.untracked.poll())  # 破坏腿：不入簿子进程存活

    @staticmethod
    def _reap(face):
        for p in (face.tracked, face.untracked):
            if p is not None and p.poll() is None:
                p.kill()
                p.wait()


if __name__ == "__main__":
    unittest.main()
