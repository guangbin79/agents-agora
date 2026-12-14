"""Req: F365 — P2C-5 peer collision 矩阵（advisory 回执语义，服务层）。

same-repo active 同 path claim 返回 collision={with_task_id,path,
author_env,untrusted:true}（author_env 经作者 task 最新 succeeded
dispatch run 的 <run_id>-start-1-1 dispatch_effect result.env）；self/
terminal/other-repo/no-path 不撞；多命中取 sequence 最新；同 op 重放
恒返首 collision 不随后续 claim/作者终态漂移；无 collision 时 result
与存储行完全相等；注入 get_operation 异常（扫描/env 解析）只省略
outcome 绝不回滚已写 claim；fail tag 独立 listable；peer 持久
task_id＝作者 task。
"""
import unittest

from agorad.api import ApiError
from agorad.application.mailbox import MailboxService
from agorad.application.operation import OperationService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore, OperationRecord
from agorad.model import TaskCreateSpec
from tests import v3_harness as harness

NOW = 1_700_000_000_000


def spec(goal="g", execution=None):
    return TaskCreateSpec(goal=goal, execution=execution or {})


class _RaisingStore:
    """get_operation 对 dispatch_effect 查询注入抛错（其余透传）——
    collision 扫描/env 解析异常面。"""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def get_operation(self, principal_id, action, operation_id):
        if action == "dispatch_effect":
            raise RuntimeError("injected")
        return self._inner.get_operation(principal_id, action,
                                         operation_id)


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.now = NOW
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: self.now)
        self.mbox = MailboxService(self.store, self.ops,
                                   clock=lambda: self.now)
        with self.store.uow():
            for pid, role in (("pr-root", "root"), ("pr-d1", "dispatcher"),
                              ("pr-w1", "worker"), ("pr-w2", "worker"),
                              ("pr-w3", "worker"), ("pr-w4", "worker")):
                self.store.put_principal(pid, role)
        self.t1 = self.task("/ra", "pr-w1")   # w1 作者 task（同仓 /ra）
        self.t2 = self.task("/ra", "pr-w2")   # 同仓作者
        self.t3 = self.task("/rb", "pr-w3")   # 异仓
        self.t4 = self.task("/ra", "pr-w4")   # 同仓第二作者

    def task(self, repo, assignee, owner="pr-d1"):
        t = self.tasks.create(owner, "dispatcher", spec(execution={
            "project_dir": repo}), "op-tk-" + assignee)
        return self.tasks.assign_for_dispatch(t.id, assignee, t.version)

    def _version(self, tid):
        return self.store.get_task_v4(tid)["version"]

    def claim(self, worker, body="src/a.py 计划", op="m-x"):
        params = {"channel": "peer", "kind": "note", "tag": "claim",
                  "body": body}
        return params, self.mbox.create(worker, "worker", params, op)

    def seed_env(self, tid, env="/envs/default"):
        """作者 task 播种 succeeded dispatch run＋build_env effect 记录。"""
        with self.store.uow():
            self.store.put_workflow_run({
                "id": f"wr-disp-{tid}", "name": "dispatch",
                "workflow_version": 1, "version": 0, "state": "succeeded",
                "step": "start", "attempt": 1, "task_id": tid,
                "created_at_ms": NOW, "updated_at_ms": NOW})
            self.store.put_operation(OperationRecord(
                principal_id="system-agorad", action="dispatch_effect",
                operation_id=f"wr-disp-{tid}-start-1-1", payload="{}",
                result={"params": {},
                        "result": {"env": env, "base": "c" * 40}},
                created_at_ms=NOW))

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code,
                         f"{code}: {cm.exception.message}")


class TestPeerAuthorTaskId(_Base):
    def test_peer_row_persists_author_task(self):  # Req: F365
        params, m = self.claim("pr-w2", op="m-a1")
        self.assertEqual((m["repo"], m["task_id"]), ("/ra", self.t2.id))
        self.assertNotIn("outcome", m)  # 无 collision：result＝存储行
        self.assertEqual(self.store.get_message_v4(m["id"]), m)
        self._code(lambda: self.mbox.create(  # 伪造 task_id 恒拒（系统派生）
            "pr-w2", "worker", dict(params, task_id=self.t2.id), "m-a2"),
            "invalid_argument")


class TestCollisionMatrix(_Base):
    def test_same_repo_same_path_hit_with_env(self):  # Req: F365
        self.seed_env(self.t2.id, "/envs/t2-env")
        _, m1 = self.claim("pr-w2", op="m-c1")  # 先到无撞
        self.assertNotIn("outcome", m1)
        _, m2 = self.claim("pr-w1", op="m-c2")
        c = m2["outcome"]["collision"]
        self.assertEqual((c["with_task_id"], c["path"], c["author_env"],
                          c["untrusted"]),
                         (self.t2.id, "src/a.py", "/envs/t2-env", True))
        self.assertEqual(m2["task_id"], self.t1.id)  # 持久作者 task
        self.assertEqual(m2, {**self.store.get_message_v4(m2["id"]),
                              "outcome": m2["outcome"]})  # 仅附加 outcome

    def test_self_no_hit(self):  # Req: F365
        _, _ = self.claim("pr-w2", op="m-s1")
        _, m2 = self.claim("pr-w2", op="m-s2")
        self.assertNotIn("outcome", m2)  # self 不撞

    def test_same_principal_other_task_no_hit(self):  # Req: F365
        # 同 worker 同仓先后两 task 认领同 path＝他人 task 语义自斥
        _, _ = self.claim("pr-w2", op="m-p1")
        self.task("/ra", "pr-w2")  # w2 更新在任 task（_peer_repo 取最新）
        _, m2 = self.claim("pr-w2", op="m-p2")
        self.assertNotIn("outcome", m2)  # 自己旧 task 的 claim 不撞

    def test_terminal_author_no_hit(self):  # Req: F365
        self.seed_env(self.t2.id)
        _, _ = self.claim("pr-w2", op="m-t1")
        self.tasks.cancel("pr-d1", "dispatcher", self.t2.id,
                          self._version(self.t2.id), "op-cancel-t2")
        _, m = self.claim("pr-w1", op="m-t2")
        self.assertNotIn("outcome", m)  # 作者终态不撞

    def test_other_repo_and_no_path_no_hit(self):  # Req: F365
        self.seed_env(self.t2.id)
        _, _ = self.claim("pr-w2", op="m-o1")
        _, m = self.claim("pr-w3", body="src/a.py", op="m-o2")  # 异仓
        self.assertNotIn("outcome", m)
        _, m2 = self.claim("pr-w1", body="just words no path", op="m-o3")
        self.assertNotIn("outcome", m2)  # no-path 不撞
        self.assertEqual(self.store.get_message_v4(m2["id"]), m2)

    def test_multi_hit_latest_sequence_wins(self):  # Req: F365
        self.seed_env(self.t2.id)
        self.seed_env(self.t4.id, "/envs/t4-env")
        _, _ = self.claim("pr-w2", op="m-h1")
        _, _ = self.claim("pr-w4", op="m-h2")
        _, m = self.claim("pr-w1", op="m-h3")
        self.assertEqual(m["outcome"]["collision"]["with_task_id"],
                         self.t4.id)  # 多命中取 sequence 最新
        self.assertEqual(m["outcome"]["collision"]["author_env"],
                         "/envs/t4-env")

    def test_author_env_none_shapes(self):  # Req: F365
        _, _ = self.claim("pr-w2", op="m-e1")  # 无 dispatch run
        _, m = self.claim("pr-w1", op="m-e2")
        self.assertEqual(m["outcome"]["collision"]["author_env"], None)
        with self.store.uow():  # env 非 str → None（不验存在不读内容）
            self.store.put_operation(OperationRecord(
                principal_id="system-agorad", action="dispatch_effect",
                operation_id=f"wr-disp-{self.t2.id}-start-1-1",
                payload="{}",
                result={"params": {}, "result": {"env": 42}},
                created_at_ms=NOW))
        _, m2 = self.claim("pr-w4", op="m-e3")
        self.assertEqual(m2["outcome"]["collision"]["author_env"], None)

    def test_replay_returns_first_collision_no_drift(self):  # Req: F365
        self.seed_env(self.t2.id)
        self.claim("pr-w2", op="m-r1")
        params, hit = self.claim("pr-w1", "src/a.py", op="m-r2")  # 撞 w2
        first = hit["outcome"]
        _, _ = self.claim("pr-w4", op="m-r3")  # 后续同 path 认领
        self.tasks.cancel("pr-d1", "dispatcher", self.t2.id,
                          self._version(self.t2.id), "op-cancel-r")
        replay = self.mbox.create("pr-w1", "worker", params, "m-r2")
        self.assertEqual(replay, hit)  # 同 op 重放恒返首 collision
        self.assertEqual(replay["outcome"], first)

    def test_scan_exception_omits_outcome_never_rolls_back(self):  # F365
        self.seed_env(self.t2.id)
        _, _ = self.claim("pr-w2", op="m-x1")
        mstore = MailboxService(_RaisingStore(self.store), self.ops,
                                clock=lambda: self.now)
        m = mstore.create("pr-w1", "worker", {
            "channel": "peer", "kind": "note", "tag": "claim",
            "body": "src/a.py"}, "m-x2")  # 注入 get_operation 抛错
        self.assertNotIn("outcome", m)  # env 解析异常仅省略 outcome
        row = self.store.get_message_v4(m["id"])
        self.assertEqual((row["id"], row["tag"], row["task_id"]),
                         (m["id"], "claim", self.t1.id))  # 写仍成功
        self.assertEqual(m, row)  # result 与存储行完全相等

    def test_fail_tag_independent_listable(self):  # Req: F365
        _, m = self.claim("pr-w2", op="m-f1")
        f = self.mbox.create("pr-w2", "worker", {
            "channel": "peer", "kind": "note", "tag": "fail",
            "body": "src/a.py 此路不通"}, "m-f2")  # 同 path fail 不撞
        self.assertNotIn("outcome", f)
        rows = self.mbox.list("pr-w1", "worker", channel="peer",
                              tag="fail")["items"]
        self.assertEqual([r["id"] for r in rows], [f["id"]])  # 独立 listable
        claims = self.mbox.list("pr-w1", "worker", channel="peer",
                                tag="claim")["items"]
        self.assertEqual([r["id"] for r in claims], [m["id"]])
