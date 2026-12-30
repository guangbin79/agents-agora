"""ag-6b34605c — worker 看板本单明细读放行＋403 指路。

断言清单（任务页，逐条机械判定）：
1 worker 持牌 board(task=本单) 200：响应含本单字段（worker_sid），state
  断言按开工迁移后形态（dispatched→running，公共前置既有迁移）。
2 worker 全局 board（无 task）403 且报错含「本单明细」指路。
3 worker board(task=他人单) 403（指路指向本单而非所请单）。
4 staff_board/marks 403 文案含指路（本单明细＋view/tasks）。
5 dispatcher 牌 board 行为零回归（单任务明细/全局/full 三形态 200）。

own 判据唯一真源＝牌面 task_id（authsvc 签发契约 L129-131）；CATALOG
角色声明与 may() 零改动，条件放行落 serverv3._dispatch 特例（任务边界）。
"""
from tests.test_v3_server import _Base


class TestBoardWorkerRead(_Base):
    def test_worker_own_task_board_allowed(self):  # 断言1
        tid = self.mk()
        wsid, wtok = self.dispatch(tid)  # state=dispatched
        s, b = self.call("board", {"task": tid}, wtok)
        self.assertEqual(s, 200, b)
        self.assertEqual(b["task"]["worker_sid"], wsid)  # 本单明细字段
        self.assertEqual(b["task"]["state"], "running")  # 开工迁移后形态
        self.assertEqual(self.stack.storage.get_task(tid).state, "running")

    def test_worker_global_board_denied_with_hint(self):  # 断言2
        tid = self.mk()
        _, wtok = self.dispatch(tid)
        s, b = self.call("board", {}, wtok)
        self.assertEqual(s, 403, b)
        self.assertIn("本单明细", b["error"])
        self.assertIn("view/tasks", b["error"])

    def test_worker_other_task_board_denied(self):  # 断言3
        tid, other = self.mk(), self.mk()
        _, wtok = self.dispatch(tid)
        s, b = self.call("board", {"task": other}, wtok)
        self.assertEqual(s, 403, b)
        self.assertIn(tid, b["error"])  # 指路＝本单，非所请单

    def test_worker_staff_board_and_marks_denied_with_hint(self):  # 断言4
        tid = self.mk()
        _, wtok = self.dispatch(tid)
        for tool in ("staff_board", "marks"):
            s, b = self.call(tool, {}, wtok)
            self.assertEqual(s, 403, (tool, b))
            self.assertIn("本单明细", b["error"], tool)
            self.assertIn("view/tasks", b["error"], tool)

    def test_dispatcher_board_unchanged(self):  # 断言5
        tid = self.mk()
        _, _ = self.dispatch(tid)
        s, b = self.call("board", {"task": tid}, self.root)
        self.assertEqual(s, 200, b)
        self.assertIn("worker_sid", b["task"])
        s, b = self.call("board", {}, self.root)
        self.assertEqual((s, "buckets" in b), (200, True))
        s, b = self.call("board", {"view": "full"}, self.root)
        self.assertEqual(s, 200, b)
