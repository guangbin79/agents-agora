"""Req: F292 — 进程归属纪律入 BOOT（首派＋reinject 同源一句）。

断言清单（任务页 ag-9bf7ce，逐条机械判定）：
a. 首派 BOOT（opencode 与 dsh 两种 harness）含进程归属四要点锚：
   pkill / killall / 本 env 路径 / 他人任务的不算。
b. reinject BOOT（compose.Recover.reinject 注入文本）同样含四要点。
c. 两处 BOOT 里这一行逐字相同（同源常量，防漂移）。
d. 既有 BOOT 锚不回归（本文件 d 段＋跑既有三套 BOOT 测试）。
"""
import shutil
import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agorad.authsvc import AuthService
from agorad.access.dsh import HarnessRouter
from agorad.compose import Recover
from agorad.domain import Task, VerifySpec
from agorad.gitstore import GitStore
from agorad.messaging import MessagingService
from agorad.tasksvc import TaskService
from tests.test_danger_shims import _CapAdapter
from tests.test_v3_task_service import FakeClock, GitxStub, OcStub

DISPATCHER, WORKER = "ses-d1", "ses-ow1"

# Req: F292 四要点锚（判据机械关键词，文案同源常量 BOOT_PROCESS_SCOPE）
SCOPE_MARKS = ("pkill", "killall", "本 env 路径", "他人任务的不算")


def _scope_line(boot):
    """从 BOOT 提取进程归属行（断言 c 逐字比较用）。"""
    for line in boot.splitlines():
        if line.startswith("进程归属: "):
            return line
    return None


class _HeadGitx:
    """gitx 桩：env 在册探针（Recover.reinject 环境探针面）。"""

    def env_on_disk(self, env):
        return True

    def head(self, env, branch=None):
        return "b" * 40


class TestDispatchBootScope(unittest.TestCase):
    """断言 a：首派 BOOT 两宿主含进程归属行。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="boot-scope-d-"))
        cls.storage = GitStore(cls.tmp / "state")
        cls.oc = OcStub()
        cls.dsh = _CapAdapter("session-d1")
        router = HarnessRouter(cls.oc, cls.dsh, _CapAdapter("session-p1"))
        cls.svc = TaskService(cls.storage, GitxStub(), router,
                              home=str(cls.tmp))
        cls.boots = {
            "opencode": cls._boot(cls.svc, cls.oc, None),
            "dsh": cls._boot(cls.svc, cls.dsh, "dsh"),
        }

    @classmethod
    def tearDownClass(cls):
        cls.storage.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def _boot(svc, adapter, host):
        execution = {"model": None, "after": None, "req_id": None,
                     "project_dir": "/repo", "client_key": None,
                     "quick": None}
        if host is not None:
            execution["harness"] = host
        spec = {"goal": "g", "title": None, "execution": execution,
                "verify": {"cmd": "true", "review_cmd": None,
                           "verify_pending": None, "verify_base_exempt": None,
                           "timeout": None},
                "delivery": {"deliverable": None, "target_branch": None}}
        tid = svc.create("disp", "dispatcher", spec)
        svc.dispatch(tid, "disp", "dispatcher")
        return adapter.boots[0]

    def test_a_dispatch_boot_names_scope_points(self):  # Req: F292
        for host, boot in self.boots.items():
            for mark in SCOPE_MARKS:
                self.assertIn(mark, boot, f"{host} 缺进程归属锚 {mark}")

    def test_c_scope_line_verbatim_shared(self):  # Req: F292
        lines = {host: _scope_line(boot)
                 for host, boot in self.boots.items()}
        for host, line in lines.items():
            self.assertIsNotNone(line, f"{host} BOOT 无进程归属行")
        self.assertEqual(lines["opencode"], lines["dsh"])

    def test_d_existing_boot_anchors_intact(self):  # Req: F292（锚不回归）
        boot = self.boots["opencode"]
        self.assertIn("repo_board", boot)  # 协作行（F172）
        self.assertIn("approval_request", boot)  # 危险工具协议行（F225/F263）
        self.assertIn("工作树即冻结", boot)  # 冻结句（F276）
        self.assertIn("goal: g", boot)  # goal 行殿后不变


class TestReinjectBootScope(unittest.TestCase):
    """断言 b/c：reinject BOOT 含同源进程归属行。"""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="boot-scope-r-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.storage = GitStore(Path(self.home) / "state")
        self.addCleanup(self.storage.close)
        self.clock = FakeClock()
        self.oc = OcStub()
        self.messaging = MessagingService(self.storage, self.oc,
                                          home=self.home, clock=self.clock)
        auth = AuthService(self.storage, home=self.home, clock=self.clock,
                           oc=self.oc)
        self.recover = Recover(self.storage, self.oc, _HeadGitx(), auth,
                               self.messaging, home=self.home,
                               clock=self.clock)
        row = dict(id="ag-b1", state="dispatched", title="t", goal="g",
                   project_dir="/repo", target_branch="v3-runtime",
                   dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                   chain_depth=1, worker_sid=WORKER,
                   env_dir="/tmp/envs/ag-b1",
                   created_ms=1, updated_ms=1,
                   verify=VerifySpec(cmd="true", state="registered",
                                     registered_by=DISPATCHER,
                                     registered_at_ms=1))
        with self.storage.uow():
            self.storage.upsert_task(Task(**row))

    def test_b_reinject_boot_names_scope_points(self):  # Req: F292
        self.assertTrue(self.recover.reinject("ag-b1"))
        boot = self.oc.boots[0]
        for mark in SCOPE_MARKS:
            self.assertIn(mark, boot, f"reinject BOOT 缺进程归属锚 {mark}")
        self.assertIn("contract:", boot)  # 合同段原文仍在

    def test_c_reinject_line_verbatim_shared(self):  # Req: F292
        self.assertTrue(self.recover.reinject("ag-b1"))
        reinject_line = _scope_line(self.oc.boots[0])
        dispatch_line = _scope_line(TestDispatchBootScope.boots["opencode"])
        self.assertIsNotNone(reinject_line)
        self.assertEqual(dispatch_line, reinject_line)


if __name__ == "__main__":
    unittest.main()
