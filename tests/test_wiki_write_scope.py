"""Req: F264 — worker wiki_write 收窄到交接命名空间 handoff/。

背景：wiki_write 此前对三角色全开（contracts.py roles=_ANY），服务端只
拒 wiki/ 前缀与 tasks/ 首段——worker 可覆写派发方的 orch/、why/、
reported.md、drafts/。裁定：worker 牌写面按 resolve 后落点首段判
（与 tasks 独占守卫同法，防 x/../orch 词法绕过），仅 handoff/ 放行，
其余 403 forbidden（拒因点名「worker 仅可写 handoff/」）；root 与
dispatcher 不变；读面 wiki_read 不动。

S1 worker 牌 handoff/x.md 200 且落盘；orch/x.md、why/x.md、
   reported.md、drafts/x.md 403 且零落盘（含目录）
S2 归一化绕过形 ./orch/x.md、q/../orch/x.md → 403 零落盘
S3 worker append 模式写 orch/x.md → 403，原文逐字节不变
S4 dispatcher 牌与 root 牌写 orch/x.md → 200（现状不变）
S5 worker 牌 wiki_read orch/x.md → 200（读面不变）
"""
import unittest
from pathlib import Path

from tests.test_v3_server import _Base as V3Base


class TestV3WikiWriteScope(V3Base):  # Req: F264
    def setUp(self):
        super().setUp()
        self.wsid, self.wtok = self.dispatch(self.mk())
        self.wiki = Path(self.home.path) / "wiki"

    def _w(self, path, body):
        return self.call("v3/wiki_write", {"path": path, **body}, self.wtok)

    def test_s1_worker_handoff_only(self):  # Req: F264（断言 a）
        st, r = self._w("handoff/x.md", {"text": "交接\n"})
        self.assertEqual((st, r), (200, {"ok": True}))
        self.assertEqual(
            (self.wiki / "handoff" / "x.md").read_text(encoding="utf-8"),
            "交接\n")
        for path in ("orch/x.md", "why/x.md", "reported.md", "drafts/x.md"):
            st, r = self._w(path, {"text": "x"})
            self.assertEqual((st, r["error"]["code"]), (403, "forbidden"),
                             path)
            self.assertIn("worker 仅可写 handoff/", r["error"]["message"],
                          path)
            self.assertFalse((self.wiki / path).exists(), path)  # 零落盘
            if path != "reported.md":  # 父目录非 wiki 根才查目录未建
                self.assertFalse((self.wiki / path).parent.is_dir(), path)

    def test_s2_normalization_bypass_rejected(self):  # Req: F264（断言 b）
        for path in ("./orch/x.md", "q/../orch/x.md"):
            st, r = self._w(path, {"text": "x"})
            self.assertEqual((st, r["error"]["code"]), (403, "forbidden"),
                             path)
            self.assertFalse((self.wiki / "orch").exists(), path)

    def test_s3_append_mode_rejected_bytes_unchanged(self):  # Req: F264（断言 c）
        page = self.wiki / "orch" / "x.md"
        page.parent.mkdir(parents=True)
        page.write_bytes(b"base-bytes\n")
        st, r = self._w("orch/x.md", {"text": "inject\n", "mode": "append"})
        self.assertEqual((st, r["error"]["code"]), (403, "forbidden"))
        self.assertEqual(page.read_bytes(), b"base-bytes\n")  # 逐字节不变

    def test_s4_dispatcher_and_root_unaffected(self):  # Req: F264（断言 d）
        s, b = self.call("cred_for_sid", {"sid": "ses-dsp"}, self.root)
        self.assertEqual((s, b.get("role")), (200, "dispatcher"))
        for tok in (b["token"], self.root):
            st, r = self.call("v3/wiki_write",
                              {"path": "orch/x.md", "text": "x"}, tok)
            self.assertEqual((st, r), (200, {"ok": True}), tok)

    def test_s5_worker_read_face_unchanged(self):  # Req: F264（断言 e）
        st, r = self.call("v3/wiki_write",
                          {"path": "orch/x.md", "text": "dsp\n"}, self.root)
        self.assertEqual((st, r), (200, {"ok": True}))
        st, r = self.call("v3/wiki_read", {"path": "orch/x.md"}, self.wtok)
        self.assertEqual((st, r["text"]), (200, "dsp\n"))


if __name__ == "__main__":
    unittest.main()
