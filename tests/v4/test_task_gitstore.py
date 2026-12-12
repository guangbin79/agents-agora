"""Req: F327 — v4 task 全版本快照与历史存储测试。
objects/v4-tasks/<bucket>/<task_id>/<store_version>.json 版本族（kind=
v4_task）：store 派号（输入 version=0＝待分配、非 0 拒）、全版本驻留重放
（内存 task_id→{store_version:data}，最新视图 max(version) 派生）、历史
不可变；versions/at_version 合并 committed∪overlay 按 version 去重；
get/at/all 深拷贝（嵌套 dict 调用方不可改）；内联契约校验（必填/state
枚举/未知键拒/created·updated int 且 bool 拒/after list[str]/字符串字段
严格，禁 import agorad.model）；CAS 弃单跳号不重号；close/reopen 最新＋
全部历史复原、空状态。
"""
import json
import re
import threading
import unittest

from agorad.gitstore import (GitStore, NoActiveUnitOfWork, StorageError)
from tests import v3_harness as harness

STATES = ("todo", "dispatched", "running", "done", "verify_failed",
          "reopened", "blocked", "merged", "closed", "cancelled")


def _task(tid="ag-1", state="todo", goal="g1", owner="pr-1", **kw):
    d = {"id": tid, "state": state, "title": "t1", "goal": goal,
         "owner_principal_id": owner, "version": 0}
    d.update(kw)
    return d


FAILPOINTS = ("write-object", "write-tree", "commit-tree", "update-ref",
              "memory-publish")


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.injector = harness.FaultInjector()
        for fp in FAILPOINTS:
            self.injector.register(fp)
        self.store = GitStore(self.home.state, injector=self.injector)

    def reopen(self) -> GitStore:
        return GitStore(self.home.state, injector=self.injector)

    def v4_paths(self) -> list:
        obs = harness.GitJournalObserver(self.home.state)
        return sorted(p for p in obs.paths()
                      if p.startswith("objects/v4-tasks/"))

    def _put(self, store=None, **kw):
        with (store or self.store).uow():
            return (store or self.store).put_task_v4(_task(**kw))


class TestTaskV4Repository(_Base):
    def test_put_allocates_store_versions_and_get_latest(self):  # Req: F327
        with self.assertRaises(NoActiveUnitOfWork):  # UoW 外写拒
            self.store.put_task_v4(_task())
        d = _task(goal="g1")
        with self.store.uow():
            out = self.store.put_task_v4(d)
        self.assertEqual(out["version"], 1)  # store 派正 int 版本
        self.assertEqual(d["version"], 0)  # 输入 dict 不被改写
        self.assertEqual(self.store.get_task_v4("ag-1")["version"], 1)
        out2 = self._put(goal="g2", state="running")  # update＝新版本
        self.assertEqual(out2["version"], 2)  # 独立 store 版本
        cur = self.store.get_task_v4("ag-1")
        self.assertEqual((cur["version"], cur["goal"], cur["state"]),
                         (out2["version"], "g2", "running"))  # 当前取 store 值
        self.assertIsNone(self.store.get_task_v4("ag-x"))

    def test_object_path_bucket_and_kind(self):  # Req: F327
        self._put()
        self._put(goal="g2")
        paths = self.v4_paths()
        pat = re.compile(
            r"^objects/v4-tasks/[0-9a-f]{2}/[0-9a-f]{2}/ag-1/"
            r"[0-9]{20}\.json$")
        for p in paths:
            self.assertRegex(p, pat)
        vs = sorted(int(p.rsplit("/", 1)[1][:20]) for p in paths)
        self.assertEqual(vs, [1, 2])  # 每版本一对象，路径含 store 版本
        obs = harness.GitJournalObserver(self.home.state)
        blob = json.loads(obs.blob(obs.paths()[paths[0]]).decode())
        self.assertEqual((blob["kind"], blob["id"], blob["data"]["version"],
                          blob["data"]["id"]), ("v4_task", "ag-1", 1, "ag-1"))

    def test_versions_ascending_and_at_version_snapshot(self):  # Req: F327
        self._put(goal="g1", owner="pr-1", state="todo", updated_at_ms=100)
        self._put(goal="g2", owner="pr-2", state="running", updated_at_ms=200)
        vers = self.store.task_v4_versions("ag-1")
        self.assertEqual(vers, [
            {"version": 1, "state": "todo", "updated_at_ms": 100},
            {"version": 2, "state": "running", "updated_at_ms": 200}])
        v1 = self.store.task_v4_at_version("ag-1", 1)  # 精确历史快照
        self.assertEqual((v1["goal"], v1["owner_principal_id"], v1["state"]),
                         ("g1", "pr-1", "todo"))
        self.assertEqual(self.store.task_v4_at_version("ag-1", 2)["goal"],
                         "g2")
        for missing in (0, 3, -1, True, "1", 1.0):
            self.assertIsNone(self.store.task_v4_at_version("ag-1", missing))
        self.assertIsNone(self.store.task_v4_at_version("ag-x", 1))
        self.assertEqual(self.store.task_v4_versions("ag-x"), [])

    def test_all_latest_per_task_sorted_by_id(self):  # Req: F327
        self._put(tid="ag-2", goal="x1")
        self._put(tid="ag-1", goal="y1")
        self._put(tid="ag-2", goal="x2")
        self._put(tid="ag-3", goal="z1")
        rows = self.store.tasks_v4_all()
        self.assertEqual([r["id"] for r in rows], ["ag-1", "ag-2", "ag-3"])
        self.assertEqual([r["goal"] for r in rows], ["y1", "x2", "z1"])
        self.assertEqual([r["version"] for r in rows], [1, 2, 1])

    def test_overlay_read_your_writes(self):  # Req: F327
        with self.store.uow():
            out = self.store.put_task_v4(_task(goal="g1"))
            self.assertEqual(self.store.get_task_v4("ag-1")["goal"], "g1")
            self.assertEqual(
                self.store.task_v4_at_version("ag-1", out["version"])["goal"],
                "g1")  # overlay 内 at_version 自见
            self.assertEqual([v["version"]
                              for v in self.store.task_v4_versions("ag-1")],
                             [out["version"]])
            self.assertEqual([r["goal"] for r in self.store.tasks_v4_all()],
                             ["g1"])
            self.assertIsNone(self.reopen().get_task_v4("ag-1"))  # 外部不见
        self.assertEqual(self.store.get_task_v4("ag-1")["goal"], "g1")

    def test_close_reopen_restores_latest_and_full_history(self):  # Req: F327
        fresh = self.reopen()  # 空状态
        self.assertIsNone(fresh.get_task_v4("ag-1"))
        self.assertEqual((fresh.tasks_v4_all(),
                          fresh.task_v4_versions("ag-1")), ([], []))
        self.assertIsNone(fresh.task_v4_at_version("ag-1", 1))
        self._put(goal="g1", owner="pr-1", state="todo")
        self._put(goal="g2", owner="pr-2", state="running")
        fresh = self.reopen()
        self.assertEqual(fresh.get_task_v4("ag-1")["goal"], "g2")  # 最新
        self.assertEqual(fresh.task_v4_at_version("ag-1", 1)["goal"], "g1")
        self.assertEqual(fresh.task_v4_at_version("ag-1", 2)["goal"], "g2")
        self.assertEqual([v["version"]
                          for v in fresh.task_v4_versions("ag-1")], [1, 2])

    def test_history_immutable_and_no_duplicate_versions(self):  # Req: F327
        self._put(goal="g1", state="todo")
        v1_snapshot = {"id": "ag-1", "state": "todo", "title": "t1",
                       "goal": "g1", "owner_principal_id": "pr-1",
                       "version": 1}
        self.assertEqual(self.store.task_v4_at_version("ag-1", 1),
                         v1_snapshot)
        for i in range(2, 5):
            self._put(goal=f"g{i}")
        self.assertEqual([v["version"] for v in
                          self.store.task_v4_versions("ag-1")], [1, 2, 3, 4])
        self.assertEqual(len(self.v4_paths()), 4)  # 每版本恰一对象
        self.assertEqual(self.store.task_v4_at_version("ag-1", 1),
                         v1_snapshot)  # 历史版本不可改

    def test_cas_abort_skips_version_without_duplicates(self):  # Req: F327
        self.injector.arm("update-ref", "before")
        with self.assertRaises(harness.FaultInjected):
            self._put(goal="lost")
        fresh = self.reopen()  # 弃单不可见
        self.assertIsNone(fresh.get_task_v4("ag-1"))
        self.assertEqual(self.v4_paths(), [])  # 弃单对象不入树
        self.injector.disarm("update-ref")
        out = self._put(goal="g1")
        self.assertEqual(out["version"], 2)  # 同实例高水位只升不降＝跳号
        fresh = self.reopen()  # 重放树：只见到案的 v2
        vers = [v["version"] for v in fresh.task_v4_versions("ag-1")]
        self.assertEqual((vers, len(set(vers))), ([2], 1))  # 不重复版本
        out2 = self._put(store=fresh, goal="g2")
        self.assertEqual(out2["version"], 3)  # 新实例续号不复用树内既有


class TestDeepCopyIsolation(_Base):
    def test_get_at_all_nested_mutation_isolated(self):  # Req: F327
        full = _task(verify={"cmd": "make"}, after=["ag-0"])
        with self.store.uow():
            self.store.put_task_v4(full)
        cur = self.store.get_task_v4("ag-1")
        cur["verify"]["cmd"] = "hacked"
        cur["after"].append("hacked")
        self.assertEqual(self.store.get_task_v4("ag-1")["verify"]["cmd"],
                         "make")  # 嵌套 dict 不可被调用方改
        at = self.store.task_v4_at_version("ag-1", 1)
        at["verify"]["cmd"] = "hacked"
        self.assertEqual(self.store.task_v4_at_version("ag-1", 1)
                         ["verify"]["cmd"], "make")
        rows = self.store.tasks_v4_all()
        rows[0]["verify"]["cmd"] = "hacked"
        self.assertEqual(self.store.tasks_v4_all()[0]["verify"]["cmd"],
                         "make")
        fresh = self.reopen()
        self.assertEqual(fresh.get_task_v4("ag-1")["after"], ["ag-0"])


class TestTaskV4Contract(_Base):
    def test_all_ten_states_accepted(self):  # Req: F327
        with self.store.uow():
            for s in STATES:
                self.store.put_task_v4(_task(tid=f"ag-{s}", state=s))
        fresh = self.reopen()
        for s in STATES:
            self.assertEqual(fresh.get_task_v4(f"ag-{s}")["state"], s)

    def test_optional_fields_roundtrip(self):  # Req: F327
        d = _task(assignee_principal_id="pr-2", after=["ag-0"],
                  project_dir="/home/u/proj", target_branch="main",
                  model="m-1", group="grp-1",
                  review_policy={"mode": "verify_only", "policy_version": 1},
                  verify={"cmd": "make check"}, delivery={"kind": "managed"},
                  created_at_ms=10, updated_at_ms=20)
        with self.store.uow():
            out = self.store.put_task_v4(d)
        self.assertEqual(out["version"], 1)
        fresh = self.reopen()
        expected = dict(d, version=1)
        self.assertEqual(fresh.get_task_v4("ag-1"), expected)  # 全字段往返
        self.assertEqual(fresh.task_v4_at_version("ag-1", 1), expected)

    def test_rejects_poison_writes_without_corruption(self):  # Req: F327
        bads = [
            ("unknown_key", _task(extra=1)),
            ("bad_state_upper", _task(state="TODO")),
            ("bad_state_value", _task(state="flurb")),
            ("bad_state_type", _task(state=5)),
            ("bad_created_str", _task(created_at_ms="boom")),
            ("bad_created_float", _task(created_at_ms=1.5)),
            ("bad_created_bool", _task(created_at_ms=True)),
            ("bad_updated_str", _task(updated_at_ms="x")),
            ("bad_updated_bool", _task(updated_at_ms=False)),
            ("missing_id", {k: v for k, v in _task().items()
                            if k != "id"}),
            ("missing_state", {k: v for k, v in _task().items()
                               if k != "state"}),
            ("missing_title", {k: v for k, v in _task().items()
                               if k != "title"}),
            ("missing_goal", {k: v for k, v in _task().items()
                              if k != "goal"}),
            ("missing_owner", {k: v for k, v in _task().items()
                               if k != "owner_principal_id"}),
            ("missing_version", {k: v for k, v in _task().items()
                                 if k != "version"}),
            ("version_nonzero", _task(version=1)),
            ("version_str", _task(version="0")),
            ("version_bool", _task(version=True)),
            ("version_float", _task(version=0.0)),
            ("version_none", _task(version=None)),
            ("not_dict", ["ag-1"]),
            ("not_dict_none", None),
            ("id_colon", _task(tid="ag:1")),
            ("id_empty", _task(tid="")),
            ("id_traversal", _task(tid="../etc")),
            ("after_tuple", _task(after=("a",))),
            ("after_str", _task(after="a")),
            ("after_int_elem", _task(after=["a", 1])),
            ("goal_int", _task(goal=123)),
            ("title_float", _task(title=1.5)),
            ("owner_none", _task(owner=None)),
            ("assignee_int", _task(assignee_principal_id=7)),
            ("group_none", _task(group=None)),
            ("review_policy_list", _task(review_policy=[])),
            ("verify_str", _task(verify="make")),
            ("delivery_int", _task(delivery=1)),
            ("verify_set_inside", _task(verify={"cmd": {"x"}})),
            ("verify_tuple_value", _task(verify={"xs": (1, 2)})),
            ("review_policy_int_key", _task(review_policy={1: "a"})),
            ("verify_undeepcopyable", _task(verify={"l": threading.Lock()})),
            ("title_surrogate", _task(title="\ud800")),
        ]
        for name, bad in bads:
            with self.subTest(name=name):
                with self.assertRaises(StorageError):
                    with self.store.uow():
                        self.store.put_task_v4(bad)
                fresh = self.reopen()  # 无毒：拒写不落账、重放不 corruption
                self.assertIsNone(fresh.get_task_v4("ag-1"))
                self.assertEqual(fresh.task_v4_versions("ag-1"), [])
                self.assertEqual(self.v4_paths(), [])


if __name__ == "__main__":
    unittest.main()
