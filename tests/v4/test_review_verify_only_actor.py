"""Req: F360 — verify_only 跨 actor 单条记账测试。

F359 actor 透传后 verify_only 的稳定 operation_id 与 (principal,action,
operation_id) 幂等键按调用方 actor 分账：root/owner/system 各记一条，
违反 F345「只记录一次」。F360 钉死：verify_only 授权通过后记账
principal 恒 system-agorad（跨 operation_id/任务版本/调用方 principal
均重放，恰一条）；worker/非 owner 拒且零 operation；opencode/command
继续以 actor 作 operation principal（审计回归不变）。
"""
import json
import unittest

from agorad.api import ApiError
from agorad.application import OperationService
from agorad.application.review import ReviewService
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.model import TaskCreateSpec
from tests import v3_harness as harness

NOW = 1_700_000_000_000
ROOT, DISP, DISP2, WORK = "pr-root", "pr-disp", "pr-disp2", "pr-work"
CMD = "python review_tool.py"
POLICY_CMD = {"mode": "command", "policy_version": 2}


def sha(n):
    return format(n, "048x")[-40:]


def _report(head, base, findings):
    return json.dumps({"head": head, "base": base, "findings": findings})


def asst_msg(text):
    return {"type": "assistant", "role": "assistant",
            "content": [{"type": "text", "text": text}]}


class FakeEnvBuilder:
    def build_env_at(self, project_dir, task_id, base_sha):
        return f"/co-{task_id}"


class FakeRunner:
    def run_review(self, command, cwd, env, timeout_ms):
        # report 随 env 动态——不同 combo 各自过 head/base 闸
        return {"rc": 0, "error": None, "report": _report(
            env["AGORA_REVIEW_HEAD"], env["AGORA_REVIEW_BASE"], [])}


class FakeSessions:
    def __init__(self, messages):
        self._messages = messages

    def create(self, env, boot, title=None, model=None, harness=None):
        return "sid-1"

    def session(self, sid):
        return {"id": sid, "time": {"updated": NOW, "idle": NOW + 1}}

    def messages(self, sid):
        return self._messages


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state, clock=lambda: NOW)
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: NOW)
        with self.store.uow():
            for pid, role in ((ROOT, "root"), (DISP, "dispatcher"),
                              (DISP2, "dispatcher"), (WORK, "worker")):
                self.store.put_principal(pid, role)

    def make_task(self, policy=None):
        spec = {"model": "prov/m-1", "project_dir": "/repo"}
        t = self.tasks.create(DISP, "root", TaskCreateSpec(goal="g",
                                                           execution=spec),
                              "op-ct")
        t = self.tasks.assign_for_dispatch(t.id, WORK, t.version)
        if policy:
            with self.store.uow():
                row = self.store.get_task_v4(t.id)
                row["review_policy"] = policy
                row["version"] = 0
                row["updated_at_ms"] = NOW
                self.store.put_task_v4(row)
        return self.store.get_task_v4(t.id)

    def svc(self, *, runner=None, sessions=None):
        return ReviewService(self.store, self.ops, clock=lambda: NOW,
                             sessions=sessions, command_runner=runner,
                             env_builder=FakeEnvBuilder() if
                             (runner or sessions) else None)

    def op_paths(self, mark):
        paths = harness.GitJournalObserver(self.home.state).paths()
        return sorted(p for p in paths
                      if p.startswith("objects/v4-operations/")
                      and mark in p)

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code)

    def _no_op(self, op_id):
        self.assertEqual(self.op_paths("review-not-required"), [])
        self.assertEqual(self.op_paths(op_id), [])


class TestVerifyOnlySingleRecord(_Base):
    def test_cross_actor_single_record(self):  # Req: F360
        t = self.make_task()
        want = {"status": "review_not_required", "task_id": t["id"],
                "mode": "verify_only"}
        s = self.svc()
        r1 = s.run(t["id"], sha(1), sha(2), t["version"], "verify_only",
                   "op-v-root", actor_principal_id=ROOT, actor_role="root")
        r2 = s.run(t["id"], sha(1), sha(2), t["version"], "verify_only",
                   "op-v-owner", actor_principal_id=DISP,
                   actor_role="dispatcher")
        r3 = s.run(t["id"], sha(1), sha(2), t["version"], "verify_only",
                   "op-v-system")  # 内部 system 调用（缺省路径）
        self.assertEqual(r1, want)
        self.assertEqual(r2, want)
        self.assertEqual(r3, want)
        self.assertEqual(self.store.reviews_v4_all(), [])  # 零 Review 对象
        self.assertEqual(len(self.op_paths("review-not-required")), 1)
        opid = f"review-not-required_{t['id']}"
        self.assertIsNotNone(self.store.get_operation(
            "system-agorad", "review_not_required", opid))
        self.assertIsNone(self.store.get_operation(
            ROOT, "review_not_required", opid))
        self.assertIsNone(self.store.get_operation(
            DISP, "review_not_required", opid))
        t2 = self.tasks.update(ROOT, "root", t["id"], {"review_cmd": "x"},
                               t["version"], "op-bump")  # 任务版本变化
        out = s.run(t2.id, sha(1), sha(2), t2.version, "verify_only",
                    "op-v-root2", actor_principal_id=ROOT, actor_role="root")
        self.assertEqual(out, want)
        self.assertEqual(len(self.op_paths("review-not-required")), 1)

    def test_unauthorized_zero_operation(self):  # Req: F360
        t = self.make_task()
        s = self.svc()
        self._code(lambda: s.run(t["id"], sha(1), sha(2), t["version"],
                                 "verify_only", "op-vw",
                                 actor_principal_id=WORK,
                                 actor_role="worker"), "unauthorized")
        self._code(lambda: s.run(t["id"], sha(1), sha(2), t["version"],
                                 "verify_only", "op-vnd",
                                 actor_principal_id=DISP2,
                                 actor_role="dispatcher"), "unauthorized")
        self._no_op("op-vw")
        self._no_op("op-vnd")


class TestActorAuditRegression(_Base):
    def test_command_actor_principal(self):  # Req: F360 — actor 审计不变
        t = self.make_task(policy=POLICY_CMD)
        s = self.svc(runner=FakeRunner())
        out = s.run(t["id"], sha(1), sha(2), t["version"], "command",
                    "op-c1", command=CMD, actor_principal_id=ROOT,
                    actor_role="root")
        self.assertEqual(out["state"], "passed")
        s.run(t["id"], sha(3), sha(4), t["version"], "command", "op-c2",
              command=CMD, actor_principal_id=DISP, actor_role="dispatcher")
        self.assertIsNotNone(self.store.get_operation(
            ROOT, "review_run", "op-c1"))  # actor 作 operation principal
        self.assertIsNotNone(self.store.get_operation(
            DISP, "review_run", "op-c2"))
        self.assertIsNone(self.store.get_operation(
            "system-agorad", "review_run", "op-c1"))

    def test_opencode_actor_principal(self):  # Req: F360 — actor 审计不变
        t = self.make_task(policy={"mode": "opencode", "policy_version": 1})
        sessions = FakeSessions([asst_msg(_report(sha(1), sha(2), []))])
        out = self.svc(sessions=sessions).run(
            t["id"], sha(1), sha(2), t["version"], "opencode", "op-o1",
            actor_principal_id=DISP, actor_role="dispatcher")
        self.assertEqual(out["state"], "passed")
        self.assertIsNotNone(self.store.get_operation(
            DISP, "review_run", "op-o1"))


if __name__ == "__main__":
    unittest.main()
