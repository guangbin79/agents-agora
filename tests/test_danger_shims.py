"""Req: F263 — 危险工具审批闸（F225）在 dsh、pi 两个 shim 上源级接线。

Req: F420——B 段（BOOT 审批工具名按宿主分流，v3 TaskService BOOT 面）
随 v3 栈退役；v4 危险门文案归 plugin hook.ts 与 shim（A 段源级锁）。

段（对齐任务页断言 a）：
  A. 源级锁：两个 shim 均从 agora-plugin/core/ 引入危险门判定并调用
     dangerGate（hook.ts）与 verifyApproval（danger.ts）——禁拷贝判定逻辑；
     index.ts 既有接线仍在（防接线回归）。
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
        # W-1 拒因宿主改写：APPROVAL_HINT 写死 opencode 面名，deny 须按宿主重写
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


if __name__ == "__main__":
    unittest.main()
