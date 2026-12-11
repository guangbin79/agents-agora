"""Req: F306 — 只读任务（deliverable=out_of_band）交付行两处 BOOT 分流。

断言清单（任务页 ag-20daf5，逐条机械判定）：
a. out_of_band 首派 BOOT：交付行含「只读任务」「交付物引用」「post(kind=done」，
   不含 managed 自动归档指路（no-op: 开头/零新增提交走 no-op 申报）与评审环
   出锚要求；managed 首派交付行逐字不变（golden）＋其余锚不回归。
b. 重注入 BOOT 同样分流：out_of_band 含「交付物引用」不含 managed 行；
   managed 合同行逐字不变（golden）；OOB 句两处同源（共享常量防漂移）。
"""
import shutil
import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agorad.authsvc import AuthService
from agorad.compose import Recover
from agorad.domain import Task, VerifySpec
from agorad.gitstore import GitStore
from agorad.messaging import MessagingService
from agorad.tasksvc import BOOT_DELIVERY_OOB, TaskService
from tests.test_v3_task_service import FakeClock, GitxStub, OcStub

DISPATCHER, WORKER = "ses-d1", "ses-ow1"

# managed 交付行 golden（首派 F234 原文逐字——Req: F306 断言 a3）
MANAGED_DELIVERY_LINE = (
    "交付: 结束前跑评审环出锚（.review-loop/.last-reviewed==分支HEAD 且 "
    ".review-base 在案），post(kind=done, body=完整40位commit sha 纯串，无前缀"
    "无附言——结论文本另发 kind=note)；零新增提交走 no-op 申报（question，"
    "body=no-op: 开头）")
# managed 重注入合同行 golden（F234 原文逐字——Req: F306 断言 b2）
MANAGED_REINJECT_LINE = (
    "contract: 会话曾死亡已重建——先 check_mail 补拉断点上下文，继续任务页"
    "目标；done 前跑评审环出锚（.review-loop 双件），post(kind=done, body="
    "完整40位commit sha 纯串，无前缀无附言——结论文本另发 kind=note)；零新增"
    "提交走 no-op 申报（question，body=no-op: 开头）")


def _line_starting(boot, prefix):
    """从 BOOT 提取指定前缀行（golden 逐字比较用）。"""
    for line in boot.splitlines():
        if line.startswith(prefix):
            return line
    return None


class TestDispatchBootOobDelivery(unittest.TestCase):
    """断言 a：首派 BOOT 交付行按 deliverable 分流。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="boot-oob-d-"))
        cls.storage = GitStore(cls.tmp / "state")
        cls.oc = OcStub()
        cls.svc = TaskService(cls.storage, GitxStub(), cls.oc,
                              home=str(cls.tmp))
        cls.boots = {
            "oob": cls._boot(cls.svc, cls.oc,
                             {"deliverable": "out_of_band"}),
            "managed": cls._boot(cls.svc, cls.oc, None),
        }

    @classmethod
    def tearDownClass(cls):
        cls.storage.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def _boot(svc, oc, delivery):
        spec = {"goal": "g", "title": None,
                "execution": {"model": None, "after": None, "req_id": None,
                              "project_dir": "/repo", "client_key": None,
                              "quick": None},
                "verify": {"cmd": "true", "review_cmd": None,
                           "verify_pending": None, "verify_base_exempt": None,
                           "timeout": None},
                "delivery": {"deliverable": None, "target_branch": None}}
        if delivery is not None:
            spec["delivery"].update(delivery)
        tid = svc.create("disp", "dispatcher", spec)
        svc.dispatch(tid, "disp", "dispatcher")
        return oc.boots[-1]

    def test_a_oob_delivery_names_deliverable_ref(self):  # Req: F306 a
        line = _line_starting(self.boots["oob"], "交付: ")
        self.assertIsNotNone(line, "OOB 首派 BOOT 无交付行")
        self.assertIn("只读任务", line)
        self.assertIn("交付物引用", line)
        self.assertIn("post(kind=done", line)

    def test_a_oob_delivery_drops_noop_lane(self):  # Req: F306 a
        line = _line_starting(self.boots["oob"], "交付: ")
        self.assertNotIn("no-op: 开头", line)  # managed 自动归档指路
        self.assertNotIn("零新增提交走 no-op 申报", line)
        self.assertNotIn("评审环出锚", line)  # 只读任务不要求出锚

    def test_a_managed_delivery_line_verbatim(self):  # Req: F306 a
        self.assertEqual(_line_starting(self.boots["managed"], "交付: "),
                         MANAGED_DELIVERY_LINE)

    def test_a_managed_boot_anchors_intact(self):  # Req: F306 a
        boot = self.boots["managed"]
        self.assertIn("repo_board", boot)  # 协作行（F172）
        self.assertIn("进程归属", boot)  # 进程归属行（F292）
        self.assertIn("approval_request", boot)  # 危险工具协议行（F225/F263）
        self.assertIn("工作树即冻结", boot)  # 冻结句（F276）
        self.assertIn("goal: g", boot)  # goal 行殿后不变


class _HeadGitx:
    """gitx 桩：env 在册探针（Recover.reinject 环境探针面）。"""

    def env_on_disk(self, env):
        return True

    def head(self, env, branch=None):
        return "b" * 40


class TestReinjectBootOobDelivery(unittest.TestCase):
    """断言 b：重注入 BOOT 交付行分流＋OOB 句两处同源。"""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="boot-oob-r-")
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

    def _reinject_boot(self, deliverable):
        row = dict(id="ag-b1", state="dispatched", title="t", goal="g",
                   project_dir="/repo", target_branch="v3-runtime",
                   dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                   chain_depth=1, worker_sid=WORKER,
                   env_dir="/tmp/envs/ag-b1",
                   created_ms=1, updated_ms=1, deliverable=deliverable,
                   verify=VerifySpec(cmd="true", state="registered",
                                     registered_by=DISPATCHER,
                                     registered_at_ms=1))
        with self.storage.uow():
            self.storage.upsert_task(Task(**row))
        self.assertTrue(self.recover.reinject("ag-b1"))
        return self.oc.boots[-1]

    def test_b_reinject_oob_names_deliverable_ref(self):  # Req: F306 b
        boot = self._reinject_boot("out_of_band")
        self.assertIn("只读任务", boot)
        self.assertIn("交付物引用", boot)
        self.assertIn("post(kind=done", boot)
        self.assertNotIn("no-op: 开头", boot)
        self.assertNotIn("评审环出锚", boot)

    def test_b_reinject_managed_contract_line_verbatim(self):  # Req: F306 b
        self.assertEqual(
            _line_starting(self._reinject_boot(None), "contract: "),
            MANAGED_REINJECT_LINE)

    def test_b_reinject_managed_anchors_intact(self):  # Req: F306 b
        boot = self._reinject_boot(None)
        self.assertIn("contract:", boot)
        self.assertIn("工作树即冻结", boot)  # 冻结句（F276）
        self.assertIn("进程归属", boot)  # 进程归属行（F292）

    def test_b_oob_sentence_shared_constant(self):  # Req: F306 b（防漂移）
        self.assertIn(BOOT_DELIVERY_OOB, self._reinject_boot("out_of_band"))
        self.assertIn(BOOT_DELIVERY_OOB,
                      TestDispatchBootOobDelivery.boots["oob"])


if __name__ == "__main__":
    unittest.main()
