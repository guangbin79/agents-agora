"""Req: F466 — repo_board 读面终局过滤（先滤后切）服务面锚。

作者任务 ∈ FROZEN_TASK_STATES（merged/closed/cancelled）的 claim/fact
条目从 messages 隐藏（tag=None/claim/fact 各查询路径同口径）；fail
（F173 durable 证伪知识）与 note（F22 数据保留）保留；blocked ∉
_TERMINAL 的作者留言继续可见；fails 尾舱不受影响。
v3_harness 临时 AGORA_HOME，不触真机 plaza。
"""
import unittest

from tests.test_v3_server import _Base

TERMINAL = ("merged", "closed", "cancelled")


class TestPeerBoardTerminalFace(_Base):
    def _worker(self, goal):
        tid = self.mk(goal)
        _, tok = self.dispatch(tid)
        return tid, tok

    def _post(self, tok, body):
        s, b = self.call("message_post", {"kind": "peer", "body": body}, tok)
        self.assertEqual(s, 200, b)
        return b["message"]["id"]

    def _seed(self, tid, state):
        # 已 dispatched（_worker 内）：链条自 running 起（TestMarksSurface 形态）
        chain = {"merged": ["running", "done", "merged"],
                 "closed": ["running", "done", "merged", "closed"],
                 "cancelled": ["cancelled"],
                 "blocked": ["running", "done", "blocked"]}[state]
        for to in chain:
            if to == "blocked":
                self.stack.tasks.transition(tid, to, delivery_failure=True)
            else:
                self.stack.tasks.transition(tid, to)

    def test_terminal_author_claim_fact_hidden(self):
        _, live = self._worker("live")
        live_bodies = ("认领:src/live.py", "确认:live-fact",
                       "live-note", "此路不通:src/live-dead.py")
        for body in live_bodies:
            self._post(live, body)
        for state in TERMINAL:
            dead, tok = self._worker(f"dead-{state}")
            for body in (f"认领:src/{state}.py", f"确认:{state}-fact",
                         f"{state}-note", f"此路不通:src/{state}-dead.py"):
                self._post(tok, body)
            self._seed(dead, state)  # 终局在留言之后：读面藏 claim/fact
        blk, blk_tok = self._worker("blk")
        self._seed(blk, "blocked")  # blocked ∉ _TERMINAL：留言继续可见
        self._post(blk_tok, "认领:src/blocked.py")
        s, b = self.call("repo_board", {"repo": "/repo"}, self.root)
        self.assertEqual(s, 200, b)
        bodies = {m["body"] for m in b["messages"]}
        for body in live_bodies:  # 在飞作者四类全现
            self.assertIn(body, bodies)
        self.assertIn("认领:src/blocked.py", bodies)
        for state in TERMINAL:
            self.assertNotIn(f"认领:src/{state}.py", bodies)  # claim 隐
            self.assertNotIn(f"确认:{state}-fact", bodies)  # fact 隐
            self.assertIn(f"{state}-note", bodies)  # note 保留
            self.assertIn(f"此路不通:src/{state}-dead.py", bodies)  # fail 保留
        s, b = self.call("repo_board", {"repo": "/repo", "tag": "claim"},
                         self.root)  # tag 查询同口径：终局认领排除
        self.assertEqual({m["body"] for m in b["messages"]},
                         {"认领:src/live.py", "认领:src/blocked.py"})
        s, b = self.call("repo_board", {"repo": "/repo"}, self.root)
        self.assertEqual(len(b["fails"]), 4)  # fails 尾舱零回归（终局 fail 在册）

    def test_filter_before_slice(self):
        live, tok = self._worker("window")
        first = self._post(tok, "n00")  # 最早在飞条目（切片首位挤占判别）
        for i in range(1, 10):
            self._post(tok, f"n{i:02d}")  # 软限 10/任务：第二作者补满窗口
        live2, tok2 = self._worker("window-2")
        for i in range(10, 20):
            self._post(tok2, f"n{i:02d}")
        dead, dead_tok = self._worker("window-dead")
        for body in ("认领:src/w.py", "确认:w-fact"):
            self._post(dead_tok, body)  # 终局行后发（切片先切必占坑）
        self._seed(dead, "merged")
        s, b = self.call("repo_board", {"repo": "/repo"}, self.root)
        self.assertEqual(s, 200, b)
        msgs = b["messages"]
        self.assertEqual(len(msgs), 20)
        self.assertEqual({m["author"] for m in msgs}, {live, live2})  # 终局零占坑
        self.assertEqual(min(m["id"] for m in msgs), first)  # 在飞条目未被挤掉


if __name__ == "__main__":
    unittest.main()
