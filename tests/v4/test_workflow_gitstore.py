"""Req: F339 — WorkflowRun 模型与 v4 全版本持久化测试（断言最小集）。
词汇表/迁移矩阵/frozen 不变式＋objects/v4-workflow-runs 版本族：store
派号、全版本驻留、历史不可变、CAS 跳号、深拷贝、契约写前拒且重开不
corruption、首版本 state 不作额外限定；__init__ 重导出不删旧名。
"""
import dataclasses
import json
import re
import unittest

from agorad.api import ApiError
from agorad.gitstore import GitStore, NoActiveUnitOfWork, StorageError
from agorad.model import (
    WorkflowName, WorkflowRun, WorkflowRunState, transition_run,
)
from tests import v3_harness as harness

NAMES = ("dispatch", "response", "completion", "recovery", "approval",
         "timer")
STATES = ("pending", "running", "waiting", "succeeded", "failed",
          "cancelled")
EDGES = {  # Req: F339 合法迁移矩阵（succeeded/failed/cancelled 无出边）
    "pending": {"running"},
    "running": {"waiting", "succeeded", "failed", "cancelled"},
    "waiting": {"running", "succeeded", "failed", "cancelled"},
    "succeeded": set(), "failed": set(), "cancelled": set(),
}


def _run(rid="wr-1", state="pending", step="s1", **kw):
    d = {"id": "wr-1", "name": "dispatch", "workflow_version": 1,
         "version": 0, "state": state, "step": step, "attempt": 1,
         "task_id": "ag-9", "created_at_ms": 10, "updated_at_ms": 10}
    d["id"] = rid
    d.update(kw)
    return d


def _model(**kw):
    fields = dict(id="wr-1", name=WorkflowName.DISPATCH, workflow_version=1,
                  version=1, state=WorkflowRunState.PENDING, step="s1",
                  attempt=1, task_id="ag-9", created_at_ms=10,
                  updated_at_ms=10)
    fields.update(kw)
    return WorkflowRun(**fields)


FAILPOINTS = ("write-object", "write-tree", "commit-tree", "update-ref",
              "memory-publish")


class TestWorkflowRunModel(unittest.TestCase):
    def test_vocabulary_and_frozen(self):  # Req: F339
        self.assertTrue(WorkflowRun.__dataclass_params__.frozen)
        self.assertEqual({s.name: s.value for s in WorkflowName},
                         {s.upper(): s for s in NAMES})  # 词汇表钉死
        self.assertEqual({s.name: s.value for s in WorkflowRunState},
                         {s.upper(): s for s in STATES})
        self.assertEqual([f.name for f in dataclasses.fields(WorkflowRun)],
                         ["id", "name", "workflow_version", "version",
                          "state", "step", "attempt", "task_id",
                          "created_at_ms", "updated_at_ms"])
        with self.assertRaises(AttributeError):
            _model().step = "x"  # frozen 不可变

    def test_scalar_invariants(self):  # Req: F339 — attempt 拒 bool/0
        for field, bad in (("attempt", 0), ("attempt", True),
                           ("attempt", 1.0),
                           ("workflow_version", 0),
                           ("workflow_version", True),
                           ("version", True), ("version", -1),
                           ("version", 1.0),
                           ("created_at_ms", True), ("created_at_ms", 1.5),
                           ("updated_at_ms", False), ("updated_at_ms", "x")):
            with self.subTest(field=field, bad=bad):
                with self.assertRaises(ApiError) as cm:
                    _model(**{field: bad})
                self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertEqual(_model(version=0).version, 0)  # 0＝待 store 分配

    def test_transition_matrix_and_strictness(self):  # Req: F339
        base_version = _model().version
        for src, dsts in EDGES.items():
            for dst in dsts:
                out = transition_run(_model(state=WorkflowRunState(src)),
                                     WorkflowRunState(dst), 999)
                self.assertEqual((out.state.value, out.version,
                                  out.updated_at_ms),
                                 (dst, base_version + 1, 999))
        for src in STATES:  # 全对逐格非法（合法边之外全拒）
            for dst in set(STATES) - EDGES[src]:
                with self.subTest(src=src, dst=dst):
                    with self.assertRaises(ApiError) as cm:
                        transition_run(_model(state=WorkflowRunState(src)),
                                       WorkflowRunState(dst), 999)
                    self.assertEqual(cm.exception.code, "state_conflict")
        for term in ("succeeded", "failed", "cancelled"):  # 终态无出边
            self.assertEqual(EDGES[term], set())
        for to, now in (("running", 999), (WorkflowRunState.RUNNING, True),
                        (WorkflowRunState.RUNNING, 1.0), ("x", 999)):
            with self.assertRaises(ApiError):  # 参数严格
                transition_run(_model(), to, now)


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
        paths = harness.GitJournalObserver(self.home.state).paths()
        return sorted(p for p in paths
                      if p.startswith("objects/v4-workflow-runs/"))

    def _put(self, store=None, **kw):
        with (store or self.store).uow():
            return (store or self.store).put_workflow_run(_run(**kw))


class TestWorkflowRunStore(_Base):
    def test_put_allocates_versions_and_workflow_version_fixed(self):  # Req: F339
        with self.assertRaises(NoActiveUnitOfWork):  # UoW 外写拒
            self.store.put_workflow_run(_run())
        d = _run(step="s1")
        with self.store.uow():
            out = self.store.put_workflow_run(d)
        self.assertEqual(out["version"], 1)  # store 派正 int 版本
        self.assertEqual(d["version"], 0)  # 输入 dict 不被改写
        self.assertEqual(self.store.get_workflow_run("wr-1")["version"], 1)
        for i, step in enumerate(("s2", "s3"), start=2):  # 每 step 版本+1
            out = self._put(step=step, state="running",
                            updated_at_ms=100 * i)
            self.assertEqual(out["version"], i)
        cur = self.store.get_workflow_run("wr-1")
        self.assertEqual((cur["step"], cur["version"], cur["state"]),
                         ("s3", 3, "running"))  # 当前取 store 值
        self.assertEqual(cur["workflow_version"], 1)  # 跨 step 固定
        self.assertEqual([self.store.workflow_run_at_version("wr-1", v)
                          ["workflow_version"] for v in (1, 2, 3)],
                         [1, 1, 1])  # 各历史版本 workflow_version 皆固定
        self.assertIsNone(self.store.get_workflow_run("wr-x"))

    def test_object_path_bucket_and_kind(self):  # Req: F339
        self._put()
        self._put(step="s2", state="running")
        paths = self.v4_paths()
        pat = re.compile(
            r"^objects/v4-workflow-runs/[0-9a-f]{2}/[0-9a-f]{2}/wr-1/"
            r"[0-9]{20}\.json$")
        for p in paths:
            self.assertRegex(p, pat)
        vs = sorted(int(p.rsplit("/", 1)[1][:20]) for p in paths)
        self.assertEqual(vs, [1, 2])  # 每版本一对象，路径含 store 版本
        obs = harness.GitJournalObserver(self.home.state)
        blob = json.loads(obs.blob(obs.paths()[paths[0]]).decode())
        self.assertEqual((blob["kind"], blob["id"],
                          blob["data"]["version"], blob["data"]["id"]),
                         ("v4_workflow_run", "wr-1", 1, "wr-1"))

    def test_versions_and_at_version(self):  # Req: F339
        self._put(state="pending", step="s1", updated_at_ms=100)
        self._put(state="running", step="s2", attempt=2, updated_at_ms=200)
        self.assertEqual(self.store.workflow_run_versions("wr-1"), [
            {"version": 1, "state": "pending", "step": "s1", "attempt": 1,
             "updated_at_ms": 100},
            {"version": 2, "state": "running", "step": "s2", "attempt": 2,
             "updated_at_ms": 200}])  # store 版本升序投影
        v1 = self.store.workflow_run_at_version("wr-1", 1)  # 精确历史快照
        self.assertEqual((v1["state"], v1["step"], v1["attempt"]),
                         ("pending", "s1", 1))
        for missing in (0, 3, -1, True, "1", 1.0):  # 非 int 版本 → None
            self.assertIsNone(
                self.store.workflow_run_at_version("wr-1", missing))
        self.assertIsNone(self.store.workflow_run_at_version("wr-x", 1))
        self.assertEqual(self.store.workflow_run_versions("wr-x"), [])

    def test_all_latest_sorted_and_first_state_free(self):  # Req: F339
        self._put(rid="wr-2", step="x1")
        self._put(rid="wr-1", state="running", step="y1")  # 首版本任意态
        self._put(rid="wr-2", step="x2", state="waiting")
        self._put(rid="wr-3", state="succeeded", step="z1")
        rows = self.store.workflow_runs_all()
        self.assertEqual([r["id"] for r in rows],
                         ["wr-1", "wr-2", "wr-3"])  # id 排序
        self.assertEqual([r["step"] for r in rows], ["y1", "x2", "z1"])
        self.assertEqual([r["version"] for r in rows], [1, 2, 1])
        for rid, state in (("wr-1", "running"), ("wr-3", "succeeded")):
            self.assertEqual(
                self.store.workflow_run_at_version(rid, 1)["state"], state)

    def test_overlay_read_your_writes(self):  # Req: F339
        with self.store.uow():
            out = self.store.put_workflow_run(_run(step="s1"))
            self.assertEqual(
                self.store.get_workflow_run("wr-1")["step"], "s1")
            self.assertEqual(self.store.workflow_run_at_version(
                "wr-1", out["version"])["step"], "s1")  # overlay 自见
            self.assertEqual([v["version"] for v in
                              self.store.workflow_run_versions("wr-1")],
                             [out["version"]])
            self.assertEqual([r["step"] for r in
                              self.store.workflow_runs_all()], ["s1"])
            self.assertIsNone(
                self.reopen().get_workflow_run("wr-1"))  # 外部不见
        self.assertEqual(self.store.get_workflow_run("wr-1")["step"], "s1")

    def test_close_reopen_restores_latest_and_full_history(self):  # Req: F339
        fresh = self.reopen()  # 空状态
        self.assertEqual((fresh.workflow_runs_all(),
                          fresh.workflow_run_versions("wr-1")), ([], []))
        self.assertIsNone(fresh.get_workflow_run("wr-1"))
        self.assertIsNone(fresh.workflow_run_at_version("wr-1", 1))
        self._put(state="pending", step="s1")
        self._put(state="running", step="s2", attempt=2)
        fresh = self.reopen()
        self.assertEqual(fresh.get_workflow_run("wr-1")["step"], "s2")  # 最新
        self.assertEqual(
            fresh.workflow_run_at_version("wr-1", 1)["step"], "s1")
        self.assertEqual(
            fresh.workflow_run_at_version("wr-1", 2)["step"], "s2")
        self.assertEqual([v["version"] for v in
                          fresh.workflow_run_versions("wr-1")], [1, 2])

    def test_history_immutable_and_no_duplicate_versions(self):  # Req: F339
        self._put(step="s1")
        for i in range(2, 5):
            self._put(step=f"s{i}", state="running")
        self.assertEqual([v["version"] for v in
                          self.store.workflow_run_versions("wr-1")],
                         [1, 2, 3, 4])
        self.assertEqual(len(self.v4_paths()), 4)  # 每版本恰一对象
        self.assertEqual(self.store.workflow_run_at_version("wr-1", 1),
                         _run(step="s1", version=1))  # 历史不可改

    def test_cas_abort_skips_version_without_duplicates(self):  # Req: F339
        self.injector.arm("update-ref", "before")
        with self.assertRaises(harness.FaultInjected):
            self._put(step="lost")
        fresh = self.reopen()  # 弃单不可见
        self.assertIsNone(fresh.get_workflow_run("wr-1"))
        self.assertEqual(self.v4_paths(), [])  # 弃单对象不入树
        self.injector.disarm("update-ref")
        out = self._put(step="s1")
        self.assertEqual(out["version"], 2)  # 同实例高水位只升不降＝跳号
        fresh = self.reopen()  # 重放树：只见到案的 v2
        vers = [v["version"] for v in fresh.workflow_run_versions("wr-1")]
        self.assertEqual((vers, len(set(vers))), ([2], 1))  # 不重复版本
        out2 = self._put(store=fresh, step="s2", state="running")
        self.assertEqual(out2["version"], 3)  # 新实例续号不复用树内既有

    def test_deep_copy_isolation(self):  # Req: F339
        with self.store.uow():
            self.store.put_workflow_run(_run())
        cur = self.store.get_workflow_run("wr-1")
        cur["step"] = "hacked"
        self.assertEqual(
            self.store.get_workflow_run("wr-1")["step"], "s1")  # 隔离
        at = self.store.workflow_run_at_version("wr-1", 1)
        at["step"] = "hacked"
        self.assertEqual(
            self.store.workflow_run_at_version("wr-1", 1)["step"], "s1")
        rows = self.store.workflow_runs_all()
        rows[0]["step"] = "hacked"
        self.assertEqual(self.store.workflow_runs_all()[0]["step"], "s1")


class TestWorkflowRunContract(_Base):
    def test_all_names_and_states_accepted(self):  # Req: F339
        with self.store.uow():
            for n in NAMES:
                for s in STATES:
                    self.store.put_workflow_run(
                        _run(rid=f"wr-{n}-{s}", name=n, state=s))
        fresh = self.reopen()
        for n in NAMES:
            for s in STATES:
                cur = fresh.get_workflow_run(f"wr-{n}-{s}")
                self.assertEqual((cur["name"], cur["state"]), (n, s))

    def test_rejects_poison_writes_without_corruption(self):  # Req: F339
        bads = [
            ("unknown_key", _run(extra=1)),
            ("bad_state_value", _run(state="flurb")),
            ("bad_state_type", _run(state=5)),
            ("bad_name_value", _run(name="flurb")),
            ("bad_created_bool", _run(created_at_ms=True)),
            ("bad_updated_float", _run(updated_at_ms=1.5)),
            ("attempt_zero", _run(attempt=0)),
            ("attempt_bool", _run(attempt=True)),
            ("workflow_version_zero", _run(workflow_version=0)),
            ("workflow_version_bool", _run(workflow_version=True)),
        ]
        for key in _run():  # 缺字段：逐键缺席全拒
            bads.append((f"missing_{key}",
                         {k: v for k, v in _run().items() if k != key}))
        bads += [
            ("version_nonzero", _run(version=1)),
            ("version_bool", _run(version=True)),
            ("version_float", _run(version=0.0)),
            ("not_dict", ["wr-1"]),
            ("not_dict_none", None),
            ("id_colon", _run(rid="wr:1")),
            ("id_empty", _run(rid="")),
            ("id_traversal", _run(rid="../etc")),
            ("task_id_none", _run(task_id=None)),
            ("step_surrogate", _run(step="\ud800")),
        ]
        for name, bad in bads:
            with self.subTest(name=name):
                with self.assertRaises(StorageError):
                    with self.store.uow():
                        self.store.put_workflow_run(bad)
                fresh = self.reopen()  # 无毒：拒写不落账、重放不 corruption
                self.assertIsNone(fresh.get_workflow_run("wr-1"))
                self.assertEqual(fresh.workflow_run_versions("wr-1"), [])
                self.assertEqual(self.v4_paths(), [])

    def test_model_roundtrip_through_store(self):  # Req: F339 — 模型→dict→store
        run = transition_run(_model(), WorkflowRunState.RUNNING, 500)
        d = dataclasses.asdict(run)
        d["name"] = run.name.value
        d["state"] = run.state.value
        d["version"] = 0  # store 提交恒 0＝待分配（application 换算）
        with self.store.uow():
            out = self.store.put_workflow_run(d)
        self.assertEqual(out["version"], 1)
        cur = self.reopen().get_workflow_run("wr-1")
        self.assertEqual((cur["state"], cur["updated_at_ms"]),
                         ("running", 500))


class TestReexports(unittest.TestCase):
    def test_model_reexports_keep_old_names(self):  # Req: F339
        import agorad.model as m
        names = ("Principal", "Role", "SessionBinding", "TaskResource",
                 "TaskState", "Message", "MessageKind", "Channel",
                 "InboxCursor", "TaskCreateSpec", "can_execute_approval",
                 "can_reply_approval", "can_update_field", "transition_task",
                 "validate_after", "escalation_target",
                 "worker_principal_for_task",
                 "WorkflowName", "WorkflowRunState", "WorkflowRun",
                 "transition_run")
        for name in names:  # 旧名不删＋新名重导出
            self.assertTrue(hasattr(m, name), name)
            self.assertIn(name, m.__all__)
        self.assertIs(m.transition_run, transition_run)


if __name__ == "__main__":
    unittest.main()
