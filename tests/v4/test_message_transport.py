"""Req: F336 — peer/staff 保留策略（独立 v4-message-tombstones 墓碑族）
与 message HTTP/MCP 动作测试。

retention：30 天边界（created_at_ms<now-30天才过期）与每 repo/channel
最新 200 条淘汰；task/direct/system 永不过期不计数；墓碑写独立对象族
（原消息对象与 sequence 零改写、历史版本留树、latest-wins 按 message id
折叠）；store 三读面返回原文＋墓碑合并视图（expired_at_ms 仅墓碑后才有），
get/list 过滤仅在 application 层；维护经 OperationService（principal 固定
pr-root-bootstrap、全载荷幂等、二次维护零新增墓碑、不入 HTTP/MCP 面）；
ack 游标不回退、已提交最大号与跳号空洞判断不受过滤破坏；分页 cursor 与
保留策略不混淆。HTTP：MessageHttpV4(TaskHttpV4) 子类叠加注册 5 动作
（create/ack mutation=True、get 缺席/foreign ok=true result=null）、
TaskHttpV4 既有 catalog 动作集零改动、独立 make_message_test_server、
逐角色正例与 foreign 错误码；MCP 通用代理 catalog 驱动（structuredContent、
request_id 非 null、ERROR_MCP 单源、无第二路由/错误表）。
"""
import json
import os
import subprocess
import sys
import unittest

from agorad.api import ApiError
from agorad.application.mailbox import MailboxService
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore, NoActiveUnitOfWork, StorageError
from agorad.model import TaskCreateSpec
from agorad.transport.http_v4 import (MessageHttpV4, TaskHttpV4,
                                      make_message_test_server)
from tests import v3_harness as harness
from tests.v4.test_identity_transport import BOOT, EXPECTED, _Base as _IdBase
from tests.v4.test_mcp_v4 import MCP_PATH, _McpProc
from tests.v4.test_task_transport import TASK_EXPECTED

NOW = 1_700_000_000_000
WIN = 2_592_000_000  # 30 天毫秒
ANY3 = ("root", "dispatcher", "worker")
# (resource, action) → (mutation, telemetry, roles, scope)——message 面目录
MESSAGE_EXPECTED = {
    ("message", "ack"): (True, False, ANY3, "own"),
    ("message", "create"): (True, False, ANY3, "own"),
    ("message", "get"): (False, False, ANY3, "own"),
    ("message", "list"): (False, False, ANY3, "own"),
    ("message", "pull"): (False, False, ANY3, "own"),
}


def _msg(mid, *, channel="peer", repo="repo-a", created=NOW, to=None,
         frm="pr-root", kind="note", tag=None, task_id=None, body="b"):
    return {"id": mid, "sequence": 0, "channel": channel, "kind": kind,
            "task_id": task_id, "repo": repo, "from_principal_id": frm,
            "to_principal_id": to, "body": body, "tag": tag,
            "created_at_ms": created, "wake": False}


class _SvcBase(unittest.TestCase):
    """纯服务层夹具：GitStore＋OperationService＋MailboxService（钟固定）。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.now = NOW
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.mbox = MailboxService(self.store, self.ops,
                                   clock=lambda: self.now)
        with self.store.uow():
            for pid, role in (("pr-root", "root"), ("pr-d1", "dispatcher"),
                              ("pr-d2", "dispatcher"), ("pr-w1", "worker"),
                              ("pr-w2", "worker")):
                self.store.put_principal(pid, role)

    def seed(self, mid, **kw):
        with self.store.uow():
            return self.store.put_message_v4(_msg(mid, **kw))

    def maintain(self, op, now=NOW):
        return self.mbox.maintain_retention(now, op)

    def paths(self, prefix):
        obs = harness.GitJournalObserver(self.home.state)
        return sorted(p for p in obs.paths() if p.startswith(prefix))

    def visible(self, actor, role, **kw):
        return [r["id"] for r in
                self.mbox.list(actor, role, **kw)["items"]]

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def tasks_for(self, owner, assignee, op, group=None, repo="/repo/x"):
        tasks = TaskService(self.store, self.ops, clock=lambda: self.now)
        t = tasks.create(owner, "dispatcher", TaskCreateSpec(
            goal="g", group=group,
            execution={"project_dir": repo} if repo else {}), op)
        return tasks.assign_for_dispatch(t.id, assignee, t.version)


class TestRetention30Day(_SvcBase):
    def test_boundary_and_never_channels(self):  # Req: F336
        self.seed("s-old", channel="staff", created=NOW - WIN - 1)
        self.seed("s-edge", channel="staff", created=NOW - WIN)
        self.seed("s-new", channel="staff", created=NOW - 1)
        self.seed("t-old", channel="task", task_id="ag-1", to="pr-d1",
                  frm="pr-w1", created=NOW - WIN - 1)
        self.seed("d-old", channel="direct", to="pr-d1", frm="pr-root",
                  kind="coord", created=NOW - WIN - 1)
        self.seed("y-old", channel="system", to="pr-d1", kind="system",
                  created=NOW - WIN - 1)
        out = self.maintain("op-r1")
        self.assertEqual(out, {"expired": 1, "kept": 5})
        tombed = self.store.get_message_tombstone_v4("s-old")
        self.assertEqual((tombed["message_id"], tombed["expired_at_ms"]),
                         ("s-old", NOW))
        self.assertIsNone(self.store.get_message_tombstone_v4("s-edge"))
        # 合并视图：仅墓碑后有 expired_at_ms；原文零改写
        row = self.store.get_message_v4("s-old")
        self.assertEqual((row["expired_at_ms"], row["body"], row["channel"]),
                         (NOW, "b", "staff"))
        for mid in ("s-edge", "s-new", "t-old", "d-old", "y-old"):
            self.assertNotIn("expired_at_ms",
                             self.store.get_message_v4(mid),
                             mid)  # task/direct/system 全保留
        self.assertEqual([m["id"] for m in self.store.messages_v4_all()
                          if "expired_at_ms" in m], ["s-old"])

    def test_application_get_list_filter_expired(self):  # Req: F336
        self.seed("s-old", channel="staff", created=NOW - WIN - 1)
        self.seed("s-edge", channel="staff", created=NOW - 1)
        self.maintain("op-r2")
        self.assertIsNone(self.mbox.get("pr-d1", "dispatcher", "s-old"))
        self.assertEqual(
            self.mbox.get("pr-d1", "dispatcher", "s-edge")["id"], "s-edge")
        self.assertEqual(
            self.visible("pr-d1", "dispatcher", channel="staff"), ["s-edge"])
        self.assertEqual(self.visible("pr-root", "root"), ["s-edge"])

    def test_peer_shared_read_filtered_after_retention(self):  # Req: F336
        self.tasks_for("pr-d1", "pr-w1", "tk-1", repo="/repo/x")
        self.tasks_for("pr-d1", "pr-w2", "tk-2", repo="/repo/x")
        self.seed("p-old", frm="pr-w1", repo="/repo/x",
                  created=NOW - WIN - 1)
        self.seed("p-new", frm="pr-w2", repo="/repo/x", created=NOW)
        self.assertEqual(self.visible("pr-w1", "worker", channel="peer"),
                         ["p-old", "p-new"])
        self.assertEqual(self.visible("pr-w2", "worker", channel="peer"),
                         ["p-old", "p-new"])
        self.assertEqual(self.visible("pr-d1", "dispatcher",
                                      channel="peer"), [])  # 无份不出列
        self.maintain("op-pr")
        self.assertEqual(self.visible("pr-w1", "worker", channel="peer"),
                         ["p-new"])
        self.assertEqual(self.visible("pr-w2", "worker", channel="peer"),
                         ["p-new"])


class TestRetentionCap(_SvcBase):
    def test_over_200_eviction_per_repo_channel(self):  # Req: F336
        for i in range(201):
            self.seed(f"p-{i:03d}", created=NOW + i)
        self.seed("st-0", channel="staff", repo="repo-a", created=NOW)
        self.seed("pb-0", repo="repo-b", created=NOW)
        out = self.maintain("op-c1")
        self.assertEqual(out, {"expired": 1, "kept": 202})
        self.assertIsNotNone(self.store.get_message_tombstone_v4("p-000"))
        for i in range(1, 201):  # 最新 200 条保留
            self.assertIsNone(
                self.store.get_message_tombstone_v4(f"p-{i:03d}"))
        self.assertIsNone(self.store.get_message_tombstone_v4("st-0"))
        self.assertIsNone(self.store.get_message_tombstone_v4("pb-0"))

    def test_second_maintenance_zero_new_tombstones(self):  # Req: F336
        self.seed("s-old", channel="staff", created=NOW - WIN - 1)
        self.seed("s-keep", channel="staff", created=NOW)
        self.assertEqual(self.maintain("op-m1"), {"expired": 1, "kept": 1})
        p1 = self.paths("objects/v4-message-tombstones/")
        self.assertEqual(len(p1), 1)
        self.assertEqual(self.maintain("op-m2"), {"expired": 0, "kept": 1})
        self.assertEqual(self.paths("objects/v4-message-tombstones/"), p1)
        self.seed("s-late", channel="staff", created=NOW + 5)
        self.assertEqual(self.maintain("op-m3"), {"expired": 0, "kept": 2})
        self.assertEqual(self.paths("objects/v4-message-tombstones/"), p1)


class TestTombstoneFamily(_SvcBase):
    def test_separate_family_original_immutable(self):  # Req: F336
        m = self.seed("s-old", channel="staff", created=NOW - WIN - 1)
        self.maintain("op-t1")
        tp = self.paths("objects/v4-message-tombstones/")
        self.assertEqual(len(tp), 1)
        self.assertTrue(all("/v4-message-tombstones/" in p for p in tp))
        self.assertEqual(len(self.paths("objects/v4-messages/")), 1)
        row = self.store.get_message_v4("s-old")
        self.assertEqual((row["sequence"], row["created_at_ms"], row["body"]),
                         (m["sequence"], NOW - WIN - 1, "b"))
        fresh = GitStore(self.home.state)  # 重放：族可重开且合并视图保持
        self.assertEqual(fresh.get_message_v4("s-old")["expired_at_ms"], NOW)
        self.assertEqual(
            fresh.get_message_tombstone_v4("s-old")["version"], 1)
        self.assertEqual([e["message_id"] for e in
                          fresh.message_tombstones_v4_all().values()],
                         ["s-old"])
        self.assertEqual([x["id"] for x in fresh.messages_v4_all()
                          if "expired_at_ms" in x], ["s-old"])
        nxt = self.seed("s-next", channel="staff", created=NOW + 1)
        self.assertEqual(nxt["sequence"], m["sequence"] + 1)  # 号不复用

    def test_tombstone_version_family_latest_wins(self):  # Req: F336
        self.seed("s-old", channel="staff", created=NOW - WIN - 1)
        self.maintain("op-v1")
        with self.store.uow():
            self.store.put_message_tombstone_v4("s-old", NOW + 7)
        self.assertEqual(self.store.get_message_tombstone_v4("s-old"),
                         {"message_id": "s-old", "expired_at_ms": NOW + 7,
                          "version": 2})
        self.assertEqual(self.store.get_message_v4("s-old")["expired_at_ms"],
                         NOW + 7)
        self.assertEqual(len(self.paths("objects/v4-message-tombstones/")), 2)
        fresh = GitStore(self.home.state)
        self.assertEqual(
            fresh.get_message_tombstone_v4("s-old")["version"], 2)
        with self.store.uow():  # 同 id 同 expired_at_ms 幂等零新版本
            again = self.store.put_message_tombstone_v4("s-old", NOW + 7)
        self.assertEqual(again["version"], 2)
        self.assertEqual(len(self.paths("objects/v4-message-tombstones/")), 2)
        with self.assertRaises(NoActiveUnitOfWork):  # UoW 外写拒
            self.store.put_message_tombstone_v4("s-x", NOW)

    def test_tombstone_write_validation(self):  # Req: F336
        with self.store.uow():
            for mid, ts in ((None, NOW), ("", NOW), ("m:x", NOW),
                            ("m-ok", True), ("m-ok", "1"), ("m-ok", -1),
                            (5, NOW)):
                with self.assertRaises(StorageError):
                    self.store.put_message_tombstone_v4(mid, ts)
        self.assertEqual(self.store.message_tombstones_v4_all(), {})


class TestRetentionAckSafe(_SvcBase):
    def test_ack_cursor_and_hole_checks_unbroken(self):  # Req: F336
        for i in range(3):
            self.seed(f"p-{i}", created=NOW - WIN - 1 - i)
        self.seed("d-new", channel="direct", to="pr-d1", frm="pr-root",
                  kind="coord", created=NOW)
        top = self.store.messages_v4_all()[-1]["sequence"]
        self.mbox.ack("pr-d1", "dispatcher", top, 0, "op-a1")
        out = self.maintain("op-a2")  # peer 3 条全过期
        self.assertEqual(out, {"expired": 3, "kept": 1})
        # 游标不被 retention 回退；pull 不重复不缺号
        self.assertEqual(
            self.store.get_inbox_cursor("pr-d1")["last_ack_sequence"], top)
        self.assertEqual(self.mbox.pull("pr-d1", "dispatcher")["items"], [])
        # 已提交最大号判断用未过滤面：top 仍可过（目标态快路径）
        again = self.mbox.ack("pr-d1", "dispatcher", top, 1, "op-a3")
        self.assertTrue(again["reentered"])
        # 跳号空洞判断不受过滤破坏：弃单号仍拒
        with self.assertRaises(RuntimeError):
            with self.store.uow():
                hole = self.store.put_message_v4(
                    _msg("p-hole", created=NOW + 1))
                raise RuntimeError("abort")
        self._code(lambda: self.mbox.ack("pr-d1", "dispatcher",
                                         hole["sequence"], 1, "op-a4"),
                   "invalid_argument")

    def test_pagination_cursor_not_confused(self):  # Req: F336
        for i in range(5):
            self.seed(f"s-{i}", channel="staff",
                      created=NOW - WIN - 1 if i % 2 else NOW + i)
        self.maintain("op-pg1")  # s-1/s-3 过期
        page1 = self.mbox.list("pr-d1", "dispatcher", channel="staff",
                               limit=2)
        self.assertEqual([r["id"] for r in page1["items"]], ["s-0", "s-2"])
        tok = page1["next_page_token"]
        self.assertEqual(tok, page1["items"][-1]["sequence"])
        page2 = self.mbox.list("pr-d1", "dispatcher", channel="staff",
                               limit=2, page_token=tok)
        self.assertEqual([r["id"] for r in page2["items"]], ["s-4"])
        self.assertIsNone(page2["next_page_token"])


class TestRetentionOperation(_SvcBase):
    def test_bootstrap_principal_full_payload_replay(self):  # Req: F336
        self.seed("s-old", channel="staff", created=NOW - WIN - 1)
        first = self.maintain("op-r9")
        rec = self.store.get_operation(BOOT, "mailbox_retention", "op-r9")
        self.assertIsNotNone(rec)
        self.assertEqual(rec.principal_id, BOOT)  # principal 固定 bootstrap
        self.assertEqual(self.maintain("op-r9"), first)  # 全载荷幂等重放
        self.assertEqual(len(self.paths("objects/v4-message-tombstones/")), 1)
        self._code(lambda: self.maintain("op-r9", now=NOW + 1),
                   "idempotency_conflict")

    def test_validation_zero_side_effect(self):  # Req: F336
        self.seed("s-old", channel="staff", created=NOW - WIN - 1)
        before = self.paths("")
        for now_ms, op in ((True, "op-x"), ("1", "op-x"), (-1, "op-x"),
                           (NOW, ""), (NOW, "a:b"), (None, "op-x"),
                           (NOW, 5), (1.5, "op-x")):
            self._code(lambda n=now_ms, o=op:
                       self.mbox.maintain_retention(n, o), "invalid_argument")
        self.assertEqual(self.paths(""), before)  # 零副作用
        self.assertIsNone(self.store.get_message_tombstone_v4("s-old"))


class _HttpBase(_IdBase):
    """合流 app（MessageHttpV4）＋三方持牌＋同仓在任三 worker 夹具。"""

    def setUp(self):
        super().setUp()
        self.tsvc = TaskService(self.store, self.ops)
        self.mbox = MailboxService(self.store, self.ops)
        self.app = MessageHttpV4(self.svc, self.tsvc, self.mbox,
                                 store=self.store, home=self.home.path)
        self.server = make_message_test_server(self.app)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._n = 0
        with self.store.uow():
            self.store.put_principal("pr-md", "dispatcher")
            self.store.put_principal("pr-md2", "dispatcher")
        for pid, sid, op, attr in (("pr-md", "ses-md", "op-md", "d"),
                                   ("pr-md2", "ses-md2", "op-md2", "d2")):
            v = self._issue_dispatcher(pid=pid, sid=sid, op=op)
            self.svc.bind(pid, sid, 0, v["pointer_file"], BOOT, "root",
                          op + "b")
            setattr(self, attr + "_pid", pid)
            setattr(self, attr + "_token", self._token_of(v))
        self.repos = {}
        for name, sid in (("ag-mw1", "ses-w1"), ("ag-mw2", "ses-w2"),
                          ("ag-mw3", "ses-w3")):
            w = self.svc.create_worker_identity(name, sid)
            self.svc.bind(w.principal_id, sid, 0, w.pointer_file,
                          w.principal_id, "worker", "op-wb" + name)
            self.repos[sid] = (w.principal_id, self._token_of(w))
        self._task_of = {}
        for sid, repo in (("ses-w1", "/repo/shared"),
                          ("ses-w2", "/repo/shared"),
                          ("ses-w3", "/repo/other")):
            pid = self.repos[sid][0]
            t = self.tsvc.create(self.d_pid, "dispatcher", TaskCreateSpec(
                goal="g", execution={"project_dir": repo}),
                "op-tk" + sid)
            self.tsvc.assign_for_dispatch(t.id, pid, t.version)
            self._task_of[sid] = t

    def _cred(self, role):
        return {"root": (self.root_token, None),
                "dispatcher": (self.d_token, "ses-md"),
                "worker": (self.repos["ses-w1"][1], "ses-w1")}[role]

    def _mk(self, role, params):
        self._n += 1
        tok, sid = self._cred(role)
        st, env = self._action("message", "create", params, token=tok,
                               session=sid, operation_id=f"op-mk{self._n}")
        self.assertEqual(st, 200, env)
        return env["result"]


class TestMessageCatalog(_HttpBase):
    def test_catalog_merged_overlay_keeps_task_face(self):  # Req: F336
        st, doc = self._call("GET", "/api/v4/catalog")
        self.assertEqual((st, doc["api_version"]), (200, 4))
        got = {(a["resource"], a["action"]): a for a in doc["actions"]}
        self.assertEqual(set(got), set(EXPECTED) | set(TASK_EXPECTED)
                         | set(MESSAGE_EXPECTED))
        self.assertEqual(doc["catalog_version"], len(EXPECTED)
                         + len(TASK_EXPECTED) + len(MESSAGE_EXPECTED))
        for key, (m, t, roles, scope) in MESSAGE_EXPECTED.items():
            a = got[key]
            self.assertEqual((a["entry"], a["mutation"], a["telemetry"],
                              a["roles"], a["scope"]),
                             (key[0], m, t, list(roles), scope), key)
        base = TaskHttpV4(self.svc, self.tsvc, store=self.store,
                          home=self.home.path)  # 叠加非改写：task 面零变化
        bdoc = base.catalog_document()
        self.assertEqual({(a["resource"], a["action"])
                          for a in bdoc["actions"]},
                         set(EXPECTED) | set(TASK_EXPECTED))
        self.assertNotEqual(bdoc["catalog_version"], doc["catalog_version"])
        self.assertNotEqual(bdoc["content_hash"], doc["content_hash"])

    def test_retention_not_in_face(self):  # Req: F336——维护仅服务层
        names = {a["resource"] + "_" + a["action"]
                 for a in self.app.catalog_document()["actions"]}
        self.assertFalse([n for n in names if "retention" in n])
        for res, act in (("message", "retention"), ("retention", "run")):
            st, env = self._action(res, act, {}, token=self.root_token,
                                   operation_id="op-x")
            self.assertEqual((st, env["error"]["code"]),
                             (404, "not_found"))


class TestMessageMatrix(_HttpBase):
    def _positive(self, key, role):
        """每动作×角色一正例参数（一次性夹具，互不串扰）。"""
        self._n += 1
        n, op = self._n, f"op-pm{self._n}"
        tok, sid = self._cred(role)
        if key == ("message", "create"):
            if role == "root":
                params = {"channel": "staff", "kind": "note",
                          "body": f"b-{n}", "repo": "/repo/staff"}
            elif role == "dispatcher":
                params = {"channel": "direct", "kind": "coord",
                          "body": f"b-{n}", "to_principal_id": BOOT}
            else:
                params = {"channel": "peer", "kind": "note",
                          "body": f"b-{n}", "tag": "claim"}
            return params, tok, sid, op
        if key == ("message", "get"):
            m = self._mk("root", {"channel": "staff", "kind": "note",
                                  "body": f"g-{n}", "repo": "/repo/staff"})
            return {"message_id": m["id"]}, tok, sid, op
        if key == ("message", "ack"):
            return ({"through_sequence": 0, "expected_cursor_version": 0},
                    tok, sid, op)
        return {}, tok, sid, op  # list/pull 缺省 {}

    def test_matrix_200_ok_true_zero_token(self):  # Req: F336
        responses = []
        for a in self.app.catalog_document()["actions"]:
            key = (a["resource"], a["action"])
            if key not in MESSAGE_EXPECTED:
                continue
            for role in a["roles"]:
                params, tok, sid, op = self._positive(key, role)
                st, env = self._action(*key, params, token=tok, session=sid,
                                       request_id=f"rq-{role}",
                                       operation_id=op)
                self.assertEqual(st, 200, (key, role, env))
                self.assertEqual(env["ok"], True, (key, role))
                self.assertEqual(env["meta"]["request_id"], f"rq-{role}")
                responses.append((f"{key[1]}:{role}",
                                  json.dumps(env, ensure_ascii=False)))
        self.assertEqual(len(responses), 15)
        for raw in (self.root_token, self.d_token,
                    self.repos["ses-w1"][1], self.repos["ses-w3"][1]):
            for label, text in responses:
                self.assertNotIn(raw, text, label)  # 响应零 token 明文


class TestChannelBehavior(_HttpBase):
    def test_task_roundtrip_worker_dispatcher(self):  # Req: F336
        t = self._task_of["ses-w1"]
        tok, sid = self.repos["ses-w1"][1], "ses-w1"
        st, env = self._action("message", "create",
                               {"channel": "task", "kind": "note",
                                "body": "progress", "task_id": t.id},
                               token=tok, session=sid, operation_id="op-tr1")
        self.assertEqual((st, env["ok"]), (200, True), env)
        m = env["result"]
        self.assertEqual((m["from_principal_id"], m["to_principal_id"],
                          m["wake"]),
                         (self.repos["ses-w1"][0], self.d_pid, True))
        st, env = self._action("message", "pull", {}, token=self.d_token,
                               session="ses-md")
        self.assertIn(m["id"],
                      [i["id"] for i in env["result"]["items"]])
        cursor = env["result"]["inbox"]
        st, env = self._action("message", "ack",
                               {"through_sequence": m["sequence"],
                                "expected_cursor_version":
                                    cursor["cursor_version"]},
                               token=self.d_token, session="ses-md",
                               operation_id="op-tr2")
        self.assertEqual((st, env["ok"], env["result"]["reentered"]),
                         (200, True, False))
        st, env = self._action("message", "pull", {}, token=self.d_token,
                               session="ses-md")
        self.assertNotIn(m["id"],
                         [i["id"] for i in env["result"]["items"]])
        st, env = self._action("message", "get", {"message_id": m["id"]},
                               token=self.d_token, session="ses-md")
        self.assertEqual(env["result"]["body"], "progress")

    def test_direct_coord_wake(self):  # Req: F336
        m = self._mk("root", {"channel": "direct", "kind": "coord",
                              "body": "wake",
                              "to_principal_id": self.d_pid})
        self.assertEqual(m["wake"], True)
        st, env = self._action("message", "list",
                               {"channel": "direct", "kind": "coord"},
                               token=self.d_token, session="ses-md")
        row = next(i for i in env["result"]["items"] if i["id"] == m["id"])
        self.assertEqual(row["wake"], True)

    def test_peer_staff_shared_read(self):  # Req: F336
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        tok2, sid2 = self.repos["ses-w2"][1], "ses-w2"
        tok3, sid3 = self.repos["ses-w3"][1], "ses-w3"
        m = self._mk("worker", {"channel": "peer", "kind": "note",
                                "body": "claim", "tag": "claim"})
        self.assertEqual(m["repo"], "/repo/shared")
        for tok, sid in ((tok1, sid1), (tok2, sid2)):  # 同仓共享读
            st, env = self._action("message", "list", {"channel": "peer"},
                                   token=tok, session=sid)
            self.assertIn(m["id"],
                          [i["id"] for i in env["result"]["items"]])
        st, env = self._action("message", "list", {"channel": "peer"},
                               token=tok3, session=sid3)  # 异仓不出列
        self.assertEqual(env["result"]["items"], [])
        s = self._mk("root", {"channel": "staff", "kind": "note",
                              "body": "board", "repo": "/repo/staff"})
        st, env = self._action("message", "list", {"channel": "staff"},
                               token=self.d_token, session="ses-md")
        self.assertIn(s["id"], [i["id"] for i in env["result"]["items"]])
        st, env = self._action("message", "list", {"channel": "staff"},
                               token=tok1, session=sid1)
        self.assertEqual(env["result"]["items"], [])

    def test_group_cross_chain_note_question(self):  # Req: F336
        ta = self.tsvc.create(self.d_pid, "dispatcher", TaskCreateSpec(
            goal="a", group="g1",
            execution={"project_dir": "/repo/shared"}), "op-ga")
        self.tsvc.assign_for_dispatch(ta.id, self.repos["ses-w1"][0],
                                      ta.version)
        tb = self.tsvc.create(self.d2_pid, "dispatcher", TaskCreateSpec(
            goal="b", group="g1",
            execution={"project_dir": "/repo/other"}), "op-gb")
        self.tsvc.assign_for_dispatch(tb.id, self.repos["ses-w2"][0],
                                      tb.version)
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        for n, kind in (("gn", "note"), ("gq", "question")):
            st, env = self._action("message", "create",
                                   {"channel": "task", "kind": kind,
                                    "body": f"x-{n}", "task_id": tb.id},
                                   token=tok1, session=sid1,
                                   operation_id=f"op-{n}")
            self.assertEqual((st, env["ok"]), (200, True), env)
            self.assertEqual(env["result"]["to_principal_id"], self.d2_pid)
        st, env = self._action("message", "create",
                               {"channel": "task", "kind": "answer",
                                "body": "a", "task_id": tb.id},
                               token=tok1, session=sid1,
                               operation_id="op-gans")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))

    def test_system_kind_and_channel_forged_rejected(self):  # Req: F336
        t = self._task_of["ses-w1"]
        bads = ({"channel": "task", "kind": "system", "body": "x",
                 "task_id": t.id},
                {"channel": "system", "kind": "note", "body": "x"},
                {"channel": "peer", "kind": "done", "body": "x",
                 "tag": "claim"},
                {"channel": "direct", "kind": "timer", "body": "x",
                 "to_principal_id": self.d_pid})
        for n, params in enumerate(bads):
            st, env = self._action("message", "create", params,
                                   token=self.root_token,
                                   operation_id=f"op-sys{n}")
            self.assertEqual((st, env["error"]["code"]),
                             (403, "unauthorized"), params)


class TestListLatest(_HttpBase):
    def test_latest_tail_default_and_wire_guards(self):  # Req: F402
        """HTTP latest=true 取 staff 尾窗（token 恒 null）、缺省仍首页；
        latest+page_token 同发与非 bool latest 经 wire schema 400。"""
        for i in range(3):
            self._mk("root", {"channel": "staff", "kind": "note",
                              "body": f"late-{i}", "repo": "/repo/staff"})
        st, env = self._action("message", "list",
                               {"channel": "staff", "limit": 2,
                                "latest": True},
                               token=self.root_token, request_id="rq-lat")
        self.assertEqual((st, env["ok"]), (200, True), env)
        self.assertEqual([i["body"] for i in env["result"]["items"]],
                         ["late-1", "late-2"])  # 尾窗升序
        self.assertIsNone(env["result"]["next_page_token"])
        st, env = self._action("message", "list",
                               {"channel": "staff", "limit": 2},
                               token=self.root_token, request_id="rq-lat0")
        self.assertEqual([i["body"] for i in env["result"]["items"]],
                         ["late-0", "late-1"])  # 缺省＝最旧首页
        st, env = self._action("message", "list",
                               {"channel": "staff", "latest": True,
                                "page_token": 1},
                               token=self.root_token, request_id="rq-lat2")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 互斥
        st, env = self._action("message", "list", {"latest": "yes"},
                               token=self.root_token, request_id="rq-lat3")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # wire schema 严检


class TestForeignAndAbsent(_HttpBase):
    def test_get_absent_and_foreign_null(self):  # Req: F336
        s = self._mk("root", {"channel": "staff", "kind": "note",
                              "body": "b", "repo": "/repo/staff"})
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        for mid in (s["id"], "msg-missing"):
            st, env = self._action("message", "get", {"message_id": mid},
                                   token=tok1, session=sid1)
            self.assertEqual((st, env["ok"], env["result"]),
                             (200, True, None))

    def test_foreign_scope_and_acl_errors(self):  # Req: F336
        tok1, sid1 = self.repos["ses-w1"][1], "ses-w1"
        tok3, sid3 = self.repos["ses-w3"][1], "ses-w3"
        st, env = self._action("message", "create",
                               {"channel": "task", "kind": "note",
                                "body": "x",
                                "task_id": self._task_of["ses-w3"].id},
                               token=tok1, session=sid1,
                               operation_id="op-f1")
        self.assertEqual((st, env["error"]["code"]),
                         (403, "unauthorized"))  # foreign task
        st, env = self._action("message", "create",
                               {"channel": "task", "kind": "note",
                                "body": "x", "task_id": "ag-absent"},
                               token=tok1, session=sid1,
                               operation_id="op-f2")
        self.assertEqual((st, env["error"]["code"]), (404, "not_found"))
        acls = (("worker", {"channel": "direct", "kind": "note",
                            "body": "x", "to_principal_id": BOOT}),
                ("worker", {"channel": "staff", "kind": "note",
                            "body": "x", "repo": "/repo/s"}),
                ("dispatcher", {"channel": "peer", "kind": "note",
                                "body": "x", "tag": "claim"}))
        for n, (role, params) in enumerate(acls):
            tok, sid = self._cred(role)
            st, env = self._action("message", "create", params, token=tok,
                                   session=sid, operation_id=f"op-acl{n}")
            self.assertEqual((st, env["error"]["code"]),
                             (403, "unauthorized"), params)
        m = self._mk("worker", {"channel": "peer", "kind": "note",
                                "body": "c", "tag": "claim"})
        st, env = self._action("message", "list", {"channel": "peer"},
                               token=tok3, session=sid3)  # 异仓 peer 不出列
        self.assertEqual(env["result"]["items"], [])
        self.assertEqual(m["repo"], "/repo/shared")

    def test_ack_validation_errors(self):  # Req: F336
        m = self._mk("root", {"channel": "direct", "kind": "note",
                              "body": "hi",
                              "to_principal_id": self.d_pid})
        top = m["sequence"]
        st, env = self._action("message", "ack",
                               {"through_sequence": top + 5,
                                "expected_cursor_version": 0},
                               token=self.d_token, session="ses-md",
                               operation_id="op-av1")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 未来号
        st, env = self._action("message", "ack",
                               {"through_sequence": top,
                                "expected_cursor_version": 999},
                               token=self.d_token, session="ses-md",
                               operation_id="op-av2")
        self.assertEqual((st, env["error"]["code"]),
                         (409, "version_conflict"))  # 旧 expected
        st, env = self._action("message", "ack",
                               {"through_sequence": top,
                                "expected_cursor_version": 0},
                               token=self.d_token, session="ses-md")
        self.assertEqual((st, env["error"]["code"]),
                         (400, "invalid_argument"))  # 缺 operation_id


class TestRetentionTransport(_HttpBase):
    def test_expired_message_hidden_over_http(self):  # Req: F336
        d = _msg("msg-old", channel="staff", repo="/repo/staff",
                 created=NOW - WIN - 1, frm=BOOT)
        with self.store.uow():
            self.store.put_message_v4(d)
        self.mbox.maintain_retention(NOW, "op-rt")
        self.assertIn("expired_at_ms", self.store.get_message_v4("msg-old"))
        for tok, sid in ((self.root_token, None),
                         (self.d_token, "ses-md")):
            st, env = self._action("message", "get",
                                   {"message_id": "msg-old"},
                                   token=tok, session=sid)
            self.assertEqual((st, env["ok"], env["result"]),
                             (200, True, None))
            st, env = self._action("message", "list",
                                   {"channel": "staff"},
                                   token=tok, session=sid)
            self.assertEqual(env["result"]["items"], [])


class TestMessageMcp(_HttpBase):
    def setUp(self):
        super().setUp()
        self.mcp = self._spawn(self.base)
        self.addCleanup(self.mcp.close)

    def _spawn(self, url):
        env = dict(os.environ)
        env["AGORAD_URL"] = url
        return _McpProc(subprocess.Popen(
            [sys.executable, MCP_PATH], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env, cwd=os.path.dirname(MCP_PATH)))

    def test_tools_list_message_face(self):  # Req: F336
        tools = {t["name"]: t
                 for t in self.mcp.rpc("tools/list")["result"]["tools"]}
        for name in ("message_create", "message_get", "message_list",
                     "message_pull", "message_ack"):
            self.assertIn(name, tools)
        self.assertFalse([n for n in tools if "retention" in n])
        self.assertIn("operation_id",
                      tools["message_create"]["inputSchema"]["required"])
        self.assertNotIn("operation_id",
                         tools["message_get"]["inputSchema"]["required"])
        self.assertIn("_meta",
                      tools["message_get"]["inputSchema"]["properties"])

    def test_call_structured_content_and_error_mapping(self):  # Req: F336
        out = self.mcp.call("message_create", {
            "channel": "staff", "kind": "note", "body": "via-mcp",
            "repo": "/repo/staff", "operation_id": "op-mcp1",
            "_meta": {"agora": {"token": self.root_token}}})
        env = out["result"]["structuredContent"]
        self.assertEqual(env["ok"], True)
        self.assertTrue(env["meta"]["request_id"])  # request_id 非 null
        self.assertEqual(env["result"]["repo"], "/repo/staff")
        from agorad.api.errors import ERROR_MCP  # 单源映射（无第二错误表）
        out = self.mcp.call("message_create", {
            "channel": "system", "kind": "note", "body": "x",
            "operation_id": "op-mcp2",
            "_meta": {"agora": {"token": self.root_token}}})
        self.assertEqual(out["error"]["code"], ERROR_MCP["unauthorized"])
        self.assertEqual(out["error"]["data"]["error"]["code"],
                         "unauthorized")


if __name__ == "__main__":
    unittest.main()
