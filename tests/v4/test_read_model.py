"""Req: F369 — 统一读模型：task.list 过滤/排序/分页＋worker 同仓协作摘要＋
Briefing/Doctor 纯组合。

先红后绿：五 view 统一 {items,next_page_token,summary?}（board 附分页前
全过滤集 summary、无 result.result 双层）；state/owner/repo/updated_since
过滤；sort 四键升降＋id 恒升兜底；page_token "<key>:<id>" keyset（非法
invalid_argument）；limit int 1..50 bool 拒；fields 须为该 view 投影键集
（marks 恰三键）只裁 items 不裁 summary；worker 仅 view=summary 且显式
repo 时扩同仓他人 in-flight 恰五键（id/title/state/project_dir/worker_env
，不受 fields 裁剪、无 goal/verify 细节），repo 不在成员集空页；
worker_env 经 read_model 纯函数从 dispatch 记录派生（untrusted，store 缺
只读面→None）；Briefing/Doctor 静态纯组合（doctor 不重算 service 诊断）；
全部查询零写零 operation，重复执行一致。
"""
import unittest

from agorad.api import ApiError
from agorad.application.mailbox import MailboxService
from agorad.application.operation import OperationService
from agorad.application.plan import PlanService
from agorad.application.read_model import Briefing, Doctor
from agorad.application.task import TaskService
from agorad.application.timer import TimerService
from agorad.gitstore import GitStore, OperationRecord
from agorad.model import TaskCreateSpec
from tests import v3_harness as harness

NOW = 1_700_000_000_000
SUMMARY_KEYS = ("id", "state", "title", "owner_principal_id",
                "assignee_principal_id", "created_at_ms", "updated_at_ms",
                "project_dir", "model", "delivery", "waiting_on")
PEER_KEYS = {"id", "title", "state", "project_dir", "worker_env"}
MARK_KEYS = {"id", "state", "owner_principal_id"}


class _CountingStore:
    """put_* 写计数代理——查询面零写断言（operation/heartbeat/binding/
    cursor 等一切落账全走 put_ 前缀）。"""

    def __init__(self, inner):
        self._inner = inner
        self.writes = 0

    def __getattr__(self, name):
        v = getattr(self._inner, name)
        if name.startswith("put_"):
            def wrapped(*a, **k):
                self.writes += 1
                return v(*a, **k)
            return wrapped
        return v


class _NoDeriveStore:
    """fake 缺 workflow_runs_all/get_operation 只读面——peer worker_env
    宽容降级 None 面。"""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        if name in ("workflow_runs_all", "get_operation"):
            raise AttributeError(name)
        return getattr(self._inner, name)


class _SpyTasks(TaskService):
    """list view 记录 spy——doctor 须以 view=diagnostic 取诊断（不重算）。"""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.views = []

    def list(self, *a, **k):
        self.views.append(k.get("view"))
        return super().list(*a, **k)


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = _CountingStore(GitStore(self.home.state))
        self.now = NOW
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.svc = TaskService(self.store, self.ops, clock=lambda: self.now)
        self.plans = PlanService(self.store, self.ops,
                                 clock=lambda: self.now)
        self.mbox = MailboxService(self.store, self.ops,
                                   clock=lambda: self.now)
        self.timers = TimerService(self.store, self.ops, tasks=self.svc,
                                   clock=lambda: self.now)
        with self.store.uow():
            for pid, role in (("pr-root", "root"), ("pr-d1", "dispatcher"),
                              ("pr-w1", "worker"), ("pr-w2", "worker"),
                              ("pr-w3", "worker")):
                self.store.put_principal(pid, role)

    def create(self, owner="pr-root", role="root", goal="g", op="op-1",
               execution=None):
        cs = TaskCreateSpec(goal=goal, execution=execution or {})
        return self.svc.create(owner, role, cs, op)

    def assigned(self, repo, assignee, owner="pr-d1", op="op-a"):
        t = self.create(owner=owner, role="dispatcher", op=op,
                        execution={"project_dir": repo})
        return self.svc.assign_for_dispatch(t.id, assignee, t.version)

    def put_raw(self, tid, state="running", **kw):
        d = {"id": tid, "state": state, "title": "t-" + tid, "goal": "g",
             "owner_principal_id": kw.pop("owner", "pr-root"), "version": 0,
             "updated_at_ms": kw.pop("updated_at_ms", NOW),
             "created_at_ms": kw.pop("created_at_ms", NOW)}
        d.update(kw)
        with self.store.uow():
            self.store.put_task_v4(d)

    def seed_env(self, tid, env="/envs/e1"):
        """播种 succeeded dispatch run＋<run_id>-start-1-1 dispatch_effect
        result.env 记录（同 test_p2c 形）。"""
        with self.store.uow():
            self.store.put_workflow_run({
                "id": f"wr-{tid}", "name": "dispatch",
                "workflow_version": 1, "version": 0, "state": "succeeded",
                "step": "start", "attempt": 1, "task_id": tid,
                "created_at_ms": NOW, "updated_at_ms": NOW})
            self.store.put_operation(OperationRecord(
                principal_id="system-agorad", action="dispatch_effect",
                operation_id=f"wr-{tid}-start-1-1", payload="{}",
                result={"params": {}, "result": {"env": env}},
                created_at_ms=NOW))

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")


class TestUnifiedShape(_Base):
    def test_summary_and_detail_items_token_shape(self):  # Req: F369
        self.put_raw("ag-s1", state="todo")
        s = self.svc.list("pr-root", "root")
        self.assertEqual(set(s), {"items", "next_page_token"})
        self.assertEqual(tuple(s["items"][0]), SUMMARY_KEYS)
        self.assertIsNone(s["next_page_token"])
        d = self.svc.list("pr-root", "root", view="detail")
        self.assertEqual(set(d), {"items", "next_page_token"})

    def test_board_shape_no_double_nesting(self):  # Req: F369
        self.put_raw("ag-b1", state="todo")
        b = self.svc.list("pr-root", "root", view="board")
        self.assertEqual(set(b), {"items", "next_page_token", "summary"})
        self.assertEqual(set(b["summary"]), {"buckets", "forest", "counts"})
        self.assertNotIn("result", b)  # 消除 result.result.summary 双层

    def test_marks_and_diagnostic_shapes(self):  # Req: F369
        self.put_raw("ag-m1", state="todo")
        m = self.svc.list("pr-root", "root", view="marks")
        self.assertEqual(set(m), {"items", "next_page_token"})
        self.assertEqual(set(m["items"][0]), MARK_KEYS)
        g = self.svc.list("pr-root", "root", view="diagnostic")
        self.assertEqual(set(g), {"items", "next_page_token"})
        self.assertIn("classification", g["items"][0])


class TestFilters(_Base):
    def setUp(self):
        super().setUp()
        self.put_raw("ag-f1", state="running", owner="pr-root",
                     updated_at_ms=NOW - 100)
        self.put_raw("ag-f2", state="todo", owner="pr-d1",
                     updated_at_ms=NOW - 50)
        self.put_raw("ag-f3", state="running", owner="pr-root",
                     project_dir="/ra", updated_at_ms=NOW - 10)

    def test_state_owner_repo_updated_since(self):  # Req: F369
        ids = lambda **kw: {i["id"] for i in
                            self.svc.list("pr-root", "root", **kw)["items"]}
        self.assertEqual(ids(state="running"), {"ag-f1", "ag-f3"})
        self.assertEqual(ids(state="todo"), {"ag-f2"})
        self.assertEqual(ids(owner="pr-d1"), {"ag-f2"})
        self.assertEqual(ids(repo="/ra"), {"ag-f3"})
        self.assertEqual(ids(updated_since=NOW - 60), {"ag-f2", "ag-f3"})
        self.assertEqual(ids(updated_since=0), {"ag-f1", "ag-f2", "ag-f3"})
        self.assertEqual(ids(repo="/ra", state="running",
                            updated_since=NOW - 10), {"ag-f3"})

    def test_filter_param_validation(self):  # Req: F369
        q = lambda **kw: self.svc.list("pr-root", "root", **kw)
        self._code(lambda: q(state="nope"), "invalid_argument")
        self._code(lambda: q(state=True), "invalid_argument")
        self._code(lambda: q(state=5), "invalid_argument")
        self._code(lambda: q(owner=""), "invalid_argument")
        self._code(lambda: q(owner=5), "invalid_argument")
        self._code(lambda: q(repo=""), "invalid_argument")
        self._code(lambda: q(repo=5), "invalid_argument")
        self._code(lambda: q(updated_since=-1), "invalid_argument")
        self._code(lambda: q(updated_since=True), "invalid_argument")
        self._code(lambda: q(updated_since="x"), "invalid_argument")


class TestSortPaging(_Base):
    def setUp(self):
        super().setUp()
        self.put_raw("ag-p1", updated_at_ms=NOW - 30)
        self.put_raw("ag-p2", updated_at_ms=NOW - 30)
        self.put_raw("ag-p3", updated_at_ms=NOW - 10)
        self.put_raw("ag-p4", state="todo", owner="pr-d1",
                     updated_at_ms=NOW - 20)
        self.put_raw("ag-p5", state="done", owner="pr-d1",
                     updated_at_ms=NOW - 20)

    def test_sort_fields_asc_desc_stable_id(self):  # Req: F369
        ids = lambda **kw: [i["id"] for i in
                            self.svc.list("pr-root", "root", **kw)["items"]]
        self.assertEqual(ids(sort="id"),
                         ["ag-p1", "ag-p2", "ag-p3", "ag-p4", "ag-p5"])
        # 主键降序、id 兜底仍升序（NOW-10 新于 NOW-20 新于 NOW-30）
        self.assertEqual(ids(sort="-updated_at_ms"),
                         ["ag-p3", "ag-p4", "ag-p5", "ag-p1", "ag-p2"])
        self.assertEqual(ids(sort="updated_at_ms"),
                         ["ag-p1", "ag-p2", "ag-p4", "ag-p5", "ag-p3"])
        self.assertEqual(ids(sort="state"),
                         ["ag-p5", "ag-p1", "ag-p2", "ag-p3", "ag-p4"])
        self.assertEqual(ids(sort="-state"),
                         ["ag-p4", "ag-p1", "ag-p2", "ag-p3", "ag-p5"])
        self.assertEqual(ids(sort="owner_principal_id"),
                         ["ag-p4", "ag-p5", "ag-p1", "ag-p2", "ag-p3"])
        self.assertEqual(ids(sort="-owner_principal_id"),
                         ["ag-p1", "ag-p2", "ag-p3", "ag-p4", "ag-p5"])

    def test_sort_validation(self):  # Req: F369
        q = lambda **kw: self.svc.list("pr-root", "root", **kw)
        for bad in ("nope", "-nope", "id-", "--id", "", 5, True):
            self._code(lambda b=bad: q(sort=b), "invalid_argument")

    def test_limit_validation(self):  # Req: F369
        q = lambda **kw: self.svc.list("pr-root", "root", **kw)
        for bad in (0, 51, -1, True, False, "2", 2.0, None):
            self._code(lambda b=bad: q(limit=b), "invalid_argument")
        self.assertEqual(len(q(limit=1)["items"]), 1)
        self.assertEqual(len(q(limit=50)["items"]), 5)

    def test_page_token_roundtrip_all_rows(self):  # Req: F369
        for sort in ("id", "-updated_at_ms", "state", "-owner_principal_id"):
            with self.subTest(sort=sort):
                seen, token = [], None
                for _ in range(6):
                    page = self.svc.list("pr-root", "root", sort=sort,
                                         limit=2, page_token=token)
                    seen.extend(i["id"] for i in page["items"])
                    token = page["next_page_token"]
                    if token is None:
                        break
                self.assertIsNone(token)
                self.assertEqual(len(seen), 5)
                self.assertEqual(len(set(seen)), 5)  # 无重无漏

    def test_page_token_invalid(self):  # Req: F369
        q = lambda **kw: self.svc.list("pr-root", "root", **kw)
        for bad in ("nocolon", ":ag-x", "ag-x:", "", 5):
            self._code(lambda b=bad: q(page_token=b), "invalid_argument")
        self._code(lambda: q(sort="updated_at_ms",
                             page_token="notint:ag-p1"), "invalid_argument")

    def test_board_summary_full_set_before_paging(self):  # Req: F369
        b = self.svc.list("pr-root", "root", view="board", limit=2,
                          state="running")
        self.assertEqual(len(b["items"]), 2)  # items 分页
        self.assertIsNotNone(b["next_page_token"])
        self.assertEqual(b["summary"]["counts"],
                         {"running": 3})  # summary 全过滤集非本页
        b2 = self.svc.list("pr-root", "root", view="board", limit=2,
                           state="running",
                           page_token=b["next_page_token"])
        self.assertEqual(len(b2["items"]), 1)
        self.assertIsNone(b2["next_page_token"])


class TestFields(_Base):
    def setUp(self):
        super().setUp()
        self.put_raw("ag-fd1", state="todo")

    def test_fields_subset_per_view(self):  # Req: F369
        q = lambda **kw: self.svc.list("pr-root", "root", **kw)
        s = q(fields=["id", "state"])
        self.assertEqual(tuple(s["items"][0]), ("id", "state"))
        g = q(view="diagnostic", fields=["id", "classification"])
        self.assertEqual(tuple(g["items"][0]), ("id", "classification"))
        m = q(view="marks", fields=["id"])
        self.assertEqual([tuple(i) for i in m["items"]], [("id",)])
        # fields 越出该 view 投影键集即 invalid_argument
        self._code(lambda: q(fields=["goal"]), "invalid_argument")
        self._code(lambda: q(view="marks", fields=["id", "title"]),
                   "invalid_argument")  # marks 恰三键
        self._code(lambda: q(view="diagnostic", fields=["nope"]),
                   "invalid_argument")
        self._code(lambda: q(fields=5), "invalid_argument")
        self._code(lambda: q(fields=["id", 5]), "invalid_argument")

    def test_fields_clips_items_not_summary(self):  # Req: F369
        b = self.svc.list("pr-root", "root", view="board", fields=["id"])
        self.assertEqual([tuple(i) for i in b["items"]], [("id",)])
        self.assertEqual(set(b["summary"]), {"buckets", "forest", "counts"})


class TestWorkerPeerSummary(_Base):
    def setUp(self):
        super().setUp()
        self.own = self.assigned("/ra", "pr-w1", op="op-own")
        self.peer = self.assigned("/ra", "pr-w2", op="op-peer")
        self.far = self.assigned("/rb", "pr-w3", op="op-far")

    def test_member_gate_peer_rows_five_keys(self):  # Req: F369
        out = self.svc.list("pr-w1", "worker", view="summary", repo="/ra")
        ids = [i["id"] for i in out["items"]]
        self.assertEqual(ids, sorted([self.own.id, self.peer.id]))
        own_row = out["items"][ids.index(self.own.id)]
        self.assertEqual(tuple(own_row), SUMMARY_KEYS)  # 自有原全键
        peer_row = out["items"][ids.index(self.peer.id)]
        self.assertEqual(set(peer_row), PEER_KEYS)  # 恰五键
        self.assertNotIn("goal", peer_row)  # 无 goal/verify 等细节
        self.assertNotIn("completion_result", peer_row)
        self.assertEqual(peer_row["project_dir"], "/ra")

    def test_repo_not_member_empty_page(self):  # Req: F369
        out = self.svc.list("pr-w1", "worker", view="summary", repo="/rb")
        self.assertEqual(out, {"items": [], "next_page_token": None})

    def test_extension_only_summary_with_repo(self):  # Req: F369
        ids = lambda **kw: {i["id"] for i in
                            self.svc.list("pr-w1", "worker", **kw)["items"]}
        self.assertEqual(ids(view="detail", repo="/ra"), {self.own.id})
        self.assertEqual(ids(view="summary"), {self.own.id})  # 无 repo 不扩

    def test_peer_inflight_only_and_own_not_duplicated(self):  # Req: F369
        with self.store.uow():  # peer 转 done（保 assignee/project_dir）
            row = self.store.get_task_v4(self.peer.id)
            row["state"] = "done"
            row["version"] = 0  # store 派号
            self.store.put_task_v4(row)
        out = self.svc.list("pr-w1", "worker", view="summary", repo="/ra")
        self.assertEqual([i["id"] for i in out["items"]],
                         [self.own.id])  # 他人 done 非 in-flight 不追加
        self.assertEqual(tuple(out["items"][0]), SUMMARY_KEYS)
        # own/direct own 同任务单行（w2 自见 peer.id 全键＋own.id 为 peer 行）
        mine = self.svc.list("pr-w2", "worker", view="summary", repo="/ra")
        self.assertEqual(sorted(i["id"] for i in mine["items"]),
                         sorted([self.peer.id, self.own.id]))
        self.assertEqual(tuple(next(i for i in mine["items"]
                                    if i["id"] == self.peer.id)),
                         SUMMARY_KEYS)
        self.assertEqual(set(next(i for i in mine["items"]
                                  if i["id"] == self.own.id)), PEER_KEYS)

    def test_peer_rows_not_clipped_by_fields(self):  # Req: F369
        out = self.svc.list("pr-w1", "worker", view="summary", repo="/ra",
                            fields=["id"])
        peer_row = next(i for i in out["items"] if i["id"] == self.peer.id)
        self.assertEqual(set(peer_row), PEER_KEYS)  # 不受 fields 裁剪
        own_row = next(i for i in out["items"] if i["id"] == self.own.id)
        self.assertEqual(tuple(own_row), ("id",))

    def test_peer_env_derived_from_dispatch_records(self):  # Req: F369
        self.seed_env(self.peer.id, "/envs/peer-env")
        out = self.svc.list("pr-w1", "worker", view="summary", repo="/ra")
        peer_row = next(i for i in out["items"] if i["id"] == self.peer.id)
        self.assertEqual(peer_row["worker_env"], "/envs/peer-env")
        own_row = next(i for i in out["items"] if i["id"] == self.own.id)
        self.assertNotIn("worker_env", own_row)  # 自有行无五键外字段

    def test_env_none_untrusted_shapes(self):  # Req: F369
        self.seed_env(self.peer.id, "")  # 空 str → None
        out = self.svc.list("pr-w1", "worker", view="summary", repo="/ra")
        self.assertIsNone(next(i for i in out["items"]
                               if i["id"] == self.peer.id)["worker_env"])
        with self.store.uow():  # 换新 run 播非 str env（同 op 重放会撞幂等）
            self.store.put_workflow_run({
                "id": f"wr2-{self.peer.id}", "name": "dispatch",
                "workflow_version": 1, "version": 0, "state": "succeeded",
                "step": "start", "attempt": 1, "task_id": self.peer.id,
                "created_at_ms": NOW, "updated_at_ms": NOW})
            self.store.put_operation(OperationRecord(
                principal_id="system-agorad", action="dispatch_effect",
                operation_id=f"wr2-{self.peer.id}-start-1-1", payload="{}",
                result={"params": {}, "result": {"env": 42}},
                created_at_ms=NOW))
        out = self.svc.list("pr-w1", "worker", view="summary", repo="/ra")
        self.assertIsNone(next(i for i in out["items"]
                               if i["id"] == self.peer.id)["worker_env"])
        with self.store.uow():  # 内层 result 非 dict（B 册 R1）→ None 不炸
            self.store.put_workflow_run({
                "id": f"wr3-{self.peer.id}", "name": "dispatch",
                "workflow_version": 1, "version": 0, "state": "succeeded",
                "step": "start", "attempt": 1, "task_id": self.peer.id,
                "created_at_ms": NOW, "updated_at_ms": NOW})
            self.store.put_operation(OperationRecord(
                principal_id="system-agorad", action="dispatch_effect",
                operation_id=f"wr3-{self.peer.id}-start-1-1", payload="{}",
                result={"params": {}, "result": "flatstring"},
                created_at_ms=NOW))
        out = self.svc.list("pr-w1", "worker", view="summary", repo="/ra")
        self.assertIsNone(next(i for i in out["items"]
                               if i["id"] == self.peer.id)["worker_env"])

    def test_env_none_when_store_lacks_surface(self):  # Req: F369
        self.seed_env(self.peer.id, "/envs/x")
        svc = TaskService(_NoDeriveStore(self.store._inner), self.ops,
                          clock=lambda: self.now)
        out = svc.list("pr-w1", "worker", view="summary", repo="/ra")
        peer_row = next(i for i in out["items"] if i["id"] == self.peer.id)
        self.assertIsNone(peer_row["worker_env"])

    def test_dispatcher_no_extension(self):  # Req: F369
        ids = {i["id"] for i in self.svc.list(
            "pr-d1", "dispatcher", view="summary", repo="/ra")["items"]}
        self.assertEqual(ids, {self.own.id, self.peer.id})  # 闭包全键非 peer


class TestQueryPurity(_Base):
    def test_repeated_queries_zero_writes(self):  # Req: F369
        self.put_raw("ag-q1", state="todo")
        t = self.create(owner="pr-root", role="root", op="op-q",
                        execution={"project_dir": "/ra"})
        self.svc.assign_for_dispatch(t.id, "pr-w1", t.version)
        self.seed_env(t.id)
        before = self.store.writes
        a = self.svc.list("pr-root", "root", view="board", sort="-state")
        b = self.svc.list("pr-root", "root", view="summary", repo="/ra")
        c = self.svc.list("pr-w1", "worker", view="summary", repo="/ra")
        self.svc.list("pr-root", "root", view="diagnostic")
        self.svc.list("pr-root", "root", view="marks")
        self.assertEqual(self.store.writes, before)  # 零写零 operation
        # 重复执行一致
        for fn in (lambda: self.svc.list("pr-root", "root", view="board",
                                         sort="-state"),
                   lambda: self.svc.list("pr-root", "root", view="summary",
                                         repo="/ra"),
                   lambda: self.svc.list("pr-w1", "worker", view="summary",
                                         repo="/ra"),
                   lambda: self.svc.list("pr-root", "root",
                                         view="diagnostic")):
            self.assertEqual(fn(), fn())
        self.assertEqual(a["summary"]["counts"],
                         {"todo": 1, "dispatched": 1})
        self.assertEqual(b["items"], c["items"])  # root 与 worker 同帧一致

    def test_view_unknown_invalid(self):  # Req: F369
        self._code(lambda: self.svc.list("pr-root", "root", view="nope"),
                   "invalid_argument")


class TestBriefingDoctor(_Base):
    def test_briefing_composes_four_sources(self):  # Req: F369
        self.put_raw("ag-br1", state="todo")
        status = {"ok": True, "booted": True}
        out = Briefing.compose(self.svc, self.plans, self.mbox, status,
                               "pr-root", "root")
        self.assertEqual(set(out), {"tasks", "plans", "messages", "system"})
        self.assertEqual(out["tasks"]["items"][0]["id"], "ag-br1")
        self.assertEqual(out["plans"]["items"], [])
        self.assertEqual(out["messages"]["items"], [])
        self.assertEqual(out["system"], status)  # 现成 dict
        out2 = Briefing.compose(self.svc, self.plans, self.mbox,
                                lambda: status, "pr-root", "root")
        self.assertEqual(out2["system"], status)  # 零参 callable
        self.assertEqual(out2, Briefing.compose(  # 重复执行一致
            self.svc, self.plans, self.mbox, lambda: status,
            "pr-root", "root"))

    def test_doctor_maps_without_recompute(self):  # Req: F369
        self.put_raw("ag-do1", state="running", updated_at_ms=NOW - 100,
                     created_at_ms=NOW - 100_000)
        self.put_raw("ag-do2", state="todo", updated_at_ms=NOW - 10,
                     created_at_ms=NOW - 10_000)
        spy = _SpyTasks(self.store, self.ops, clock=lambda: self.now)
        self.timers.create("pr-root", "root", "ag-do1", "worker",
                           due_at_ms=NOW - 1000, body="t", operation_id="op-t")
        status = {"ok": True}
        out = Doctor.compose(spy, self.timers, status, "pr-root", "root")
        self.assertEqual(spy.views, ["diagnostic"])  # 诊断取自 task.list
        diag = self.svc.list("pr-root", "root", view="diagnostic")["items"]
        self.assertEqual(out["classification"],
                         {i["id"]: i["classification"] for i in diag})
        self.assertEqual(out["age_rank"],
                         [["ag-do1", 100], ["ag-do2", 10]])  # 最僵在前
        self.assertEqual([r["task_id"] for r in out["timers_overdue"]],
                         ["ag-do1"])  # overdue=true 直取 timer.list
        self.assertEqual(out["system"], status)
        self.assertEqual(out, Doctor.compose(spy, self.timers, status,
                                             "pr-root", "root"))  # 一致

    def test_doctor_pages_through_beyond_default_limit(self):  # Req: F369
        # 诊断面禁静默截断（评审环 R1）：>limit=20 行逐页收拢
        for n in range(21):
            self.put_raw(f"ag-pg{n:02d}", state="todo",
                         updated_at_ms=NOW - n)
        out = Doctor.compose(self.svc, self.timers, dict,
                             "pr-root", "root")
        self.assertEqual(len(out["classification"]), 21)
        self.assertEqual(len(out["age_rank"]), 21)
        self.assertEqual(out["age_rank"][0], ["ag-pg00", 0])  # 最新→age 最小
        for n in range(21):  # 21 条 overdue timer 同面
            self.timers.create("pr-root", "root", f"ag-pg{n:02d}", "worker",
                               due_at_ms=NOW - 1000, body=f"t{n}",
                               operation_id=f"op-tg{n:02d}")
        out = Doctor.compose(self.svc, self.timers, dict,
                             "pr-root", "root")
        self.assertEqual(len(out["timers_overdue"]), 21)

    def test_compose_queries_zero_writes(self):  # Req: F369
        self.put_raw("ag-pz1", state="todo")
        before = self.store.writes
        Briefing.compose(self.svc, self.plans, self.mbox, dict,
                         "pr-root", "root")
        Doctor.compose(self.svc, self.timers, dict, "pr-root", "root")
        self.assertEqual(self.store.writes, before)  # 查询零落账


if __name__ == "__main__":
    unittest.main()
