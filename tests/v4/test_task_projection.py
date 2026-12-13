"""Req: F331 — 统一 TaskProjection（classify 单源）与 task.history/diff。

分类词汇统一为 None/queued/stale_candidate/busy_round/fresh（F328 自定义
ready/attention/dispatched 与 F329 stalled 旧口径 dropped/superseded，替代
关系见 docs/reqs/entries/F331.md）；history/diff 走真实 task_v4_versions/
task_v4_at_version 快照（分页/越权/脱敏/只读零 operation），marks 第五
视图（仅非终态、恰三键），board result.summary 不被 fields 裁剪，forest
仅 parent_task_id 边（after 只作可见闭包），detail/diagnostic 同 now 同
分类；旧 import TaskProjection from application.task 与新模块独立导入
双面可用。
"""
import ast
import dataclasses
import json
import sys
import unittest
from pathlib import Path

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.application.task import TaskProjection as LegacyProjection
from agorad.application.task import TaskService
from agorad.application.task_projection import TaskProjection, redact
from agorad.gitstore import GitStore
from agorad.model import TaskCreateSpec, TaskResource
from tests import v3_harness as harness

ROOT = Path(__file__).resolve().parent.parent.parent
NOW = 1_700_000_000_000
FRESH_MAX = 1_200_000  # 20min（ms）——fresh/stale_candidate 阈
DETAIL_KEYS = tuple(dict.fromkeys(  # Req: F355——completion_result 入模型字段，去双计
    tuple(f.name for f in dataclasses.fields(TaskResource))
    + ("completion_result", "classification")))
STATES = ("todo", "dispatched", "running", "reopened", "done", "blocked",
          "verify_failed", "merged", "closed", "cancelled")


def row(state="running", assignee="w1", updated=NOW, created=NOW,
        tid="ag-x", **kw):
    d = {"id": tid, "state": state, "title": "t", "goal": "g",
         "owner_principal_id": "p1", "version": 1}
    if updated is not None:
        d["updated_at_ms"] = updated
    if created is not None:
        d["created_at_ms"] = created
    if assignee is not None:
        d["assignee_principal_id"] = assignee
    d.update(kw)
    return d


def classify(r, others=(), *, busy=None, gate=None):
    return TaskProjection.classify(r, {x["id"]: x for x in others}, NOW,
                                   worker_busy=busy, gate_state=gate)


class TestClassifyF331(unittest.TestCase):
    def test_terminal_or_unassigned_none(self):  # Req: F331
        for s in ("merged", "closed", "cancelled"):
            self.assertIsNone(classify(row(s, assignee="w1")))
        self.assertIsNone(classify(row("todo", assignee=None)))
        self.assertIsNone(classify(row("running", assignee=None)))

    def test_done_queued_needs_other_in_gate(self):  # Req: F331
        done = row("done", tid="ag-d")
        other = row("running", tid="ag-o")
        self.assertEqual(classify(done, (other,), gate=lambda t: t == "ag-o"),
                         "queued")
        self.assertEqual(classify(done, (other,)), "fresh")  # 门空非 queued
        self.assertNotEqual(  # 自身门内不计「其他任务」
            classify(done, (other,), gate=lambda t: t == "ag-d"), "queued")

    def test_busy_round_beats_stale(self):  # Req: F331
        stale = row(created=NOW - FRESH_MAX - 2,
                    updated=NOW - FRESH_MAX - 1)
        self.assertEqual(classify(stale, busy=lambda t: True), "busy_round")
        self.assertEqual(classify(stale), "stale_candidate")

    def test_stale_fresh_threshold_and_clamp(self):  # Req: F331
        self.assertEqual(classify(row(created=NOW - FRESH_MAX - 2,
                                      updated=NOW - FRESH_MAX - 1)),
                         "stale_candidate")
        self.assertEqual(classify(row(created=NOW - FRESH_MAX,
                                      updated=NOW - FRESH_MAX)), "fresh")
        self.assertEqual(classify(row(updated=NOW + 9_999)), "fresh")  # clamp
        self.assertEqual(  # updated 缺失按 created_at_ms
            classify(row(updated=None, created=NOW - FRESH_MAX - 1)),
            "stale_candidate")
        self.assertEqual(  # 双缺失基线 0→超阈
            classify(row(updated=None, created=None)), "stale_candidate")

    def test_injection_defaults_off(self):  # Req: F331
        self.assertEqual(classify(row("done")), "fresh")  # 恒 False 注入缺省
        self.assertEqual(classify(row(created=NOW - FRESH_MAX - 2,
                                      updated=NOW - FRESH_MAX - 1)),
                         "stale_candidate")  # 无 busy 注入不 busy_round


class TestViewConsistencyF331(unittest.TestCase):
    def test_detail_diagnostic_share_classify(self):  # Req: F331
        rows = [row(s, updated=u, created=u, tid=f"ag-{s}{u}")
                for s in STATES for u in (NOW, NOW - FRESH_MAX - 1)]
        tmap = {r["id"]: r for r in rows}
        kw = dict(worker_busy=lambda t: t["state"] == "running",
                  gate_state=lambda t: t == "ag-done%d" % NOW)
        for r in rows:
            want = TaskProjection.classify(r, tmap, NOW, **kw)
            self.assertEqual(
                TaskProjection.detail(r, NOW, tasks_map=tmap,
                                      **kw)["classification"], want,
                r["id"])
            self.assertEqual(
                TaskProjection.diagnostic(r, NOW, tasks_map=tmap,
                                          **kw)["classification"], want)

    def test_detail_keys_shape_no_timer_approval(self):  # Req: F331
        d = TaskProjection.detail(row())
        self.assertEqual(tuple(d), DETAIL_KEYS)
        self.assertIsNone(d["completion_result"])
        self.assertNotIn("timer", d)
        self.assertNotIn("approval", d)

    def test_detail_without_now_fresh(self):  # Req: F331（F329 面保留）
        self.assertEqual(TaskProjection.detail(
            row(updated=NOW - FRESH_MAX - 1))["classification"], "fresh")


class _Svc(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.now = NOW
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.svc = TaskService(self.store, self.ops, clock=lambda: self.now)
        with self.store.uow():
            self.store.put_principal("pr-w1", "worker")
            self.store.put_principal("pr-d1", "dispatcher")

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _put_raw(self, tid, state="running", **kw):
        d = {"id": tid, "state": state, "title": "t", "goal": "g",
             "owner_principal_id": kw.pop("owner", "pr-root"), "version": 0,
             "updated_at_ms": kw.pop("updated_at_ms", self.now),
             "created_at_ms": kw.pop("created_at_ms", self.now)}
        d.update(kw)
        with self.store.uow():
            self.store.put_task_v4(d)

    def create(self, op="op-1", **kw):
        s = TaskCreateSpec(goal=kw.pop("goal", "g"), title="",
                           execution=kw.pop("execution", {}),
                           verify=kw.pop("verify", {}),
                           delivery=kw.pop("delivery", {}),
                           group=kw.pop("group", None))
        return self.svc.create("pr-root", "root", s, op)


class TestHistoryAndClassificationF331(_Svc):
    """验收锚（wiki verify 注册类名）：history/diff 真实快照与分类注入。"""

    def _lifecycle(self):
        t = self.create(op="op-c")  # v1 todo
        self.svc.update("pr-root", "root", t.id, {"title": "n"}, 1,
                        "op-u")  # v2
        self._put_raw(t.id, state="closed")  # v3 关闭
        self._put_raw(t.id, state="reopened")  # v4 重开
        return t

    def test_history_real_versions_close_reopen_kept(self):  # Req: F331
        t = self._lifecycle()
        h = self.svc.history("pr-root", "root", t.id)
        self.assertEqual([v["version"] for v in h["versions"]], [1, 2, 3, 4])
        self.assertEqual([v["state"] for v in h["versions"]],
                         ["todo", "todo", "closed", "reopened"])
        self.assertIsNone(h["next_page_token"])

    def test_history_pagination(self):  # Req: F331
        t = self._lifecycle()
        p1 = self.svc.history("pr-root", "root", t.id, limit=2)
        self.assertEqual([v["version"] for v in p1["versions"]], [1, 2])
        self.assertEqual(p1["next_page_token"], 2)
        p2 = self.svc.history("pr-root", "root", t.id, cursor=2, limit=2)
        self.assertEqual([v["version"] for v in p2["versions"]], [3, 4])
        self.assertIsNone(p2["next_page_token"])

    def test_history_bounds_and_missing(self):  # Req: F331
        t = self.create()
        for bad in (0, 51, True, 1.5, "2"):
            self._code(lambda b=bad: self.svc.history(
                "pr-root", "root", t.id, limit=b), "invalid_argument")
        for bad in (True, "x", 1.5, ""):
            self._code(lambda b=bad: self.svc.history(
                "pr-root", "root", t.id, cursor=b), "invalid_argument")
        self._code(lambda: self.svc.history("pr-root", "root", "ag-nope"),
                   "not_found")

    def test_history_permissions_scope_same_as_get(self):  # Req: F331
        t = self.create()
        self._code(lambda: self.svc.history("pr-w1", "worker", t.id),
                   "unauthorized")  # 非派任非 own
        self._code(lambda: self.svc.history("pr-d1", "dispatcher", t.id),
                   "unauthorized")
        self.svc.assign_for_dispatch(t.id, "pr-w1", 1)
        h = self.svc.history("pr-w1", "worker", t.id)
        self.assertEqual([v["version"] for v in h["versions"]], [1, 2])

    def test_history_redacted_no_token(self):  # Req: F331
        self._put_raw("ag-sec", state="todo",
                      delivery={"token": "sk-1", "ok": 1})
        out = self.svc.history("pr-root", "root", "ag-sec")
        self.assertNotIn("sk-1", json.dumps(out))

    def test_diff_shape_canonical_json(self):  # Req: F331
        t = self._lifecycle()
        out = self.svc.diff("pr-root", "root", t.id, 1, 2)
        lines = out["diff"].splitlines()
        self.assertEqual((lines[0], lines[1]), ("--- v1", "+++ v2"))
        self.assertTrue(lines[2].startswith("@@"))
        minus = json.loads(lines[3][1:])
        plus = json.loads(lines[4][1:])
        self.assertEqual((minus["title"], plus["title"]), ("g", "n"))
        self.assertEqual(list(minus), sorted(minus))  # canonical sort_keys

    def test_diff_order_missing_empty(self):  # Req: F331
        t = self._lifecycle()
        self._code(lambda: self.svc.diff("pr-root", "root", t.id, 2, 1),
                   "invalid_argument")  # from > to
        self.assertEqual(self.svc.diff("pr-root", "root", t.id, 2, 2),
                         {"diff": ""})  # from == to 空
        self._code(lambda: self.svc.diff("pr-root", "root", t.id, 2, 9),
                   "not_found")  # 版本缺失
        self._code(lambda: self.svc.diff("pr-root", "root", "ag-nope", 1, 2),
                   "not_found")
        for bad in ("1", True, 1.5):
            self._code(lambda b=bad: self.svc.diff("pr-root", "root",
                                                   t.id, b, 2),
                       "invalid_argument")

    def test_diff_readonly_no_operation_no_version(self):  # Req: F331
        t = self._lifecycle()
        before = self.store.task_v4_versions(t.id)
        self.svc.diff("pr-root", "root", t.id, 1, 2)
        self.svc.history("pr-root", "root", t.id)
        self.assertEqual(self.store.task_v4_versions(t.id), before)
        self.assertIsNone(self.store.get_operation(
            "pr-root", "task_diff", "x"))  # 无 diff operation 面

    def test_diff_redacted_no_token(self):  # Req: F331
        t = self._lifecycle()
        self._put_raw(t.id, state="todo", verify={"token_sha256": "abc",
                                                  "secret": "s"})
        out = self.svc.diff("pr-root", "root", t.id, 2, 3)
        self.assertNotIn("abc", out["diff"])
        self.assertNotIn("token", out["diff"])
        self.assertNotIn("secret", out["diff"])

    def test_marks_view_nonterminal_three_keys(self):  # Req: F331
        a = self.create(op="op-a")  # todo 无 assignee＝非终态
        self._put_raw("ag-run", state="running",
                      assignee_principal_id="pr-w1")
        self._put_raw("ag-closed", state="closed",
                      assignee_principal_id="pr-w1")
        m = self.svc.list("pr-root", "root", view="marks")
        self.assertEqual([i["id"] for i in m["tasks"]],
                         sorted([a.id, "ag-run"]))
        for i in m["tasks"]:
            self.assertEqual(tuple(i), ("id", "state", "owner_principal_id"))
        m = self.svc.list("pr-root", "root", view="marks", fields=["id"])
        self.assertEqual([tuple(i) for i in m["tasks"]], [("id",), ("id",)])
        self._code(lambda: self.svc.list("pr-root", "root", view="nope"),
                   "invalid_argument")

    def test_board_fields_keep_result_summary(self):  # Req: F331
        p = self.create(op="op-p")
        c = self.create(op="op-c", execution={"parent_task_id": p.id})
        x = self.create(op="op-x", execution={"after": [p.id]})  # 非森林边
        b = self.svc.list("pr-root", "root", view="board", fields=["id"])
        self.assertEqual([tuple(i) for i in b["tasks"]],
                         [("id",), ("id",), ("id",)])
        summ = b["result"]["summary"]  # fields 不裁剪 board result
        self.assertEqual(set(summ), {"buckets", "forest", "counts"})
        self.assertEqual(summ["counts"], {"todo": 3})
        roots = {n["id"]: n for n in summ["forest"]}
        self.assertEqual(set(roots), {p.id, x.id})  # parent 唯一边：x 独立根
        self.assertEqual([n["id"] for n in roots[p.id]["children"]], [c.id])

    def test_forest_after_not_edge(self):  # Req: F331
        a = self.create(op="op-a")
        x = self.create(op="op-x", execution={"after": [a.id]})
        summ = self.svc.list("pr-root", "root",
                             view="board")["result"]["summary"]
        roots = {n["id"]: n for n in summ["forest"]}
        self.assertEqual(set(roots), {a.id, x.id})  # after 不成边→两个根
        self.assertEqual(roots[a.id]["children"], [])

    def test_gate_worker_busy_injected_views(self):  # Req: F331
        d = self.create(op="op-d")
        o = self.create(op="op-o")
        self._put_raw(d.id, state="done", assignee_principal_id="pr-w1")
        self._put_raw(o.id, state="running", assignee_principal_id="pr-w1")
        svc = TaskService(self.store,
                          OperationService(self.store,
                                           clock=lambda: self.now),
                          clock=lambda: self.now,
                          worker_busy=lambda t: t["id"] == o.id,
                          gate_state=lambda tid: tid == o.id)
        items = {x["id"]: x for x in
                 svc.list("pr-root", "root", view="diagnostic")["tasks"]}
        self.assertEqual(items[d.id]["classification"], "queued")
        self.assertEqual(items[o.id]["classification"], "busy_round")

    def test_legacy_and_standalone_import(self):  # Req: F331
        from agorad.application.task_projection import \
            TaskProjection as fresh
        self.assertIs(LegacyProjection, fresh)  # 旧 import 同一对象
        text = (ROOT / "agorad/application/task_projection.py").read_text(
            encoding="utf-8")
        self.assertNotIn("GitStore", text)  # 投影层零存储依赖
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = ([a.name for a in node.names]
                         if isinstance(node, ast.Import)
                         else [node.module or ""])
                for name in names:
                    self.assertTrue(
                        name.split(".")[0] in sys.stdlib_module_names
                        or name in ("agorad", "agorad.model"),
                        f"非法 import {name}")

    def test_redact_recursive(self):  # Req: F331
        dirty = {"a": 1, "token": "t", "TOKEN_SHA256": "x",
                 "nested": {"secret": "s", "credential": "c",
                            "keep": [1, {"token": "inner", "ok": 2}]}}
        self.assertEqual(redact(dirty),
                         {"a": 1, "nested": {"keep": [1, {"ok": 2}]}})
        self.assertEqual(redact([{"token": 1}, 2]), [{}, 2])
        self.assertEqual(redact("plain"), "plain")


if __name__ == "__main__":
    unittest.main()
