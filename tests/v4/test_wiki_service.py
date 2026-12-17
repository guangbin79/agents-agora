"""Req: F371 — P3-6 版本化 WikiPage/v4-wiki-pages 全版本族/WikiService 测试（TDD 先红后绿）。

模型：十字段恰一/frozen/type 恒 wiki_page/id=wp-<sha256(canonical)[:16]> 绑定、
normalize 单源（前导 /、wiki 首段词法＋归一后同判、穿越/空段/控制字符拒、
./a.md 与 a.md 同页）、deleted 严格 bool。
store：objects/v4-wiki-pages 独立全版本族——store 派号、tombstone 同族全驻
留不折叠、latest 含 tombstone、读侧 hash 闸 StorageError、五处族接线、
data id/version 与路径 fail-closed、深拷贝、毒写入拒且重开零 corruption。
service：create/replace/append/delete CAS（expected_version 恒必填 int bool
拒、create 仅零版本 ev=0、重建走 replace+ev=tombstone 版本、无目标态幂等
特例）、append 无尾换行先补 \\n、空 append bump、hash 服务端算、同 op 重放
首结果、删后再删 state_conflict、权限矩阵（保护段全角色禁写删、worker 仅
handoff/、root/dispatcher 公共段）、外层拒零 operation、write_service_owned
审计＋可入保护段＋无 service delete＋不进 catalog、list 排 tombstone id
升序 keyset token、prefix 归一化过滤、读全角色无 scope。
"""
import hashlib
import dataclasses
import json
import re
import unittest

import agorad.application
import agorad.model
from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.application.wiki import WikiService, data_to_wiki, wiki_to_data
from agorad.gitstore import GitStore, NoActiveUnitOfWork, StorageError
from agorad.model import Role
from agorad.model.wiki import WikiPage, normalize, page_id
from tests import v3_harness as harness

NOW = 1_700_000_000_000
PROTECTED = ("tasks", "knowledge", "system")
TOMB_SHA = hashlib.sha256(b"").hexdigest()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _wp(**kw):
    path = kw.pop("path", "notes/a.md")
    fields = dict(id=page_id(path), type="wiki_page", path=path,
                  content="c1", version=3, content_sha256=_sha("c1"),
                  created_by_principal_id="pr-root", created_at_ms=1,
                  updated_at_ms=2, deleted=False)
    fields.update(kw)
    return WikiPage(**fields)


def _wiki_dict(path="notes/a.md", **kw):
    d = {"id": page_id(path), "type": "wiki_page", "path": path,
         "content": "c1", "version": 0, "content_sha256": _sha("c1"),
         "created_by_principal_id": "pr-root", "created_at_ms": 1,
         "updated_at_ms": 2, "deleted": False}
    d.update(kw)
    return d


def _v4_paths(state_path):
    paths = harness.GitJournalObserver(state_path).paths()
    return sorted(p for p in paths
                  if p.startswith("objects/v4-wiki-pages/"))


class TestWikiModel(unittest.TestCase):
    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def test_ten_fields_frozen_type_id_digest(self):  # Req: F371
        self.assertTrue(WikiPage.__dataclass_params__.frozen)
        self.assertEqual(
            [f.name for f in dataclasses.fields(WikiPage)],
            ["id", "type", "path", "content", "version", "content_sha256",
             "created_by_principal_id", "created_at_ms", "updated_at_ms",
             "deleted"])
        w = _wp()
        self.assertEqual((w.type, w.id, w.version, w.deleted),
                         ("wiki_page", page_id("notes/a.md"), 3, False))
        self.assertEqual(page_id("notes/a.md"),
                         "wp-" + _sha("notes/a.md")[:16])
        with self.assertRaises(AttributeError):
            w.content = "x"  # frozen 不可变

    def test_scalar_and_binding_invariants(self):  # Req: F371 — bool 拒
        bads = [("type", "page"), ("type", 5),
                ("id", "pl-0000000000000001"), ("id", "wp-GHIJ"),
                ("id", page_id("notes/b.md")),  # id 与 path 摘要不绑
                ("path", ""), ("path", "notes//a.md"), ("path", "../a.md"),
                ("path", "./notes/a.md"),  # 模型侧存 canonical path
                ("content", 5), ("content", None),
                ("version", True), ("version", -1), ("version", 1.0),
                ("content_sha256", "XYZ"),
                ("content_sha256", "A" * 64),  # 大写拒
                ("created_by_principal_id", ""),
                ("created_at_ms", True), ("updated_at_ms", 1.5),
                ("deleted", 0), ("deleted", 1), ("deleted", None),
                ("deleted", "False")]
        for field, bad in bads:
            with self.subTest(field=field, bad=bad):
                self._code(lambda f=field, b=bad: _wp(**{f: b}),
                           "invalid_argument")
        self.assertEqual(_wp(version=0).version, 0)  # 0＝待 store 分配
        self._code(lambda: _wp(content="a\ud800b"), "invalid_argument")
        self._code(lambda: normalize("a\ud800b"), "invalid_argument")
        # 孤代理（JSON 反序列化可产）拒——评审环 C-1/B1 回归锚

    def test_normalize_single_source(self):  # Req: F371/F420（F219 前缀守卫独有断言并入）
        self.assertEqual(normalize("a.md"), "a.md")
        self.assertEqual(normalize("./a.md"), "a.md")  # ./a.md 与 a.md 同页
        self.assertEqual(normalize("handoff/x.md"), "handoff/x.md")
        self.assertEqual(normalize("a/./b.md"), "a/b.md")  # 点段折叠
        self.assertEqual(normalize("wikipedia/x.md"), "wikipedia/x.md")  # F219 B4：首段非 wiki 不受守卫影响
        self.assertEqual(page_id(normalize("./a.md")), page_id("a.md"))
        bads = ["", "/abs.md", "a//b.md", "a/", "a/../b.md", "..", "./..",
                "wiki/x.md", "./wiki/x.md", "wiki", "notes\n.md", "a\tb",
                "probe/../wiki/x.md",  # F219 B5 回归形：折叠后首段 wiki 同判
                "a\x07.md", "a\x85.md",  # C1 控制字符同拒（round-2）
                "a\ud800b",  # 孤代理拒（round-1 C-1）
                5, None]
        for bad in bads:
            with self.subTest(bad=bad):
                self._code(lambda b=bad: normalize(b), "invalid_argument")

    def test_data_roundtrip(self):  # Req: F371 — 模型→dict→模型
        d = wiki_to_data(_wp(version=9))
        self.assertEqual(d["version"], 0)  # 恒 0＝待 store 派号
        self.assertEqual(data_to_wiki(d).path, "notes/a.md")
        self.assertEqual(data_to_wiki(wiki_to_data(_wp())),
                         _wp(version=0))  # version 恒折 0（待 store 派号）


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.now = NOW
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.wiki = WikiService(self.store, self.ops, clock=lambda: self.now)
        with self.store.uow():
            for pid, role in (("pr-w1", "worker"), ("pr-d1", "dispatcher"),
                              ("pr-root", "root")):
                self.store.put_principal(pid, role)

    def reopen(self) -> GitStore:
        return GitStore(self.home.state)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _no_op(self, actor, action, op):
        self.assertIsNone(self.store.get_operation(actor, action, op),
                          f"零 operation 违例: {action}/{op}")

    def _put_row(self, path="notes/a.md", deleted=False, **kw):
        d = _wiki_dict(path=path, deleted=deleted, **kw)
        if deleted:
            d.update(content="", content_sha256=TOMB_SHA)
        with self.store.uow():
            return self.store.put_wiki_page_v4(d)


class TestWikiStore(_Base):
    def test_put_allocates_versions_input_untouched(self):  # Req: F371
        with self.assertRaises(NoActiveUnitOfWork):
            self.store.put_wiki_page_v4(_wiki_dict())
        d = _wiki_dict()
        with self.store.uow():
            out = self.store.put_wiki_page_v4(d)
        self.assertEqual(out["version"], 1)  # store 派正 int 版本
        self.assertEqual(d["version"], 0)  # 输入 dict 不被改写
        with self.store.uow():
            self.assertEqual(
                self.store.put_wiki_page_v4(
                    _wiki_dict(content="c2",
                               content_sha256=_sha("c2")))["version"], 2)
        self.assertEqual(self.store.get_wiki_page_v4(
            page_id("notes/a.md"))["content"], "c2")

    def test_object_path_family_and_header(self):  # Req: F371
        self._put_row()
        self._put_row(path="notes/a.md", content="c2",
                      content_sha256=_sha("c2"))
        wid = page_id("notes/a.md")
        paths = _v4_paths(self.home.state)
        pat = re.compile(
            r"^objects/v4-wiki-pages/[0-9a-f]{2}/[0-9a-f]{2}/"
            + re.escape(wid) + r"/[0-9]{20}\.json$")
        for p in paths:
            self.assertRegex(p, pat)
        vs = sorted(int(p.rsplit("/", 1)[1][:20]) for p in paths)
        self.assertEqual(vs, [1, 2])  # 全版本驻留每版本恰一对象
        obs = harness.GitJournalObserver(self.home.state)
        blob = json.loads(obs.blob(obs.paths()[paths[0]]).decode())
        self.assertEqual((blob["kind"], blob["id"], blob["data"]["id"],
                          blob["data"]["version"]),
                         ("v4_wiki_page", wid, wid, 1))
        all_paths = harness.GitJournalObserver(self.home.state).paths()
        self.assertNotIn(True,
                         [p.startswith("objects/wiki/") for p in all_paths],
                         "禁撞 v3 盘面 wiki/ 对象命名")

    def test_latest_all_versions_at_version(self):  # Req: F371
        self._put_row(path="notes/b.md")
        self._put_row(path="notes/a.md", deleted=True)
        self._put_row(path="notes/a.md", deleted=False, content="c2",
                      content_sha256=_sha("c2"))
        # get 最新含 tombstone（a.md 最新为 live 重建版）
        self.assertEqual(self.store.get_wiki_page_v4(
            page_id("notes/a.md"))["version"], 2)
        self.assertEqual(self.store.get_wiki_page_v4(
            page_id("notes/b.md"))["path"], "notes/b.md")
        self.assertIsNone(self.store.get_wiki_page_v4("wp-" + "0" * 16))
        rows = self.store.wiki_pages_v4_all()  # 每 id 最新含 tombstone
        self.assertEqual([r["id"] for r in rows],
                         sorted(r["id"] for r in rows))  # id 升序
        self.assertEqual(sorted(r["path"] for r in rows),
                         ["notes/a.md", "notes/b.md"])
        self._put_row(path="notes/c.md", deleted=True)  # 纯 tombstone id
        rows = self.store.wiki_pages_v4_all()
        self.assertEqual([r["id"] for r in rows],
                         sorted(r["id"] for r in rows))
        self.assertEqual(sorted(r["path"] for r in rows),
                         ["notes/a.md", "notes/b.md", "notes/c.md"])
        self.assertEqual({r["path"]: r["deleted"] for r in rows}
                         ["notes/a.md"], False)
        self.assertEqual(
            self.store.wiki_page_v4_versions(page_id("notes/a.md")),
            [{"version": 1, "deleted": True, "updated_at_ms": 2},
             {"version": 2, "deleted": False, "updated_at_ms": 2}])
        v1 = self.store.wiki_page_v4_at_version(page_id("notes/a.md"), 1)
        self.assertEqual((v1["deleted"], v1["content"]), (True, ""))
        for missing in (0, 3, -1, True, "1", 1.0):  # 非 int 版本 → None
            self.assertIsNone(self.store.wiki_page_v4_at_version(
                page_id("notes/a.md"), missing))
        self.assertIsNone(self.store.wiki_page_v4_at_version(
            "wp-" + "0" * 16, 1))

    def test_close_reopen_tombstone_not_folded(self):  # Req: F371
        self._put_row()
        self._put_row(path="notes/a.md", deleted=True)  # tombstone v2
        wid = page_id("notes/a.md")
        fresh = self.reopen()
        self.assertEqual([v["version"] for v in
                          fresh.wiki_page_v4_versions(wid)], [1, 2])
        self.assertEqual(fresh.get_wiki_page_v4(wid)["deleted"], True)
        self.assertEqual(fresh.wiki_page_v4_at_version(wid, 1)["content"],
                         "c1")  # 历史不物理抹除
        with fresh.uow():  # 重开后版本接续不重号（全生命周期单调）
            self.assertEqual(fresh.put_wiki_page_v4(
                _wiki_dict(content="c3",
                           content_sha256=_sha("c3")))["version"], 3)

    def test_overlay_and_deep_copy(self):  # Req: F371
        self._put_row()
        wid = page_id("notes/a.md")
        with self.store.uow():
            row = self.store.put_wiki_page_v4(
                _wiki_dict(content="c2", content_sha256=_sha("c2")))
            row["content"] = "tampered"  # 改返回值不穿内里
        self.assertEqual(
            self.store.get_wiki_page_v4(wid)["content"], "c2")
        got = self.store.get_wiki_page_v4(wid)
        got["path"] = "x"
        self.assertEqual(
            self.store.get_wiki_page_v4(wid)["path"], "notes/a.md")

    def test_rejects_poison_writes_without_corruption(self):  # Req: F371
        bads = [dict(_wiki_dict(), extra=1),  # 未知键
                {k: v for k, v in _wiki_dict().items() if k != "path"},
                _wiki_dict(type="page"),
                _wiki_dict(id="wp-GHIJ"),
                _wiki_dict(id=page_id("notes/b.md")),  # id≠path 摘要
                _wiki_dict(content_sha256=_sha("c2")),  # hash≠content
                _wiki_dict(content_sha256="XYZ"),
                _wiki_dict(version=True),
                _wiki_dict(version=1),  # put 恒 version=0 待派号
                _wiki_dict(created_at_ms=True),
                _wiki_dict(deleted=1),
                _wiki_dict(created_by_principal_id=""),
                _wiki_dict(path="../a.md"),  # 穿越/空段
                _wiki_dict(path="notes//a.md"),
                _wiki_dict(content=None)]
        for bad in bads:
            with self.subTest(bad=str(sorted(bad))[:60]):
                with self.assertRaises(StorageError):
                    with self.store.uow():
                        self.store.put_wiki_page_v4(bad)
        self.assertEqual(_v4_paths(self.home.state), [])  # 零对象入账
        fresh = self.reopen()  # 重开零 corruption
        self.assertEqual(fresh.wiki_pages_v4_all(), [])

    def test_read_side_hash_gate(self):  # Req: F371 — 读侧不匹配拒
        self._put_row()
        wid = page_id("notes/a.md")
        poisoned = dict(self.store.get_wiki_page_v4(wid),
                        content_sha256=_sha("c2"))
        snap = dict(self.store._snap)
        pages = dict(snap["v4_wiki_pages"])
        pages[wid] = {1: poisoned}  # 白箱播种毒行（绕过 put 闸）
        snap["v4_wiki_pages"] = pages
        self.store._snap = snap
        for name, read in (("get", lambda: self.store.get_wiki_page_v4(wid)),
                           ("all", lambda: self.store.wiki_pages_v4_all()),
                           ("at", lambda: self.store.wiki_page_v4_at_version(
                               wid, 1))):
            with self.subTest(read=name):
                with self.assertRaises(StorageError):
                    read()


class TestWikiService(_Base):
    # ---- create ----

    def test_create_happy_server_hash(self):  # Req: F371
        row = self.wiki.create("pr-d1", "dispatcher", "notes/x.md", "v1",
                               expected_version=0, operation_id="op-1")
        self.assertEqual((row["path"], row["version"], row["deleted"]),
                         ("notes/x.md", 1, False))
        self.assertEqual(row["content_sha256"], _sha("v1"))  # 服务端算
        self.assertEqual(row["created_by_principal_id"], "pr-d1")
        rec = self.store.get_operation("pr-d1", "wiki_write", "op-1")
        self.assertIsNotNone(rec)  # 审计入账

    def test_create_expected_version_strict(self):  # Req: F371
        for ev in (None, True, False, 1, "0", 1.0):
            with self.subTest(ev=ev):
                self._code(lambda e=ev: self.wiki.create(
                    "pr-root", "root", "notes/x.md", "c",
                    expected_version=e, operation_id="op-ev"),
                    "invalid_argument")
                self._no_op("pr-root", "wiki_write", "op-ev")

    def test_create_on_existing_or_tombstone_conflict(self):  # Req: F371
        self._code(lambda: self.wiki.create(  # 非 str content 拒（B1 回归）
            "pr-root", "root", "notes/x.md", 123,
            expected_version=0, operation_id="op-b1"), "invalid_argument")
        self._code(lambda: self.wiki.create(
            "pr-root", "root", "notes/x.md", {"a": 1},
            expected_version=0, operation_id="op-b1c"), "invalid_argument")
        self._no_op("pr-root", "wiki_write", "op-b1")
        self.wiki.create("pr-root", "root", "notes/x.md", "v1",
                         expected_version=0, operation_id="op-1")
        self._code(lambda: self.wiki.create(
            "pr-root", "root", "notes/x.md", "v2",
            expected_version=0, operation_id="op-2"), "version_conflict")
        self._no_op("pr-root", "wiki_write", "op-2")  # CAS 闸零账
        self.wiki.delete("pr-root", "root", "notes/x.md",
                         expected_version=1, operation_id="op-3")
        self._code(lambda: self.wiki.create(  # 零版本才可 create——
            "pr-root", "root", "notes/x.md", "v3",  # tombstone 亦占版本
            expected_version=0, operation_id="op-4"), "version_conflict")
        self._no_op("pr-root", "wiki_write", "op-4")

    # ---- replace/append ----

    def test_replace_cas_and_id_level_fields(self):  # Req: F371
        row = self.wiki.create("pr-d1", "dispatcher", "notes/x.md", "v1",
                               expected_version=0, operation_id="op-1")
        out = self.wiki.replace("pr-d1", "dispatcher", "notes/x.md", "v2",
                                expected_version=1, operation_id="op-2")
        self.assertEqual((out["version"], out["content"]), (2, "v2"))
        self._code(lambda: self.wiki.replace(  # 非 str content 拒（B1 回归）
            "pr-d1", "dispatcher", "notes/x.md", [1],
            expected_version=2, operation_id="op-b1"), "invalid_argument")
        self._no_op("pr-d1", "wiki_write", "op-b1")
        self._code(lambda: self.wiki.replace(  # 孤代理 content 拒（C-1）
            "pr-d1", "dispatcher", "notes/x.md", "a\ud800",
            expected_version=2, operation_id="op-surr"), "invalid_argument")
        self._no_op("pr-d1", "wiki_write", "op-surr")
        self.assertEqual(out["created_at_ms"], row["created_at_ms"])
        self.assertEqual(out["created_by_principal_id"], "pr-d1")
        for ev in (None, True, "1"):
            with self.subTest(ev=ev):
                self._code(lambda e=ev: self.wiki.replace(
                    "pr-root", "root", "notes/x.md", "v3",
                    expected_version=e, operation_id="op-x"),
                    "invalid_argument")
        self._code(lambda: self.wiki.replace(
            "pr-root", "root", "notes/x.md", "v3",
            expected_version=1, operation_id="op-3"), "version_conflict")
        obs = harness.GitJournalObserver(self.home.state)
        n = len([p for p in obs.paths() if "v4-wiki-pages" in p])
        self.assertEqual(n, 2)  # 冲突零账
        self._code(lambda: self.wiki.replace(  # 缺席页 not_found 零 op
            "pr-root", "root", "notes/absent.md", "v",
            expected_version=0, operation_id="op-4"), "not_found")
        self._no_op("pr-root", "wiki_write", "op-4")
        self._code(lambda: self.wiki.replace(  # 缺席＋ev≠0 亦 not_found
            "pr-root", "root", "notes/absent.md", "v",  # 非version_conflict
            expected_version=5, operation_id="op-4b"), "not_found")
        self._no_op("pr-root", "wiki_write", "op-4b")
        self._code(lambda: self.wiki.append(  # append 缺席同款（round-2）
            "pr-root", "root", "notes/absent.md", "v",
            expected_version=3, operation_id="op-4c"), "not_found")
        self._no_op("pr-root", "wiki_write", "op-4c")

    def test_append_join_rule_and_empty_bump(self):  # Req: F371
        self.wiki.create("pr-root", "root", "notes/x.md", "a",
                         expected_version=0, operation_id="op-1")
        out = self.wiki.append("pr-root", "root", "notes/x.md", "b",
                               expected_version=1, operation_id="op-2")
        self.assertEqual((out["content"], out["version"]), ("a\nb", 2))
        out = self.wiki.append("pr-root", "root", "notes/x.md", "c",
                               expected_version=2, operation_id="op-3")
        self.assertEqual(out["content"], "a\nb\nc")  # 有尾换行直拼
        out = self.wiki.append("pr-root", "root", "notes/x.md", "",
                               expected_version=3, operation_id="op-4")
        self.assertEqual((out["content"], out["version"]),
                         ("a\nb\nc\n", 4))  # 空 append 接受并 bump——无尾
        # 换行先补 \n 再拼接（规则字面执行），仅首空 append 补一次缝线
        self._code(lambda: self.wiki.append(
            "pr-root", "root", "notes/absent.md", "b",
            expected_version=0, operation_id="op-5"), "not_found")
        self._no_op("pr-root", "wiki_write", "op-5")

    # ---- delete/tombstone/重建 ----

    def test_delete_tombstone_shape_and_history(self):  # Req: F371
        self.wiki.create("pr-d1", "dispatcher", "notes/x.md", "v1",
                         expected_version=0, operation_id="op-1")
        out = self.wiki.delete("pr-d1", "dispatcher", "notes/x.md",
                               expected_version=1, operation_id="op-2")
        self.assertEqual((out["version"], out["deleted"], out["content"]),
                         (2, True, ""))
        self.assertEqual(out["content_sha256"], TOMB_SHA)  # 空串 hash
        self._code(lambda: self.wiki.get(
            "pr-w1", "worker", "notes/x.md"), "not_found")
        self.assertNotIn(page_id("notes/x.md"),
                         [r["id"] for r in self.wiki.list(
                             "pr-w1", "worker")["items"]])  # list 排除
        wid = page_id("notes/x.md")
        v1 = self.store.wiki_page_v4_at_version(wid, 1)
        self.assertEqual(v1["content"], "v1")  # 历史不物理抹除

    def test_delete_replay_and_repeat_conflict(self):  # Req: F371
        self.wiki.create("pr-root", "root", "notes/x.md", "v1",
                         expected_version=0, operation_id="op-1")
        first = self.wiki.delete("pr-root", "root", "notes/x.md",
                                 expected_version=1, operation_id="op-2")
        again = self.wiki.delete("pr-root", "root", "notes/x.md",
                                 expected_version=1, operation_id="op-2")
        self.assertEqual(again, first)  # 同 op 重放首结果
        self.assertEqual([v["version"] for v in self.store
                          .wiki_page_v4_versions(page_id("notes/x.md"))],
                         [1, 2])  # 重放零新版本
        self._code(lambda: self.wiki.delete(  # 新 op 再删 conflict
            "pr-root", "root", "notes/x.md",
            expected_version=2, operation_id="op-3"), "state_conflict")
        self._no_op("pr-root", "wiki_delete", "op-3")
        self._code(lambda: self.wiki.append(  # tombstone 不可 append
            "pr-root", "root", "notes/x.md", "b",
            expected_version=2, operation_id="op-4"), "state_conflict")
        self._no_op("pr-root", "wiki_write", "op-4")
        # 守卫先于状态判定：worker 探测不存在页→unauthorized（非
        # not_found），不泄露 absent/deleted 态（round-2 信息泄露修复）
        self._code(lambda: self.wiki.delete(
            "pr-w1", "worker", "notes/never.md",
            expected_version=1, operation_id="op-5"), "unauthorized")
        self._no_op("pr-w1", "wiki_delete", "op-5")
        self._code(lambda: self.wiki.delete(
            "pr-w1", "worker", "notes/x.md",
            expected_version=2, operation_id="op-6"), "unauthorized")
        self._no_op("pr-w1", "wiki_delete", "op-6")

    def test_rebuild_after_delete_replace_tombstone_ev(self):  # Req: F371
        created = self.wiki.create("pr-d1", "dispatcher", "notes/x.md", "v1",
                                   expected_version=0, operation_id="op-1")
        self.wiki.delete("pr-d1", "dispatcher", "notes/x.md",
                         expected_version=1, operation_id="op-2")
        row = self.wiki.replace("pr-d1", "dispatcher", "notes/x.md", "v2",
                                expected_version=2, operation_id="op-3")
        self.assertEqual((row["version"], row["deleted"], row["content"]),
                         (3, False, "v2"))
        self.assertEqual(row["created_at_ms"], created["created_at_ms"])
        self.assertEqual(row["created_by_principal_id"], "pr-d1")
        self.assertEqual(  # 版本按 id 全生命周期单调不重置
            [v["version"] for v in self.store.wiki_page_v4_versions(
                page_id("notes/x.md"))], [1, 2, 3])

    # ---- 权限矩阵 ----

    def test_permission_matrix(self):  # Req: F371
        actors = (("pr-root", Role.ROOT), ("pr-d1", Role.DISPATCHER),
                  ("pr-w1", Role.WORKER))
        # 保护段：全角色禁写删（含 root），零 operation
        for seg in PROTECTED:
            path = f"{seg}/p.md"
            self.wiki.write_service_owned(path, "svc",
                                          operation_id=f"svc-{seg}")
            version = self.store.get_wiki_page_v4(
                page_id(path))["version"]
            for actor, role in actors:
                with self.subTest(seg=seg, actor=actor):
                    self._code(lambda a=actor, r=role: self.wiki.create(
                        a, r, path, "x", expected_version=0,
                        operation_id=f"op-{a}-{seg}"), "unauthorized")
                    self._code(lambda a=actor, r=role: self.wiki.replace(
                        a, r, path, "x", expected_version=version,
                        operation_id=f"op-{a}-{seg}"), "unauthorized")
                    self._code(lambda a=actor, r=role: self.wiki.append(
                        a, r, path, "x", expected_version=version,
                        operation_id=f"op-{a}-{seg}"), "unauthorized")
                    self._code(lambda a=actor, r=role: self.wiki.delete(
                        a, r, path, expected_version=version,
                        operation_id=f"op-{a}-{seg}"), "unauthorized")
                    for action in ("wiki_write", "wiki_delete"):
                        self._no_op(actor, action, f"op-{actor}-{seg}")
        # worker：仅 handoff/ 可写删；公共段/根名 handoff 拒
        row = self.wiki.create("pr-w1", "worker", "handoff/w.md", "w1",
                               expected_version=0, operation_id="op-h1")
        self.assertEqual(row["version"], 1)
        self.wiki.delete("pr-w1", "worker", "handoff/w.md",
                         expected_version=1, operation_id="op-h2")
        for path in ("notes/pub.md", "handoff"):
            with self.subTest(path=path):
                op = f"op-w-{path.replace('/', '-')}"
                self._code(lambda p=path, o=op: self.wiki.create(
                    "pr-w1", "worker", p, "x", expected_version=0,
                    operation_id=o), "unauthorized")
                self._no_op("pr-w1", "wiki_write", op)
        # root/dispatcher：公共段可写删（含 handoff/）
        for i, (actor, role) in enumerate((("pr-root", Role.ROOT),
                                           ("pr-d1", Role.DISPATCHER)),
                                          start=1):
            path = f"notes/pub-{i}.md"
            self.wiki.create(actor, role, path, "p",
                             expected_version=0,
                             operation_id=f"op-pub-{actor}")
            self.wiki.delete(actor, role, path,
                             expected_version=1,
                             operation_id=f"op-pubd-{actor}")

    def test_guard_precedes_absent_state_probe(self):  # Req: F378
        # replace/append 守卫上移到 absent/deleted 判定之前（与 delete 同
        # 序）：未授权 worker 探保护段缺席页恒 unauthorized——不泄漏
        # absent 态（零 operation）；授权角色探缺席页仍 not_found 不变。
        for verb in ("replace", "append"):
            op = f"op-f378-{verb}"
            self._code(lambda v=verb, o=op: getattr(self.wiki, v)(
                "pr-w1", Role.WORKER, "tasks/absent.md", "x",
                expected_version=0, operation_id=o), "unauthorized")
            self._no_op("pr-w1", "wiki_write", op)
        for verb in ("replace", "append"):
            self._code(lambda v=verb: getattr(self.wiki, v)(
                "pr-root", Role.ROOT, "absent-f378.md", "x",
                expected_version=1, operation_id=f"op-f378-root-{v}"),
                "not_found")

    # ---- 读面 ----

    def test_get_no_scope_all_roles(self):  # Req: F371
        self.wiki.write_service_owned("tasks/p.md", "svc",
                                      operation_id="svc-1")
        for actor, role in (("pr-root", Role.ROOT),
                            ("pr-d1", Role.DISPATCHER),
                            ("pr-w1", Role.WORKER)):
            row = self.wiki.get(actor, role, "tasks/p.md")
            self.assertEqual((row["path"], row["content"]),
                             ("tasks/p.md", "svc"))  # 读全角色无 scope
        self._code(lambda: self.wiki.get(
            "pr-root", "root", "absent.md"), "not_found")
        self._code(lambda: self.wiki.get(
            "pr-root", "root", "tasks/missing.md"), "not_found")

    def test_get_normalizes_path(self):  # Req: F371
        self.wiki.create("pr-root", "root", "notes/x.md", "v1",
                         expected_version=0, operation_id="op-1")
        self.assertEqual(
            self.wiki.get("pr-root", "root", "./notes/x.md")["content"],
            "v1")  # ./a.md 与 a.md 同页
        for bad in ("/notes/x.md", "notes/../notes/x.md", "wiki/x.md", ""):
            with self.subTest(bad=bad):
                self._code(lambda b=bad: self.wiki.get(
                    "pr-root", "root", b), "invalid_argument")

    def test_list_keyset_excludes_tombstone_prefix(self):  # Req: F371
        self.wiki.create("pr-root", "root", "handoff/b.md", "b",
                         expected_version=0, operation_id="op-1")
        self.wiki.create("pr-root", "root", "notes/a.md", "a",
                         expected_version=0, operation_id="op-2")
        self.wiki.create("pr-root", "root", "handoff/gone.md", "g",
                         expected_version=0, operation_id="op-3")
        self.wiki.delete("pr-root", "root", "handoff/gone.md",
                         expected_version=1, operation_id="op-4")
        page = self.wiki.list("pr-w1", "worker", limit=1)
        ids = [r["id"] for r in page["items"]]
        self.assertEqual(len(ids), 1)
        self.assertTrue(page["next_page_token"])
        self.assertRegex(page["next_page_token"], r"\Awp-[0-9a-f]{16}\Z")
        seen = list(ids)
        while page["next_page_token"]:
            page = self.wiki.list("pr-w1", "worker", limit=1,
                                  page_token=page["next_page_token"])
            seen += [r["id"] for r in page["items"]]
        self.assertEqual(seen, sorted(seen))  # id 升序
        self.assertNotIn(page_id("handoff/gone.md"), seen)  # 排 tombstone
        self.assertEqual([r["path"] for r in self.wiki.list(
            "pr-w1", "worker", prefix="handoff")["items"]],
            ["handoff/b.md"])  # prefix 过滤
        self.assertEqual(  # prefix 归一化：./handoff 同 handoff
            self.wiki.list("pr-w1", "worker", prefix="./handoff")["items"],
            self.wiki.list("pr-w1", "worker", prefix="handoff")["items"])
        self.assertEqual(self.wiki.list(
            "pr-w1", "worker", prefix="notes/a.md")["items"][0]["path"],
            "notes/a.md")
        for limit in (0, 51, True, "5", 1.0):
            with self.subTest(limit=limit):
                self._code(lambda l=limit: self.wiki.list(
                    "pr-root", "root", limit=l), "invalid_argument")
        self._code(lambda: self.wiki.list(
            "pr-root", "root", page_token="garbage"), "invalid_argument")
        self._code(lambda: self.wiki.list(
            "pr-root", "root", prefix="/abs"), "invalid_argument")

    # ---- write_service_owned ----

    def test_write_service_owned_protected_and_audit(self):  # Req: F371
        row = self.wiki.write_service_owned("tasks/p.md", "svc-v1",
                                            operation_id="svc-1")
        self.assertEqual((row["path"], row["version"], row["deleted"]),
                         ("tasks/p.md", 1, False))
        rec = self.store.get_operation("system-agorad", "wiki_write",
                                       "svc-1")
        self.assertIsNotNone(rec)  # 审计入账
        out = self.wiki.write_service_owned("tasks/p.md", "svc-v2",
                                            operation_id="svc-2")
        self.assertEqual((out["version"], out["content"]), (2, "svc-v2"))
        out = self.wiki.write_service_owned("./tasks/p.md", "svc-v3",
                                            operation_id="svc-3")
        self.assertEqual(out["version"], 3)  # 路径仍过 normalize 同页
        self._code(lambda: self.wiki.write_service_owned(
            "/tasks/p.md", "x", operation_id="svc-4"), "invalid_argument")
        self._no_op("system-agorad", "wiki_write", "svc-4")
        # 无 service-owned delete：保护段任何角色不可删（含 root）
        version = self.store.get_wiki_page_v4(
            page_id("tasks/p.md"))["version"]
        self._code(lambda: self.wiki.delete(
            "pr-root", "root", "tasks/p.md", expected_version=version,
            operation_id="op-del"), "unauthorized")
        self._no_op("pr-root", "wiki_delete", "op-del")

    def test_service_surface_exact(self):  # Req: F371 — 无 service delete
        self.assertEqual(
            sorted(n for n in vars(WikiService) if not n.startswith("_")),
            ["append", "create", "delete", "get", "list", "replace",
             "write_service_owned"])
        import agorad.api.catalog as catalog
        import agorad.transport.http_v4 as t4
        specs = []

        def _collect(v):
            if isinstance(v, catalog.ActionSpec):
                specs.append(v)
            elif isinstance(v, (list, tuple)):
                for x in v:
                    _collect(x)

        for name in dir(t4):  # 传输面全部 ActionSpec（F378 起 wiki 四公
            # 开动作入 P3OpsHttpV4 目录；服务独占面仍不入 catalog）
            _collect(getattr(t4, name))
        self.assertTrue(specs)  # 传输面动作表在案
        names = {s.resource + "." + s.action for s in specs}
        for exposed in ("wiki.get", "wiki.list", "wiki.write",
                        "wiki.delete"):
            self.assertIn(exposed, names, exposed)  # F378 公开四动作在面
        for internal in ("wiki.write_service_owned", "wiki.record_internal",
                         "wiki.maintain_retention"):
            self.assertNotIn(internal, names, internal)  # 独占面不入面

    def test_not_registered_in_inits(self):  # Req: F371
        self.assertNotIn("WikiPage", vars(agorad.model))
        self.assertNotIn("normalize", vars(agorad.model))
        self.assertNotIn("WikiService", vars(agorad.application))
        self.assertNotIn("wiki_to_data", vars(agorad.application))


if __name__ == "__main__":
    unittest.main()
