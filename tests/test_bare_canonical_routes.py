"""裸面收编正名全集锚（ag-ce91e2，单面化阶段 1）。

恰三断言：(a) 裸路径打全部 CATALOG 正名各一发 200（task_create 双形状
兼容各实打一发）；(b) 旧名三件仍 200（阶段 3 才删）；(c) 裸面正名投影
恰闭合 CATALOG−{sleep}（多一少一都红）。桩栈复用 test_v3_server。
"""
import time
import unittest

from agorad.adapter import LEGACY_ROUTES
from agorad.contracts import CATALOG, LEGACY_TO_V3
from tests.test_v3_server import C, _ChainBase


class TestBareCanonicalRoutes(_ChainBase):
    """(a)(b)：HTTP 裸路径实打。"""

    def _await_external(self, tid):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            d = self.stack.storage.get_task(tid).delivery
            if d is not None and d.status == "awaiting_external":
                return
            time.sleep(0.02)
        t = self.stack.storage.get_task(tid)
        self.fail(f"external handoff 未达 awaiting_external: state={t.state} "
                  f"delivery={t.delivery} "
                  f"events={[e.event for e in self.stack.storage.events_for_task(tid)]} "
                  f"runner_calls={self.runner.calls}")

    def test_a_bare_canonical_all_200(self):
        tid, tid2, tid3 = self.mk(), self.mk("g2"), self.mk("g3")
        self.injector.register("approval_request").register("approval_reply")
        # task_create 双形状：嵌套形状直通（扁平形状＝上方 mk() 已实打）
        s, b = self.call("task_create",
                         {"goal": "g-n",
                          "execution": {"project_dir": "/repo"},
                          "verify": {"cmd": "true"}}, self.root)
        self.assertEqual(s, 200, b)
        _, wtok = self.to_running(tid)  # 派发（探针红）→running＋worker 牌
        for name, body in (("task_update", {"task": tid2,
                                            "verify_cmd": "true"}),
                           ("task_wait", {"task": tid, "wait_on": tid2})):
            s, b = self.call(name, body, self.root)
            self.assertEqual(s, 200, (name, b))
        s, b = self.call("timer_create",
                         {"task": tid2, "target": "dispatcher",
                          "after_seconds": 60}, self.root)
        self.assertEqual(s, 200, b)
        s, b = self.call("timer_cancel", {"timer_id": b["timer"]}, self.root)
        self.assertEqual(s, 200, b)
        s, b = self.call("approval_request",
                         {"task": tid2, "business_action": "ba"}, self.root)
        self.assertEqual(s, 200, b)
        s, b = self.call("approval_reply",
                         {"approval_id": b["approval"],
                          "decision": "approve"}, self.root)
        self.assertEqual(s, 200, b)
        s, b = self.call("message_post",
                         {"task": tid, "kind": "note", "body": "x"},
                         self.root)
        self.assertEqual(s, 200, b)
        for name, body in (("message_pull", {}), ("board", {}),
                           ("marks", {}), ("doctor", {}),
                           ("repo_board", {"repo": "/repo"}),
                           ("staff_board", {"repo": "/repo"}),
                           ("wiki_write", {"path": "x.md", "text": "t"}),
                           ("wiki_read", {"path": "x.md"}),
                           ("enforce", {"on": False}),
                           ("task_cancel", {"task": tid3})):
            s, b = self.call(name, body, self.root)
            self.assertEqual(s, 200, (name, b))
        # task_deliver：external_branch 全链（done→awaiting_external→确认）
        # （须在 reverify 窗前——delay 探针延后弹脚本会吃掉本链脚本项）
        s, b = self.call("task_create",
                         {"goal": "g-ext", "project_dir": "/repo",
                          "verify_cmd": "true",
                          "deliverable": "external_branch",
                          "target_branch": "main"}, self.root)
        self.assertEqual(s, 200, b)
        ext = b["task"]
        self.runner.script = [(1, "base-red")]  # 派发探针红
        s, b = self.call("task_dispatch", {"task": ext}, self.root)
        self.assertEqual(s, 200, b)
        wtok2 = self.call("cred_for_sid", {"sid": self.stack.storage.get_task(
            ext).worker_sid})[1]["token"]
        s, b = self.call("post", {"task": ext, "kind": "question",
                                  "body": "x"}, wtok2)
        self.assertEqual(s, 200, b)
        self.runner.delay = 0
        self.runner.script = [(1, "base-red"), (0, "ok")]  # 门内基础探针红
        s, b = self.call("post", {"task": ext, "kind": "done", "body": C},
                         wtok2)
        self.assertEqual((s, b), (200, {"result": "accepted"}))
        self._await_external(ext)
        s, b = self.call("task_deliver", {"task": ext, "outcome": "delivered",
                                          "commit": C}, self.root)
        self.assertEqual(s, 200, b)
        # task_reverify：done 驻留窗（门慢执行，legacy_retired 同款）——
        # 压轴：delay 探针延后弹脚本，其后不再有别的大门用户
        self.runner.script = [(0, "ok")]
        self.runner.delay = 0.5
        s, b = self.call("post", {"task": tid, "kind": "done", "body": C},
                         wtok)
        self.assertEqual((s, b), (200, {"result": "accepted"}))
        s, b = self.call("task_reverify", {"task": tid}, self.root)
        self.assertEqual(s, 200, b)

    def test_b_legacy_names_still_200(self):
        tid = self.mk()
        _, wtok = self.to_running(tid)
        s, b = self.call("post", {"task": tid, "kind": "note", "body": "x"},
                         self.root)
        self.assertEqual(s, 200)
        s, b = self.call("check_mail", {}, self.root)
        self.assertEqual((s, "messages" in b), (200, True))
        self.runner.script = [(0, "ok"), (0, "ok")]
        self.runner.delay = 0.5  # 门慢执行——reverify 落在 done 驻留窗内
        s, b = self.call("post", {"task": tid, "kind": "done", "body": C},
                         wtok)
        self.assertEqual((s, b), (200, {"result": "accepted"}))
        s, b = self.call("reverify", {"task": tid}, self.root)
        self.assertEqual(s, 200)


class TestBareCanonClosure(unittest.TestCase):
    """(c)：裸面正名投影恰闭合 CATALOG−{sleep}。"""

    def test_projection_closed(self):
        self.assertEqual({LEGACY_TO_V3.get(r, r) for r in LEGACY_ROUTES},
                         frozenset(CATALOG) - {"sleep"})


if __name__ == "__main__":
    unittest.main()
