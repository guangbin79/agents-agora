"""Req: F328 — TaskService 创建/读取/更新/内部 assign_for_dispatch 与 ownership。

先红后绿：创建规则（goal/title 缺省/model/group/project/harness/delivery 校验、
req_id 显式/auto/查重/锚点重放稳定、after 经模型校验、幂等全载荷）、worker
嵌套继承与显式覆盖逐项拒绝、ownership 三级可见面（get/list/update）、list
五视图与 fields/repo 过滤与统一 classification、update 字段白名单/状态/worker
权限/after 环/零副作用、assign_for_dispatch 合法态/assignee/版本 CAS；
harness/req_id/parent_task_id/create_operation_id 在模型与 store 回放不丢；
应用层零 GitStore 依赖（AST 锁）。
"""
import ast
import dataclasses
import sys
import unittest
from pathlib import Path

from agorad.api import ApiError
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.model import TaskCreateSpec, TaskResource, TaskState
from tests import v3_harness as harness

ROOT = Path(__file__).resolve().parent.parent.parent
NOW = 1_700_000_000_000
SUMMARY_KEYS = ("id", "state", "title", "owner_principal_id",
                "assignee_principal_id", "created_at_ms", "updated_at_ms",
                "project_dir", "model", "delivery", "waiting_on")
DETAIL_KEYS = tuple(dict.fromkeys(  # Req: F355——completion_result 入模型字段，去双计
    tuple(f.name for f in dataclasses.fields(TaskResource))
    + ("completion_result", "classification")))


def spec(goal="g", **kw):
    return TaskCreateSpec(goal=goal, title=kw.get("title", ""),
                          execution=kw.get("execution", {}),
                          verify=kw.get("verify", {}),
                          delivery=kw.get("delivery", {}),
                          group=kw.get("group"))


class _Base(unittest.TestCase):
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

    def create(self, actor="pr-root", role="root", op="op-1", **kw):
        return self.svc.create(actor, role, spec(kw.pop("goal", "g"), **kw), op)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")

    def _put_raw(self, tid, state="running", **kw):
        d = {"id": tid, "state": state, "title": "t", "goal": "g",
             "owner_principal_id": kw.pop("owner", "pr-root"), "version": 0,
             "updated_at_ms": kw.pop("updated_at_ms", NOW)}
        d.update(kw)
        with self.store.uow():
            self.store.put_task_v4(d)


class TestCreate(_Base):
    def test_top_level_defaults_and_store_roundtrip(self):  # Req: F328
        t = self.create(goal="fix the bug\nsecond line", op="op-a")
        self.assertEqual((t.state, t.title, t.version, t.owner_principal_id),
                         (TaskState.TODO, "fix the bug", 1, "pr-root"))
        self.assertEqual(t.review_policy,
                         {"mode": "verify_only", "policy_version": 1})
        self.assertEqual(t.delivery, {"deliverable": "managed"})
        self.assertEqual((t.created_at_ms, t.updated_at_ms), (NOW, NOW))
        self.assertIsNone(t.req_id)
        self.assertEqual(t.create_operation_id, "op-a")
        self.assertEqual((t.parent_task_id, t.harness, t.assignee_principal_id),
                         (None, None, None))
        row = self.store.get_task_v4(t.id)  # 新字段落 store
        for k in ("harness", "req_id", "parent_task_id",
                  "create_operation_id"):
            self.assertEqual(row.get(k), getattr(t, k))
        fresh = GitStore(self.home.state)  # 重放不丢
        row = fresh.get_task_v4(t.id)
        self.assertEqual(tuple(row.get(k) for k in
                               ("harness", "req_id", "parent_task_id",
                                "create_operation_id")),
                         (None, None, None, "op-a"))
        self.assertEqual(self.svc.get("pr-root", "root", t.id), t)

    def test_title_default_first_line_40(self):  # Req: F328
        t = self.create(goal="x" * 50 + "\nrest")
        self.assertEqual(t.title, "x" * 40)
        self.assertEqual(self.create(goal="ab", op="op-2").title, "ab")

    def test_value_validations(self):  # Req: F328
        bads = [
            ("goal_empty", dict(goal="  ")),
            ("goal_type", dict(goal=7)),
            ("model_no_slash", dict(execution={"model": "glm"})),
            ("model_two_slash", dict(execution={"model": "a/b/c"})),
            ("model_type", dict(execution={"model": 5})),
            ("project_rel", dict(execution={"project_dir": "rel/path"})),
            ("project_type", dict(execution={"project_dir": 3})),
            ("group_long", dict(group="g" * 65)),
            ("group_blank", dict(group="   ")),
            ("harness_bad", dict(execution={"harness": "codex"})),
            ("harness_type", dict(execution={"harness": 1})),
            ("verify_bad_key", dict(verify={"nope": 1})),
            ("verify_cmd_blank", dict(verify={"cmd": " "})),
            ("verify_timeout_zero", dict(verify={"timeout_ms": 0})),
            ("verify_timeout_bool", dict(verify={"timeout_ms": True})),
            ("delivery_bad_kind", dict(delivery={"deliverable": "quick"})),
            ("execution_bad_key", dict(execution={"quick": True})),
        ]
        for name, kw in bads:
            with self.subTest(name):
                self._code(lambda: self.create(**kw), "invalid_argument")
        t = self.create(execution={"model": "p/m", "project_dir": "/repo",
                                   "harness": "dsh"}, group="  grp-1  ",
                        delivery={"deliverable": "external_branch",
                                  "target_branch": "main"},
                        verify={"cmd": "make", "timeout_ms": 100})
        self.assertEqual((t.model, t.project_dir, t.harness, t.group),
                         ("p/m", "/repo", "dsh", "grp-1"))
        self.assertEqual(t.delivery, {"deliverable": "external_branch",
                                      "target_branch": "main"})
        self.assertEqual(t.verify, {"cmd": "make", "timeout_ms": 100})

    def test_req_id_explicit_dup_and_bad_format(self):  # Req: F328
        t = self.create(execution={"req_id": "F500"})
        self.assertEqual(t.req_id, "F500")
        self._code(lambda: self.create(execution={"req_id": "F500"}, op="op-2"),
                   "conflict")  # 全量查重
        for bad in ("f500", "F50x", "G1", "500", ""):
            self._code(lambda b=bad: self.create(execution={"req_id": b},
                                                 op="op-x"), "invalid_argument")
        self.create(execution={"req_id": "F501"}, op="op-3")  # 不冲突

    def test_req_id_auto_alloc_and_replay_stable(self):  # Req: F328
        t1 = self.create(execution={"req_id": "auto"}, op="op-a")
        t2 = self.create(execution={"req_id": "auto"}, op="op-b")
        self.assertEqual((t1.req_id, t2.req_id), ("F1", "F2"))
        out = self.create(execution={"req_id": "auto"}, op="op-a")  # 锚点重放
        self.assertEqual((out.id, out.req_id, out.version), (t1.id, "F1", 1))
        self.assertEqual(len(self.store.tasks_v4_all()), 2)  # 零新增
        with self.assertRaises(ApiError) as cm:  # 同键异载荷
            self.create(goal="other", execution={"req_id": "auto"}, op="op-a")
        self.assertEqual(cm.exception.code, "idempotency_conflict")

    def test_after_validation(self):  # Req: F328
        a = self.create(op="op-a")
        self._code(lambda: self.create(execution={"after": ["ghost"]},
                                       op="op-1"), "not_found")
        self._code(lambda: self.create(execution={"after": "ag-1"}, op="op-1"),
                   "invalid_argument")  # 裸 str 拒（模型口径）
        self._code(lambda: self.create(execution={"after": ["a", "b"]},
                                       op="op-1"), "invalid_argument")
        self._put_raw("ag-b1", state="todo", after=["ag-b2"], owner="pr-root")
        self._put_raw("ag-b2", state="todo", after=["ag-b1"], owner="pr-root")
        self._code(lambda: self.create(execution={"after": ["ag-b1"]},
                                       op="op-1"), "state_conflict")
        t = self.create(execution={"after": [a.id]}, op="op-2")
        self.assertEqual(t.after, (a.id,))

    def test_idempotent_full_payload_and_drift(self):  # Req: F328
        kw = dict(goal="do it", group="grp", verify={"cmd": "make"},
                  execution={"model": "p/m", "req_id": "F9"})
        t = self.create(**kw, op="op-i")
        out = self.create(**kw, op="op-i")
        self.assertEqual((out.id, out.version, out.review_policy),
                         (t.id, t.version, t.review_policy))
        self.assertEqual(len(self.store.tasks_v4_all()), 1)
        self._code(lambda: self.create(goal="drift", op="op-i"),
                   "idempotency_conflict")

    def test_staff_nested_and_worker_top_level_denied(self):  # Req: F328
        p = self.create(op="op-p")
        c = self.create(execution={"parent_task_id": p.id}, op="op-c")
        self.assertEqual(c.parent_task_id, p.id)
        self._code(lambda: self.create(execution={"parent_task_id": "ghost"},
                                       op="op-x"), "not_found")
        self._code(lambda: self.svc.create("pr-w1", "worker",
                                           spec("w goal"), "op-w0"),
                   "unauthorized")  # worker 顶层拒

    def test_worker_inheritance(self):  # Req: F328
        p = self.create(goal="parent", group="grp-9",
                        execution={"model": "p/m", "project_dir": "/repo",
                                   "harness": "pi"},
                        delivery={"deliverable": "external_branch",
                                  "target_branch": "dev"},
                        verify={"cmd": "make", "review_cmd": "review.sh",
                                "verify_base_exempt": True,
                                "timeout_ms": 5000}, op="op-p")
        c = self.svc.create("pr-w1", "worker", spec("child goal",
                            verify={"cmd": "child-make"},
                            execution={"parent_task_id": p.id}), "op-c")
        self.assertEqual((c.owner_principal_id, c.parent_task_id),
                         ("pr-w1", p.id))
        self.assertEqual((c.model, c.project_dir, c.harness, c.group),
                         ("p/m", "/repo", "pi", "grp-9"))
        self.assertEqual(c.delivery, {"deliverable": "external_branch",
                                      "target_branch": "dev"})
        self.assertEqual(c.verify, {"cmd": "child-make",
                                    "review_cmd": "review.sh",
                                    "verify_base_exempt": True})
        self.assertEqual(c.review_policy["mode"], "verify_only")  # 缺省
        self.assertIsNotNone(c.create_operation_id)

    def test_worker_explicit_override_denied(self):  # Req: F328
        p = self.create(group="grp", execution={"model": "p/m",
                        "project_dir": "/repo", "harness": "dsh"},
                        delivery={"deliverable": "managed"},
                        verify={"review_cmd": "r.sh",
                                "verify_base_exempt": True}, op="op-p")

        def w(**kw):
            ex = kw.pop("execution", {})
            ex["parent_task_id"] = p.id
            return self.svc.create("pr-w1", "worker",
                                   spec(kw.pop("goal", "c"), execution=ex,
                                        **kw), "op-w")

        for name, kw in (
                ("model", dict(execution={"model": "q/n"})),
                ("project_dir", dict(execution={"project_dir": "/x"})),
                ("harness", dict(execution={"harness": "opencode"})),
                ("group", dict(group="own-grp")),
                ("deliverable", dict(delivery={"deliverable": "managed"})),
                ("target_branch", dict(delivery={"target_branch": "m"})),
                ("verify_base_exempt", dict(verify={"verify_base_exempt":
                                                    False})),
                ("review_cmd", dict(verify={"review_cmd": "own.sh"})),
                ("timeout_ms", dict(verify={"timeout_ms": 10}))):
            with self.subTest(name):
                self._code(lambda: w(**kw), "unauthorized")
        c = w(verify={"cmd": "ok"})  # verify.cmd 允许
        self.assertEqual(c.verify["cmd"], "ok")


class TestVisibility(_Base):
    def setUp(self):
        super().setUp()
        self.a = self.create(actor="pr-d1", role="dispatcher", goal="a",
                             op="op-a")  # d1 顶层
        self.b = self.svc.create("pr-w1", "worker", spec("b",
                                 execution={"parent_task_id": self.a.id}),
                                 "op-b")  # w1 子任务
        self.x = self.create(goal="x", op="op-x",
                             execution={"after": [self.a.id]})  # after 后代
        self.foreign = self.create(goal="f", op="op-f")  # root 所有
        self._put_raw("ag-y", owner="pr-root")  # 无关 running

    def test_get_scopes(self):  # Req: F328
        self.assertEqual(self.svc.get("pr-d1", "dispatcher", self.a.id), self.a)
        self.assertEqual(self.svc.get("pr-d1", "dispatcher", self.b.id), self.b)
        self.assertEqual(self.svc.get("pr-d1", "dispatcher", self.x.id), self.x)
        self._code(lambda: self.svc.get("pr-d1", "dispatcher", "ag-y"),
                   "unauthorized")
        self.assertEqual(self.svc.get("pr-w1", "worker", self.b.id), self.b)
        self._code(lambda: self.svc.get("pr-w1", "worker", self.a.id),
                   "unauthorized")  # 非本人建、非派给自己
        self._code(lambda: self.svc.get("pr-w1", "worker", "ag-nope"),
                   "not_found")
        self.assertEqual(self.svc.get("pr-root", "root", "ag-y").id, "ag-y")

    def test_list_scopes(self):  # Req: F328
        ids = lambda actor, role: {i["id"] for i in
                                   self.svc.list(actor, role)["items"]}
        self.assertEqual(ids("pr-root", "root"),
                         {self.a.id, self.b.id, self.x.id, self.foreign.id,
                          "ag-y"})
        self.assertEqual(ids("pr-d1", "dispatcher"),
                         {self.a.id, self.b.id, self.x.id})
        self.assertEqual(ids("pr-w1", "worker"), {self.b.id})
        t = self.svc.assign_for_dispatch(self.a.id, "pr-w1", 1)
        self.assertEqual(ids("pr-w1", "worker"), {self.a.id, self.b.id})
        self.assertEqual(t.assignee_principal_id, "pr-w1")


class TestListViews(_Base):
    def setUp(self):
        super().setUp()
        self.a = self.create(goal="root-a", op="op-a",
                             execution={"project_dir": "/repo-a",
                                        "model": "p/m"})
        self.b = self.svc.create("pr-w1", "worker", spec("child-b",
                                 execution={"parent_task_id": self.a.id}),
                                 "op-b")
        self._put_raw("ag-done", state="done", owner="pr-root")
        self._put_raw("ag-blk", state="blocked", owner="pr-root")
        self._put_raw("ag-run", state="running", owner="pr-root",
                      assignee_principal_id="pr-w1")
        self._put_raw("ag-stale", state="running", owner="pr-root",
                      assignee_principal_id="pr-w1")

    @staticmethod
    def _ids(items):
        return [i["id"] for i in items]

    def test_four_views_shapes(self):  # Req: F328
        root = "pr-root"
        s = self.svc.list(root, "root")
        self.assertEqual(set(s), {"items", "next_page_token"})
        for i in s["items"]:
            self.assertEqual(tuple(i), SUMMARY_KEYS)
        d = self.svc.list(root, "root", view="detail")
        i = next(x for x in d["items"] if x["id"] == self.a.id)
        self.assertEqual(tuple(i), DETAIL_KEYS)
        self.assertIsNone(i["completion_result"])
        self.assertEqual(i["state"], "todo")
        self.assertEqual(i["after"], [])
        b = self.svc.list(root, "root", view="board")
        self.assertEqual(set(b), {"items", "next_page_token", "summary"})
        summ = b["summary"]
        self.assertEqual(set(summ), {"buckets", "forest", "counts"})
        self.assertEqual(summ["counts"], {"todo": 2, "done": 1, "blocked": 1,
                                          "running": 2})
        self.assertEqual(summ["buckets"]["active"],
                         sorted([self.a.id, self.b.id, "ag-run", "ag-stale"]))
        self.assertEqual(summ["buckets"]["done"], ["ag-done"])
        self.assertEqual(summ["buckets"]["attention"], ["ag-blk"])
        flat = sorted([self.a.id, "ag-blk", "ag-done", "ag-run", "ag-stale"])
        expected = [{"id": i, "children": ([{"id": self.b.id, "children": []}]
                                           if i == self.a.id else [])}
                    for i in flat]
        self.assertEqual(summ["forest"], expected)
        g = self.svc.list(root, "root", view="diagnostic")
        i = next(x for x in g["items"] if x["id"] == self.a.id)
        self.assertEqual(set(i), set(SUMMARY_KEYS) | {
            "classification", "age_seconds", "env_active_seconds_ago"})
        # F331 词汇：无 assignee→None（旧 ready 口径 dropped）
        self.assertEqual((i["classification"], i["age_seconds"],
                          i["env_active_seconds_ago"]), (None, 0, None))
        self.now += 1_800_000  # +30min：running 超 20min→stale_candidate
        i = next(x for x in self.svc.list(root, "root",
                                          view="diagnostic")["items"]
                 if x["id"] == "ag-stale")
        self.assertEqual(i["classification"], "stale_candidate")

    def test_classification_vocabulary(self):  # Req: F331
        self._put_raw("ag-m", state="merged", owner="pr-root",
                      assignee_principal_id="pr-w1")
        self._put_raw("ag-q", state="cancelled", owner="pr-root",
                      assignee_principal_id="pr-w1")
        self._put_raw("ag-d", state="done", owner="pr-root",
                      assignee_principal_id="pr-w1")
        items = {i["id"]: i["classification"] for i in
                 self.svc.list("pr-root", "root", view="diagnostic")["items"]}
        self.assertIsNone(items["ag-m"])  # 终态无分类
        self.assertIsNone(items["ag-q"])
        self.assertEqual(items["ag-d"], "fresh")  # done 无门内他任务→按龄
        self.assertIsNone(items["ag-blk"])  # 无 assignee→None
        self.assertEqual(items["ag-run"], "fresh")  # 派任且新鲜

    def test_fields_and_repo_filters(self):  # Req: F328
        s = self.svc.list("pr-root", "root", fields=["id", "state"])
        for i in s["items"]:
            self.assertEqual(tuple(i), ("id", "state"))
        s = self.svc.list("pr-root", "root", fields=["id", "classification"],
                          view="diagnostic")
        i = next(x for x in s["items"] if x["id"] == self.a.id)
        self.assertEqual(tuple(i), ("id", "classification"))
        s = self.svc.list("pr-root", "root", repo="/repo-a")
        self.assertEqual(self._ids(s["items"]), sorted([self.a.id, self.b.id]))
        b = self.svc.list("pr-root", "root", view="board", repo="/repo-a")
        self.assertEqual(len(b["summary"]["forest"]), 1)
        self._code(lambda: self.svc.list("pr-root", "root", view="nope"),
                   "invalid_argument")
        self._code(lambda: self.svc.list("pr-root", "boss"), "invalid_argument")


class TestUpdate(_Base):
    def setUp(self):
        super().setUp()
        self.t = self.create(goal="g0", op="op-c",
                             execution={"project_dir": "/repo"})
        self.own = self.svc.create("pr-w1", "worker", spec("w",
                                   execution={"parent_task_id": self.t.id}),
                                   "op-w")

    def test_update_todo_and_version(self):  # Req: F328
        out = self.svc.update("pr-root", "root", self.t.id,
                              {"title": "n1", "goal": "g1", "group": "grp",
                               "execution": {"model": "p/m"},
                               "verify": {"cmd": "make"},
                               "delivery": {"deliverable": "out_of_band"}},
                              1, "op-u")
        self.assertEqual((out.title, out.goal, out.group, out.version),
                         ("n1", "g1", "grp", 2))
        self.assertEqual((out.model, out.verify, out.delivery),
                         ("p/m", {"cmd": "make"},
                          {"deliverable": "out_of_band"}))
        self.assertEqual(out.updated_at_ms, NOW)
        self.assertEqual(self.svc.get("pr-root", "root", self.t.id).version, 2)

    def test_version_cas_and_replay(self):  # Req: F328
        out = self.svc.update("pr-root", "root", self.t.id, {"title": "n"},
                              1, "op-u")
        self._code(lambda: self.svc.update("pr-root", "root", self.t.id,
                                           {"title": "z"}, 1, "op-u2"),
                   "version_conflict")
        self.assertEqual(self.svc.get("pr-root", "root", self.t.id).title, "n")
        again = self.svc.update("pr-root", "root", self.t.id, {"title": "n"},
                                1, "op-u")
        self.assertEqual((again.title, again.version), ("n", out.version))
        self._code(lambda: self.svc.update("pr-root", "root", self.t.id,
                                           {"title": "z2"}, 1, "op-u3"),
                   "version_conflict")  # 过期版本（现值已是 2）
        self.assertEqual(self.svc.get("pr-root", "root", self.t.id).title, "n")
        for bad in (None, True, "1", 1.0):
            self._code(lambda v=bad: self.svc.update(
                "pr-root", "root", self.t.id, {"title": "x"}, v, "op-v"),
                "invalid_argument")

    def test_field_whitelist_and_state(self):  # Req: F328
        self._code(lambda: self.svc.update("pr-root", "root", self.t.id,
                                           {"nope": 1}, 1, "op-u"),
                   "invalid_argument")
        for k in ("id", "owner_principal_id", "state", "review_policy",
                  "assignee_principal_id", "req_id", "parent_task_id",
                  "create_operation_id", "harness"):
            self._code(lambda n=k: self.svc.update(
                "pr-root", "root", self.t.id, {n: "x"}, 1, "op-u"),
                "invalid_argument")
        self._put_raw("ag-r", owner="pr-root")  # running
        self._code(lambda: self.svc.update("pr-root", "root", "ag-r",
                                           {"title": "x"}, 1, "op-u"),
                   "invalid_argument")  # todo-only 字段
        out = self.svc.update("pr-root", "root", "ag-r",
                              {"verify.cmd": "make2", "verify.timeout_ms": 7,
                               "review_cmd": "r2"}, 1, "op-u")
        self.assertEqual(out.verify, {"cmd": "make2", "timeout_ms": 7,
                                      "review_cmd": "r2"})
        self._code(lambda: self.svc.update("pr-root", "root", self.t.id,
                                           {"after": [self.t.id]}, 1, "op-u"),
                   "state_conflict")  # 自环

    def test_worker_update_permissions(self):  # Req: F328
        self._code(lambda: self.svc.update("pr-w1", "worker", self.t.id,
                                           {"title": "x"}, 1, "op-u"),
                   "unauthorized")  # 非本人建、未派
        out = self.svc.update("pr-w1", "worker", self.own.id, {"title": "w1"},
                              1, "op-u")
        self.assertEqual(out.title, "w1")
        for k in ("verify.cmd", "verify.timeout_ms", "review_cmd",
                  "review_policy", "verify"):
            self._code(lambda n=k: self.svc.update(
                "pr-w1", "worker", self.own.id, {n: "x"}, 2, "op-u2"),
                "unauthorized")

    def test_after_update_and_zero_side_effects(self):  # Req: F328
        other = self.create(op="op-o")
        out = self.svc.update("pr-root", "root", self.t.id,
                              {"after": [other.id]}, 1, "op-u")
        self.assertEqual(out.after, (other.id,))
        self._put_raw("ag-c1", state="todo", after=["ag-c2"], owner="pr-root")
        self._put_raw("ag-c2", state="todo", after=["ag-c1"], owner="pr-root")
        for patch, code in (({"after": ["ag-c1"]}, "state_conflict"),
                            ({"after": ["ghost"]}, "not_found"),
                            ({"after": "ag-c1"}, "invalid_argument"),
                            ({"nope": 1}, "invalid_argument"),
                            ({"title": 5}, "invalid_argument"),
                            ("not-a-dict", "invalid_argument"),
                            ([], "invalid_argument")):
            with self.subTest(patch=patch):
                self._code(lambda p=patch: self.svc.update(
                    "pr-root", "root", self.t.id, p, 1, "op-bad"), code)
            self.assertIsNone(self.store.get_operation(
                "pr-root", "task_update", "op-bad"))
        self.assertEqual(self.svc.get("pr-root", "root", self.t.id).after,
                         (other.id,))  # 零副作用
        self.assertEqual(len(self.store.tasks_v4_all()), 5)


class TestUpdateExecutionContractF329(_Base):
    """Req: F329 — update 执行面缺口收口：值校验与创建共用、execution
    恒不可变键出现即拒、worker 权限先于值校验、group=None 显式 null
    立即 invalid_argument（不穿 StorageError）、非法 patch 零副作用。"""

    def setUp(self):
        super().setUp()
        self.t = self.create(goal="g0", op="op-c",
                             execution={"model": "p/m",
                                        "project_dir": "/repo"})
        self.own = self.svc.create("pr-w1", "worker", spec("w",
                                   execution={"parent_task_id": self.t.id}),
                                   "op-w")

    def _zero_side_effect(self, op="op-bad"):
        self.assertIsNone(self.store.get_operation(
            "pr-root", "task_update", op))
        cur = self.svc.get("pr-root", "root", self.t.id)
        self.assertEqual((cur.version, cur.model, cur.project_dir, cur.group),
                         (1, "p/m", "/repo", None))

    def test_execution_values_share_create_validation(self):  # Req: F329
        bads = [("model_noslash", {"model": "glm"}),
                ("model_two_slash", {"model": "a/b/c"}),
                ("model_type", {"model": 5}),
                ("project_rel", {"project_dir": "rel/path"}),
                ("project_type", {"project_dir": 3}),
                ("harness_bad", {"harness": "codex"}),
                ("harness_type", {"harness": 1})]
        for name, ex in bads:
            with self.subTest(name):
                self._code(lambda e=ex: self.svc.update(
                    "pr-root", "root", self.t.id, {"execution": e}, 1,
                    "op-bad"), "invalid_argument")
            self._zero_side_effect()
        out = self.svc.update("pr-root", "root", self.t.id,
                              {"execution": {"model": "q/n",
                                             "project_dir": "/abs"}},
                              1, "op-ok")
        self.assertEqual((out.model, out.project_dir), ("q/n", "/abs"))

    def test_execution_immutable_keys_always_rejected(self):  # Req: F329
        for k in ("harness", "parent_task_id", "create_operation_id",
                  "req_id"):
            with self.subTest(k):
                self._code(lambda n=k: self.svc.update(
                    "pr-root", "root", self.t.id,
                    {"execution": {n: "x"}}, 1, "op-bad"),
                    "invalid_argument")
            self._zero_side_effect()
        self._code(lambda: self.svc.update(  # 整体替换混入不可变键同拒
            "pr-root", "root", self.t.id,
            {"execution": {"model": "q/n", "harness": "pi"}}, 1,
            "op-bad"), "invalid_argument")
        self._zero_side_effect()
        self._code(lambda: self.svc.update(  # 不做存在性检查——直接拒
            "pr-root", "root", self.t.id,
            {"execution": {"parent_task_id": "ag-ghost"}}, 1, "op-bad"),
            "invalid_argument")

    def test_group_explicit_null_invalid_not_storage_error(self):  # Req: F329
        self._code(lambda: self.svc.update(
            "pr-root", "root", self.t.id, {"group": None}, 1, "op-bad"),
            "invalid_argument")
        self._zero_side_effect()

    def test_worker_denied_before_value_validation(self):  # Req: F329
        for name, ex in (("model", {"model": "bad"}),
                         ("project_dir", {"project_dir": "rel"})):
            with self.subTest(name):
                self._code(lambda e=ex: self.svc.update(
                    "pr-w1", "worker", self.own.id, {"execution": e}, 1,
                    "op-bad"), "unauthorized")
        self.assertIsNone(self.store.get_operation(
            "pr-w1", "task_update", "op-bad"))
        cur = self.svc.get("pr-w1", "worker", self.own.id)
        self.assertEqual((cur.version, cur.model), (1, "p/m"))

    def test_detail_view_passes_now_to_classification(self):  # Req: F329
        self._put_raw("ag-run", state="running", owner="pr-root",
                      assignee_principal_id="pr-w1")
        items = lambda: {x["id"]: x for x in
                         self.svc.list("pr-root", "root",
                                       view="detail")["items"]}
        self.assertEqual(items()["ag-run"]["classification"], "fresh")
        self.now += 1_800_000  # +30min：running 超 20min→detail 亦陈旧
        self.assertEqual(items()["ag-run"]["classification"],
                         "stale_candidate")


class TestAssignForDispatch(_Base):
    def test_todo_to_dispatched(self):  # Req: F328
        t = self.create(op="op-c")
        out = self.svc.assign_for_dispatch(t.id, "pr-w1", 1)
        self.assertEqual((out.state, out.assignee_principal_id, out.version),
                         (TaskState.DISPATCHED, "pr-w1", 2))
        self.assertEqual(out.updated_at_ms, NOW)
        self.assertIsNotNone(self.store.get_operation(
            "root", "task_dispatch", f"dispatch_{t.id}_1"))
        replay = self.svc.assign_for_dispatch(t.id, "pr-w1", 1)
        self.assertEqual((replay.version, replay.state),
                         (2, TaskState.DISPATCHED))
        self._code(lambda: self.svc.assign_for_dispatch(t.id, "pr-d1", 2),
                   "state_conflict")  # dispatched 不可再派
        self.assertEqual(len(self.store.tasks_v4_all()), 1)

    def test_blocked_allowed_and_version_cas(self):  # Req: F328
        self._put_raw("ag-b", state="blocked", owner="pr-root")
        out = self.svc.assign_for_dispatch("ag-b", "pr-w1", 1)
        self.assertEqual(out.state, TaskState.DISPATCHED)
        self._code(lambda: self.svc.assign_for_dispatch("ag-b", "pr-w1", 9),
                   "version_conflict")
        self._put_raw("ag-todo", state="todo", owner="pr-root")
        self._code(lambda: self.svc.assign_for_dispatch("ag-todo", "ghost", 1),
                   "not_found")  # worker principal 须存在
        self._code(lambda: self.svc.assign_for_dispatch("ag-nope", "pr-w1", 1),
                   "not_found")


class TestLayeringAst(unittest.TestCase):
    def test_application_never_imports_concrete_gitstore(self):  # Req: F328
        text = (ROOT / "agorad/application/task.py").read_text(encoding="utf-8")
        self.assertNotIn("GitStore", text)
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""])
            for name in names:
                self.assertTrue(
                    name.split(".")[0] in sys.stdlib_module_names
                    or name in ("agorad", "agorad.api", "agorad.model",
                                "agorad.application.operation",
                                "agorad.application.task_projection",
                                "agorad.application.read_model"),
                    f"非法 import {name}")

    def test_projection_module_never_imports_storage(self):  # Req: F331
        text = (ROOT / "agorad/application/task_projection.py").read_text(
            encoding="utf-8")
        self.assertNotIn("GitStore", text)
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""])
            for name in names:
                self.assertTrue(
                    name.split(".")[0] in sys.stdlib_module_names
                    or name in ("agorad", "agorad.model"),
                    f"非法 import {name}")


if __name__ == "__main__":
    unittest.main()
