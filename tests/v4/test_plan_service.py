"""Req: F367 — PlanService 生命周期与 content/DAG/normalize/only/hash
校验测试：五集合/item 键恰一/label 唯一/引用/环与重复边/读态派生
（update 重置 draft）/幂等 archive/重放/漂移回滚零账/hash 单源。
apply（Task3）不在本单。"""
import json
import types
import unittest

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.application.plan import (
    PlanService,
    plan_content_hash,
    validate_only,
    validate_plan_content,
)
from agorad.gitstore import GitStore
from agorad.model.plan import PlanState, derive_plan_state
from tests import v3_harness as harness

NOW = 1_000_000_000


def _task(label="tx", **over):
    d = {"label": label, "goal": "g", "title": "t", "execution": {},
         "verify": {}, "delivery": {}, "group": "grp"}
    d.update(over)
    return d


def _content(**over):
    c = {
        "tasks": [_task("t1"), _task("t2"), _task("t3")],
        "goals": [{"label": "g-1", "text": "goal one"}],
        "relations": [{"type": "after", "from": "t1", "to": "t2"}],
        "regress": [{"label": "r-1", "task": "t3"}],
        "notes": [{"type": "risk", "text": "watch fs"}],
    }
    c.update(over)
    return c


def _tc(tasks):  # 仅换 tasks 的 content（rel/regress 引用随换防悬空）
    return _content(tasks=tasks, relations=[], regress=[])


def _rev(c):  # 顶层五列表全逆序（同逻辑内容）
    return {k: list(reversed(v)) for k, v in c.items()}


class TestValidateContent(unittest.TestCase):
    """Req: F367 — validate_plan_content 形状/DAG/normalize 全矩阵。"""

    def _code(self, content, code="invalid_argument"):
        with self.assertRaises(ApiError) as cm:
            validate_plan_content(content)
        self.assertEqual(cm.exception.code, code)

    def test_five_keys_exact(self):  # Req: F367
        self.assertEqual(sorted(validate_plan_content(_content())),
                         ["goals", "notes", "regress", "relations",
                          "tasks"])  # 恰五键
        for key in ("tasks", "goals", "relations", "regress", "notes"):
            with self.subTest(missing=key):
                self._code({k: v for k, v in _content().items()
                            if k != key})
            with self.subTest(not_list=key):
                self._code(_content(**{key: "x"}))  # 非 list 拒
        self._code({**_content(), "extra": []})  # 多键拒
        self._code("x")  # 非 dict 拒

    def test_task_item_shape(self):  # Req: F367 — 恰七键/类型/label
        self._code(_tc([["x"]]))  # 非 dict item
        for key in ("label", "goal", "title", "execution", "verify",
                    "delivery", "group"):
            with self.subTest(missing=key):
                self._code(_tc([{k: v for k, v in _task().items()
                                 if k != key}]))
        for key in ("goal", "title", "group"):  # 自由 str 字段
            for bad in (1, None, ["x"], {}):
                with self.subTest(str_field=f"{key}:{bad!r}"):
                    self._code(_tc([_task(**{key: bad})]))
        for key in ("execution", "verify", "delivery"):  # 只查 dict 型
            for bad in ([], "x", 1, None):
                with self.subTest(dict_field=f"{key}:{bad!r}"):
                    self._code(_tc([_task(**{key: bad})]))
        for bad in ("", "a b", "工", "t.1", "t/x", None, 5):
            with self.subTest(label=bad):
                self._code(_tc([_task(label=bad)]))  # 坏 label
        self._code(_tc([_task("t1"), _task("t1")]))  # 命名空间重复
        ok = validate_plan_content(
            _tc([_task("A-_9"), _task("b-c_d")]))["tasks"]
        self.assertEqual([t["label"] for t in ok], ["A-_9", "b-c_d"])

    def test_task_paths_optional(self):  # Req: F401 — task 可选 paths
        self._code(_tc([dict(_task(), paths="src")]))  # 非 list 拒
        self._code(_tc([dict(_task(), paths=[1])]))    # 非 str 元素拒
        self._code(_tc([dict(_task(), paths=None)]))   # None 拒
        self._code(_tc([dict(_task(), extra=1)]))      # 未知键仍拒
        ok = validate_plan_content(_tc([dict(_task("t1"), paths=[]),
                                        dict(_task("t2"),
                                             paths=["src/a.cpp", "b.md"])]))
        self.assertEqual([t.get("paths") for t in ok["tasks"]],
                         [[], ["src/a.cpp", "b.md"]])  # normalize 保留
        base = plan_content_hash(_tc([_task("t1")], ), ["t1"])
        withp = plan_content_hash(_tc([dict(_task("t1"), paths=["p"])]),
                                  ["t1"])
        self.assertNotEqual(base, withp)  # hash 随 paths 变

    def test_relation_reason_optional(self):  # Req: F401 — relation 可选 reason
        for t in ("after", "serial", "independent"):
            rel = ({"type": t, "from": "t1", "to": "t2"} if t == "after"
                   else {"type": t, "tasks": ["t1", "t2"]})
            with self.subTest(t=t):
                self._code(_content(relations=[dict(rel, reason=1)]))
                ok = validate_plan_content(
                    _content(relations=[dict(rel, reason="同文件")]))
                self.assertEqual(ok["relations"][0]["reason"], "同文件")
        self._code(_content(relations=[{"type": "after", "from": "t1",
                                        "to": "t2", "extra": 1,
                                        "reason": "x"}]))  # 未知键仍拒

    def test_pair_item_shapes(self):  # Req: F367 — goals/regress/notes
        G = lambda *items: {"goals": list(items)}
        R = lambda *items: {"regress": list(items)}
        N = lambda *items: {"notes": list(items)}
        bads = (  # 恰两键/类型/唯一/引用矩阵
                ("goals_missing_text", G({"label": "g-1"})),
                ("goals_extra", G({"label": "g-1", "text": "t", "x": 1})),
                ("goals_bad_label", G({"label": "bad label", "text": "t"})),
                ("goals_text_type", G({"label": "g-1", "text": None})),
                ("goals_dup", G({"label": "g-1", "text": "t"},
                                {"label": "g-1", "text": "u"})),
                ("regress_missing_task", R({"label": "r-1"})),
                ("regress_extra", R({"label": "r-1", "task": "t3", "x": 1})),
                ("regress_bad_label", R({"label": "bad l", "task": "t3"})),
                ("regress_unknown", R({"label": "r-1", "task": "nope"})),
                ("regress_task_type", R({"label": "r-1", "task": 1})),
                ("regress_dup", R({"label": "r-1", "task": "t3"},
                                  {"label": "r-1", "task": "t2"})),
                ("notes_missing_text", N({"type": "risk"})),
                ("notes_extra", N({"type": "risk", "text": "t", "x": 1})),
                ("notes_empty_type", N({"type": "", "text": "t"})),
                ("notes_type_type", N({"type": 1, "text": "t"})),
                ("notes_text_type", N({"type": "risk", "text": 5})))
        for name, over in bads:
            with self.subTest(name=name):
                self._code(_content(**over))
        self.assertEqual(validate_plan_content(_content())["goals"],
                         [{"label": "g-1", "text": "goal one"}])
        ok = validate_plan_content(_content(regress=[  # 命名空间独立：
            {"label": "t1", "task": "t2"}]))["regress"]  # 可撞 task 名
        self.assertEqual(ok, [{"label": "t1", "task": "t2"}])
        ok = validate_plan_content(_content(notes=[
            {"type": "b", "text": "u"}, {"type": "a", "text": "z"},
            {"type": "a", "text": "m"}]))["notes"]
        self.assertEqual(ok, [{"type": "a", "text": "m"},
                              {"type": "a", "text": "z"},
                              {"type": "b", "text": "u"}])  # (type,text) 序

    def test_relation_after_shape(self):  # Req: F367 — 恰三键/引用/自环
        self._code(_content(relations=[{"type": "after", "from": "t1"}]))
        self._code(_content(relations=[{"type": "after", "from": "t1",
                                        "to": "t2", "extra": 1}]))
        self._code(_content(relations=[{"type": "after", "from": "nope",
                                        "to": "t2"}]))  # from 未知
        self._code(_content(relations=[{"type": "after", "from": "t1",
                                        "to": "nope"}]))  # to 未知
        self._code(_content(relations=[{"type": "after", "from": 1,
                                        "to": "t2"}]))  # 非 str
        self._code(_content(relations=[{"type": "after", "from": "t1",
                                        "to": "t1"}]))  # 自环
        self._code(_content(relations=[
            {"type": "after", "from": "t1", "to": "t2"},
            {"type": "after", "from": "t1", "to": "t2"}]))  # 重复边
        self.assertEqual(validate_plan_content(_content())["relations"],
                         [{"type": "after", "from": "t1", "to": "t2"}])

    def test_relation_serial_independent_shape(self):  # Req: F367
        for t in ("serial", "independent"):
            for name, rel in (("missing", {"type": t}),
                              ("extra", {"type": t, "tasks": ["t1"],
                                         "extra": 1}),
                              ("not_list", {"type": t, "tasks": "t1"}),
                              ("single", {"type": t, "tasks": ["t1"]}),
                              ("dup", {"type": t, "tasks": ["t1", "t1"]}),
                              ("unknown", {"type": t,
                                           "tasks": ["t1", "nope"]}),
                              ("elem_type", {"type": t, "tasks": [1, 2]})):
                with self.subTest(t=f"{t}:{name}"):
                    self._code(_content(relations=[rel]))
            ok = validate_plan_content(_content(relations=[
                {"type": t, "tasks": ["t2", "t1"]}]))["relations"]
            self.assertEqual(ok, [{"type": t,
                                   "tasks": ["t2", "t1"]}])  # 序列内序保留
        self._code(_content(relations=[{"type": "flurb"}]))  # 未知 type
        for bad_type in ([], {}, 1):  # 不可哈希 type 先闸（评审环 B 册）
            with self.subTest(bad_type=bad_type):
                self._code(_content(relations=[{"type": bad_type}]))
        self._code(_content(relations=["x"]))  # 非 dict item

    def test_after_cycle_only_after_edges(self):  # Req: F367
        rel = lambda *r: _content(relations=list(r))
        self._code(rel({"type": "after", "from": "t1", "to": "t2"},
                       {"type": "after", "from": "t2", "to": "t1"}))  # 二环
        self._code(rel({"type": "after", "from": "t1", "to": "t2"},
                       {"type": "after", "from": "t2", "to": "t3"},
                       {"type": "after", "from": "t3", "to": "t1"}))  # 三环
        self.assertEqual(len(validate_plan_content(rel(  # 菱形无环
            {"type": "after", "from": "t1", "to": "t2"},
            {"type": "after", "from": "t1", "to": "t3"},
            {"type": "after", "from": "t2", "to": "t3"}))["relations"]), 3)
        # serial/independent 不建边：after 反向＋serial 不成环
        self.assertEqual(len(validate_plan_content(rel(
            {"type": "after", "from": "t2", "to": "t1"},
            {"type": "serial", "tasks": ["t1", "t2"]}))["relations"]), 2)
        ok = validate_plan_content(rel(
            {"type": "independent", "tasks": ["t1", "t2"]}))
        self.assertEqual(len(ok["relations"]), 1)

    def test_normalize_canonical_and_isolated(self):  # Req: F367
        raw = _content(
            tasks=[_task("t3"), _task("t1"), _task("t2")],
            goals=[{"label": "g-2", "text": "z"},
                   {"label": "g-1", "text": "a"}],
            relations=[{"type": "after", "from": "t2", "to": "t3"},
                       {"type": "after", "from": "t1", "to": "t2"}],
            regress=[{"label": "r-2", "task": "t3"},
                     {"label": "r-1", "task": "t1"}],
            notes=[{"type": "b", "text": "u"}, {"type": "a", "text": "m"}])
        norm = validate_plan_content(raw)
        self.assertEqual([t["label"] for t in norm["tasks"]],
                         ["t1", "t2", "t3"])  # label 升序
        self.assertEqual([g["label"] for g in norm["goals"]],
                         ["g-1", "g-2"])
        self.assertEqual([r["label"] for r in norm["regress"]],
                         ["r-1", "r-2"])
        self.assertEqual(norm["relations"],
                         [{"type": "after", "from": "t1", "to": "t2"},
                          {"type": "after", "from": "t2", "to": "t3"}])
        self.assertEqual(validate_plan_content(_rev(raw)), norm)  # 逆序同形
        raw["tasks"][1]["execution"]["cmd"] = "hacked"  # 输入改写不渗透
        self.assertEqual(
            norm["tasks"][0]["execution"], {})  # t1 深拷贝隔离
        norm["tasks"][0]["title"] = "hacked"
        self.assertEqual(validate_plan_content(_content())["tasks"][0]
                         ["title"], "t")  # 返回值改写不渗透后续调用
        empty = {k: [] for k in
                 ("tasks", "goals", "relations", "regress", "notes")}
        self.assertEqual(validate_plan_content(empty), empty)  # 空列表合法

    def test_json_values_gate(self):  # Req: F367 — tuple/set/NaN 拒
        for name, bad in (("tuple", _task(execution={"a": (1, 2)})),
                          ("set", _task(execution={"a": {1}})),
                          ("nan", _task(execution={"a": float("nan")})),
                          ("inf", _task(verify={"a": float("inf")}))):
            with self.subTest(name=name):
                self._code(_tc([bad]))
        deep = {"v": 1}  # 深嵌套栈耗尽折单源（评审环 C 册）
        for _ in range(1200):
            deep = {"v": deep}
        self._code(_tc([_task(execution=deep)]))


class TestHelpers(unittest.TestCase):
    """Req: F367 — validate_only/hash/derive 纯 helper。"""

    def _code(self, fn):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, "invalid_argument")

    def test_validate_only_sorted_dedup_known(self):  # Req: F367
        c = _content()
        self.assertEqual(validate_only(c, ["t2", "t3", "t1"]),
                         ["t1", "t2", "t3"])
        self.assertEqual(validate_only(c, ["t2", "t2", "t1"]), ["t1", "t2"])
        for bad in ([], "t1", ["t1", 2], ["nope"], {"t1"}, None,
                    ["t1", "g-1"]):  # 非空/list[str]/未知/越命名空间
            with self.subTest(bad=bad):
                self._code(lambda b=bad: validate_only(c, b))
        self._code(lambda: validate_only({"tasks": []}, ["t1"]))  # content 先校验

    def test_hash_single_source_stable(self):  # Req: F367
        import hashlib
        rich = _content(
            tasks=[_task("t3"), _task("t1"), _task("t2")],
            goals=[{"label": "g-2", "text": "z"},
                   {"label": "g-1", "text": "a"}],
            relations=[{"type": "after", "from": "t2", "to": "t3"},
                       {"type": "after", "from": "t1", "to": "t2"}],
            regress=[{"label": "r-2", "task": "t3"},
                     {"label": "r-1", "task": "t1"}],
            notes=[{"type": "b", "text": "u"}, {"type": "a", "text": "m"}])
        h1 = plan_content_hash(rich, ["t2", "t1"])
        self.assertEqual(h1, plan_content_hash(_rev(rich), ["t1", "t2"]))
        # normalize 单源：重排内容＋重排 scope 同 hash
        self.assertRegex(h1, r"[0-9a-f]{64}")
        raw = json.dumps({"content": validate_plan_content(rich),
                          "scope": ["t1", "t2"]},
                         sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False)
        self.assertEqual(h1, hashlib.sha256(raw.encode()).hexdigest())  # 公式
        self.assertNotEqual(
            plan_content_hash(rich, ["t1"]),
            plan_content_hash(_tc([_task("t1", title="x")]), ["t1"]))
        # 内容差异入 hash
        self.assertNotEqual(
            plan_content_hash(rich, ["t1", "t2"]),
            plan_content_hash(rich, ["t1", "t3"]))  # scope 入 hash
        self.assertNotEqual(plan_content_hash(rich, []), h1)
        for scope in ("t1", ["t1", 2], None, {"t1"}, ()):
            with self.subTest(scope=scope):
                self._code(lambda s=scope: plan_content_hash(rich, s))

    def test_derive_plan_state_pure_mapping(self):  # Req: F367
        labels = {"t1", "t2", "t3"}
        self.assertIs(derive_plan_state(labels, set()), PlanState.DRAFT)
        self.assertIs(derive_plan_state(labels, {"t1"}),
                      PlanState.PARTIALLY_APPLIED)
        self.assertIs(derive_plan_state(labels, {"t1", "t2"}),
                      PlanState.PARTIALLY_APPLIED)
        self.assertIs(derive_plan_state(labels, labels), PlanState.APPLIED)
        self.assertIs(derive_plan_state(set(), set()), PlanState.DRAFT)


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self._tick = 0

        def clock():  # 每次 +1ms：落账时间戳逐笔可判
            self._tick += 1
            return NOW + self._tick

        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.svc = PlanService(self.store, self.ops, tasks=None, clock=clock)

    def put_plan(self, pid="pl-0000000000000001", state="draft", **kw):
        d = {"id": pid, "type": "plan", "version": 0, "state": state,
             "content": _content(), "created_by_principal_id": "pr-d1",
             "created_at_ms": NOW, "updated_at_ms": NOW,
             "archived_at_ms": None}
        d.update(kw)
        with self.store.uow():
            return self.store.put_plan_v4(d)

    def put_app(self, pid="pl-0000000000000001", version=1, labels=("t1",),
                aid="pa-0000000000000001"):
        scope = sorted(labels)
        d = {"id": aid, "type": "plan_application", "plan_id": pid,
             "plan_version": version, "scope": scope,
             "content_hash": "a" * 64,
             "task_map": {k: "ag-x" for k in scope},
             "created_by_principal_id": "pr-root", "operation_id": "op-seed",
             "created_at_ms": NOW}
        with self.store.uow():
            return self.store.put_plan_application_v4(d)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _no_op(self, actor, action, op):
        self.assertIsNone(self.store.get_operation(actor, action, op),
                          f"零 operation 违例: {action}/{op}")

    def _drift_get(self, nth, override):  # 第 nth 次权威读注入窗内漂移
        orig = self.store.get_plan_v4
        calls = {"n": 0}

        def flaky(pid_):
            row = orig(pid_)
            calls["n"] += 1
            return override(row) if calls["n"] == nth and row is not None \
                else row

        self.store.get_plan_v4 = flaky
        self.addCleanup(setattr, self.store, "get_plan_v4", orig)


class TestPlanCreate(_Base):
    def test_root_and_dispatcher_create(self):  # Req: F367
        out = self.svc.create("pr-root", "root", _content(), "op-c1")
        self.assertRegex(out["id"], r"pl-[0-9a-f]{16}")
        self.assertEqual((out["state"], out["version"], out["type"]),
                         ("draft", 1, "plan"))  # create 写 draft
        self.assertEqual(out["created_by_principal_id"], "pr-root")
        self.assertIsNone(out["archived_at_ms"])
        self.assertEqual(out["content"],
                         validate_plan_content(_content()))  # 存 normalize
        out2 = self.svc.create("pr-d1", "dispatcher",
                               _tc([_task("t1")]), "op-c2")  # dispatcher 可建
        self.assertEqual(out2["created_by_principal_id"], "pr-d1")
        self.assertIsNotNone(
            self.store.get_operation("pr-root", "plan_create", "op-c1"))

    def test_guards_zero_side_effect(self):  # Req: F367
        self._code(lambda: self.svc.create("pr-w1", "worker", _content(),
                                           "op-w"), "unauthorized")
        self._code(lambda: self.svc.create("pr-d1", "dispatcher",
                                           {"tasks": []}, "op-bad"),
                   "invalid_argument")
        self.put_plan(pid="pl-" + "a" * 16)
        self.svc._new_plan_id = lambda: "pl-" + "a" * 16  # mutate 内撞既有
        self._code(lambda: self.svc.create("pr-root", "root", _content(),
                                           "op-clash"), "conflict")
        del self.svc._new_plan_id  # 摘除撞 id 注入，恢复随机派号
        first = self.svc.create("pr-root", "root", _content(), "op-r")
        self.assertEqual(self.svc.create("pr-root", "root", _content(),
                                         "op-r"), first)  # 重放返首结果
        self.assertEqual(len(self.store.plans_v4_all()), 2)  # 拒绝零副作用
        self._code(lambda: self.svc.create("pr-root", "root",
                                           _tc([_task("t1")]),
                                           "op-r"), "idempotency_conflict")
        for actor, op in (("pr-w1", "op-w"), ("pr-d1", "op-bad"),
                          ("pr-root", "op-clash")):
            self._no_op(actor, "plan_create", op)  # 零 operation 零账


class TestPlanGetList(_Base):
    def setUp(self):
        super().setUp()
        self.pid = self.put_plan(pid="pl-" + "1" * 16)["id"]
        self.pid2 = self.put_plan(pid="pl-" + "2" * 16,
                                  created_by_principal_id="pr-d2")["id"]
        self.put_app(pid=self.pid, version=1, labels=("t1",))  # 部分应用

    def test_get_permission_shape(self):  # Req: F367
        row = self.svc.get("pr-root", "root", self.pid)
        self.assertEqual((row["id"], row["version"]), (self.pid, 1))
        self.assertEqual(row["state"], "partially_applied")  # 读态派生
        self.assertIsNone(self.svc.get("pr-root", "root",
                                       "pl-" + "f" * 16))  # 缺席同形 null
        self.assertEqual(self.svc.get("pr-d1", "dispatcher", self.pid),
                         row)  # owner dispatcher
        self.assertIsNone(self.svc.get("pr-d1", "dispatcher",
                                       self.pid2))  # foreign dispatcher
        self.assertIsNone(self.svc.get("pr-w1", "worker", self.pid))  # worker
        for bad in ("", 5):
            self._code(lambda b=bad: self.svc.get("pr-root", "root", b),
                       "invalid_argument")
        self._code(lambda: self.svc.get("pr-root", "flurb", self.pid),
                   "invalid_argument")

    def test_list_scope_derived_paging(self):  # Req: F367
        out = self.svc.list("pr-root", "root")
        self.assertEqual([r["id"] for r in out["items"]],
                         [self.pid, self.pid2])  # id 升序全量
        self.assertEqual([r["state"] for r in out["items"]],
                         ["partially_applied", "draft"])  # 派生态
        self.assertIsNone(out["next_page_token"])
        self.assertEqual([r["id"] for r in
                          self.svc.list("pr-d1", "dispatcher")["items"]],
                         [self.pid])  # dispatcher 仅 own
        self.assertEqual(self.svc.list("pr-w1", "worker"),
                         {"items": [], "next_page_token": None})  # worker 空页
        out = self.svc.list("pr-root", "root", limit=1)
        self.assertEqual([r["id"] for r in out["items"]], [self.pid])
        self.assertEqual(out["next_page_token"], self.pid)  # 末 id token
        out2 = self.svc.list("pr-root", "root", limit=1,
                             page_token=out["next_page_token"])
        self.assertEqual([r["id"] for r in out2["items"]], [self.pid2])
        self.assertIsNone(out2["next_page_token"])
        self.assertEqual(self.svc.list("pr-root", "root",
                                       page_token=self.pid2)["items"], [])
        for kw in ({"limit": 0}, {"limit": 51}, {"limit": True},
                   {"limit": "5"}, {"limit": 1.0},
                   {"page_token": 5}, {"page_token": "pl-1"},
                   {"page_token": "pl-" + "G" * 16}):
            with self.subTest(kw=kw):
                self._code(lambda kw=kw: self.svc.list("pr-root", "root",
                                                       **kw),
                           "invalid_argument")


class TestPlanUpdate(_Base):
    def setUp(self):
        super().setUp()
        self.pid = self.put_plan()["id"]
        self.patch = {"notes": [{"type": "risk", "text": "changed"}]}

    def test_sparse_merge_full_revalidation(self):  # Req: F367
        out = self.svc.update("pr-d1", "dispatcher", self.pid, self.patch, 1,
                              "op-u1")
        self.assertEqual((out["version"], out["state"]), (2, "draft"))
        # 内容变化新 version 写 draft
        cur = self.store.get_plan_v4(self.pid)
        self.assertEqual(cur["content"]["notes"],
                         [{"type": "risk", "text": "changed"}])  # 键整体替换
        self.assertEqual(cur["content"]["tasks"],
                         validate_plan_content(_content())["tasks"])  # 余键保
        self.assertEqual((cur["created_at_ms"], cur["updated_at_ms"]),
                         (NOW, NOW + 1))  # 创建元数据保留
        out2 = self.svc.update("pr-root", "root", self.pid,
                               {"relations": [], "regress": [],
                                "tasks": [_task("t9")]}, 2, "op-u2")
        self.assertEqual(out2["version"], 3)
        cur = self.store.get_plan_v4(self.pid)
        self.assertEqual([t["label"] for t in cur["content"]["tasks"]],
                         ["t9"])  # tasks 列表整体替换
        self.assertEqual(cur["content"]["relations"], [])  # relations 清空
        out = self.svc.update("pr-d1", "dispatcher", self.pid, self.patch, 3,
                              "op-same")  # 逻辑无变化（合并 normalize 等值）
        self.assertEqual(out["version"], 3)  # 零 bump
        self._no_op("pr-d1", "plan_update", "op-same")  # 零 operation

    def test_patch_validation_matrix(self):  # Req: F367
        for bad in ({}, "x", [], None,
                    {"flurb": []},  # 未知顶层键
                    {"tasks": "x"},  # 合并后校验拒
                    {"tasks": [_task("bad label")]},  # 全量校验拒
                    {"notes": {"type": "x"}}):  # 键非 list
            with self.subTest(bad=bad):
                self._code(lambda b=bad: self.svc.update(
                    "pr-d1", "dispatcher", self.pid, b, 1, "op-x"),
                    "invalid_argument")
        self.assertEqual(self.store.get_plan_v4(self.pid)["version"], 1)
        self._no_op("pr-d1", "plan_update", "op-x")  # 预读拒绝零 operation

    def test_permission_archived_stale(self):  # Req: F367
        self._code(lambda: self.svc.update("pr-w1", "worker", self.pid,
                                           self.patch, 1, "op-w"),
                   "unauthorized")
        self._code(lambda: self.svc.update("pr-d2", "dispatcher", self.pid,
                                           self.patch, 1, "op-f"),
                   "unauthorized")  # foreign dispatcher
        self._code(lambda: self.svc.update("pr-d1", "dispatcher",
                                           "pl-" + "e" * 16, self.patch, 1,
                                           "op-m"), "not_found")
        self._code(lambda: self.svc.update("pr-d1", "dispatcher", self.pid,
                                           self.patch, 99, "op-stale"),
                   "version_conflict")
        self.put_plan(state="archived", archived_at_ms=NOW)  # 覆盖 archived
        self._code(lambda: self.svc.update("pr-root", "root", self.pid,
                                           self.patch, 2, "op-a"),
                   "state_conflict")  # archived update 拒
        for actor, op in (("pr-w1", "op-w"), ("pr-d2", "op-f"),
                          ("pr-d1", "op-m"), ("pr-d1", "op-stale"),
                          ("pr-root", "op-a")):
            self._no_op(actor, "plan_update", op)  # 预读拒绝零 operation

    def test_replay_and_drift_rollback(self):  # Req: F367
        first = self.svc.update("pr-d1", "dispatcher", self.pid, self.patch,
                                1, "op-rp")
        self.assertEqual(self.svc.update("pr-d1", "dispatcher", self.pid,
                                         self.patch, 1, "op-rp"),
                         first)  # 同 op 重放返首结果
        self.assertEqual(self.store.get_plan_v4(self.pid)["version"], 2)
        self._code(lambda: self.svc.update("pr-d1", "dispatcher", self.pid,
                                           {"notes": [{"type": "risk",
                                                       "text": "zz"}]}, 1,
                                           "op-rp"), "idempotency_conflict")
        self._drift_get(3, lambda row: {**row, "version": 7})
        # mutate 权威读窗内版本漂移
        self._code(lambda: self.svc.update(
            "pr-d1", "dispatcher", self.pid,
            {"notes": [{"type": "risk", "text": "n9"}]}, 2,
            "op-drift"), "version_conflict")
        cur = self.store.get_plan_v4(self.pid)
        self.assertEqual(cur["version"], 2)  # 回滚零账零写
        self.assertEqual(cur["content"]["tasks"], first["content"]["tasks"])
        self._no_op("pr-d1", "plan_update", "op-drift")

    def test_store_seeded_bad_id_fails_closed(self):  # Req: F367 评审环
        # store 契约只保非空 str id：异形 id 行 update/archive 在
        # mutate 模型构造处壳化折 ApiError（防 frozen 穿 CM 成 500）
        self.put_plan(pid="weird")
        self._code(lambda: self.svc.update("pr-d1", "dispatcher", "weird",
                                           self.patch, 1, "op-badid"),
                   "invalid_argument")
        self._code(lambda: self.svc.archive("pr-d1", "dispatcher", "weird",
                                            1, "op-badid2"),
                   "invalid_argument")
        self.assertEqual(self.store.get_plan_v4("weird")["version"], 1)
        self._no_op("pr-d1", "plan_update", "op-badid")
        self._no_op("pr-d1", "plan_archive", "op-badid2")

    def test_poisoned_clock_and_content_fail_closed(self):  # Req: F367 评审环
        # float clock 注入：create mutate 模型构造壳化折 ApiError（B 册 F-1）
        svc = PlanService(self.store, self.ops, tasks=None,
                          clock=lambda: NOW + 0.5)
        self._code(lambda: svc.create("pr-root", "root", _content(),
                                      "op-floatclock"), "invalid_argument")
        self.assertEqual(len(self.store.plans_v4_all()), 1)  # 仅 setUp 播种行
        # store 契约 content 仅查 dict：毒行 {} 读派生折 ApiError（B 册 F-2）
        self.put_plan(pid="pl-" + "6" * 16, content={})
        self._code(lambda: self.svc.get("pr-root", "root",
                                        "pl-" + "6" * 16), "invalid_argument")
        self._code(lambda: self.svc.list("pr-root", "root"), "invalid_argument")


class TestGetApplication(_Base):
    """Req: F401 — plan.get 的 application 读面（with_application 专用）。"""

    def put_app2(self, aid, labels_tid, version=1, at=NOW):
        d = {"id": aid, "type": "plan_application",
             "plan_id": "pl-0000000000000001", "plan_version": version,
             "scope": sorted(labels_tid),
             "content_hash": "a" * 64, "task_map": dict(labels_tid),
             "created_by_principal_id": "pr-root",
             "operation_id": "op-" + aid[-4:], "created_at_ms": at}
        with self.store.uow():
            return self.store.put_plan_application_v4(d)

    def test_absent_without_application(self):  # Req: F401
        self.put_plan()
        row = self.svc.get("pr-d1", "dispatcher", "pl-0000000000000001",
                           with_application=True)
        self.assertNotIn("application", row)  # 无 application 不带键
        self.svc.get("pr-root", "root", "pl-0000000000000001")  # 缺省不带

    def test_latest_operation_union_first_writer_wins(self):  # Req: F401
        self.put_plan()
        self.put_app2("pa-0000000000000001", {"t1": "ag-111111"}, at=NOW + 1)
        self.put_app2("pa-0000000000000002", {"t1": "ag-999999",
                                              "t2": "ag-222222"},
                      at=NOW + 2)
        row = self.svc.get("pr-d1", "dispatcher", "pl-0000000000000001",
                           with_application=True)
        app = row["application"]
        self.assertEqual(app["task_map"],
                         {"t1": "ag-111111", "t2": "ag-222222"})  # 首写者胜
        self.assertEqual((app["applied_at"], app["operation_id"]),
                         (NOW + 2, "op-0002"))  # 最新一条
        lst = self.svc.list("pr-d1", "dispatcher")
        self.assertNotIn("application", lst["items"][0])  # list 不带
        old = self.svc.get("pr-d1", "dispatcher",
                           "pl-0000000000000001")  # 缺省不附
        self.assertNotIn("application", old)

    def test_other_version_application_not_attached(self):  # Req: F401
        self.put_plan()
        self.put_app2("pa-0000000000000003", {"t1": "ag-111111"}, version=2)
        row = self.svc.get("pr-root", "root", "pl-0000000000000001",
                           with_application=True)
        self.assertNotIn("application", row)  # 旧 version 的 application 不附
        self.svc.update("pr-d1", "dispatcher", "pl-0000000000000001",
                        {"notes": [{"type": "risk", "text": "bump"}]}, 1,
                        "op-bump")  # v1→v2 后即附
        row = self.svc.get("pr-root", "root", "pl-0000000000000001",
                           with_application=True)
        self.assertEqual(row["application"]["task_map"], {"t1": "ag-111111"})


class TestPlanArchive(_Base):
    def setUp(self):
        super().setUp()
        self.pid = self.put_plan()["id"]

    def test_archive_bump_idempotent_and_guards(self):  # Req: F367
        out = self.svc.archive("pr-d1", "dispatcher", self.pid, 1, "op-a1")
        self.assertEqual((out["state"], out["version"]),
                         ("archived", 2))  # bump version
        self.assertEqual(out["archived_at_ms"], NOW + 1)  # at_ms 落账
        cur = self.store.get_plan_v4(self.pid)
        self.assertEqual(cur["content"], _content())  # content 原样
        again = self.svc.archive("pr-root", "root", self.pid, 9, "op-a2")
        self.assertEqual((again["state"], again["version"]),
                         ("archived", 2))  # 已 archived 返当前零 bump
        self._no_op("pr-root", "plan_archive", "op-a2")  # 零 operation 零写
        self.assertEqual(len(self.store.plan_v4_versions(self.pid)), 2)
        self._code(lambda: self.svc.archive("pr-w1", "worker", self.pid, 2,
                                            "op-w"), "unauthorized")
        self._code(lambda: self.svc.archive("pr-d2", "dispatcher", self.pid,
                                            2, "op-f"), "unauthorized")
        self._code(lambda: self.svc.archive("pr-d1", "dispatcher",
                                            "pl-" + "e" * 16, 1,
                                            "op-m"), "not_found")
        pid2 = self.put_plan(pid="pl-" + "7" * 16)["id"]  # draft 版可用
        self._code(lambda: self.svc.archive("pr-d1", "dispatcher", pid2,
                                            99, "op-stale"),
                   "version_conflict")
        for actor, op in (("pr-w1", "op-w"), ("pr-d2", "op-f"),
                          ("pr-d1", "op-m"), ("pr-d1", "op-stale")):
            self._no_op(actor, "plan_archive", op)

    def test_replay_and_drift_rollback(self):  # Req: F367
        first = self.svc.archive("pr-d1", "dispatcher", self.pid, 1, "op-rp")
        self.assertEqual(self.svc.archive("pr-d1", "dispatcher", self.pid,
                                          1, "op-rp"), first)  # 重放返首
        self.assertEqual(len(self.store.plan_v4_versions(self.pid)), 2)
        pid2 = self.put_plan(pid="pl-" + "9" * 16)["id"]
        self._drift_get(3, lambda row: {**row, "state": "archived",
                                        "archived_at_ms": NOW})
        # mutate 权威读窗内漂移 archived
        self._code(lambda: self.svc.archive("pr-root", "root", pid2, 1,
                                            "op-drift"), "state_conflict")
        row = self.store.get_plan_v4(pid2)
        self.assertEqual((row["state"], row["version"]), ("draft", 1))
        self._no_op("pr-root", "plan_archive", "op-drift")  # 回滚零账




class TestDerivedStateLifecycle(_Base):
    def test_three_states_update_reset_archived(self):  # Req: F367
        pid = self.svc.create("pr-d1", "dispatcher", _content(),
                              "op-c")["id"]
        self.assertEqual(self.svc.get("pr-root", "root", pid)["state"],
                         "draft")  # 0 映射 draft
        self.put_app(pid=pid, version=1, labels=("t1",), aid="pa-" + "1" * 16)
        self.assertEqual(self.svc.get("pr-root", "root", pid)["state"],
                         "partially_applied")  # 真子集
        self.put_app(pid=pid, version=1, labels=("t1", "t2", "t3"),
                     aid="pa-" + "2" * 16)
        self.assertEqual(self.svc.get("pr-root", "root", pid)["state"],
                         "applied")  # 全覆盖
        self.put_app(pid=pid, version=99, labels=("t1",),
                     aid="pa-" + "3" * 16)  # 版本不符不参与派生
        self.svc.update("pr-d1", "dispatcher", pid,
                        {"notes": [{"type": "risk", "text": "n2"}]}, 1,
                        "op-u")
        self.assertEqual(self.store.get_plan_v4(pid)["state"], "draft")
        # 存储态恒 draft/archived
        self.assertEqual(self.svc.get("pr-root", "root", pid)["state"],
                         "draft")  # update 重置 draft（v2 无 application）
        apps = self.store.plan_applications_v4_all()
        self.assertEqual(len(apps), 3)  # 旧 application 历史保留
        self.svc.archive("pr-d1", "dispatcher", pid, 2, "op-a")
        self.assertEqual(self.svc.get("pr-root", "root", pid)["state"],
                         "archived")  # archived 短路
        self.assertEqual(self.svc.list("pr-root", "root")
                         ["items"][0]["state"], "archived")  # list 亦派生态


class TestModuleSurface(unittest.TestCase):
    def test_surface_converters_helpers_service(self):  # Req: F366/F367
        import agorad.application.plan as m
        funcs = {n for n, v in vars(m).items()
                 if isinstance(v, types.FunctionType)
                 and getattr(v, "__module__", None) == m.__name__
                 and not n.startswith("_")}  # 公开面（_ 私有 helper 不计）
        self.assertEqual(
            funcs, {"plan_to_data", "data_to_plan", "application_to_data",
                    "data_to_application", "validate_plan_content",
                    "validate_only", "plan_content_hash"})
        # 4 转换＋3 helper
        services = {n for n, v in vars(m).items()
                    if isinstance(v, type) and n.endswith("Service")
                    and getattr(v, "__module__", None) == m.__name__}
        self.assertEqual(services, {"PlanService"})  # 服务恰 PlanService
        import agorad.application
        import agorad.model
        import agorad.model.plan as mp
        self.assertTrue(hasattr(mp, "derive_plan_state"))  # 纯派生 helper
        self.assertNotIn("Plan", vars(agorad.model))  # __init__ 仍零登记
        self.assertNotIn("PlanService", vars(agorad.application))
        self.assertNotIn("validate_plan_content", vars(agorad.application))


if __name__ == "__main__":
    unittest.main()
