"""Req: F354 — OpenCode 评审执行面真实 HarnessRouter 契约回归。

完成判断＝session(sid) time busy 口径（updated>idle）＋messages(sid)
末条 assistant text parts（兼容嵌套 parts/顶层串双形状）；busy 与无
assistant 共用 600000ms deadline、轮询 200ms；完成路径禁调
alive/last_message，busy 不调 messages；坏报告全 error 不变绿。
"""
import json
import unittest
from unittest import mock

from agorad.application import OperationService
from agorad.application.review import (DEFAULT_REVIEW_TIMEOUT_MS,
                                       REVIEW_POLL_INTERVAL_S,
                                       ReviewService)
from agorad.application.task import TaskService
from agorad.gitstore import GitStore
from agorad.model import TaskCreateSpec
from tests import v3_harness as harness

NOW = 1_700_000_000_000
DISP, WORK = "pr-disp", "pr-work"


def sha(n):
    return format(n, "048x")[-40:]


def finding(sev="low"):
    return {"severity": sev, "code": "c", "message": "m", "path": "p",
            "line": 1, "rule_id": "r"}


def report(head, base, findings):
    return json.dumps({"head": head, "base": base, "findings": findings})


def user_msg():
    return {"type": "user", "role": "user",
            "content": [{"type": "text", "text": "[agora] boot"}],
            "time": {"created": NOW}}


def asst(content):  # content 任意形状：parts 列表＝OC 嵌套形；str＝顶层
    return {"type": "assistant", "role": "assistant", "content": content,
            "time": {"created": NOW + 1000}}


def idle_rec():
    return {"type": "idle", "time": {"created": NOW + 2000}}


def sess_rec(updated, idle):
    return {"id": "sid-1",
            "time": {"created": NOW, "updated": updated, "idle": idle}}


IDLE = sess_rec(NOW, NOW + 1)  # updated<=idle＝不 busy
BUSY = sess_rec(NOW + 5, NOW)  # updated>idle＝busy


class FakeClock:
    def __init__(self, start=NOW, step=0):
        self.now = start
        self.step = step

    def __call__(self):
        v = self.now
        self.now += self.step
        return v


class FakeEnvBuilder:
    def build_env_at(self, project_dir, task_id, base_sha):
        return f"/co-{task_id}"


class FakeGateway:
    """HarnessRouter 最小面：session/messages 序列回放＋调用计数（元素＝
    逐轮回放序列，messages 元素＝单页消息列表）；alive/last_message 仅计数。"""

    def __init__(self, sessions=(IDLE,), messages=()):
        self._sessions = list(sessions)
        self._pages = [list(p) for p in messages]
        self.calls = {"session": 0, "messages": 0, "alive": 0,
                      "last_message": 0}

    def create(self, env, boot, title=None, model=None, harness=None):
        return "sid-1"

    def session(self, sid):
        self.calls["session"] += 1
        return self._sessions.pop(0) if len(self._sessions) > 1 \
            else self._sessions[0]

    def messages(self, sid):
        self.calls["messages"] += 1
        return list(self._pages.pop(0)) if len(self._pages) > 1 \
            else list(self._pages[0])

    def alive(self, sid):
        self.calls["alive"] += 1
        return True

    def last_message(self, sid):
        self.calls["last_message"] += 1
        return None


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.now = NOW
        self.store = GitStore(self.home.state, clock=lambda: self.now)
        self.ops = OperationService(self.store, clock=lambda: self.now)
        self.tasks = TaskService(self.store, self.ops, clock=lambda: self.now)
        with self.store.uow():
            for pid, role in ((DISP, "dispatcher"), (WORK, "worker")):
                self.store.put_principal(pid, role)
        t = self.tasks.create(DISP, "root", TaskCreateSpec(
            goal="g", execution={"model": "prov/m-1", "project_dir": "/repo"}),
            "op-ct")
        t = self.tasks.assign_for_dispatch(t.id, WORK, t.version)
        with self.store.uow():  # review_policy 无 create 通路——store 直写夹具
            row = self.store.get_task_v4(t.id)
            row["review_policy"] = {"mode": "opencode", "policy_version": 1}
            row["version"] = 0
            row["updated_at_ms"] = self.now
            self.store.put_task_v4(row)
        self.t = self.store.get_task_v4(t.id)

    def run_review(self, gw, clock):
        sleeps = []
        with mock.patch("agorad.application.review.time.sleep",
                        new=sleeps.append):
            out = ReviewService(self.store, self.ops, clock=clock,
                                sessions=gw,
                                env_builder=FakeEnvBuilder()).run(
                self.t["id"], sha(1), sha(2), self.t["version"],
                "opencode", "op-oc1")
        return out, sleeps

    def assert_not_via_alive(self, gw):
        self.assertEqual(gw.calls["alive"], 0)
        self.assertEqual(gw.calls["last_message"], 0)


class TestReportPickup(_Base):
    def test_trailing_idle_passed(self):  # Req: F354 — 尾条 idle 不碍取件
        rep = report(sha(1), sha(2), [finding()])
        gw = FakeGateway(messages=[[user_msg(),
                                    asst([{"type": "text", "text": rep}]),
                                    idle_rec()]])
        out, sleeps = self.run_review(gw, FakeClock())
        self.assertEqual(out["state"], "passed")
        self.assertEqual(out["findings"], [finding()])
        self.assertEqual(out["evidence"]["session_id"], "sid-1")
        self.assertEqual(gw.calls["messages"], 1)
        self.assertEqual(sleeps, [])  # 一次取件成功，零轮询
        self.assert_not_via_alive(gw)

    def test_content_shapes(self):  # Req: F354 — 嵌套 parts 与顶层串双形状
        rep = report(sha(1), sha(2), [])
        for content in ([{"type": "text", "text": rep}], rep):
            gw = FakeGateway(
                messages=[[user_msg(), asst(content), idle_rec()]])
            out, _ = self.run_review(gw, FakeClock())
            self.assertEqual(out["state"], "passed", content)
            self.assert_not_via_alive(gw)


class TestTurnLifecycle(_Base):
    def test_startup_race_busy_then_success(self):  # Req: F354
        rep = report(sha(1), sha(2), [])
        pages = [[user_msg()],  # 启动竞态：尚无 assistant
                 [user_msg(), asst([{"type": "text", "text": rep}]),
                  idle_rec()]]
        gw = FakeGateway(sessions=(IDLE, BUSY, IDLE), messages=pages)
        out, sleeps = self.run_review(gw, FakeClock(step=1))
        self.assertEqual(out["state"], "passed")
        self.assertEqual(gw.calls["session"], 3)
        self.assertEqual(gw.calls["messages"], 2)  # busy 那轮不读报告
        self.assertEqual(set(sleeps), {REVIEW_POLL_INTERVAL_S})  # 200ms
        self.assert_not_via_alive(gw)

    def test_persistent_busy_timeout(self):  # Req: F354 — busy 共用 deadline
        gw = FakeGateway(sessions=(BUSY,))
        out, sleeps = self.run_review(
            gw, FakeClock(step=DEFAULT_REVIEW_TIMEOUT_MS // 2 + 1))
        self.assertEqual(out["state"], "error")
        self.assertIn(f"timeout after {DEFAULT_REVIEW_TIMEOUT_MS}ms",
                      out["evidence"]["error"])
        self.assertEqual(gw.calls["messages"], 0)  # busy 不读报告
        self.assertTrue(sleeps)
        self.assertEqual(set(sleeps), {REVIEW_POLL_INTERVAL_S})
        self.assert_not_via_alive(gw)

    def test_no_assistant_timeout(self):  # Req: F354 — 无 assistant 不变绿
        gw = FakeGateway(messages=[[user_msg(), idle_rec()]])
        out, _ = self.run_review(
            gw, FakeClock(step=DEFAULT_REVIEW_TIMEOUT_MS // 3 + 1))
        self.assertEqual(out["state"], "error")
        self.assertIn("timeout", out["evidence"]["error"])
        self.assert_not_via_alive(gw)


class TestFailClosed(_Base):
    def test_session_none_error(self):  # Req: F354 — 会话缺席 error
        gw = FakeGateway(sessions=(None,))
        out, _ = self.run_review(gw, FakeClock())
        self.assertEqual(out["state"], "error")
        self.assertIn("session 不存在", out["evidence"]["error"])
        self.assertEqual(gw.calls["messages"], 0)
        self.assert_not_via_alive(gw)

    def test_gateway_exception_error(self):  # Req: F354 — 网关异常→error
        gw = FakeGateway()
        gw.session = mock.MagicMock(side_effect=RuntimeError("oc down"))
        out, _ = self.run_review(gw, FakeClock())
        self.assertEqual(out["state"], "error")
        self.assertIn("oc down", out["evidence"]["error"])

    def test_bad_assistant_reports_error(self):  # Req: F354 — 全部 error
        bad_findings = [{"severity": "critical", "code": "c", "message": "m",
                         "path": "p", "line": 1, "rule_id": "r"}]
        cases = ("",  # 顶层串空文本
                 [],  # 无 text parts＝空文本
                 [{"type": "text", "text": "{nope"}],  # 坏 JSON
                 [{"type": "tool", "name": "bash"}],  # tool 残余无文本
                 [{"type": "text",
                   "text": report(sha(9), sha(2), [])}],  # 错 head
                 [{"type": "text",
                   "text": report(sha(1), sha(9), [])}],  # 错 base
                 [{"type": "text", "text": json.dumps(
                     {"head": sha(1), "base": sha(2),
                      "findings": bad_findings})}])  # 非法 findings
        for content in cases:
            with self.subTest(content=content):
                gw = FakeGateway(messages=[[user_msg(), asst(content)]])
                out, _ = self.run_review(gw, FakeClock())
                self.assertEqual(out["state"], "error")
                self.assert_not_via_alive(gw)
