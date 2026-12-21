"""Req: F271 — 接口面时间单位与游标语义约定（钉测防漂移；零线上形状改动）。
四条约定（改任何一条＝破坏性变更，须先改本 docstring 并过评审）：
1. v2 兼容投影（task_row/task_row_detail 的 created/updated/last_seen 等）＝
   epoch 毫秒÷1000 浮点秒，键名不带单位后缀——v2 golden 锚定，勿改。
2. v3 新投影（TimerService projection/_row、ApprovalService _row、
   view/tasks/<tid>.json）＝epoch 毫秒整数，键名必须带 _ms 后缀；唯一
   例外：timers recent 行 fired_ms 在未 fired 的取消/终态取消行＝None。
3. v2 消息 dict（message_dict）的 ts＝浮点秒字符串，replay_of 同为字符串。
4. MailCursor.last_read_ms（agorad/domain.py）名带 _ms 实存消息 id（历史
   命名，勿按毫秒解读）：pull 写本批最大消息 id，messages_for_sid 按 id 比较。
断言对象全取真实产出（httpface／GitStore＋服务夹具／生产渲染链），禁手写常量自证。
"""
import json
import types
import unittest
from pathlib import Path

from agorad import httpface, domain
from agorad.approvalsvc import ApprovalService
from agorad.gitstore import GitStore, _task_data
from agorad.ledger_view import _render_task
from agorad.messaging import MessagingService
from agorad.timersvc import TimerService
from tests import v3_harness as harness

NOW = 1697930000000  # epoch ms 输入固定值（期望一律由产出换算，非自证常量）
DOMAIN = Path(httpface.__file__).with_name("domain.py")

def _task(tid="ag-1", **over):
    f = dict(id=tid, state="running", title="t", dispatcher_sid="d1",
             worker_sid="w1", created_ms=NOW, updated_ms=NOW + 60_000,
             last_seen_ms=NOW + 30_000, project_dir="/r", goal="g")
    return domain.Task(**{**f, **over})

def _store(self):
    home = harness.TempAgoraHome()
    self.addCleanup(home.cleanup)
    store = GitStore(home.state)
    self.addCleanup(store.close)
    return home, store


class TestTimeConventions(unittest.TestCase):
    """断言编号对应派发单清单 a–e。"""

    def test_v2_rows_are_float_seconds(self):  # Req: F271 断言a
        t = _task()
        row = httpface.task_row(t)
        self.assertIsInstance(row["created"], float)
        self.assertEqual(round(row["created"] * 1000), t.created_ms)
        self.assertIsInstance(row["last_seen"], float)
        self.assertEqual(round(row["last_seen"] * 1000), t.last_seen_ms)
        self.assertEqual(round(httpface.task_row_detail(t)["updated"] * 1000),
                         t.updated_ms)

    def test_message_ts_is_string_seconds(self):  # Req: F271 断言a
        m = domain.Message(id=7, ts_ms=NOW + 123, task_id="ag-1", kind="note",
                           from_sid="d1", to_sid="w1", body="b", replay_of=3)
        row = httpface.message_dict(m)
        self.assertIsInstance(row["ts"], str)
        self.assertEqual(round(float(row["ts"]) * 1000), m.ts_ms)  # 毫秒可还原
        self.assertIsInstance(row["replay_of"], str)

    def test_timers_projection_ms_keys(self):  # Req: F271 断言b
        _, store = _store(self)
        fires = {"state": domain.TimerState.FIRED, "fired_ms": NOW + 300_500}
        with store.uow():
            for tid, over in (("tm-p", {}), ("tm-r", fires)):
                store.upsert_timer(domain.Timer(id=tid, task_id="ag-1",
                                                due_ms=NOW + 300_000,
                                                created_ms=NOW, **over))
        svc = TimerService(store, object(), clock=lambda: NOW + 60_000)
        rows = [r for k in ("pending", "overdue", "recent")
                for r in svc.projection("ag-1")[k]]
        for row in rows:
            ms = [v for k, v in row.items() if k.endswith("_ms")]
            self.assertTrue(ms and all(v is None or isinstance(v, int) for v in ms), row)  # None＝取消行未 fired
            self.assertFalse({"due", "fired"} & set(row))  # 无无后缀别名
        self.assertEqual(TimerService._row(store.get_timer("tm-p")),
                         {"timer": "tm-p", "due_ms": NOW + 300_000,
                          "status": "pending"})

    def test_approval_row_ms_key(self):  # Req: F271 断言b
        row = ApprovalService._row(domain.Approval(
            id="ap-1", deadline_ms=NOW + 1_800_000))
        self.assertIsInstance(row["deadline_ms"], int)
        self.assertNotIn("deadline", row)  # 无无后缀别名

    def test_view_created_ms_matches_v2_seconds(self):  # Req: F271 断言c
        _, store = _store(self)
        t = _task("ag-c1")
        with store.uow():
            store.upsert_task(t)
        # _task_data→_render_task＝生产序列化＋渲染链＝view/tasks 落盘字节
        view = json.loads(_render_task(_task_data(store.get_task("ag-c1"))))
        self.assertIsInstance(view["created_ms"], int)
        self.assertEqual(view["created_ms"], t.created_ms)
        self.assertEqual(round(httpface.task_row(t)["created"] * 1000),
                         view["created_ms"])

    def test_pull_cursor_stores_max_message_id(self):  # Req: F271 断言d
        home, store = _store(self)
        with store.uow():
            store.upsert_task(_task("ag-m1", state="done"))
        # 注入通道假面恒 False＝注入失败回 pending 留库（pull 补拉可达）
        no = lambda sid, text: False
        oc = types.SimpleNamespace(inject_notify=no, inject_silent=no,
                                   inject=no)
        svc = MessagingService(store, oc, home=str(home.path),
                               clock=lambda: 1_000_000)
        ids = [svc.post("ses-w1", "ses-d1", "ag-m1", "result", x).id
               for x in ("x", "y")]
        self.assertEqual([m.id for m in svc.pull("ses-d1")], ids)
        cursor = store.get_cursor("ses-d1")
        self.assertEqual(cursor.last_read_ms, max(ids))
        self.assertLess(cursor.last_read_ms, 1_700_000_000_000)  # id 量级非 ms

    def test_domain_cursor_comment_anchor(self):  # Req: F271 断言e
        self.assertIn("实存消息 id（历史命名，勿按毫秒解读）", DOMAIN.read_text())
