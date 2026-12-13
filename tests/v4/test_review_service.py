"""Req: F345 — 结构化 Review 资源＋verify_only 默认＋opencode/command/
attestation 模式测试。

Review 模型词汇表/迁移矩阵/frozen/sha 归一/findings 形状；verify_only
只记一次 review_not_required（换 operation_id/任务版本变化均重放、零
Review 对象）；command 模式 rc/findings 分流协议（rc∈{0,1} findings
为准、rc≥2 恒 error、true/空/坏 JSON/错 head/base/超时均 error 不变
green）；opencode 网关 create/session busy 口径/messages 末条 assistant
＋超时 error；幂等键
task+head+base+mode+policy_version+规范化 command（同组合异
operation_id 重放、新 HEAD 令旧 review superseded 历史保留）；
attestation 仅 root/owner dispatcher；get/list scope 同 task 可见性
＋分页/过滤；env_builder/project_dir/sessions 缺席 state_conflict。
"""
import json
import unittest

from agorad.api import ApiError
from agorad.application import OperationService
from agorad.application.review import (DEFAULT_REVIEW_TIMEOUT_MS,
                                       ReviewService)
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.model import TaskCreateSpec
from agorad.model.review import Review, ReviewState, transition_review
from tests import v3_harness as harness

NOW = 1_700_000_000_000
ROOT, DISP, DISP2, WORK = "pr-root", "pr-disp", "pr-disp2", "pr-work"
STATES = ("queued", "running", "passed", "failed", "error", "cancelled",
          "superseded")
EDGES = {  # Req: F345 迁移矩阵（cancelled/superseded 无出边）
    "queued": {"running", "cancelled", "superseded"},
    "running": {"passed", "failed", "error", "cancelled", "superseded"},
    "passed": {"superseded"}, "failed": {"superseded"},
    "error": {"superseded"}, "cancelled": set(), "superseded": set(),
}


def sha(n):  # 每用例独立 40 位小写 hex，防幂等组合串味
    return format(n, "048x")[-40:]


def _rv(**kw):
    f = dict(id="rv-1", task_id="ag-t1", head_sha=sha(1), base_sha=sha(2),
             mode="command", state=ReviewState.QUEUED, version=0,
             findings=[], reviewer={"principal_id": "pr-reviewer-ag-t1",
                                    "role": "worker"},
             evidence={}, policy_version=1, created_at_ms=NOW,
             updated_at_ms=NOW)
    f.update(kw)
    return Review(**f)


def finding(sev="medium", **kw):
    f = {"severity": sev, "code": "c", "message": "m", "path": "p",
         "line": 1, "rule_id": "r"}
    f.update(kw)
    return f


def _report(head, base, findings):
    return json.dumps({"head": head, "base": base, "findings": findings})


class FakeEnvBuilder:
    def __init__(self):
        self.calls = []

    def build_env_at(self, project_dir, task_id, base_sha):
        self.calls.append((project_dir, task_id, base_sha))
        return f"/co-{task_id}"


class FakeRunner:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def run_review(self, command, cwd, env, timeout_ms):
        self.calls.append((command, cwd, env, timeout_ms))
        return dict(self.result)


class FakeSessions:
    """Req: F354 契约面——session/messages；alive/last_message 弃用。"""

    def __init__(self, *, session=None, messages=None):
        self.created = []
        self._session = session or {"id": "sid-1",
                                    "time": {"updated": NOW, "idle": NOW + 1}}
        self._messages = messages if messages is not None else []

    def create(self, env, boot, title=None, model=None, harness=None):
        self.created.append((env, boot, model, harness))
        return "sid-1"

    def session(self, sid):
        return self._session

    def messages(self, sid):
        return self._messages

    def inject(self, sid, text):
        return True


def asst_msg(text):
    """assistant 记录（Req: F354 OC 形状——content 嵌套 text part）。"""
    return {"type": "assistant", "role": "assistant",
            "content": [{"type": "text", "text": text}],
            "time": {"created": NOW + 1000}}


class TestReviewModel(unittest.TestCase):
    def test_vocabulary_and_frozen(self):  # Req: F345
        self.assertTrue(Review.__dataclass_params__.frozen)
        self.assertEqual({s.name: s.value for s in ReviewState},
                         {s.upper(): s for s in STATES})
        import dataclasses
        self.assertEqual(
            [f.name for f in dataclasses.fields(Review)],
            ["id", "task_id", "head_sha", "base_sha", "mode", "state",
             "version", "findings", "reviewer", "evidence", "policy_version",
             "created_at_ms", "updated_at_ms"])
        with self.assertRaises(AttributeError):
            _rv().mode = "x"  # frozen 不可变

    def test_transitions(self):  # Req: F345
        for src, dsts in EDGES.items():
            for dst in STATES:
                r = _rv(state=ReviewState(src))
                if dst in dsts:
                    out = transition_review(r, ReviewState(dst), NOW + 1)
                    self.assertEqual((out.state.value, out.version),
                                     (dst, r.version + 1))
                    self.assertEqual(out.updated_at_ms, NOW + 1)
                else:
                    with self.assertRaises(ApiError) as cm:
                        transition_review(r, ReviewState(dst), NOW + 1)
                    self.assertEqual(cm.exception.code, "state_conflict")
        for to, now in (("running", True), (ReviewState.RUNNING, 1.0),
                        (ReviewState.RUNNING, "x")):
            with self.assertRaises(ApiError):  # now_ms 参数严格
                transition_review(_rv(), to, now)

    def test_sha_normalize_and_scalar_invariants(self):  # Req: F345
        self.assertEqual(_rv(head_sha=sha(3).upper()).head_sha, sha(3))
        self.assertEqual(_rv(base_sha=sha(4).upper()).base_sha, sha(4))
        for field, bad in (("head_sha", "short"), ("head_sha", "z" * 40),
                           ("head_sha", 5), ("base_sha", "g" * 40),
                           ("id", ""), ("task_id", ""),
                           ("version", True), ("version", -1),
                           ("version", 1.0), ("policy_version", 0),
                           ("policy_version", True),
                           ("created_at_ms", True), ("updated_at_ms", 1.5),
                           ("mode", "manual"), ("state", "queued"),
                           ("findings", {}), ("reviewer", []),
                           ("evidence", [])):
            with self.subTest(field=field, bad=bad):
                with self.assertRaises(ApiError) as cm:
                    _rv(**{field: bad})
                self.assertEqual(cm.exception.code, "invalid_argument")

    def test_finding_shape(self):  # Req: F345 — 六键定形＋severity 枚举
        ok = _rv(findings=[finding("blocker"), finding("high"),
                           finding("medium"), finding("low")])
        self.assertEqual(len(ok.findings), 4)
        for bad in (finding("critical"), finding("blocker", line=True),
                    finding("blocker", line="1"), {k: v for k, v in
                                                   finding().items()
                                                   if k != "code"},
                    {**finding(), "extra": 1}, "x", [finding("high"), None]):
            with self.assertRaises(ApiError) as cm:
                _rv(findings=[bad])
            self.assertEqual(cm.exception.code, "invalid_argument")


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.now = NOW
        self.store = GitStore(self.home.state, clock=lambda: self.now)
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: self.now)
        with self.store.uow():
            for pid, role in ((ROOT, "root"), (DISP, "dispatcher"),
                              (DISP2, "dispatcher"), (WORK, "worker")):
                self.store.put_principal(pid, role)

    def make_task(self, tid="ag-t1", owner=DISP, policy=None,
                  model="prov/m-1", project_dir="/repo"):
        spec = {"model": model}
        if project_dir:
            spec["project_dir"] = project_dir
        t = self.tasks.create(owner, "root", TaskCreateSpec(
            goal="g", execution=spec), f"op-ct-{tid}")
        if owner != ROOT:
            t = self.tasks.assign_for_dispatch(t.id, WORK, t.version)
        if policy:  # review_policy 无 create/update 通路——store 直写夹具
            with self.store.uow():
                row = self.store.get_task_v4(t.id)
                row["review_policy"] = policy
                row["version"] = 0
                row["updated_at_ms"] = self.now
                self.store.put_task_v4(row)
        return self.store.get_task_v4(t.id)

    def svc(self, *, env_builder=None, runner=None, sessions=None,
            clock=None):
        return ReviewService(self.store, self.ops, clock=clock or
                             (lambda: self.now), sessions=sessions,
                             command_runner=runner, env_builder=env_builder)

    def op_paths(self, mark):
        paths = harness.GitJournalObserver(self.home.state).paths()
        return sorted(p for p in paths
                      if p.startswith("objects/v4-operations/") and mark in p)

    def review_paths(self):
        paths = harness.GitJournalObserver(self.home.state).paths()
        return sorted(p for p in paths if p.startswith("objects/v4-reviews/"))

    def _code(self, fn, code):
        with self.assertRaises(ApiError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code)
        return cm.exception


CMD = "python review_tool.py"
POLICY_CMD = {"mode": "command", "policy_version": 2}


class TestVerifyOnly(_Base):
    def test_not_required_recorded_once(self):  # Req: F345
        t = self.make_task()
        out = self.svc().run(t["id"], sha(1), sha(2), t["version"], "verify_only",
                             "op-v1")
        self.assertEqual(out, {"status": "review_not_required",
                               "task_id": t["id"], "mode": "verify_only"})
        self.assertEqual(self.store.reviews_v4_all(), [])  # 零 Review 对象
        t2 = self.tasks.update(ROOT, "root", t["id"], {"review_cmd": "x"},
                               t["version"], "op-bump")  # 任务版本变化
        out2 = self.svc().run(t2.id, sha(1), sha(2), t2.version,
                              "verify_only", "op-v2")  # 换 operation_id
        self.assertEqual(out2, out)
        self.assertEqual(len(self.op_paths("review-not-required")), 1)

    def test_policy_mismatch_and_bad_input(self):  # Req: F345
        t = self.make_task(policy=POLICY_CMD)
        s = self.svc()
        self._code(lambda: s.run(t["id"], sha(1), sha(2), t["version"],
                                 "verify_only", "op-v"), "state_conflict")
        self._code(lambda: s.run("ag-x", sha(1), sha(2), 1, "verify_only",
                                 "op-v"), "not_found")
        self._code(lambda: s.run(t["id"], sha(1), sha(2), 1, "manual", "op-v"),
                   "invalid_argument")


class TestCommandMode(_Base):
    def test_happy_path_passed(self):  # Req: F345
        t = self.make_task(policy=POLICY_CMD)
        eb, runner = FakeEnvBuilder(), FakeRunner(
            {"rc": 0, "report": _report(sha(1), sha(2), []), "error": None})
        out = self.svc(env_builder=eb, runner=runner).run(
            t["id"], sha(1), sha(2), t["version"], "command", "op-c1",
            command=CMD)
        self.assertEqual(out["state"], "passed")
        self.assertEqual(out["mode"], "command")
        self.assertEqual(out["policy_version"], 2)
        self.assertTrue(out["id"].startswith("rv-"))
        self.assertEqual(out["head_sha"], sha(1))
        self.assertEqual(out["base_sha"], sha(2))
        tid = t["id"]
        self.assertEqual(out["reviewer"], {"principal_id":
                                           f"pr-reviewer-{tid}",
                                           "role": "worker"})
        self.assertEqual(out["evidence"], {"command": CMD, "rc": 0})
        self.assertEqual(eb.calls, [("/repo", tid, sha(2))])
        self.assertEqual(runner.calls, [(
            CMD, f"/co-{tid}",
            {"AGORA_REVIEW_TASK_ID": t["id"], "AGORA_REVIEW_BASE": sha(2),
             "AGORA_REVIEW_HEAD": sha(1), "AGORA_REVIEW_OUT": "review.json"},
            DEFAULT_REVIEW_TIMEOUT_MS)])
        self.assertEqual(runner.calls[0][3], 600000)

    def test_command_normalization_replay(self):  # Req: F345 — strip 不折空白
        t = self.make_task(policy=POLICY_CMD)
        s = self.svc(env_builder=FakeEnvBuilder(), runner=FakeRunner(
            {"rc": 0, "report": _report(sha(1), sha(2), []), "error": None}))
        r1 = s.run(t["id"], sha(1), sha(2), t["version"], "command", "op-n1",
                   command=f"  {CMD}\n")
        r2 = s.run(t["id"], sha(1), sha(2), t["version"], "command", "op-n2",
                   command=CMD)  # 同组合异 operation_id → 重放
        self.assertEqual(r1["id"], r2["id"])
        self.assertEqual(r1["evidence"]["command"], CMD)

    def test_rc_findings_matrix(self):  # Req: F345 — rc/findings 分流
        cases = [(0, [], "passed"), (0, [finding("medium"), finding("low")],
                                  "passed"), (0, [finding("blocker")],
                                            "failed"),
                 (1, [finding("high")], "failed"), (1, [], "passed"),
                 (2, [], "error"), (3, [finding("medium")], "error")]
        for i, (rc, findings, want) in enumerate(cases):
            with self.subTest(rc=rc, want=want):
                t = self.make_task(tid=f"ag-rc{i}", policy=POLICY_CMD)
                runner = FakeRunner({"rc": rc, "report": _report(
                    sha(100 + i), sha(2), findings), "error": None})
                out = self.svc(env_builder=FakeEnvBuilder(),
                               runner=runner).run(
                    t["id"], sha(100 + i), sha(2), t["version"], "command",
                    f"op-rc{i}", command=CMD)
                self.assertEqual(out["state"], want)
                if want != "error":
                    self.assertEqual(out["findings"], findings)

    def test_report_faults_stay_error(self):  # Req: F345 — 不得变绿
        faults = {"true": "true", "empty": "", "badjson": "{nope",
                  "wrong_head": _report(sha(9), sha(2), []),
                  "wrong_base": _report(sha(1), sha(9), []),
                  "bad_findings": json.dumps({"head": sha(1), "base": sha(2),
                                              "findings": "nope"})}
        for i, (name, report) in enumerate(faults.items()):
            with self.subTest(fault=name):
                t = self.make_task(tid=f"ag-f{i}", policy=POLICY_CMD)
                runner = FakeRunner({"rc": 0, "report": report,
                                     "error": None})
                out = self.svc(env_builder=FakeEnvBuilder(),
                               runner=runner).run(
                    t["id"], sha(1), sha(2), t["version"], "command", f"op-f{i}",
                    command=CMD)
                self.assertEqual(out["state"], "error")

    def test_runner_error_and_inputs(self):  # Req: F345 — 超时/不可用 error
        t = self.make_task(policy=POLICY_CMD)
        runner = FakeRunner({"rc": 1, "report": None,
                             "error": "timeout after 600000ms"})
        out = self.svc(env_builder=FakeEnvBuilder(), runner=runner).run(
            t["id"], sha(1), sha(2), t["version"], "command", "op-e1", command=CMD)
        self.assertEqual(out["state"], "error")
        s = self.svc(env_builder=FakeEnvBuilder(), runner=runner)
        self._code(lambda: s.run(t["id"], sha(3), sha(2), t["version"], "command",
                                 "op-e2"), "invalid_argument")  # command 缺
        self._code(lambda: s.run(t["id"], sha(3), sha(2), t["version"], "command",
                                 "op-e3", command="  "), "invalid_argument")
        self._code(lambda: s.run(t["id"], sha(3), sha(2), t["version"], "command",
                                 "op-e4", command=7), "invalid_argument")
        self._code(lambda: s.run(t["id"], sha(3), sha(2), t["version"],
                                 "command", "op-e7", command="x\ud800"),
                   "invalid_argument")  # 孤立代理对拒（评审环 B4）
        self._code(lambda: ReviewService(
            self.store, self.ops, clock=lambda: self.now,
            command_runner=FakeRunner({"rc": 0, "report": "", "error": None})
        ).run(t["id"], sha(3), sha(2), t["version"], "command", "op-e5",
              command=CMD), "state_conflict")  # env_builder 缺席
        bare = self.make_task(tid="ag-bare", owner=ROOT,
                              policy=POLICY_CMD, project_dir=None)
        self._code(lambda: self.svc(env_builder=FakeEnvBuilder(),
                                    runner=runner).run(
            bare["id"], sha(1), sha(2), bare["version"], "command", "op-e6",
            command=CMD), "state_conflict")


class TestOpencodeMode(_Base):
    def setUp(self):
        super().setUp()
        self.t = self.make_task(policy={"mode": "opencode",
                                        "policy_version": 1})
        self.report = _report(sha(1), sha(2), [finding("low")])
        self.msgs = [{"type": "user", "role": "user",
                      "content": [{"type": "text", "text": "[agora] boot"}],
                      "time": {"created": NOW}},
                     asst_msg(self.report),
                     {"type": "idle", "time": {"created": NOW + 2000}}]

    def test_happy_path_passed(self):  # Req: F345/F354
        ses = FakeSessions(messages=self.msgs)
        eb = FakeEnvBuilder()
        out = self.svc(env_builder=eb, sessions=ses).run(
            self.t["id"], sha(1), sha(2), self.t["version"], "opencode", "op-o1")
        self.assertEqual(out["state"], "passed")
        self.assertEqual(out["findings"], [finding("low")])  # low 仅警告
        self.assertEqual(out["reviewer"]["principal_id"],
                         f'pr-reviewer-{self.t["id"]}')
        self.assertNotEqual(out["reviewer"]["principal_id"], WORK)
        self.assertEqual(eb.calls, [("/repo", self.t["id"], sha(2))])
        env, boot, model, harness_ = ses.created[0]
        self.assertEqual((env, model), (f"/co-{self.t['id']}", "prov/m-1"))
        for frag in (self.t["id"], sha(1), sha(2)):
            self.assertIn(frag, boot)

    def test_timeout_is_error(self):  # Req: F345/F354 — busy 持续→600000ms 到期
        ses = FakeSessions(session={"id": "sid-1",
                                    "time": {"updated": NOW + 5, "idle": NOW}})
        import itertools
        ticks = itertools.chain([NOW, NOW], itertools.repeat(NOW + 600001))
        out = self.svc(env_builder=FakeEnvBuilder(), sessions=ses,
                       clock=lambda: next(ticks)).run(
            self.t["id"], sha(1), sha(2), self.t["version"], "opencode", "op-o2")
        self.assertEqual(out["state"], "error")
        self.assertIn("timeout", out["evidence"]["error"])

    def test_missing_deps_and_faults(self):  # Req: F345 — state_conflict
        s = self.svc(env_builder=FakeEnvBuilder(),
                     sessions=FakeSessions(messages=[asst_msg("true")]))
        out = s.run(self.t["id"], sha(1), sha(2), self.t["version"], "opencode",
                    "op-o3")
        self.assertEqual(out["state"], "error")  # true 报文不变绿
        self._code(lambda: self.svc(sessions=FakeSessions(
                                        messages=self.msgs)).run(
            self.t["id"], sha(1), sha(2), self.t["version"], "opencode", "op-o4"),
            "state_conflict")  # env_builder 缺席
        self._code(lambda: self.svc(env_builder=FakeEnvBuilder()).run(
            self.t["id"], sha(1), sha(2), self.t["version"], "opencode", "op-o5"),
            "state_conflict")  # sessions 缺席
        bad = FakeSessions(messages=[asst_msg("{nope")])
        out = self.svc(env_builder=FakeEnvBuilder(), sessions=bad).run(
            self.t["id"], sha(1), sha(2), self.t["version"], "opencode", "op-o6")
        self.assertEqual(out["state"], "error")


class TestSupersedeAndIdempotency(_Base):
    def test_new_head_supersedes_old_keeps_history(self):  # Req: F345
        t = self.make_task(policy=POLICY_CMD)
        s = self.svc(env_builder=FakeEnvBuilder(), runner=FakeRunner(
            {"rc": 0, "report": _report(sha(1), sha(2), []), "error": None}))
        r1 = s.run(t["id"], sha(1), sha(2), t["version"], "command", "op-s1",
                   command=CMD)
        runner2 = FakeRunner({"rc": 0, "report": _report(
            sha(3), sha(2), []), "error": None})
        r2 = self.svc(env_builder=FakeEnvBuilder(), runner=runner2).run(
            t["id"], sha(3), sha(2), t["version"], "command", "op-s2", command=CMD)
        self.assertNotEqual(r1["id"], r2["id"])
        old = self.store.get_review_v4(r1["id"])
        self.assertEqual(old["state"], "superseded")  # 旧 review 被压栈
        self.assertEqual(old["head_sha"], sha(1))  # 历史保留可读
        self.assertGreaterEqual(len(self.store.review_v4_versions(r1["id"])),
                                4)  # queued/running/passed/superseded
        self.assertEqual(r2["state"], "passed")

    def test_new_base_and_policy_create_new_run(self):  # Req: F345 — 换
        # base/policy_version 同建新 run 并令旧 review superseded
        t = self.make_task(policy=POLICY_CMD)
        rep = lambda h, b: {"rc": 0, "report": _report(h, b, []),
                            "error": None}
        r1 = self.svc(env_builder=FakeEnvBuilder(),
                      runner=FakeRunner(rep(sha(1), sha(2)))).run(
            t["id"], sha(1), sha(2), t["version"], "command", "op-b1",
            command=CMD)
        r2 = self.svc(env_builder=FakeEnvBuilder(),
                      runner=FakeRunner(rep(sha(1), sha(4)))).run(
            t["id"], sha(1), sha(4), t["version"], "command", "op-b2",
            command=CMD)  # 换 base
        self.assertNotEqual(r1["id"], r2["id"])
        self.assertEqual(self.store.get_review_v4(r1["id"])["state"],
                         "superseded")
        with self.store.uow():  # 换 policy_version：同 head/base 亦新 run
            row = self.store.get_task_v4(t["id"])
            row["review_policy"] = {"mode": "command", "policy_version": 3}
            row["version"] = 0
            self.store.put_task_v4(row)
        t3 = self.store.get_task_v4(t["id"])
        r3 = self.svc(env_builder=FakeEnvBuilder(),
                      runner=FakeRunner(rep(sha(1), sha(4)))).run(
            t3["id"], sha(1), sha(4), t3["version"], "command", "op-b3",
            command=CMD)
        self.assertNotEqual(r2["id"], r3["id"])
        self.assertEqual(r3["policy_version"], 3)
        self.assertEqual(self.store.get_review_v4(r2["id"])["state"],
                         "superseded")

    def test_stale_queued_driven_by_same_combo_call(self):  # Req: F345 —
        # 崩溃遗留 queued 由任意同组合调用收殓（评审环 B3）
        t = self.make_task(policy=POLICY_CMD)
        rid = "rv-" + "b" * 12
        with self.store.uow():
            self.store.put_review_v4({"id": rid, "task_id": t["id"],
                                      "head_sha": sha(1), "base_sha": sha(2),
                                      "mode": "command", "state": "queued",
                                      "version": 0, "findings": [],
                                      "reviewer": {"principal_id":
                                                   f'pr-reviewer-{t["id"]}',
                                                   "role": "worker"},
                                      "evidence": {"command": CMD},
                                      "policy_version": 2,
                                      "created_at_ms": NOW,
                                      "updated_at_ms": NOW})
        out = self.svc(env_builder=FakeEnvBuilder(), runner=FakeRunner(
            {"rc": 0, "report": _report(sha(1), sha(2), []),
             "error": None})).run(t["id"], sha(1), sha(2), t["version"],
                                  "command", "op-rescue", command=CMD)
        self.assertEqual((out["id"], out["state"]), (rid, "passed"))

    def test_failed_not_confused_with_error(self):  # Req: F345
        t = self.make_task(policy=POLICY_CMD)
        s = self.svc(env_builder=FakeEnvBuilder(), runner=FakeRunner(
            {"rc": 0, "report": _report(sha(1), sha(2),
                                        [finding("blocker")]),
             "error": None}))
        rf = s.run(t["id"], sha(1), sha(2), t["version"], "command", "op-x1",
                   command=CMD)
        re_ = self.svc(env_builder=FakeEnvBuilder(), runner=FakeRunner(
            {"rc": 2, "report": None, "error": "boom"})).run(
            t["id"], sha(3), sha(2), t["version"], "command", "op-x2", command=CMD)
        self.assertEqual(rf["state"], "failed")
        self.assertEqual(re_["state"], "error")
        self.assertNotEqual(self.store.get_review_v4(rf["id"])["id"],
                            self.store.get_review_v4(re_["id"])["id"])


class TestAttestation(_Base):
    def setUp(self):
        super().setUp()
        self.t = self.make_task(policy={"mode": "attestation",
                                        "policy_version": 3})
        self.att = {"head_sha": sha(1), "base_sha": sha(2), "findings": [],
                    "reviewer": {"principal_id": DISP, "role": "dispatcher"},
                    "evidence": {"note": "lgm"}}

    def attest(self, actor, role, att=None, version=None, op="op-a",
               tid=None):
        tid = tid or self.t["id"]
        if version is None:  # 缺省恒取当前版本（显式传值才测 CAS）
            version = self.store.get_task_v4(tid)["version"]
        return self.svc().attest(actor, role, tid, att or self.att,
                                 version, op)

    def test_owner_dispatcher_and_root_pass(self):  # Req: F345
        out = self.attest(DISP, "dispatcher")
        self.assertEqual((out["state"], out["mode"],
                          out["policy_version"]), ("passed", "attestation", 3))
        self.assertEqual(out["reviewer"], self.att["reviewer"])
        self.assertEqual(out["evidence"], self.att["evidence"])
        att2 = {**self.att, "head_sha": sha(5)}
        out2 = self.attest(ROOT, "root", att2, op="op-a2")
        self.assertEqual(out2["state"], "passed")

    def test_blocker_fails_and_worker_rejected(self):  # Req: F345
        att = {**self.att, "findings": [finding("blocker")]}
        self.assertEqual(self.attest(DISP, "dispatcher", att,
                                     op="op-a3")["state"], "failed")
        att2 = {**self.att, "head_sha": sha(7)}
        self._code(lambda: self.attest(WORK, "worker", att2, op="op-a4"),
                   "unauthorized")  # worker 即使在场也拒
        self._code(lambda: self.attest(DISP2, "dispatcher", att2, op="op-a5"),
                   "unauthorized")  # 非 owner dispatcher 拒
        self._code(lambda: self.attest(DISP, "dispatcher",
                                       {k: v for k, v in self.att.items()
                                        if k != "evidence"}, op="op-a6"),
                   "invalid_argument")  # 缺 evidence
        att3 = {**self.att, "head_sha": sha(11)}
        self._code(lambda: self.attest(DISP, "dispatcher", att3, version=99,
                                       op="op-a7"), "version_conflict")
        self._code(lambda: self.svc().run(self.t["id"], sha(1), sha(2),
                                          self.t["version"], "attestation",
                                          "op-ra"),
                   "invalid_argument")  # run 不受理 attestation（人审专面）
        att_bad = {**self.att, "head_sha": sha(13),
                   "evidence": {"k": "\ud800"}}
        self._code(lambda: self.attest(DISP, "dispatcher", att_bad,
                                       op="op-a10"),
                   "invalid_argument")  # 孤立代理对拒（评审环 B4）
        att_cmd = {**self.att, "head_sha": sha(14),
                   "evidence": {"command": "manual pair review"}}
        ra1 = self.attest(DISP, "dispatcher", att_cmd, op="op-a11")
        ra2 = self.attest(DISP, "dispatcher", att_cmd, op="op-a12")
        self.assertEqual(ra1["id"], ra2["id"])  # evidence 含 "command" 键
        # 不进组合键（评审环 ocr#6——attest 重放仍同 review）

    def test_cas_and_supersede(self):  # Req: F345
        r1 = self.attest(DISP, "dispatcher")
        old = self.t["version"]
        self.tasks.update(ROOT, "root", self.t["id"], {"review_cmd": "y"},
                          old, "op-bump2")  # 任务版本前移
        att_s = {**self.att, "head_sha": sha(12)}
        self._code(lambda: self.attest(DISP, "dispatcher", att_s,
                                       version=old, op="op-a8"),
                   "version_conflict")  # expected_version 过期
        att2 = {**self.att, "head_sha": sha(9)}
        r2 = self.attest(ROOT, "root", att2, op="op-a9")
        self.assertEqual(self.store.get_review_v4(r1["id"])["state"],
                         "superseded")


class TestGetList(_Base):
    def setUp(self):
        super().setUp()
        self.t = self.make_task(policy=POLICY_CMD)
        self.t2 = self.make_task(tid="ag-t2", owner=DISP2,
                                 policy=POLICY_CMD)
        self.t3 = self.make_task(tid="ag-t3", owner=DISP,
                                 policy={"mode": "attestation",
                                         "policy_version": 1})
        self.svc(env_builder=FakeEnvBuilder(), runner=FakeRunner(
            {"rc": 0, "report": _report(sha(1), sha(2), []),
             "error": None})).run(self.t["id"], sha(1), sha(2),
                                  self.t["version"],
                                  "command", "op-g1", command=CMD)
        self.svc(env_builder=FakeEnvBuilder(), runner=FakeRunner(
            {"rc": 0, "report": _report(sha(3), sha(2), [finding("high")]),
             "error": None})).run(self.t["id"], sha(3), sha(2),
                                  self.t["version"],
                                  "command", "op-g2", command=CMD)
        att = {"head_sha": sha(5), "base_sha": sha(2), "findings": [],
               "reviewer": {"principal_id": DISP, "role": "dispatcher"},
               "evidence": {}}
        self.svc().attest(DISP, "dispatcher", self.t3["id"], att,
                          self.t3["version"], "op-g3")
        self.rows = sorted(self.store.reviews_v4_all(),
                           key=lambda r: r["id"])

    def test_get_scope(self):  # Req: F345 — scope 同 task 可见性
        s = self.svc()
        rid = self.rows[0]["id"]
        for actor, role in ((ROOT, "root"), (DISP, "dispatcher"),
                            (WORK, "worker")):
            self.assertEqual(s.get(actor, role, rid)["id"], rid)
        self.assertIsNone(s.get(DISP2, "dispatcher", rid))  # foreign 同形 None
        self.assertIsNone(s.get(ROOT, "root", "rv-x"))  # 缺席 None
        ghost = {"id": "rv-ghost", "task_id": "ag-ghost", "head_sha": sha(1),
                 "base_sha": sha(2), "mode": "command", "state": "queued",
                 "version": 0, "findings": [], "reviewer": {},
                 "evidence": {}, "policy_version": 1,
                 "created_at_ms": NOW, "updated_at_ms": NOW}
        with self.store.uow():
            self.store.put_review_v4(dict(ghost))
        self.assertEqual(self.svc().get(ROOT, "root", "rv-ghost")["id"],
                         "rv-ghost")  # root 全量
        self.assertIsNone(self.svc().get(DISP, "dispatcher", "rv-ghost"))

    def test_list_filters_and_paging(self):  # Req: F345
        s = self.svc()
        ids = sorted(r["id"] for r in self.rows
                     if r["task_id"] == self.t["id"])  # t 的两笔（id 升序）
        self.assertEqual([r["id"] for r in s.list(ROOT, "root", self.t["id"])
                          ["items"]], ids)
        self.assertEqual([r["id"] for r in s.list(DISP2, "dispatcher",
                                                  self.t["id"])["items"]], [])
        passed = s.list(ROOT, "root", self.t3["id"], state="passed")
        self.assertEqual(len(passed["items"]), 1)
        self.assertIsNone(passed["next_page_token"])
        # 同 task 新 HEAD 压栈：r1 passed→superseded、r2 failed 现态
        self.assertEqual(len(s.list(ROOT, "root", self.t["id"],
                                    state="superseded")["items"]), 1)
        self.assertEqual(len(s.list(ROOT, "root", self.t["id"],
                                    state="failed")["items"]), 1)
        self.assertEqual(len(s.list(ROOT, "root", self.t3["id"],
                                    mode="attestation")["items"]), 1)
        self.assertEqual(len(s.list(ROOT, "root", self.t["id"], mode="command",
                                    state="failed")["items"]), 1)
        p1 = s.list(ROOT, "root", self.t["id"], limit=1)
        self.assertEqual((len(p1["items"]),
                          p1["next_page_token"]), (1, ids[0]))
        p2 = s.list(ROOT, "root", self.t["id"], limit=1,
                    page_token=p1["next_page_token"])
        self.assertEqual((len(p2["items"]), p2["items"][0]["id"]),
                         (1, ids[1]))
        self.assertIsNone(p2["next_page_token"])
        ghost = s.list(ROOT, "root", self.t["id"], page_token="rv-zzz")
        self.assertEqual((ghost["items"], ghost["next_page_token"]),
                         ([], None))
        self._code(lambda: s.list(ROOT, "root", self.t["id"], limit=0),
                   "invalid_argument")
        self._code(lambda: s.list(ROOT, "root", self.t["id"], limit=51),
                   "invalid_argument")
        self._code(lambda: s.list(ROOT, "root", self.t["id"], limit=True),
                   "invalid_argument")
        self._code(lambda: s.list(ROOT, "root", self.t["id"], state="nope"),
                   "invalid_argument")
        self._code(lambda: s.list(ROOT, "root", self.t["id"], mode="manual"),
                   "invalid_argument")


if __name__ == "__main__":
    unittest.main()
