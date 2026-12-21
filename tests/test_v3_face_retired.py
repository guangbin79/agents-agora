"""单面化阶段 3 退役钉（ag-a0cd5b）：/v3 面删除＋3 旧名退役。

恰四断言：(a) POST /v3/* 与 GET /v3/tools → 404（/v3 分发与 face 层处理
整面删除）；(b) 裸路径旧名（post/check_mail/reverify）→ 400 结构化
unknown_action 含正名提示（手拼拒面——unknown_action 非 ERROR_TABLE 档，
不经 ContractError/error_response）；(c) 裸正名面 200（金锚承载等价）；
(d) tools/list 口径恰 22 件且旧名零广告（GET /tools 裸路由）。
"""
import json
import unittest
import urllib.request

from agorad.serverv3 import _RETIRED_TOOLS
from tests.test_v3_server import _ChainBase


class TestV3FaceRetired(_ChainBase):
    def test_v3_paths_gone(self):  # /v3/* → 404（分发与 GET 面）
        for path in ("v3/board", "v3/task_create", "v3/doctor", "v3/tools"):
            s, b = self.call(path, {}, self.root)
            self.assertEqual((s, b), (404, {"error": "not found"}), path)
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/tools", timeout=10) as r:
            self.assertEqual(r.status, 200)  # GET /tools 裸路由在位

    def test_retired_old_names_structured_reject(self):
        for old, canon in _RETIRED_TOOLS.items():
            s, b = self.call(old, {"task": "ag-nope"}, self.root)
            self.assertEqual(s, 400, (old, s, b))
            self.assertEqual(b["error"]["code"], "unknown_action")
            self.assertIn("已退役", b["error"]["message"])
            self.assertIn(canon, b["error"]["message"])  # 正名提示
            self.assertEqual(b["error"]["details"],
                             {"retired": old, "canonical": canon})
            self.assertFalse(b["error"]["retryable"])
            self.assertIsInstance(b["error"]["message"], str)

    def test_bare_canonical_still_serve(self):  # 裸正名面 200
        s, b = self.call("board", {}, self.root)
        self.assertEqual((s, set(b)), (200, {"buckets", "chain", "forest"}))
        s, b = self.call("doctor", {}, self.root)
        self.assertEqual(s, 200, b)
        self.assertIn("timers_overdue", b)  # 投影迁共享分发（F145）
        s, b = self.call("message_pull", {}, self.root)
        self.assertEqual((s, "messages" in b), (200, True))

    def test_tools_list_surface_22_no_retired(self):
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/tools", timeout=10) as r:
            names = {t["name"] for t in json.loads(r.read())["tools"]}
        self.assertEqual(len(names), 22)  # 21 服务端＋sleep
        self.assertEqual(names & set(_RETIRED_TOOLS), set())


if __name__ == "__main__":
    unittest.main()
