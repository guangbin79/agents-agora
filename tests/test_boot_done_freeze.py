"""Req: F276 — done 后工作树冻结协议入 BOOT（首派＋reinject 同源一句）。

断言清单（任务页 ag-4b1178，逐条机械判定）：
a. harness=opencode/dsh/pi 三宿主派发 BOOT 均含冻结句（三宿主共用同一句）。
b. reinject BOOT 含冻结句。
c. 冻结句同提三要点：不再改文件、不再提交、kind=note 报备。
d. 既有 BOOT 锚不回归：协作行/危险工具协议行/交付行原样在。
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

# Req: F276 冻结句锚（断言 c 三要点＋收口语义机械关键词）
FREEZE_MARKS = ("工作树即冻结", "不再改文件", "不再提交", "kind=note",
                "结束回合", "派发方裁定")


class _HeadGitx:
    """gitx 桩：env 在册探针（Recover.reinject 环境探针面）。"""

    def env_on_disk(self, env):
        return True

    def head(self, env, branch=None):
        return "b" * 40


class TestDispatchBootFreeze(unittest.TestCase):
    """断言 a/d：三宿主派发 BOOT 含冻结句＋既有锚不回归。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="boot-freeze-d-"))
        cls.storage = GitStore(cls.tmp / "state")
        cls.oc = OcStub()
        cls.dsh = _CapAdapter("session-d1")
        cls.pi = _CapAdapter("session-p1")
        router = HarnessRouter(cls.oc, cls.dsh, cls.pi)
        cls.svc = TaskService(cls.storage, GitxStub(), router,
                              home=str(cls.tmp))
        cls.boots = {
            "opencode": cls._boot(cls.svc, cls.oc, None),
            "dsh": cls._boot(cls.svc, cls.dsh, "dsh"),
            "pi": cls._boot(cls.svc, cls.pi, "pi"),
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

    def test_a_all_hosts_boot_carry_freeze_line(self):  # Req: F276
        for host, boot in self.boots.items():
            for mark in FREEZE_MARKS:
                self.assertIn(mark, boot, f"{host} 缺冻结句锚 {mark}")

    def test_c_freeze_line_names_three_points(self):  # Req: F276
        boot = self.boots["opencode"]
        self.assertIn("不再改文件", boot)  # 要点1 勿再改文件
        self.assertIn("不再提交", boot)  # 要点2 勿再提交
        self.assertIn("kind=note", boot)  # 要点3 增量发现 note 报备
        self.assertIn("派发方裁定", boot)  # 裁定权归派发方

    def test_d_existing_boot_anchors_intact(self):  # Req: F276（锚不回归）
        boot = self.boots["opencode"]
        self.assertIn("repo_board", boot)  # 协作行（F172）
        self.assertIn("仅供参考", boot)  # 协作行尾锚
        self.assertIn("approval_request", boot)  # 危险工具协议行（F225/F263）
        self.assertIn("AGORA_APPROVAL", boot)
        self.assertIn("40位", boot)  # 交付行（F234）
        self.assertIn("review-loop", boot)
        self.assertIn("no-op", boot)
        self.assertIn("goal: g", boot)  # goal 行殿后不变


class TestReinjectBootFreeze(unittest.TestCase):
    """断言 b：reinject BOOT 含冻结句（contract 段同源一句）。"""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="boot-freeze-r-")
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

    def test_b_reinject_boot_carry_freeze_line(self):  # Req: F276
        self.assertTrue(self.recover.reinject("ag-b1"))
        boot = self.oc.boots[0]
        for mark in FREEZE_MARKS:
            self.assertIn(mark, boot, f"reinject BOOT 缺冻结句锚 {mark}")
        self.assertIn("contract:", boot)  # 合同段原文仍在
        self.assertIn("no-op", boot)  # F234 done 协议四要素不回归


if __name__ == "__main__":
    unittest.main()
