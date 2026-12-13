"""Req: F337 — P1B 出口契约：跨层 mailbox 契约与 catalog 驱动 mailbox 文档。

复用 F336 传输夹具与 catalog 矩阵（禁重复已覆盖场景）：restart after
bind/ack（游标/凭据存续、ack 幂等重放跨重启）；cursor 随 principal 非
session；task/direct/system HTTP pull/ack；peer/staff 只读共享 list；
get 缺席/foreign ok=true result=null 经 MCP；token 零泄漏
HTTP/MCP/journal；二次维护零新增墓碑复合。文档：v4-mailbox.md 逐字
再生、仅 message 资源行、静态规范段、负向 probe、identity/task 零混入。
"""
import json
import os
import pathlib
import subprocess
import sys
import unittest

from agorad.api.catalog import (render_identity_markdown,
                                render_message_markdown,
                                render_task_markdown)
from agorad.application.identity import IdentityService
from agorad.application.mailbox import MailboxService
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.transport.http_v4 import MessageHttpV4, make_message_test_server
from tests import v3_harness as harness
from tests.v4.test_message_transport import (MESSAGE_EXPECTED, _HttpBase,
                                             _msg)
from tests.v4.test_identity_transport import BOOT
from tests.v4.test_mcp_v4 import MCP_PATH, _McpProc

DOCS = pathlib.Path(__file__).resolve().parents[2] / "docs" / "api"
NOW = 1_700_000_000_000
WIN = 2_592_000_000  # 30 天毫秒


class TestMailboxDoc(_HttpBase):
    def test_mailbox_doc_regen_exact(self):  # Req: F337
        doc = self.app.catalog_document()
        self.assertEqual(
            render_message_markdown(doc),
            (DOCS / "v4-mailbox.md").read_text(encoding="utf-8"))
        # identity/task 文档零改动：23 动作合流下子集投影逐字节再生
        self.assertEqual(
            render_identity_markdown(doc),
            (DOCS / "v4-identity.md").read_text(encoding="utf-8"))
        self.assertEqual(
            render_task_markdown(doc),
            (DOCS / "v4-task.md").read_text(encoding="utf-8"))

    def test_doc_message_only_rows(self):  # Req: F337
        text = (DOCS / "v4-mailbox.md").read_text(encoding="utf-8")
        rows = [ln for ln in text.splitlines() if ln.startswith("| ")]
        for res in ("credential", "session", "system", "task"):
            self.assertFalse([x for x in rows
                              if x.split("|")[1].strip()
                              .startswith(res + ".")], res)  # 资源过滤
        for res, act in MESSAGE_EXPECTED:
            row = next(ln for ln in rows
                       if ln.startswith(f"| {res}.{act} |"))
            self.assertIn("True（operation_id 必填）" if MESSAGE_EXPECTED[
                (res, act)][0] else "False（可省）", row, act)
        for head in ("# Agora API v4 mailbox 面（生成文档）", "## 版本",
                     "api_version: 4", "catalog_version: 5",
                     "## 信封（静态规范）", "## 动作表",
                     "## 错误映射", "| unauthorized | 403 | -32003 |"):
            self.assertIn(head, text)

    def test_doc_static_semantics(self):  # Req: F337——静态规范段齐备
        text = (DOCS / "v4-mailbox.md").read_text(encoding="utf-8")
        self.assertIn("## message 通道与游标语义（静态规范）", text)
        self.assertIn("ok=true、result=null（不是 404", text)  # get 缺席语义
        for frag in ("task＝链边 owner/assignee 互发",  # channel ACL
                     "peer＝worker 同仓广播", "staff＝root/dispatcher",
                     "system channel 与系统 kind 用户一律 403",
                     "cursor 按 principal 键而非 session",  # 游标语义
                     "pull＝个人 inbox 只读投影", "最新 200 条",
                     "expected_cursor_version 漂移 409",  # 保留策略
                     "created_at_ms<now-30 天", "二次维护零新增墓碑",
                     "不入 HTTP/MCP 面"):
            self.assertIn(frag, text, frag)

    def test_probe_message_face_dynamic(self):  # Req: F337——防静态模板
        from agorad.api import ActionSpec, ApiCatalog
        repo = (DOCS / "v4-mailbox.md").read_text(encoding="utf-8")
        cat = ApiCatalog()
        cat.register(ActionSpec(resource="message", action="probe",
                                entry="message", mutation=False,
                                roles=("root",)))
        text = render_message_markdown(cat.catalog_document())
        self.assertIn("| message.probe |", text)
        self.assertNotEqual(text, repo)  # 注册 message.probe 后文本变化
        for other in (render_identity_markdown(cat.catalog_document()),
                      render_task_markdown(cat.catalog_document())):
            self.assertNotIn("| message.probe |", other)  # 零混入他面
            self.assertNotIn("| message.get |", other)
        cat.register(ActionSpec(resource="message", action="pong",
                                entry="message", mutation=False,
                                roles=("root",)))
        self.assertNotEqual(render_message_markdown(cat.catalog_document()),
                            text)  # 再注册文本再变


class TestCrossLayerRestart(_HttpBase):
    def _fresh_server(self):
        """同 home 重建 store/service/app/server（进程重启等价面）。"""
        store = GitStore(self.home.state)
        ops = OperationService(store)
        svc = IdentityService(store, ops, home=self.home.path,
                              sessions=self.sessions)
        app = MessageHttpV4(svc, TaskService(store, ops), MailboxService(
            store, ops), store=store, home=self.home.path)
        server = make_message_test_server(app)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        old, self.base = self.base, (
            f"http://127.0.0.1:{server.server_address[1]}")
        self.addCleanup(setattr, self, "base", old)
        return server

    def test_restart_after_bind(self):  # Req: F337
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("session", "heartbeat", {}, token=tok1,
                               session=sid1)
        self.assertEqual((st, env["result"]["principal_id"]),
                         (200, self.repos["ses-w1"][0]))
        self._fresh_server()
        st, env = self._action("session", "heartbeat", {}, token=tok1,
                               session=sid1)
        self.assertEqual((st, env["result"]["principal_id"]),
                         (200, self.repos["ses-w1"][0]))  # 凭据跨重启
        st, env = self._action("message", "pull", {}, token=tok1,
                               session=sid1)
        self.assertEqual((st, env["ok"], env["result"]["inbox"]),
                         (200, True, {"last_ack_sequence": 0,
                                      "cursor_version": 0}))

    def test_restart_after_ack_and_replay(self):  # Req: F337
        self._mk("worker", {"channel": "peer", "kind": "note",
                            "body": "c", "tag": "claim"})
        top = self.store.messages_v4_all()[-1]["sequence"]
        st, env = self._action("message", "ack",
                               {"through_sequence": top,
                                "expected_cursor_version": 0},
                               token=self.repos["ses-w1"][1],
                               session="ses-w1", operation_id="op-rs1")
        self.assertEqual((st, env["ok"], env["result"]["reentered"]),
                         (200, True, False))
        self._fresh_server()  # ack 后「崩溃」重启：游标持久可续
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("message", "pull", {}, token=tok1,
                               session=sid1)
        self.assertEqual((env["result"]["inbox"],
                          [i["id"] for i in env["result"]["items"]]),
                         ({"last_ack_sequence": top, "cursor_version": 1},
                          []))  # 不重投递
        st, env = self._action("message", "ack",
                               {"through_sequence": top,
                                "expected_cursor_version": 0},
                               token=tok1, session=sid1,
                               operation_id="op-rs1")  # 同 op 跨重启重放
        self.assertEqual((st, env["ok"], env["result"]["reentered"]),
                         (200, True, True))

    def test_cursor_follows_principal_not_session(self):  # Req: F337
        tok1 = self.repos["ses-w1"][1]
        m = self._mk("worker", {"channel": "peer", "kind": "note",
                                "body": "c", "tag": "claim"})
        top = m["sequence"]
        st, env = self._action("message", "ack",
                               {"through_sequence": top,
                                "expected_cursor_version": 0},
                               token=tok1, session="ses-w1",
                               operation_id="op-cp1")
        self.assertEqual((st, env["ok"]), (200, True))
        self.sessions.alive_set = {"ses-w1r"}  # 探活闸：仅新号活
        out = self.svc.redispatch_worker_identity("ag-mw1", "ses-w1r")
        tok_r = self._token_of(out["credential"])
        st, env = self._action("message", "pull", {}, token=tok_r,
                               session="ses-w1r", request_id="rq-cp")
        self.assertEqual((st, env["result"]["inbox"]),
                         (200, {"last_ack_sequence": top,
                                "cursor_version": 1}))  # 游标随 principal
        self.assertEqual(env["meta"]["request_id"], "rq-cp")  # 非 null
        st, _ = self._action("message", "pull", {}, token=tok1,
                             session="ses-w1")
        self.assertEqual(st, 401)  # 旧 session token 已撤


class TestInboxChannelsHttp(_HttpBase):
    def test_task_direct_system_pull_ack(self):  # Req: F337
        t = self._task_of["ses-w1"]
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("message", "create",
                               {"channel": "task", "kind": "note",
                                "body": "t", "task_id": t.id},
                               token=tok1, session=sid1,
                               operation_id="op-ch1")
        self.assertEqual(st, 200, env)
        m_task = env["result"]
        st, env = self._action("message", "create",
                               {"channel": "direct", "kind": "coord",
                                "body": "d", "to_principal_id": self.d_pid},
                               token=self.root_token,
                               operation_id="op-ch2")
        self.assertEqual(st, 200, env)
        m_direct = env["result"]
        with self.store.uow():  # system channel 无用户 create 路由（伪造拒）
            m_sys = self.store.put_message_v4(_msg(
                "msg-sys-ch", channel="system", kind="system",
                to=self.d_pid, frm=BOOT))
        st, env = self._action("message", "pull", {}, token=self.d_token,
                               session="ses-md")
        self.assertEqual((st, env["ok"]), (200, True), env)
        items = env["result"]["items"]
        self.assertEqual([i["channel"] for i in items],
                         ["task", "direct", "system"])  # 升序全通道
        self.assertEqual([i["id"] for i in items],
                         [m_task["id"], m_direct["id"], m_sys["id"]])
        self.assertEqual(env["result"]["inbox"],
                         {"last_ack_sequence": 0, "cursor_version": 0})
        top = max(m_task["sequence"], m_direct["sequence"],
                  m_sys["sequence"])
        st, env = self._action("message", "ack",
                               {"through_sequence": top,
                                "expected_cursor_version": 0},
                               token=self.d_token, session="ses-md",
                               operation_id="op-ch3")
        self.assertEqual((st, env["ok"], env["result"]["reentered"],
                          env["result"]["cursor_version"]),
                         (200, True, False, 1))
        st, env = self._action("message", "pull", {}, token=self.d_token,
                               session="ses-md")
        self.assertEqual((env["result"]["items"],
                          env["result"]["inbox"]["cursor_version"]),
                         ([], 1))  # ack 后清空


class TestReadOnlyShared(_HttpBase):
    def test_peer_staff_list_zero_journal_write(self):  # Req: F337
        self._mk("worker", {"channel": "peer", "kind": "note",
                            "body": "c", "tag": "claim"})
        self._mk("root", {"channel": "staff", "kind": "note",
                          "body": "b", "repo": "/repo/staff"})
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        tok2, sid2 = self.repos["ses-w2"][1], "ses-w2"
        before = harness.GitJournalObserver(self.home.state).paths()
        for tok, sid in ((tok1, sid1), (tok2, sid2)):  # 同仓共享只读
            for channel in ("peer", "staff"):
                st, env = self._action("message", "list",
                                       {"channel": channel},
                                       token=tok, session=sid)
                self.assertEqual((st, env["ok"]), (200, True), channel)
        self.assertEqual(harness.GitJournalObserver(
            self.home.state).paths(), before)  # list 零 journal 写
        st, env = self._action("message", "list", {"channel": "peer"},
                               token=self.d_token, session="ses-md")
        self.assertEqual(env["result"]["items"], [])  # 无份不出列


class TestMcpGetNullAndZeroToken(_HttpBase):
    def setUp(self):
        super().setUp()
        env = dict(os.environ, AGORAD_URL=self.base)
        self.mcp = _McpProc(subprocess.Popen(
            [sys.executable, MCP_PATH], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env, cwd=os.path.dirname(MCP_PATH)))
        self.addCleanup(self.mcp.close)
        self.mcp.rpc("initialize")

    def test_get_absent_foreign_null_over_mcp(self):  # Req: F337
        s = self._mk("root", {"channel": "staff", "kind": "note",
                              "body": "b", "repo": "/repo/staff"})
        tok3, sid3 = self.repos["ses-w3"][1], "ses-w3"  # 异仓 worker
        for mid in (s["id"], "msg-missing"):
            out = self.mcp.call("message_get", {
                "message_id": mid,
                "_meta": {"agora": {"token": tok3, "session_id": sid3}}})
            self.assertNotIn("error", out, mid)  # 非 404 非错误
            env = out["result"]["structuredContent"]
            self.assertEqual((env["ok"], env["result"]), (True, None))
            self.assertTrue(env["meta"]["request_id"])  # request_id 非 null

    def test_http_mcp_journal_zero_token(self):  # Req: F337
        responses = []
        for role, params in (
                ("root", {"channel": "staff", "kind": "note", "body": "s",
                          "repo": "/repo/staff"}),
                ("dispatcher", {"channel": "direct", "kind": "coord",
                                "body": "d", "to_principal_id": self.d_pid}),
                ("worker", {"channel": "peer", "kind": "note", "body": "p",
                            "tag": "claim"})):
            m = self._mk(role, params)
            responses.append(("create:" + role, json.dumps(m)))
            st, env = self._action("message", "get",
                                   {"message_id": m["id"]},
                                   token=self.root_token)
            self.assertEqual((st, env["ok"]), (200, True))
            responses.append(("get:" + role, json.dumps(env)))
        top = self.store.messages_v4_all()[-1]["sequence"]
        st, env = self._action("message", "ack",
                               {"through_sequence": top,
                                "expected_cursor_version": 0},
                               token=self.d_token, session="ses-md",
                               operation_id="op-zt1")
        self.assertEqual(st, 200, env)
        responses.append(("ack", json.dumps(env)))
        out = self.mcp.call("message_pull", {
            "_meta": {"agora": {"token": self.d_token,
                                "session_id": "ses-md"}}})
        env = out["result"]["structuredContent"]
        self.assertTrue(env["ok"] and env["meta"]["request_id"])
        responses.append(("mcp:pull", json.dumps(out)))
        tokens = [p.read_bytes() for p in
                  pathlib.Path(self.home.path).rglob("credential.token")]
        self.assertGreater(len(tokens), 5)  # 扫描面非空
        for raw in tokens:
            for label, text in responses:
                self.assertNotIn(raw, text.encode(), label)  # 响应零明文
        for p in pathlib.Path(self.home.state).rglob("*"):
            if p.is_file():  # journal blob 零 token 明文
                blob = p.read_bytes()
                for raw in tokens:
                    self.assertNotIn(raw, blob, f"journal 泄漏: {p}")


class TestRetentionSecondPass(_HttpBase):
    def test_second_maintain_zero_new_tombstones_http_hidden(self):
        # Req: F337——复合：维护一次→HTTP 不可见；再维护零新增墓碑
        with self.store.uow():
            self.store.put_message_v4(_msg(
                "msg-old-b1", channel="staff", repo="/repo/staff",
                created=NOW - WIN - 1, frm=BOOT))
        self.assertEqual(self.mbox.maintain_retention(NOW, "op-b1"),
                         {"expired": 1, "kept": 0})
        st, env = self._action("message", "get", {
            "message_id": "msg-old-b1"}, token=self.root_token)
        self.assertEqual((st, env["ok"], env["result"]), (200, True, None))
        obs = harness.GitJournalObserver(self.home.state)
        before = [p for p in obs.paths()
                  if p.startswith("objects/v4-message-tombstones/")]
        self.assertEqual(len(before), 1)
        self.assertEqual(self.mbox.maintain_retention(NOW, "op-b2"),
                         {"expired": 0, "kept": 0})  # 二次维护零新增
        self.assertEqual(
            [p for p in obs.paths()
             if p.startswith("objects/v4-message-tombstones/")], before)


if __name__ == "__main__":
    unittest.main()
