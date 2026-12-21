"""Req: F275 — dispatcher 横向协调面：coord 推送＋staff 留言板。

断言清单（任务页 ag-f00c7c，逐条机械判定）：
1 coord 投递：A message_post(kind=coord, task=<B 的任务>)→200，消息落 B
  dispatcher_sid 收件箱（message_pull 可拉）、B 在线 stub 收到 WAKE 注入。
2 worker 牌 403：kind=coord、kind=staff_note、staff_board 三面全拒。
3 coord 寻址：任务不存在→404 not_found；缺 task→invalid_argument。
4 staff_note 写读：dispatcher 落 state/staff-board.jsonl（首行「认领:」→
  tag=claim）；staff_board(repo) 读回作者 sid＋age_seconds。
5 仓分区隔离（他仓留言不可见）＋tag 过滤生效。
6 同作者 sid 同仓软限 10：第 11 条拒写 conflict。
7 非 staff_note kind 带 repo→invalid_argument。
8 DeliveryPolicy.KINDS 含 coord/staff_note；decision("coord") 模式=WAKE。
9 契约同步：POST_KINDS／golden enum／message_post repo 字段／staff_board
  ToolSpec（roles=_STAFF）／MCP tools/list 同面。
10 legacy post 路由同面生效（coord/staff_note 经 v2 adapter 汇入同函数）；
  staff_board 为 v3-only 无 legacy 路由。
"""
import json
import pathlib
import unittest
from pathlib import Path

from agorad import contracts, domain, serverv3
from agorad.compose import StaffBoard, parse_tag
from tests.test_v3_server import _Base

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((ROOT / "tests" / "fixtures" /
                     "v3_contract_golden.json").read_text(encoding="utf-8"))

A, B = "ses-da", "ses-db"
REPO1, REPO2 = "/repo1", "/repo2"


class _CoordBase(_Base):
    """两名 dispatcher（A/B）各持本任务链：task_create 即 dispatcher_sid=作者。"""

    def setUp(self):
        super().setUp()
        self.tok_a = self.stack.auth.issue(A, "dispatcher")[0]
        self.tok_b = self.stack.auth.issue(B, "dispatcher")[0]

    def mk(self, token, project_dir="/repo"):
        s, b = self.call("task_create",
                         {"goal": "g", "project_dir": project_dir,
                          "verify_cmd": "true"}, token)
        self.assertEqual(s, 200, b)
        return b["task"]


class TestCoordPush(_CoordBase):
    def test_coord_delivered_to_target_dispatcher(self):  # 断言1
        tid_b = self.mk(self.tok_b)
        s, b = self.call("v3/message_post",
                         {"kind": "coord", "task": tid_b,
                          "body": "交接: F275 改 contracts.py 请避开"}, self.tok_a)
        self.assertEqual((s, sorted(b)), (200, ["message"]))
        # 落库：B 收件箱 message_pull 可拉
        s, b = self.call("v3/message_pull", {}, self.tok_b)
        self.assertEqual(s, 200, b)
        coord = [m for m in b["messages"] if m["kind"] == "coord"]
        self.assertEqual(len(coord), 1)
        self.assertEqual(coord[0]["from"], A)
        self.assertIn("contracts.py", coord[0]["body"])
        # 在线注入：B 的 stub 收到 WAKE 文本（task 行内含 tid）
        hits = [t for ch, sid, t in self.oc.injects
                if ch == "wake" and sid == B and "coord" in t and tid_b in t]
        self.assertEqual(len(hits), 1)

    def test_worker_token_rejected_on_new_faces(self):  # 断言2
        tid = self.mk(self.root)
        wsid, wtok = self.dispatch(tid)
        cases = [("v3/message_post", {"kind": "coord", "task": tid,
                                      "body": "x"}),
                 ("v3/message_post", {"kind": "staff_note", "repo": REPO1,
                                      "body": "x"}),
                 ("v3/staff_board", {"repo": REPO1})]
        for path, body in cases:
            s, b = self.call(path, body, wtok)
            self.assertEqual((s, b["error"]["code"]), (403, "forbidden"),
                             (path, b))

    def test_coord_addressing(self):  # 断言3
        s, b = self.call("v3/message_post",
                         {"kind": "coord", "task": "ag-nope", "body": "x"},
                         self.tok_a)
        self.assertEqual((s, b["error"]["code"]), (404, "not_found"))
        s, b = self.call("v3/message_post", {"kind": "coord", "body": "x"},
                         self.tok_a)
        self.assertEqual((s, b["error"]["code"]),
                         (400, "invalid_argument"))


class TestStaffBoard(_CoordBase):
    def test_staff_note_write_readback(self):  # 断言4
        s, b = self.call("v3/message_post",
                         {"kind": "staff_note", "repo": REPO1,
                          "body": "认领: ag-f00c7c——路径 src/foo.py"},
                         self.tok_a)
        self.assertEqual((s, sorted(b["message"])), (200, ["id"]))
        path = Path(self.home.path) / "state" / "staff-board.jsonl"
        row = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((row["kind"], row["tag"], row["from"]),
                         ("staff_note", "claim", A))
        self.assertIn("src/foo.py", row["body"])
        s, b = self.call("v3/staff_board", {"repo": REPO1}, self.tok_b)
        self.assertEqual(s, 200, b)
        self.assertEqual(len(b["messages"]), 1)
        m = b["messages"][0]
        self.assertEqual((m["author"], m["tag"]), (A, "claim"))
        self.assertIsInstance(m["age_seconds"], int)
        self.assertTrue(m["untrusted"])

    def test_partition_isolation_and_tag_filter(self):  # 断言5
        for repo, body in ((REPO1, "确认: repo1 事实"), (REPO2, "认领: repo2")):
            s, b = self.call("v3/message_post",
                             {"kind": "staff_note", "repo": repo,
                              "body": body}, self.tok_a)
            self.assertEqual(s, 200, b)
        s, b = self.call("v3/staff_board", {"repo": REPO1}, self.tok_a)
        self.assertEqual([m["tag"] for m in b["messages"]], ["fact"])
        s, b = self.call("v3/staff_board", {"repo": REPO2}, self.tok_b)
        self.assertEqual([m["tag"] for m in b["messages"]], ["claim"])
        s, b = self.call("v3/staff_board", {"tag": "fact"}, self.tok_a)
        self.assertEqual(len(b["messages"]), 1)  # repo2 的 claim 不可见

    def test_soft_limit_ten_per_author_repo(self):  # 断言6
        for i in range(10):
            s, b = self.call("v3/message_post",
                             {"kind": "staff_note", "repo": REPO1,
                              "body": f"note {i}"}, self.tok_a)
            self.assertEqual(s, 200, b)
        s, b = self.call("v3/message_post",
                         {"kind": "staff_note", "repo": REPO1,
                          "body": "第 11 条"}, self.tok_a)
        self.assertEqual((s, b["error"]["code"]), (409, "conflict"))
        # 他仓不受该作者软限连带
        s, b = self.call("v3/message_post",
                         {"kind": "staff_note", "repo": REPO2,
                          "body": "另仓首条"}, self.tok_a)
        self.assertEqual(s, 200, b)

    def test_repo_field_rejected_on_other_kinds(self):  # 断言7
        s, b = self.call("v3/message_post",
                         {"kind": "note", "task": self.mk(self.tok_a),
                          "body": "x", "repo": REPO1}, self.tok_a)
        self.assertEqual((s, b["error"]["code"]),
                         (400, "invalid_argument"))


class TestDomainAndContracts(unittest.TestCase):
    def test_delivery_policy_kinds_and_coord_wake(self):  # 断言8
        self.assertIn("coord", domain.DeliveryPolicy.KINDS)
        self.assertIn("staff_note", domain.DeliveryPolicy.KINDS)
        d = domain.DeliveryPolicy().decision("coord")
        self.assertEqual(d.mode, domain.Delivery.WAKE)

    def test_contract_sync(self):  # 断言9
        self.assertEqual(contracts.POST_KINDS[-2:], ("coord", "staff_note"))
        self.assertIn("repo", contracts.CATALOG["message_post"].request)
        spec = contracts.CATALOG["staff_board"]
        self.assertEqual(spec.roles, ("root", "dispatcher"))
        self.assertEqual(spec.ownership, "global")
        # Req: F311：mcp_schema 死面删除后，kind enum 面改经 v3_mcp_tools 验
        tools = {t["name"]: t for t in serverv3.v3_mcp_tools()}
        self.assertEqual(
            tools["message_post"]["inputSchema"]["properties"]["kind"]["enum"],
            list(contracts.POST_KINDS), "message_post")
        # golden 同面：legacy post enum 与活码一致（F275 显式偏离基线）
        self.assertEqual(GOLDEN["mcp"]["tools"]["post"]["enums"]["kind"],
                         list(contracts.POST_KINDS))
        # MCP tools/list 广告面（描述＋schema 单源生成）
        self.assertIn("staff_board", tools)
        self.assertEqual(tools["staff_board"]["description"],
                         contracts.CATALOG["staff_board"].desc)
        self.assertIn("repo", tools["staff_board"]["inputSchema"]["properties"])
        self.assertEqual(tools["staff_board"]["inputSchema"]["required"], [])

    def test_post_kinds_reach_mcp_schema_fields(self):  # 断言9 补面
        # golden http_string_fields 同步（unasserted 基线字段，记录偏离）
        self.assertIn("repo", GOLDEN["http_string_fields"]["post"])
        self.assertEqual(GOLDEN["http_string_fields"]["staff_board"],
                         ["repo", "tag"])


class TestLegacyRoute(_CoordBase):
    def test_legacy_post_same_surface(self):  # 断言10
        tid_b = self.mk(self.tok_b)
        s, b = self.call("post", {"kind": "coord", "task": tid_b,
                                  "body": "legacy coord"}, self.tok_a)
        self.assertEqual((s, sorted(b)), (200, ["message"]))
        s, b = self.call("check_mail", {}, self.tok_b)
        self.assertEqual([m["kind"] for m in b["messages"]], ["coord"])
        s, b = self.call("post", {"kind": "staff_note", "repo": REPO1,
                                  "body": "认领: legacy"}, self.tok_a)
        self.assertEqual(s, 200, b)
        s, b = self.call("staff_board", {"repo": REPO1}, self.tok_b)
        self.assertEqual(s, 200, b)  # ag-ce91e2 阶段 1 裸面收编正名（原 404 钉翻转）
        self.assertIn("认领: legacy", json.dumps(b, ensure_ascii=False))
        s, b = self.call("post", {"kind": "note", "task": tid_b,
                                  "body": "x", "repo": REPO1}, self.tok_a)
        self.assertEqual(s, 400)  # legacy 面同拒 repo 滥用


class TestStaffBoardUnit(unittest.TestCase):
    """StaffBoard 纯单元面（compose 装配前可独立行为锚）。"""

    def _board(self, tmp):
        return StaffBoard(tmp, clock=lambda: 1_000_000)

    def test_post_parse_tag_and_read(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            board = self._board(tmp)
            r = board.post(A, REPO1, "此路不通: X 方案撞 y")
            self.assertEqual(sorted(r), ["id"])
            out = board.board(REPO1)
            self.assertEqual(out["repo"], str(Path(REPO1).resolve()))
            self.assertEqual(out["messages"][0]["tag"], "fail")
            self.assertEqual(parse_tag("认领: z"), ("claim", " z"))

    def test_bad_tag_rejected(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(contracts.ContractError) as cm:
                self._board(tmp).board(REPO1, tag="nope")
            self.assertEqual(cm.exception.code, "invalid_argument")

    def test_corrupt_ts_row_does_not_break_read(self):  # 评审环 R1 修复锚
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            board = self._board(tmp)
            board.post(A, REPO1, "正常行")
            path = pathlib.Path(tmp) / "state" / "staff-board.jsonl"
            with path.open("a", encoding="utf-8") as f:  # 合法 JSON 坏 ts 行
                f.write(json.dumps({"id": 99, "ts": "corrupt",
                                    "kind": "staff_note", "repo": REPO1,
                                    "from": B, "body": "坏行", "tag": "note"},
                                   ensure_ascii=False) + "\n")
            out = board.board(REPO1)
            ages = {m["author"]: m["age_seconds"] for m in out["messages"]}
            self.assertEqual(ages[B], 0)  # 坏 ts 归 0 不瘫读面
            self.assertEqual(ages[A], 0)  # 正常行不受影响

    def test_line_separator_body_survives_roundtrip(self):  # 评审环 R1-C 册锚
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            board = self._board(tmp)
            board.post(A, REPO1, "a\u2028b\u0085c")  # splitlines 断行符
            out = board.board(REPO1)
            self.assertEqual(len(out["messages"]), 1)  # 不撕裂不丢信
            self.assertEqual(out["messages"][0]["body"],
                             "a\\u2028b\\u0085c")  # 压平为显式转义
            board.post(A, REPO1, "第二条")  # 软限计数仍见首条（行完整）
            self.assertEqual(len(board.board(REPO1)["messages"]), 2)

    def test_repo_overlong_rejected(self):  # C 册 F-2（suggestion 采纳）
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(contracts.ContractError) as cm:
                self._board(tmp).post(A, "/" + "x" * 512, "b")
            self.assertEqual(cm.exception.code, "invalid_argument")


if __name__ == "__main__":
    unittest.main()
