"""Req: F312 — 重注入 BOOT 补齐首派已有的协作行与危险工具审批行（同源）。

断言清单（任务页 ag-765821，逐条机械判定）：
a. 重注入 BOOT（opencode 与 dsh 两种 harness）含协作行，且含危险工具行
   与宿主对应的审批工具名。
b. 首派 BOOT 的这两行与重注入 BOOT 的对应行逐字相同（同源常量防漂移）。
c. 首派 BOOT 行序不变：危险工具行仍在协作行之后、交付行之前。
d. 既有 BOOT 用例不回归（本文件 d 段＋verify 跑既有 BOOT 测试）。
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
from tests.test_boot_process_scope import _HeadGitx
from tests.test_danger_shims import _CapAdapter
from tests.test_v3_task_service import FakeClock, GitxStub, OcStub

DISPATCHER, WORKER = "ses-d1", "ses-ow1"
COLLAB_MARK = "协作: repo_board"  # Req: F312 协作行锚
DANGER_MARK = "危险工具: "  # Req: F312 危险工具行锚
APPROVAL_TOOLS = {"opencode": "agora_approval_request",
                  "dsh": "mcp__agora__approval_request"}


def _line(boot, prefix):
    """从 BOOT 提取指定前缀行（断言 b 逐字比较用）。"""
    for line in boot.splitlines():
        if line.startswith(prefix):
            return line
    return None


class _RecoverOc:
    """reinject oc 桩：两宿主 create（harness 形参收口）＋死会话探针。"""

    def __init__(self):
        self.boots = []

    def create(self, env, boot, title=None, model=None, harness=None):
        self.boots.append((boot, harness))
        return f"ses-w{len(self.boots)}"

    def session(self, sid):
        return None  # 死会话＝照常重建（不走复活认回）

    def generation(self):
        return "g1"


def _dispatch_boot(svc, adapter, host):
    """首派 BOOT 捕获（照 test_boot_process_scope._boot 同款走真 TaskService）。"""
    execution = {"model": None, "after": None, "req_id": None,
                 "project_dir": "/repo", "client_key": None, "quick": None}
    if host is not None:
        execution["harness"] = host
    spec = {"goal": "g", "title": None, "execution": execution,
            "verify": {"cmd": "true", "review_cmd": None,
                       "verify_pending": None, "verify_base_exempt": None,
                       "timeout": None},
            "delivery": {"deliverable": None, "target_branch": None}}
    tid = svc.create("disp", "dispatcher", spec)
    svc.dispatch(tid, "disp", "dispatcher")
    return tid, adapter.boots[0]


class TestReinjectBootCollabDanger(unittest.TestCase):
    """断言 a/b：reinject BOOT 补协作行与危险工具行，且与首派同源。"""

    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp(prefix="boot-reinject-f312-d-"))
        storage = GitStore(tmp / "state")
        oc = OcStub()
        dsh = _CapAdapter("session-d1")
        svc = TaskService(storage, GitxStub(),
                          HarnessRouter(oc, dsh, _CapAdapter("session-p1")),
                          home=str(tmp))
        cls.dispatch = {
            "opencode": _dispatch_boot(svc, oc, None),
            "dsh": _dispatch_boot(svc, dsh, "dsh"),
        }
        storage.close()
        shutil.rmtree(tmp, ignore_errors=True)
        cls.tmp = Path(tempfile.mkdtemp(prefix="boot-reinject-f312-"))
        cls.storage = GitStore(cls.tmp / "state")
        cls.clock = FakeClock()
        cls.oc = _RecoverOc()
        cls.messaging = MessagingService(cls.storage, cls.oc,
                                         home=str(cls.tmp), clock=cls.clock)
        auth = AuthService(cls.storage, home=str(cls.tmp), clock=cls.clock,
                           oc=cls.oc)
        cls.recover = Recover(cls.storage, cls.oc, _HeadGitx(), auth,
                              cls.messaging, home=str(cls.tmp),
                              clock=cls.clock)
        rows = [
            dict(id="ag-b1", state="dispatched", title="t", goal="g",
                 project_dir="/repo", target_branch="v3-runtime",
                 dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                 chain_depth=1, worker_sid=WORKER,
                 env_dir="/tmp/envs/ag-b1",
                 created_ms=1, updated_ms=1),
            dict(id="ag-b2", state="dispatched", title="t", goal="g",
                 project_dir="/repo", target_branch="v3-runtime",
                 dispatcher_sid=DISPATCHER, root_sid=DISPATCHER,
                 chain_depth=1, worker_sid=WORKER,
                 env_dir="/tmp/envs/ag-b2", harness="dsh",
                 created_ms=1, updated_ms=1),
        ]
        with cls.storage.uow():
            for row in rows:
                cls.storage.upsert_task(Task(verify=VerifySpec(
                    cmd="true", state="registered",
                    registered_by=DISPATCHER, registered_at_ms=1), **row))
        cls.reinject = {}
        for host, tid in (("opencode", "ag-b1"), ("dsh", "ag-b2")):
            cls.assertTrue(cls.recover.reinject(tid), f"{host} reinject 败")
            cls.reinject[host] = cls.oc.boots[-1][0]

    @classmethod
    def tearDownClass(cls):
        cls.storage.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_a_reinject_boot_has_both_lines(self):  # Req: F312
        for host, boot in self.reinject.items():
            self.assertIn(COLLAB_MARK, boot, f"{host} reinject 缺协作行")
            self.assertIn(DANGER_MARK, boot, f"{host} reinject 缺危险工具行")
            self.assertIn(APPROVAL_TOOLS[host], boot,
                          f"{host} reinject 缺宿主审批工具名")

    def test_b_two_lines_verbatim_shared_with_dispatch(self):  # Req: F312
        for host, (dtid, dispatch) in self.dispatch.items():
            boot, rtid = self.reinject[host], dict(opencode="ag-b1",
                                                   dsh="ag-b2")[host]
            for prefix in (COLLAB_MARK, DANGER_MARK):
                # 危险工具行内嵌 task={tid}（F296）——tid 归一后逐字比较
                dl = _line(dispatch, prefix).replace(dtid, "<tid>")
                rl = _line(boot, prefix).replace(rtid, "<tid>")
                self.assertEqual(dl, rl,
                                 f"{host} {prefix}… 两处不同源")

    def test_d_existing_reinject_anchors_intact(self):  # Req: F312
        boot = self.reinject["opencode"]
        self.assertIn("contract:", boot)  # 合同段原文仍在
        self.assertIn("工作树即冻结", boot)  # 冻结句（F276）
        self.assertIn("进程归属: ", boot)  # 进程归属行（F292）
        self.assertIn("(reinject)", boot)  # 重注入页头


class TestDispatchBootLineOrder(unittest.TestCase):
    """断言 c：首派 BOOT 行序不变（协作→危险→交付）。"""

    @classmethod
    def setUpClass(cls):
        tmp = Path(tempfile.mkdtemp(prefix="boot-reinject-f312-o-"))
        storage = GitStore(tmp / "state")
        oc = OcStub()
        _, cls.boot = _dispatch_boot(
            TaskService(storage, GitxStub(),
                        HarnessRouter(oc, _CapAdapter("session-d1"),
                                      _CapAdapter("session-p1")),
                        home=str(tmp)),
            oc, None)
        storage.close()
        shutil.rmtree(tmp, ignore_errors=True)

    def test_c_danger_line_between_collab_and_delivery(self):  # Req: F312
        lines = self.boot.splitlines()
        idx = {p: next(i for i, ln in enumerate(lines)
                       if ln.startswith(p))
               for p in (COLLAB_MARK, DANGER_MARK, "交付: ")}
        self.assertLess(idx[COLLAB_MARK], idx[DANGER_MARK])
        self.assertLess(idx[DANGER_MARK], idx["交付: "])


if __name__ == "__main__":
    unittest.main()
