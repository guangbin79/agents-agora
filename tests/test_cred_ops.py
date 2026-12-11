"""Req: F268 — 凭据生命周期 root 通道：/root_rotate、/cred_revoke 两 legacy
根路由内部端点＋CLI rotate-root/revoke 两动词。

断言清单（任务页 ag-87d39b，逐条机械判定；HTTP 面用真实服务夹具
test_v3_server._Base——临时 home，不触真实部署 root 牌）：
a. /root_rotate：旧 root 牌立即 401，新牌（回读 root.token）可用，落
   root_rotated 审计（authsvc.rotate_root 事件行），响应体不含牌文本。
b. /cred_revoke：目标 sid 的牌立即 401；不存在的 sid 回 revoked=false；
   吊销落 cred_revoked 审计行。
c. 两个端点：无牌得 401；dispatcher 牌与 worker 牌得 403 并落
   auth_denied 审计（判据同 _task_alarm）。
d. worker 牌被吊销后，其在飞任务的 cancel 路径不受影响（撤牌幂等）。
e. CLI 两动词的成功与失败退出码有测试锚（discover/_call 取数缝桩）；
   agora --help 列出两动词。
f. GET /v3/tools 条目数不扩（CATALOG＋旧别名计数不变），两新端点不在
   工具面（不扩 CATALOG 与 MCP 面——工具计数保持派发单裁定值）。
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from agorad import contracts
from tests.test_v3_server import _Base

ROOT = Path(__file__).resolve().parent.parent

_loader = importlib.machinery.SourceFileLoader("agora_cli", str(ROOT / "agora"))
_spec = importlib.util.spec_from_loader("agora_cli", _loader)
agora = importlib.util.module_from_spec(_spec)
_loader.exec_module(agora)


def _run_cli(argv, env_over=None):
    """in-process CLI 运行：rc＝退出码，out/err＝输出
    （test_root_channel 同法；OPENCODE_SESSION_ID 缺省清出）。"""
    env = {k: v for k, v in os.environ.items() if k != "OPENCODE_SESSION_ID"}
    env.update(env_over or {})
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env, clear=True), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = agora.main(argv)
    return rc, out.getvalue(), err.getvalue()


def _events(self, event):
    return [e for e in self.stack.storage.events_all() if e.event == event]


class TestRootRotateEndpoint(_Base):
    """断言 a：/root_rotate 真实服务夹具（临时 home）。"""

    def test_old_dead_new_works_audit_body_clean(self):  # Req: F268
        old = self.root
        s, b = self.call("root_rotate", {}, old)
        self.assertEqual((s, b), (200, {"rotated": True}))
        new = json.loads((self.home.agora / "root.token")
                         .read_text(encoding="utf-8"))["token"]
        body = json.dumps(b)  # 响应体不含任何牌文本（新旧均不进响应）
        self.assertNotIn(old, body)
        self.assertNotIn(new, body)
        self.assertNotEqual(new, old)
        s2, _ = self.call("cred_revoke", {"sid": "ses-x"}, old)
        self.assertEqual(s2, 401)  # 旧 root 牌立即废
        s3, b3 = self.call("cred_revoke", {"sid": "ses-x"}, new)
        self.assertEqual((s3, b3), (200, {"revoked": False}))  # 新牌可用
        self.assertEqual(len(_events(self, "root_rotated")), 1)  # 事件审计


class TestRootOpsAuditActor(_Base):
    """Req: F295 b：enforce/root_rotate 审计 actor＝操作者会话（root 牌带
    X-Agora-Sid 时即 _bind_caller 归属 sid）；无头调用 actor="root"。"""

    SID = "ses-ops-f295"

    def test_actor_follows_session_header(self):  # Req: F295 b
        s, b = self.call("enforce", {"on": True}, self.root, sid=self.SID)
        self.assertEqual((s, b), (200, {"enforce_on": True}))
        s, b = self.call("root_rotate", {}, self.root, sid=self.SID)
        self.assertEqual((s, b), (200, {"rotated": True}))
        acts = {e.event: e.actor for e in self.stack.storage.events_all()
                if e.event in ("enforce_on", "root_rotated")}
        self.assertEqual(acts, {"enforce_on": self.SID,
                                "root_rotated": self.SID})

    def test_headless_actor_is_root(self):  # Req: F295 b
        self.assertEqual(self.call("enforce", {"on": True}, self.root),
                         (200, {"enforce_on": True}))
        self.assertEqual(self.call("root_rotate", {}, self.root),
                         (200, {"rotated": True}))
        acts = {e.event: e.actor for e in self.stack.storage.events_all()
                if e.event in ("enforce_on", "root_rotated")}
        self.assertEqual(acts, {"enforce_on": "root",
                                "root_rotated": "root"})


class TestCredRevokeEndpoint(_Base):
    """断言 b：/cred_revoke 目标牌即废＋不存在 sid revoked=false。"""

    def test_revoke_worker_token_and_missing_sid(self):  # Req: F268
        tid = self.mk()
        wsid, wtok = self.dispatch(tid)
        s, b = self.call("cred_revoke", {"sid": wsid}, self.root)
        self.assertEqual((s, b), (200, {"revoked": True}))
        s2, _ = self.call("board", {"task": tid}, wtok)
        self.assertEqual(s2, 401)  # 目标 sid 牌立即废
        s3, b3 = self.call("cred_revoke", {"sid": "ses-nope"}, self.root)
        self.assertEqual((s3, b3), (200, {"revoked": False}))  # 幂等空撤
        rows = _events(self, "cred_revoked")
        self.assertEqual(len(rows), 2)  # 吊销与空撤均落审计行
        notes = [(r.detail or {}).get("note", "") for r in rows]
        self.assertTrue(any(wsid in n and "revoked=true" in n for n in notes))
        self.assertTrue(any("ses-nope" in n and "revoked=false" in n
                            for n in notes))
        s4, _ = self.call("cred_revoke", {"sid": "root"}, self.root)
        self.assertEqual(s4, 400)  # daemon 身份钉死位拒（root 通道自锁防）
        self.assertEqual(self.call("cred_revoke", {"sid": "ses-nope"},
                                   self.root)[0], 200)  # root 牌仍可用


class TestEndpointAuth(_Base):
    """断言 c：无牌 401；dispatcher/worker 牌 403＋auth_denied 审计。"""

    def test_no_token_is_401(self):  # Req: F268
        self.assertEqual(self.call("root_rotate", {})[0], 401)
        self.assertEqual(self.call("cred_revoke", {"sid": "ses-x"})[0], 401)

    def test_non_root_403_with_auth_denied_audit(self):  # Req: F268
        tid = self.mk()
        wsid, wtok = self.dispatch(tid)
        dtok, _ = self.stack.auth.issue("ses-d9", "dispatcher")
        cases = (("root_rotate", {}, dtok, "root_rotate", "role=dispatcher"),
                 ("cred_revoke", {"sid": wsid}, wtok, "cred_revoke",
                  "role=worker"))
        for path, body, tok, tool, note in cases:
            with self.subTest(tool=tool):
                s, b = self.call(path, body, tok)
                self.assertEqual(s, 403, b)
        rows = _events(self, "auth_denied")
        self.assertEqual({(r.detail["tool"], r.detail["note"]) for r in rows},
                         {(c[3], c[4]) for c in cases})


class TestRevokeThenCancel(_Base):
    """断言 d：worker 牌吊销后其在飞任务 cancel 路径不受影响（撤牌幂等）。"""

    def test_cancel_path_unaffected_by_revoked_worker(self):  # Req: F268
        tid = self.mk()
        wsid, wtok = self.to_running(tid)
        s, b = self.call("cred_revoke", {"sid": wsid}, self.root)
        self.assertEqual(b, {"revoked": True})
        s2, b2 = self.call("cred_revoke", {"sid": wsid}, self.root)
        self.assertEqual(b2, {"revoked": False})  # 重撤幂等
        s3, b3 = self.call("task_cancel", {"task": tid}, self.root)
        self.assertEqual(s3, 200, b3)
        self.assertGreaterEqual(b3["cancelled"], 1)
        self.assertEqual(self.stack.storage.get_task(tid).state, "cancelled")


class TestToolFaceStable(_Base):
    """断言 f：GET /v3/tools 条目数不扩，两新端点不在工具面。"""

    def test_tools_count_unchanged_no_new_entries(self):  # Req: F268
        s, b = self.call("v3/tools", method="GET")
        self.assertEqual(s, 200)
        names = [t["name"] for t in b["tools"]]
        self.assertEqual(len(names),
                         len(contracts.CATALOG) + len(contracts.LEGACY_TO_V3))
        self.assertEqual(len(names), len(set(names)))
        self.assertNotIn("root_rotate", names)
        self.assertNotIn("cred_revoke", names)


class TestCliVerbs(unittest.TestCase):
    """断言 e：CLI 两动词退出码锚（discover/_call 取数缝桩）＋--help。"""

    def test_rotate_root_success_reads_new_token(self):  # Req: F268
        toks = iter(["old-tok", "new-tok"])
        seen = []

        def fake_call(base, token, path, body, **kw):
            seen.append((path, token))
            return {"rotated": True}

        with mock.patch.object(agora, "discover",
                               lambda: ("http://x", next(toks))), \
                mock.patch.object(agora, "_call", fake_call):
            rc, out, err = _run_cli(["rotate-root"])
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(seen, [("/root_rotate", "old-tok")])
        self.assertIn("rotated", out)

    def test_rotate_root_reject_is_exit_2(self):  # Req: F268
        with mock.patch.object(agora, "discover",
                               lambda: ("http://x", "old")), \
                mock.patch.object(agora, "_call", mock.Mock(
                    side_effect=agora.Rejected("HTTP 401: /root_rotate"))):
            rc, out, err = _run_cli(["rotate-root"])
        self.assertEqual(rc, 2)
        self.assertIn("401", err)

    def test_rotate_root_stale_reread_is_exit_2(self):  # Req: F268
        # 回读 root.token 未见新牌（与旧牌同值）＝失败
        with mock.patch.object(agora, "discover",
                               lambda: ("http://x", "same")), \
                mock.patch.object(agora, "_call",
                                  lambda *a, **k: {"rotated": True}):
            rc, out, err = _run_cli(["rotate-root"])
        self.assertEqual(rc, 2)
        self.assertTrue(err.strip())

    def test_revoke_success_exit_0(self):  # Req: F268
        seen = []
        with mock.patch.object(agora, "discover",
                               lambda: ("http://x", "root-tok")), \
                mock.patch.object(agora, "_call",
                                  lambda b, t, p, body, **kw:
                                  seen.append(body) or {"revoked": True}):
            rc, out, err = _run_cli(["revoke", "ses-x1"])
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(seen, [{"sid": "ses-x1"}])

    def test_revoke_no_token_exit_1(self):  # Req: F268
        with mock.patch.object(agora, "discover",
                               lambda: ("http://x", "root-tok")), \
                mock.patch.object(agora, "_call",
                                  lambda *a, **k: {"revoked": False}):
            rc, out, err = _run_cli(["revoke", "ses-x1"])
        self.assertEqual(rc, 1)
        self.assertIn("ses-x1", out)

    def test_revoke_bad_shape_exit_2_no_http(self):  # Req: F268
        boom = mock.Mock()
        with mock.patch.object(agora, "discover",
                               lambda: ("http://x", "root-tok")), \
                mock.patch.object(agora, "_call", boom):
            rc, out, err = _run_cli(["revoke", "ses/a"])
        self.assertEqual(rc, 2)
        boom.assert_not_called()  # 客户端形态校验先行，零 HTTP
        self.assertIn("ses/a", err)

    def test_revoke_unreachable_exit_2(self):  # Req: F268
        with mock.patch.object(agora, "discover",
                               lambda: ("http://x", "root-tok")), \
                mock.patch.object(agora, "_call", mock.Mock(
                    side_effect=agora.Transient("conn refused"))):
            rc, out, err = _run_cli(["revoke", "ses-x1"])
        self.assertEqual(rc, 2)

    def test_verbs_carry_session_header(self):  # Req: F268
        # 会话头先例（dispatch/cancel 同口径）：审计 actor 记操作者会话
        seen = []

        def fake(b, t, p, body, headers=None, **kw):
            seen.append((p, headers))
            return {"revoked": True}

        with mock.patch.object(agora, "discover",
                               lambda: ("http://x", "root-tok")), \
                mock.patch.object(agora, "_call", fake):
            rc, _, _ = _run_cli(["revoke", "ses-x1"],
                                {"OPENCODE_SESSION_ID": "ses-op"})
        toks = iter(["old-tok", "new-tok"])
        with mock.patch.object(agora, "discover",
                               lambda: ("http://x", next(toks))), \
                mock.patch.object(agora, "_call", fake):
            rc2, _, _ = _run_cli(["rotate-root"],
                                 {"OPENCODE_SESSION_ID": "ses-op"})
        self.assertEqual(rc, 0)
        self.assertEqual(rc2, 0)
        self.assertEqual(seen, [("/cred_revoke",
                                 {"X-Agora-Sid": "ses-op"}),
                                ("/root_rotate",
                                 {"X-Agora-Sid": "ses-op"})])

    def test_help_lists_verbs(self):  # Req: F268
        p = subprocess.run([sys.executable, str(ROOT / "agora"), "--help"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0)
        self.assertIn("rotate-root", p.stdout)  # 顶层子命令清单
        self.assertIn("revoke", p.stdout)


if __name__ == "__main__":
    unittest.main()
