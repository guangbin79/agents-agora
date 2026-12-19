"""⑧ MCP 旧名退役钉子（ag-8015ce，B3 分立裁决）。

MCP/tools-list 与 /v3 面退役三旧名（post/check_mail/reverify）：调旧名＝
结构化 unknown_action 报错附正名提示；legacy HTTP 裸路径与正名面照常
（HTTP 面观察窗未毕零改动）；tools/list 口径恰 22＝21 服务端＋sleep。
"""
import json
import unittest
import urllib.request

from agorad import contracts
from tests.test_v3_server import C, _ChainBase

CANON = frozenset(contracts.CATALOG) - {"sleep"}
RETIRED = {"post": "message_post", "check_mail": "message_pull",
           "reverify": "task_reverify"}  # 退役三件（与 LEGACY_TO_V3 同键）


class TestLegacyMcpRetired(_ChainBase):
    def test_tools_list_excludes_retired(self):
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/v3/tools", timeout=10) as r:
            names = {t["name"] for t in json.loads(r.read())["tools"]}
        self.assertEqual(names, CANON | {"sleep"})
        self.assertEqual(len(names), 22)  # 21 服务端＋sleep（旧名零广告）
        self.assertEqual(names & set(RETIRED), set())

    def test_v3_old_names_rejected_with_canonical_hint(self):
        for old, canon in RETIRED.items():
            s, b = self.call(f"v3/{old}", {}, self.root)
            self.assertEqual(s, 400, (old, s, b))
            self.assertEqual(b["error"]["code"], "unknown_action")
            self.assertIn("已退役", b["error"]["message"])
            self.assertIn(canon, b["error"]["message"])  # 正名提示
            # ag-dba48c 补锚：⑧ 报错形状全息（details 二键＋不可重试）
            self.assertEqual(b["error"]["details"],
                             {"retired": old, "canonical": canon})
            self.assertFalse(b["error"]["retryable"])

    def test_legacy_http_routes_still_serve(self):  # 钉「HTTP 面未退役」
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

    def test_canonical_names_unchanged(self):  # 正名面照常
        s, b = self.call("v3/message_pull", {}, self.root)
        self.assertEqual((s, "messages" in b), (200, True))
        tid = self.mk()
        self.to_running(tid)
        s, b = self.call("v3/message_post", {"task": tid, "kind": "note",
                                             "body": "x"}, self.root)
        self.assertEqual(s, 200)


if __name__ == "__main__":
    unittest.main()
