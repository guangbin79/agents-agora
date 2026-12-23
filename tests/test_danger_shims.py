"""Req: F263 — 危险工具审批闸（F225）在 dsh、pi 两个 shim 上源级接线＋
BOOT 审批工具名按宿主分流。

三段（对齐任务页断言 a/c）：
  A. 源级锁：两个 shim 均从 agora-plugin/core/ 引入危险门判定并调用
     dangerGate（hook.ts）与 verifyApproval（danger.ts）——禁拷贝判定逻辑；
     index.ts 既有接线仍在（防接线回归）。
  B. BOOT 工具名按宿主：harness=opencode → agora_approval_request；
     harness=dsh／pi → mcp__agora__approval_request；各不含另一形态。
"""
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

REPO = Path(__file__).resolve().parents[1]


def _src(rel):
    return (REPO / rel).read_text(encoding="utf-8")


# ---- A 段：shim 源级锁（Req: F263 断言 a） ----

class TestSourceLevelLock(unittest.TestCase):
    """两个 shim 均从 core 引危险门判定并调用 dangerGate/verifyApproval。"""

    def _assert_wired(self, src):
        # core 引入面（源级 import，非拷贝）：hook.ts 门判定＋danger.ts 核验
        self.assertIn('from "../agora-plugin/core/hook.ts"', src)
        self.assertIn('from "../agora-plugin/core/danger.ts"', src)
        self.assertIn("dangerCategory", src)
        self.assertIn("dangerGate", src)
        self.assertIn("verifyApproval", src)
        self.assertIn("approvalDenyHint", src)
        # 完整接线面：引用提取/spec 归一/代执行上报同源（禁本地副本）
        self.assertIn("approvalRefOf", src)
        self.assertIn("specOf", src)
        self.assertIn("notifyApprovalExecuted", src)
        # W-1 拒因宿主改写：拒因已插值本次真名，deny 宿主面仍须改写 approval_request 前缀
        self.assertIn("replaceAll(", src)
        self.assertIn('"agora_approval_request", "mcp__agora__approval_request"',
                      src)

    def test_dsh_shim_wires_danger_gate(self):  # Req: F263
        self._assert_wired(_src("dsh-shim/agora-shim.ts"))

    def test_pi_shim_wires_danger_gate(self):  # Req: F263
        self._assert_wired(_src("pi-shim/pi-shim-core.ts"))

    def test_index_wiring_intact(self):  # Req: F263（既有接线回归锚）
        src = _src("agora-plugin/index.ts")
        self.assertIn("dangerGate", src)
        self.assertIn("verifyApproval", src)
        self.assertIn("dangerCategory", src)
        self.assertIn("approvalDenyHint", src)
        self.assertIn("notifyApprovalExecuted", src)


# ---- B 段：BOOT 审批工具名按宿主（Req: F263 断言 c） ----

class _CapAdapter:
    """dsh/pi 桩：捕获 boot 文本＋路由面最小注册表（_DshLike 同形）。"""

    def __init__(self, sid):
        self.sid = sid
        self.boots = []

    def has(self, sid):
        return sid == self.sid

    def create(self, env, boot, title=None, model=None):
        self.boots.append(boot)
        return self.sid

    def inject(self, sid, text, model=None):
        return True

    def inject_silent(self, sid, text):
        return True

    def inject_notify(self, sid, text):
        return True

    def alive(self, sid):
        return sid == self.sid

    def session(self, sid):
        return {"id": sid} if sid == self.sid else None

    def last_message(self, sid):
        return None

    def messages(self, sid):
        return []


class TestBootApprovalToolName(unittest.TestCase):
    """BOOT 危险工具行的审批工具名按 harness 取（Req: F263）。"""

    @classmethod
    def setUpClass(cls):
        import tempfile
        from agorad.gitstore import GitStore
        from agorad.tasksvc import TaskService
        from agorad.access.dsh import HarnessRouter
        from tests.test_v3_task_service import GitxStub, OcStub
        cls.tmp = Path(tempfile.mkdtemp(prefix="danger-shims-t-"))
        cls.storage = GitStore(cls.tmp / "state")
        cls.oc = OcStub()
        cls.dsh = _CapAdapter("session-d1")
        cls.pi = _CapAdapter("session-p1")
        router = HarnessRouter(cls.oc, cls.dsh, cls.pi)
        cls.svc = TaskService(cls.storage, GitxStub(), router,
                              home=str(cls.tmp))
        cls.boots = {
            "opencode": cls._boot(cls.svc, cls.oc, harness=None),
            "dsh": cls._boot(cls.svc, cls.dsh, harness="dsh"),
            "pi": cls._boot(cls.svc, cls.pi, harness="pi"),
        }

    @classmethod
    def tearDownClass(cls):
        cls.storage.close()
        import shutil
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def _boot(svc, adapter, harness):
        execution = {"model": None, "after": None, "req_id": None,
                     "project_dir": "/repo", "client_key": None,
                     "quick": None}
        if harness is not None:
            execution["harness"] = harness
        spec = {"goal": "g", "title": None, "execution": execution,
                "verify": {"cmd": "true", "review_cmd": None,
                           "verify_pending": None, "verify_base_exempt": None,
                           "timeout": None},
                "delivery": {"deliverable": None, "target_branch": None}}
        tid = svc.create("disp", "dispatcher", spec)
        svc.dispatch(tid, "disp", "dispatcher")
        return adapter.boots[0]

    def test_opencode_boot_uses_plugin_tool_name(self):  # Req: F263
        boot = self.boots["opencode"]
        self.assertIn("agora_approval_request", boot)
        self.assertNotIn("mcp__agora__approval_request", boot)

    def test_dsh_boot_uses_mcp_tool_name(self):  # Req: F263
        boot = self.boots["dsh"]
        self.assertIn("mcp__agora__approval_request", boot)
        self.assertNotIn("agora_approval_request", boot)

    def test_pi_boot_uses_mcp_tool_name(self):  # Req: F263
        boot = self.boots["pi"]
        self.assertIn("mcp__agora__approval_request", boot)
        self.assertNotIn("agora_approval_request", boot)


if __name__ == "__main__":
    unittest.main()
