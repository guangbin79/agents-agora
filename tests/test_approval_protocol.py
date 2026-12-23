"""Req: F288 — 危险工具审批协议下发文案补必填 `task` 参数。

F272 把 approval_request 的 `task` 设为契约必填（缺它即 400 missing
required field: task），但教 worker 怎么调的文案只教 business_action 与
spec。断言清单（任务页 ag-485141）：
  a. 首派 BOOT（opencode 与 dsh 两宿主，真实 TaskService 捕获）：危险工具
     行含 `task=<该任务 tid>`，且与 approval_request 同一物理行。
  b. agora-plugin/core/hook.ts 的 approvalHint 模板串含 `task=`。
  c. dsh-shim 与 pi-shim 仍含 replaceAll 派生改写（shim 文案由
     approvalHint 派生，源头改它们自动跟上——禁各写一份）。
  d. 既有要素不丢：BOOT 仍含 input._approval／AGORA_APPROVAL=／
     ②发完即结束回合。
"""
import shutil
import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agorad.gitstore import GitStore
from agorad.access.dsh import HarnessRouter
from agorad.tasksvc import TaskService
from tests.test_danger_shims import _CapAdapter
from tests.test_v3_task_service import GitxStub, OcStub

REPO = Path(__file__).resolve().parents[1]


def _src(rel):
    return (REPO / rel).read_text(encoding="utf-8")


class TestBootApprovalTaskParam(unittest.TestCase):
    """断言 a/d：BOOT 危险工具行含 task=<tid>＋既有要素不丢（Req: F288）。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="approval-protocol-t-"))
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
        return tid, adapter.boots[0]

    def _danger_line(self, boot):
        lines = [ln for ln in boot.splitlines() if "危险工具" in ln]
        self.assertEqual(len(lines), 1)
        return lines[0]

    def test_opencode_boot_task_param(self):  # Req: F288 断言 a
        tid, boot = self.boots["opencode"]
        line = self._danger_line(boot)
        self.assertIn(f"task={tid}", line)
        self.assertIn("approval_request", line)

    def test_dsh_boot_task_param(self):  # Req: F288 断言 a
        tid, boot = self.boots["dsh"]
        line = self._danger_line(boot)
        self.assertIn(f"task={tid}", line)
        self.assertIn("approval_request", line)

    def test_boot_existing_elements_intact(self):  # Req: F288 断言 d
        _, boot = self.boots["opencode"]
        self.assertIn("input._approval", boot)
        self.assertIn("AGORA_APPROVAL=", boot)
        self.assertIn("②发完即结束回合", boot)


class TestApprovalHintAndShims(unittest.TestCase):
    """断言 b/c：approvalHint 模板串含 task=＋shim 派生改写仍在（Req: F288；ag-6b2b346 常量改插值函数）。"""

    def test_approval_hint_has_task_param(self):  # Req: F288 断言 b
        src = _src("agora-plugin/core/hook.ts")
        start = src.index("export const approvalHint")
        end = src.index("`;", start)
        self.assertIn("task=", src[start:end])

    def test_shims_keep_derived_rewrite(self):  # Req: F288 断言 c
        for rel in ("dsh-shim/agora-shim.ts", "pi-shim/pi-shim-core.ts"):
            src = _src(rel)
            self.assertIn("replaceAll(", src)
            self.assertIn('"agora_approval_request", "mcp__agora__approval_request"',
                          src)


if __name__ == "__main__":
    unittest.main()
