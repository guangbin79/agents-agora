"""Req: F425 — 派任 worker 首笔任务写自动开工（dispatched→running）传输
层六测试：白名单写触发＋恰增一版；同 operation_id 重放零增版；纯读、
dispatcher 写、非派任 worker 写不触发；running 态重复触发零增版。夹具
复用 message 面三方持牌＋dispatched 任务（task 面同册在案）。"""
from tests.v4.test_message_transport import _HttpBase


class TestAutostart(_HttpBase):
    def _dispatched(self, sid="ses-w1"):
        """夹具任务（assign 已落＝dispatched）：回 (tid, 实际版本,
        worker_pid, token)。"""
        t = self._task_of[sid]
        pid, tok = self.repos[sid]
        return t.id, t.version + 1, pid, tok

    def test_first_worker_write_autostarts_exactly_one_version(self):  # ①
        tid, ver, pid, tok = self._dispatched()
        st, env = self._action("message", "create",
                               {"channel": "task", "kind": "note",
                                "body": "开工", "task_id": tid},
                               token=tok, session="ses-w1",
                               operation_id="op-as1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        row = self.store.get_task_v4(tid)
        self.assertEqual((row["state"], row["version"]),
                         ("running", ver + 1))  # 恰增一版（assign 后基线）
        self.assertIsNotNone(self.store.get_operation(
            pid, "task_start", f"autostart-{tid}-v{ver}"))  # 审计同条

    def test_replay_same_operation_id_zero_bump(self):  # ②
        tid, ver, pid, tok = self._dispatched()
        params = {"channel": "task", "kind": "note", "body": "开工",
                  "task_id": tid}
        first = None
        for _ in range(2):  # 同 op_id 重放：mailbox 去重，autostart 不二发
            st, env = self._action("message", "create", dict(params),
                                   token=tok, session="ses-w1",
                                   operation_id="op-as2")
            self.assertEqual((st, env["ok"]), (200, True), env)
            first = first or env["result"]
        self.assertEqual(env["result"], first)  # 同 id 零新消息
        row = self.store.get_task_v4(tid)
        self.assertEqual((row["state"], row["version"]),
                         ("running", ver + 1))  # 零增版
        self.assertIsNotNone(self.store.get_operation(
            pid, "task_start", f"autostart-{tid}-v{ver}"))  # 审计恰一条

    def test_worker_pure_read_no_trigger(self):  # ③
        tid, ver, _, tok = self._dispatched()
        st, env = self._action("task", "get", {"task_id": tid},
                               token=tok, session="ses-w1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        row = self.store.get_task_v4(tid)
        self.assertEqual((row["state"], row["version"]),
                         ("dispatched", ver))  # 纯读零迁移零增版

    def test_dispatcher_write_no_trigger(self):  # ④
        tid, ver, pid, _ = self._dispatched()
        st, env = self._action("task", "update",
                               {"task_id": tid,
                                "patch": {"verify.cmd": "true"},
                                "expected_version": ver},
                               token=self.d_token, session="ses-md",
                               operation_id="op-as4")
        self.assertEqual((st, env["ok"]), (200, True), env)
        row = self.store.get_task_v4(tid)
        self.assertEqual((row["state"], row["version"]),
                         ("dispatched", ver + 1))  # 只增版不开工
        self.assertIsNone(self.store.get_operation(
            pid, "task_start", f"autostart-{tid}-v{ver}"))

    def test_non_assignee_worker_write_rejected_no_trigger(self):  # ⑤
        tid, ver, _, _ = self._dispatched()
        st, env = self._action("message", "create",
                               {"channel": "task", "kind": "note",
                                "body": "闯入", "task_id": tid},
                               token=self.repos["ses-w2"][1],
                               session="ses-w2", operation_id="op-as5")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"), env)
        row = self.store.get_task_v4(tid)
        self.assertEqual((row["state"], row["version"]),
                         ("dispatched", ver))  # 被拒且不触发

    def test_running_state_repeat_zero_bump(self):  # ⑥
        tid, ver, pid, tok = self._dispatched()
        for body, op in (("首笔", "op-as6a"), ("二笔", "op-as6b")):
            st, env = self._action("message", "create",
                                   {"channel": "task", "kind": "note",
                                    "body": body, "task_id": tid},
                                   token=tok, session="ses-w1",
                                   operation_id=op)
            self.assertEqual((st, env["ok"]), (200, True), env)
        row = self.store.get_task_v4(tid)
        self.assertEqual((row["state"], row["version"]),
                         ("running", ver + 1))  # 二笔零增版
        self.assertIsNone(self.store.get_operation(
            pid, "task_start", f"autostart-{tid}-v{ver + 1}"))  # 无幻审计

    def test_worker_task_update_triggers_then_rejected(self):  # ⑦ 评审补
        """触发先于 handler 的 schema 严检与业务闸：worker task.update
        白名单命中即开工（恰增一版＋审计一条），patch 本身恒拒——worker
        可改字段仅 todo 态，dispatched/running 下 verify 五键走 403 权
        限闸、其余键走 400 字段态闸，task.update 对 worker 实为仅触发
        路径。"""
        tid, ver, pid, tok = self._dispatched()
        st, env = self._action("task", "update",
                               {"task_id": tid, "patch": {"title": "w"},
                                "expected_version": ver},
                               token=tok, session="ses-w1",
                               operation_id="op-as7")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"), env)
        row = self.store.get_task_v4(tid)
        self.assertEqual((row["state"], row["version"]),
                         ("running", ver + 1))  # 拒写但开工已生效
        self.assertIsNotNone(self.store.get_operation(
            pid, "task_start", f"autostart-{tid}-v{ver}"))  # 审计同条
