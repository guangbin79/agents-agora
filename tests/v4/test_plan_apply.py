"""Req: F368 — 原子幂等 plan.apply(only)＋TaskService UoW 内建单入口。

prepare_create/create_in_uow 单源（create 重构回归、失败零 operation、
_Fail 接力、无嵌套 UoW）；apply 同 op 重放冻结首响应/新 op 同 identity
already_applied/异载荷 idempotency_conflict/不同 identity 重叠 scope 只
建缺失；strict after 闭包/补剩余全闭包/合并入度>1/空 scope/未知 label
拒；确定性 Kahn 拓扑与 execution.after label→id 解析；archived/stale/
worker 拒、archived 后同 op 重放返首；apply 零 put/bump；每 task 与
application 后 fault 全回滚；restart/replay 无重复；F367 update 归档/
无变化重放返首结果。两 service 共享同一 GitStore 实例。
"""
import json
import unittest

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.application.plan import PlanService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore, StorageError
from agorad.model import TaskCreateSpec, TaskState
from tests import v3_harness as harness

NOW = 1_700_000_000_000


def _task(label="tx", execution=None, **over):
    d = {"label": label, "goal": "g", "title": "t",
         "execution": dict(execution or {}), "verify": {},
         "delivery": {}, "group": "grp"}
    d.update(over)
    return d


def _content(tasks=None, relations=None):
    return {
        "tasks": tasks if tasks is not None
        else [_task("t1"), _task("t2"), _task("t3")],
        "goals": [{"label": "g-1", "text": "goal one"}],
        "relations": relations if relations is not None
        else [{"type": "after", "from": "t1", "to": "t2"}],
        "regress": [],
        "notes": [],
    }


def _spec(**kw):
    return TaskCreateSpec(goal=kw.get("goal", "g"), title=kw.get("title", ""),
                          execution=kw.get("execution", {}),
                          verify=kw.get("verify", {}),
                          delivery=kw.get("delivery", {}),
                          group=kw.get("group"))


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)  # 两 service 共享同一实例
        self._tick = 0

        def clock():  # 每次 +1ms：创建次序经时间戳可判
            self._tick += 1
            return NOW + self._tick

        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=clock)
        self.svc = PlanService(self.store, self.ops, tasks=self.tasks,
                               clock=clock)

    def make_plan(self, content=None, actor="pr-d1", role="dispatcher",
                  op="op-p"):
        return self.svc.create(actor, role, content or _content(), op)

    def apply(self, pid, version=1, op="op-a1", only=None,
              actor="pr-d1", role="dispatcher"):
        return self.svc.apply(actor, role, pid, version, op, only=only)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _no_op(self, actor, action, op):
        self.assertIsNone(self.store.get_operation(actor, action, op),
                          f"零 operation 违例: {action}/{op}")


class TestCreateSingleSource(_Base):
    """Req: F368 — prepare_create/create_in_uow 单源与 UoW 接力。"""

    def test_create_in_uow_needs_outer_uow_and_writes_zero_operation(self):
        with self.assertRaises(StorageError):  # 不开 UoW：store 直拒
            self.tasks.create_in_uow("pr-root", "root", _spec(), "op-x")
        with self.store.uow():  # 嵌套调用不开新 UoW/不写 OperationRecord
            t = self.tasks.create_in_uow("pr-root", "root", _spec(), "op-x")
        self.assertEqual((t.state, t.create_operation_id),
                         (TaskState.TODO, "op-x"))
        self.assertIsNotNone(self.store.get_task_v4(t.id))
        self._no_op("pr-root", "task_create", "op-x")

    def test_prepare_single_source_payload_and_record(self):  # Req: F368
        p = self.tasks.prepare_create(
            "pr-root", "root",
            _spec(goal="hello world", execution={"req_id": "F7"}), "op-y")
        self.assertEqual((p["req_id"], p["title"], p["owner_principal_id"]),
                         ("F7", "hello world", "pr-root"))
        t = self.tasks.create("pr-root", "root",
                              _spec(goal="hello world",
                                    execution={"req_id": "F7"}), "op-y")
        row = self.store.get_task_v4(t.id)
        for k in ("goal", "title", "req_id", "owner_principal_id"):
            self.assertEqual(row.get(k), p[k])  # 内层与外层同一 prepare
        rec = self.store.get_operation("pr-root", "task_create", "op-y")
        self.assertEqual(json.loads(rec.payload)["payload"], p)  # canonical 单源

    def test_create_regression_replay_and_zero_op_failure(self):  # Req: F368
        t = self.tasks.create("pr-root", "root", _spec(goal="fix\nrest"),
                              "op-r1")
        self.assertEqual((t.state, t.title, t.version),
                         (TaskState.TODO, "fix", 1))
        again = self.tasks.create("pr-root", "root", _spec(goal="fix\nrest"),
                                  "op-r1")
        self.assertEqual(again.id, t.id)  # 重放返首结果
        self.tasks.create("pr-root", "root",
                          _spec(execution={"req_id": "F1"}), "op-f1")
        self._code(lambda: self.tasks.create(
            "pr-root", "root", _spec(execution={"req_id": "F1"}), "op-dup"),
            "conflict")  # req_id 已占用
        self._code(lambda: self.tasks.create(
            "pr-root", "root", _spec(goal=" "), "op-bad"), "invalid_argument")
        self._no_op("pr-root", "task_create", "op-bad")
        self._no_op("pr-root", "task_create", "op-dup")

    def test_create_fail_relay_drift(self):  # Req: F368 — _Fail 转真 ApiError
        self.tasks.create("pr-root", "root",
                          _spec(execution={"req_id": "F901"}), "op-seed")
        orig = self.store.tasks_v4_all
        calls = {"n": 0}

        def flaky():
            rows = orig()
            calls["n"] += 1
            if calls["n"] == 2:  # 第 2 次＝mutate 内 prepare 权威读：窗内漂移
                rows = list(rows) + [{
                    "id": "ag-poison00", "version": 1, "state": "todo",
                    "title": "t", "goal": "g", "owner_principal_id": "pr-x",
                    "req_id": "F901", "create_operation_id": "op-other",
                    "after": [], "verify": {}, "delivery": {},
                    "review_policy": {"mode": "verify_only",
                                      "policy_version": 1},
                    "created_at_ms": NOW, "updated_at_ms": NOW}]
            return rows

        self.store.tasks_v4_all = flaky
        self.addCleanup(setattr, self.store, "tasks_v4_all", orig)
        self._code(lambda: self.tasks.create(
            "pr-root", "root", _spec(execution={"req_id": "F901"}),
            "op-drift"), "conflict")  # 非裸 _Fail：壳接力正确
        self._no_op("pr-root", "task_create", "op-drift")  # 失败零 operation

    def test_create_in_uow_converts_fail_shell_to_api_error(self):  # R1-F2
        seed = self.tasks.create("pr-root", "root", _spec(), "op-seed")
        import agorad.application.task as tmod
        orig = tmod.secrets.token_hex

        def flaky_hex(n):
            return seed.id[3:] if n == 6 else orig(n)  # 撞 seed task id

        tmod.secrets.token_hex = flaky_hex
        self.addCleanup(setattr, tmod.secrets, "token_hex", orig)
        with self.store.uow(), self.assertRaises(ApiError) as cm:
            self.tasks.create_in_uow("pr-root", "root", _spec(), "op-clash")
        self.assertEqual(cm.exception.code, "conflict")  # 非裸 _Fail 泄漏


    def test_create_payload_drift_fail_closed(self):  # Req: F368 R1-F1
        orig = self.store.tasks_v4_all
        calls = {"n": 0}

        def flaky():
            rows = orig()
            calls["n"] += 1
            if calls["n"] == 2:  # 内层 prepare 权威读：他任务已占 F1
                rows = list(rows) + [{
                    "id": "ag-poison01", "version": 1, "state": "todo",
                    "title": "t", "goal": "g", "owner_principal_id": "pr-x",
                    "req_id": "F1", "create_operation_id": "op-other",
                    "after": [], "verify": {}, "delivery": {},
                    "review_policy": {"mode": "verify_only",
                                      "policy_version": 1},
                    "created_at_ms": NOW, "updated_at_ms": NOW}]
            return rows

        self.store.tasks_v4_all = flaky
        self.addCleanup(setattr, self.store, "tasks_v4_all", orig)
        self._code(lambda: self.tasks.create(
            "pr-root", "root", _spec(execution={"req_id": "auto"}),
            "op-drift2"), "state_conflict")  # canonical F1≠权威 F2 拒
        self._no_op("pr-root", "task_create", "op-drift2")
        self.assertEqual(len(self.store.tasks_v4_all()), 0)  # 零写


class TestPlanApply(_Base):
    """Req: F368 — apply 原子幂等主矩阵。"""

    def test_apply_full_happy_path_zero_put_bump(self):  # Req: F368
        pid = self.make_plan()["id"]
        out = self.apply(pid)
        self.assertIs(out["already_applied"], False)
        app = out["application"]
        self.assertEqual((app["type"], app["plan_id"], app["plan_version"]),
                         ("plan_application", pid, 1))
        self.assertEqual(app["operation_id"], "op-a1")
        self.assertEqual(sorted(app["task_map"]), ["t1", "t2", "t3"])
        self.assertEqual(out["plan"]["state"], "applied")  # 派生态含本次
        self.assertEqual(out["plan"]["version"], 1)  # apply 不 bump
        self.assertEqual(len(self.store.plan_v4_versions(pid)), 1)  # 零 put
        self.assertIsNotNone(
            self.store.get_operation("pr-d1", "plan_apply", "op-a1"))
        tid = app["task_map"]["t2"]
        row = self.store.get_task_v4(tid)
        self.assertEqual(row["after"], [app["task_map"]["t1"]])  # label→id
        self.assertEqual(row["create_operation_id"], "op-a1:t2")
        self.assertEqual(row["owner_principal_id"], "pr-d1")
        self.assertEqual(row["group"], "grp")
        self.assertEqual(self.tasks.get("pr-d1", "dispatcher", tid).id, tid)

    def test_apply_replay_same_op_frozen(self):  # Req: F368
        pid = self.make_plan()["id"]
        r1 = self.apply(pid, op="op-a1")
        r2 = self.apply(pid, op="op-a1")
        self.assertEqual(r2, r1)  # 冻结首响应
        self.assertEqual(len(self.store.plan_applications_v4_all()), 1)
        self.assertEqual(len(self.store.tasks_v4_all()), 3)  # 零重复 task

    def test_apply_new_op_same_identity_already_applied(self):  # Req: F368
        pid = self.make_plan()["id"]
        r1 = self.apply(pid, only=["t1"], op="op-a1")
        r2 = self.apply(pid, only=["t1"], op="op-a2")
        self.assertIs(r2["already_applied"], True)
        self.assertEqual(r2["application"], r1["application"])  # 同 pa
        self.assertEqual(len(self.store.tasks_v4_all()), 1)  # 零新 task

    def test_apply_payload_conflict(self):  # Req: F368
        pid = self.make_plan()["id"]
        self.apply(pid, only=["t1"], op="op-a1")
        self._code(lambda: self.apply(pid, only=["t1", "t2"], op="op-a1"),
                   "idempotency_conflict")

    def test_apply_overlapping_scope_creates_missing_only(self):  # Req: F368
        pid = self.make_plan()["id"]
        r1 = self.apply(pid, only=["t1"], op="op-a1")
        t1 = r1["application"]["task_map"]["t1"]
        r2 = self.apply(pid, only=["t1", "t2"], op="op-a2")
        self.assertIs(r2["already_applied"], False)
        self.assertEqual(r2["application"]["task_map"]["t1"], t1)  # 复用
        t2 = r2["application"]["task_map"]["t2"]
        self.assertNotEqual(t2, t1)
        self.assertEqual(self.store.get_task_v4(t2)["after"], [t1])
        self.assertEqual(sorted(r2["application"]["task_map"]),
                         ["t1", "t2"])  # scope 全量 map
        self.assertEqual(len(self.store.plan_applications_v4_all()), 2)

    def test_apply_first_response_frozen_against_wider_scope(self):  # Req: F368
        pid = self.make_plan()["id"]
        r1 = self.apply(pid, only=["t1"], op="op-a1")
        self.assertEqual(r1["plan"]["state"], "partially_applied")
        self.apply(pid, op="op-a2")  # 全量：现读派生 applied
        self.assertEqual(self.svc.get("pr-root", "root", pid)["state"],
                         "applied")
        # 旧 op 重放冻结首响应，不改写为新派生态
        self.assertEqual(self.apply(pid, only=["t1"], op="op-a1"), r1)
        self.assertEqual(self.apply(pid, only=["t1"], op="op-a1")
                         ["plan"]["state"], "partially_applied")

    def test_strict_closure_rejects_partial_scope(self):  # Req: F368
        pid = self.make_plan()["id"]  # t1→t2
        self._code(lambda: self.apply(pid, only=["t2"], op="op-c1"),
                   "invalid_argument")
        self._no_op("pr-d1", "plan_apply", "op-c1")
        out = self.apply(pid, only=["t1"], op="op-c2")  # 无祖先可闭
        self.assertEqual(sorted(out["application"]["task_map"]), ["t1"])

    def test_supplement_requires_full_closure_and_reuses(self):  # Req: F368
        pid = self.make_plan()["id"]  # t1→t2
        r1 = self.apply(pid, only=["t1"], op="op-a1")
        self._code(lambda: self.apply(pid, only=["t2"], op="op-a2"),
                   "invalid_argument")  # 部分应用后补剩余仍须全闭包
        self._no_op("pr-d1", "plan_apply", "op-a2")
        r2 = self.apply(pid, op="op-a3")  # 全量 scope：t1 复用不重建
        self.assertEqual(r2["application"]["task_map"]["t1"],
                         r1["application"]["task_map"]["t1"])
        self.assertEqual(len(self.store.plan_applications_v4_all()), 2)

    def test_merged_indegree_gt1_rejected(self):  # Req: F368
        rels = [{"type": "after", "from": "t1", "to": "t3"},
                {"type": "after", "from": "t2", "to": "t3"}]
        pid = self.make_plan(_content(relations=rels))["id"]
        self._code(lambda: self.apply(pid, op="op-d1"), "invalid_argument")
        self._no_op("pr-d1", "plan_apply", "op-d1")
        # 同源 union 不叠加：relation t1→t2 与 t2.execution.after=t1 合并入度 1
        pid2 = self.make_plan(_content(tasks=[_task("t1"), _task(
            "t2", execution={"after": "t1"})], relations=[]), op="op-pd")["id"]
        out = self.apply(pid2, op="op-d2")
        self.assertEqual(len(out["application"]["task_map"]), 2)
        # 异源叠加拒：relation t1→t3 ＋ t3.execution.after=t2
        pid3 = self.make_plan(_content(
            tasks=[_task("t1"), _task("t2"),
                   _task("t3", execution={"after": "t2"})],
            relations=[{"type": "after", "from": "t1", "to": "t3"}]),
            op="op-pe2")["id"]
        self._code(lambda: self.apply(pid3, op="op-d3"), "invalid_argument")
        self._no_op("pr-d1", "plan_apply", "op-d3")

    def test_execution_after_unknown_and_self_rejected(self):  # Req: F368
        pid = self.make_plan(_content(tasks=[_task("t1", execution={
            "after": "nope"})], relations=[]), op="op-pe")["id"]
        self._code(lambda: self.apply(pid, op="op-e1"), "invalid_argument")
        pid2 = self.make_plan(_content(tasks=[_task("t1", execution={
            "after": "t1"})], relations=[]), op="op-pf")["id"]
        self._code(lambda: self.apply(pid2, op="op-e2"), "invalid_argument")
        self._no_op("pr-d1", "plan_apply", "op-e1")

    def test_empty_scope_and_unknown_label(self):  # Req: F368
        empty = self.make_plan(_content(tasks=[], relations=[]), op="op-p0")
        self._code(lambda: self.apply(empty["id"], op="op-f1"),
                   "invalid_argument")  # 空 scope（plan 无 task）
        pid = self.make_plan()["id"]
        self._code(lambda: self.apply(pid, only=[], op="op-f2"),
                   "invalid_argument")
        self._code(lambda: self.apply(pid, only=["nope"], op="op-f3"),
                   "invalid_argument")
        self._code(lambda: self.apply(pid, only="t1", op="op-f4"),
                   "invalid_argument")
        self._no_op("pr-d1", "plan_apply", "op-f1")

    def test_tasks_none_state_conflict(self):  # Req: F368
        bare = PlanService(self.store, self.ops, tasks=None)
        pid = self.make_plan()["id"]
        self._code(lambda: bare.apply("pr-root", "root", pid, 1, "op-g1"),
                   "state_conflict")
        self._no_op("pr-root", "plan_apply", "op-g1")

    def test_guards_archive_stale_worker(self):  # Req: F368
        pid = self.make_plan()["id"]
        self._code(lambda: self.apply(pid, version=9, op="op-h1"),
                   "version_conflict")  # stale 预读
        self._code(lambda: self.apply(pid, op="op-h2", actor="pr-w1",
                                      role="worker"), "unauthorized")
        self._code(lambda: self.apply("pl-" + "f" * 16, op="op-h3"),
                   "not_found")
        self._no_op("pr-d1", "plan_apply", "op-h1")
        self.svc.archive("pr-d1", "dispatcher", pid, 1, "op-h4")
        self._code(lambda: self.apply(pid, op="op-h5"), "state_conflict")
        self._no_op("pr-d1", "plan_apply", "op-h5")

    def test_archived_replay_returns_first_result(self):  # Req: F368
        pid = self.make_plan()["id"]
        r1 = self.apply(pid, op="op-a1")
        self.svc.archive("pr-d1", "dispatcher", pid,
                         r1["plan"]["version"], "op-h1")
        self.assertEqual(self.apply(pid, op="op-a1"), r1)  # 不先拒 archive

    def test_topo_order_deterministic_and_after_resolution(self):  # Req: F368
        tasks = [_task("z"), _task("a"), _task("m")]
        pid = self.make_plan(_content(tasks=tasks, relations=[]),
                             op="op-p1")["id"]
        tm = self.apply(pid, op="op-i1")["application"]["task_map"]
        rows = {k: self.store.get_task_v4(v) for k, v in tm.items()}
        # ready 按 label 排序出队：a < m < z
        self.assertLess(rows["a"]["created_at_ms"], rows["m"]["created_at_ms"])
        self.assertLess(rows["m"]["created_at_ms"], rows["z"]["created_at_ms"])
        # 链 1：z→a 经 relation 解析（z 先建）
        pid2 = self.make_plan(
            _content(tasks=[_task("z"), _task("a")],
                     relations=[{"type": "after", "from": "z", "to": "a"}]),
            op="op-p2")["id"]
        tm2 = self.apply(pid2, op="op-i2")["application"]["task_map"]
        self.assertEqual(self.store.get_task_v4(tm2["a"])["after"],
                         [tm2["z"]])  # relation 前驱 label→id
        self.assertLess(
            self.store.get_task_v4(tm2["z"])["created_at_ms"],
            self.store.get_task_v4(tm2["a"])["created_at_ms"])
        # 链 2：a.execution.after=m label 引用解析（m 先于 a）
        pid3 = self.make_plan(
            _content(tasks=[_task("a", execution={"after": "m"}),
                            _task("m")], relations=[]), op="op-p4")["id"]
        tm3 = self.apply(pid3, op="op-i3")["application"]["task_map"]
        self.assertEqual(self.store.get_task_v4(tm3["a"])["after"],
                         [tm3["m"]])  # execution.after label→id
        self.assertLess(
            self.store.get_task_v4(tm3["m"])["created_at_ms"],
            self.store.get_task_v4(tm3["a"])["created_at_ms"])

    def test_auto_req_id_per_label_anchor(self):  # Req: F368
        items = [_task(l, execution={"req_id": "auto"})
                 for l in ("t1", "t2", "t3")]
        pid = self.make_plan(_content(tasks=items, relations=[]),
                             op="op-p3")["id"]
        tm = self.apply(pid, op="op-j1")["application"]["task_map"]
        reqs = [self.store.get_task_v4(tm[l])["req_id"]
                for l in ("t1", "t2", "t3")]
        self.assertEqual(reqs, ["F1", "F2", "F3"])  # per-label 锚点稳定
        self.assertEqual(
            self.store.get_task_v4(tm["t1"])["create_operation_id"],
            "op-j1:t1")  # ':' 单射分隔（评审环 R1-F4）

    def test_pa_id_collision_fail_closed(self):  # Req: F368
        pid = self.make_plan()["id"]
        first = self.apply(pid, only=["t1"], op="op-a1")
        pa = first["application"]["id"]
        self.svc._new_app_id = lambda: pa
        self.addCleanup(delattr, self.svc, "_new_app_id")
        n_tasks = len(self.store.tasks_v4_all())
        self._code(lambda: self.apply(pid, only=["t1", "t2"], op="op-k1"),
                   "conflict")
        self.assertEqual(len(self.store.tasks_v4_all()), n_tasks)  # 全回滚
        self.assertEqual(len(self.store.plan_applications_v4_all()), 1)
        self._no_op("pr-d1", "plan_apply", "op-k1")

    def test_fault_after_task_create_rolls_back_all(self):  # Req: F368
        pid = self.make_plan()["id"]
        orig = self.tasks.create_in_uow
        calls = {"n": 0}

        def flaky(*a, **kw):
            calls["n"] += 1
            if calls["n"] == 2:  # 第 2 个 label 建时失败
                raise ApiError(code="conflict", message="注入失败")
            return orig(*a, **kw)

        self.tasks.create_in_uow = flaky
        self.addCleanup(delattr, self.tasks, "create_in_uow")
        self._code(lambda: self.apply(pid, op="op-l1"), "conflict")
        self.assertEqual(len(self.store.tasks_v4_all()), 0)  # 零残留
        self.assertEqual(len(self.store.plan_applications_v4_all()), 0)
        self._no_op("pr-d1", "plan_apply", "op-l1")
        out = self.apply(pid, op="op-l1")  # 重试全量恰一次
        self.assertEqual(len(out["application"]["task_map"]), 3)
        self.assertEqual(len(self.store.tasks_v4_all()), 3)

    def test_fault_after_application_rolls_back_all(self):  # Req: F368
        pid = self.make_plan()["id"]
        orig = self.store.put_plan_application_v4

        def flaky(d):
            orig(d)
            raise ApiError(code="conflict", message="注入失败")

        self.store.put_plan_application_v4 = flaky
        self.addCleanup(setattr, self.store, "put_plan_application_v4", orig)
        self._code(lambda: self.apply(pid, op="op-m1"), "conflict")
        self.assertEqual(len(self.store.tasks_v4_all()), 0)
        self.assertEqual(len(self.store.plan_applications_v4_all()), 0)
        self._no_op("pr-d1", "plan_apply", "op-m1")

    def test_restart_replay_no_duplicates(self):  # Req: F368
        pid = self.make_plan()["id"]
        r1 = self.apply(pid, op="op-a1")
        fresh_store = GitStore(self.home.state)  # restart 后重放
        ops2 = OperationService(fresh_store, clock=lambda: NOW)
        tasks2 = TaskService(fresh_store, ops2, clock=lambda: NOW + 999)
        svc2 = PlanService(fresh_store, ops2, tasks=tasks2, clock=lambda: NOW)
        r2 = svc2.apply("pr-d1", "dispatcher", pid, 1, "op-a1")
        self.assertEqual(r2, r1)
        self.assertEqual(len(fresh_store.tasks_v4_all()), 3)
        self.assertEqual(len(fresh_store.plan_applications_v4_all()), 1)
        tm = r2["application"]["task_map"]
        self.assertEqual(fresh_store.get_task_v4(tm["t2"])["after"],
                         [tm["t1"]])  # after 无重复


    def test_create_op_id_injective_across_dash_labels(self):  # Req: F368
        items = [_task("a-b"), _task("b")]
        pid = self.make_plan(_content(tasks=items, relations=[]),
                             op="op-x")["id"]
        tm = self.apply(pid, op="op-x-a", only=["a-b"],
                        version=1)["application"]["task_map"]
        self.assertEqual(
            self.store.get_task_v4(tm["a-b"])["create_operation_id"],
            "op-x-a:a-b")  # '-' 拼接下将与 op-x:a-b 撞键；':' 单射不撞
        self.assertNotEqual(
            self.store.get_task_v4(tm["a-b"])["create_operation_id"],
            "op-x:a-b")


class TestPlanUpdateReplay(_Base):
    """Req: F368/F367 — update 重放顺序修复。"""

    def test_update_archived_replay_returns_first(self):  # Req: F368
        pid = self.make_plan()["id"]
        patch = {"notes": [{"type": "x", "text": "y"}]}
        r1 = self.svc.update("pr-d1", "dispatcher", pid, patch, 1, "op-u1")
        self.svc.archive("pr-d1", "dispatcher", pid, r1["version"], "op-u0")
        r2 = self.svc.update("pr-d1", "dispatcher", pid, patch, 1, "op-u1")
        self.assertEqual(r2, r1)  # 归档后同 op 重放返首结果，不 state_conflict

    def test_update_no_change_replay_zero_operation(self):  # Req: F368
        pid = self.make_plan()["id"]
        row = self.svc.get("pr-root", "root", pid)
        r1 = self.svc.update("pr-d1", "dispatcher", pid, {"notes": []},
                             row["version"], "op-u2")  # 逻辑无变化
        self.assertEqual(r1["version"], row["version"])  # 零 bump
        self.assertIsNone(
            self.store.get_operation("pr-d1", "plan_update", "op-u2"))
        r2 = self.svc.update("pr-d1", "dispatcher", pid, {"notes": []},
                             row["version"], "op-u2")
        self.assertEqual(r2, r1)
        self.assertIsNone(
            self.store.get_operation("pr-d1", "plan_update", "op-u2"))


if __name__ == "__main__":
    unittest.main()
