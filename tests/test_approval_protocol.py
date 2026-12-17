"""Req: F288 — 危险工具审批协议下发文案补必填 `task` 参数。

F272 把 approval_request 的 `task` 设为契约必填。断言清单（任务页
ag-485141；Req: F420——断言 a/d 的 v3 TaskService BOOT 面随栈退役，
本文件只留客户端侧 b/c）：
  b. agora-plugin/core/hook.ts 的 APPROVAL_HINT 赋值串含 `task=`。
  c. dsh-shim 与 pi-shim 仍含 replaceAll 派生改写（shim 文案由
     APPROVAL_HINT 派生，源头改它们自动跟上——禁各写一份）。
"""
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

REPO = Path(__file__).resolve().parents[1]


def _src(rel):
    return (REPO / rel).read_text(encoding="utf-8")


class TestApprovalHintAndShims(unittest.TestCase):
    """断言 b/c：APPROVAL_HINT 含 task=＋shim 派生改写仍在（Req: F288）。"""

    def test_approval_hint_has_task_param(self):  # Req: F288 断言 b
        src = _src("agora-plugin/core/hook.ts")
        start = src.index("export const APPROVAL_HINT")
        end = src.index('";', start)
        self.assertIn("task=", src[start:end])

    def test_shims_keep_derived_rewrite(self):  # Req: F288 断言 c
        for rel in ("dsh-shim/agora-shim.ts", "pi-shim/pi-shim-core.ts"):
            src = _src(rel)
            self.assertIn("replaceAll(", src)
            self.assertIn('"agora_approval_request", "mcp__agora__approval_request"',
                          src)


if __name__ == "__main__":
    unittest.main()
