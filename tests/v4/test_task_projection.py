"""Req: F329 — TaskProjection detail/diagnostic 分类一致性。

detail 与 diagnostic 共用同一 now_ms 口径（F328 缺口：detail 恒不传
now_ms，running/reopened 超 20min 仍 fresh）；修复后两视图对同一行同
now_ms 分类恒一致，running/reopened 超 20min 均 stalled。纯投影单测，
零存储依赖。
"""
import unittest

from agorad.application.task import TaskProjection

NOW = 1_700_000_000_000
STALE = 21 * 60 * 1000  # >20min（_STALE_MS）
STATES = ("todo", "dispatched", "running", "reopened", "done", "blocked",
          "verify_failed", "merged", "closed", "cancelled")


def row(state="running", updated=None):
    return {"id": "ag-x", "state": state, "title": "t", "goal": "g",
            "owner_principal_id": "p1", "version": 1,
            "created_at_ms": NOW,
            "updated_at_ms": NOW if updated is None else updated}


class TestDetailDiagnosticClassificationF329(unittest.TestCase):
    def test_stale_running_reopened_stalled_both_views(self):  # Req: F329
        for state in ("running", "reopened"):
            r = row(state, updated=NOW - STALE)
            self.assertEqual(
                TaskProjection.detail(r, NOW)["classification"], "stalled")
            self.assertEqual(
                TaskProjection.diagnostic(r, NOW)["classification"],
                "stalled")

    def test_fresh_running_agrees(self):  # Req: F329
        r = row("running")
        self.assertEqual(TaskProjection.detail(r, NOW)["classification"],
                         "fresh")
        self.assertEqual(TaskProjection.diagnostic(r, NOW)["classification"],
                         "fresh")

    def test_matrix_detail_equals_diagnostic(self):  # Req: F329
        for state in STATES:
            for updated in (NOW, NOW - STALE):
                r = row(state, updated=updated)
                self.assertEqual(
                    TaskProjection.detail(r, NOW)["classification"],
                    TaskProjection.diagnostic(r, NOW)["classification"],
                    f"{state}@{updated}")

    def test_detail_without_now_stays_fresh(self):  # Req: F329
        # 缺 now_ms 不虚构时钟：恒 fresh（直调 detail 的旧调用面不变）
        self.assertEqual(
            TaskProjection.detail(row("running", NOW - STALE))
            ["classification"], "fresh")


if __name__ == "__main__":
    unittest.main()
