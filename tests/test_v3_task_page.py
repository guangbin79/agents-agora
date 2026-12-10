"""Req: F259 — 任务页跟随渲染（v3 恢复 wiki/tasks/<tid>.md 服务端写点）。

断言清单（ag-58278e）：a 建单→派发后 <home>/wiki/tasks/<tid>.md 存在
——frontmatter id/state/project_dir/env_dir/dispatcher_sid/worker_sid＋
goal 全文＋verify 行；b cancel/done 迁移后 state 行跟随；c 门内
gate_resource/gate_artifact 落行后状态投影段出现；d 关联段列 after 前驱
与子任务；e 同 home 重建栈启动补渲染——未再变更的非终态页在、终态页不
补；f 渲染桩必败——记账照常提交、服务调用不抛、stderr 留痕。栈夹具＝
v3_harness TempAgoraHome＋test_v3_server 桩族（零真 oc/gitx）。
"""
import dataclasses
import io
import shutil
import time
import unittest
from pathlib import Path
from unittest import mock

from agorad import compose
from agorad.domain import Artifact, Task
from tests import v3_harness as harness
from tests.test_v3_server import (AnchorStub, FakeClock, GitxStub, OcStub,
                                  RunnerStub)
from tests.test_v3_task_service import make_task_spec

ROOT, WORKER = "ses-r0", "ses-w1"


class TaskPageBase(unittest.TestCase):
    """git 后端 V3Stack 栈夹具（v2 page_writer 面 v3 恢复的行为锚）。"""

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.clock = FakeClock()
        self.oc = OcStub()
        self.stack = self._stack()
        self.addCleanup(self._shutdown)

    def _stack(self):
        return compose.V3Stack(
            self.home.path, oc=self.oc, gitx=GitxStub(),
            runner=RunnerStub(), anchor_reader=AnchorStub(),
            clock=self.clock).start()

    def _shutdown(self):
        self.stack.close()

    def _page(self, tid):
        return Path(self.home.path) / "wiki" / "tasks" / f"{tid}.md"

    def _wait_page(self, tid, timeout=5.0, cond=None):
        """页跟随是后台异步写——轮询至条件满足（超时即跟随失灵）。"""
        deadline = time.monotonic() + timeout
        text = None
        while time.monotonic() < deadline:
            try:
                text = self._page(tid).read_text(encoding="utf-8")
            except OSError:
                text = None
            if text is not None and (cond is None or cond(text)):
                return text
            time.sleep(0.01)
        self.fail(f"任务页 {tid} 未跟随（cond={cond}）")

    def _mk(self, goal="修复构建", verify="true", execution=None):
        return self.stack.tasks.create(
            ROOT, "root",
            make_task_spec(goal=goal, verify={"cmd": verify},
                           execution=execution))

    def _dispatch(self, tid):
        self.stack.tasks.dispatch(tid, ROOT, "root")
        return self.stack.storage.get_task(tid).worker_sid


class TestPageFollowsLedger(TaskPageBase):
    def test_a_create_dispatch_page_frontmatter(self):  # Req: F259
        goal = "恢复任务页渲染并随任务行变更保持当前态"
        tid = self._mk(goal=goal)
        self._dispatch(tid)
        text = self._wait_page(tid, cond=lambda t: "state: dispatched" in t)
        fm = text.split("---\n")[1]  # 首对 --- 之间＝frontmatter
        for key in ("id", "state", "project_dir", "env_dir",
                    "dispatcher_sid", "worker_sid"):
            self.assertTrue(
                any(ln.startswith(f"{key}: ") for ln in fm.splitlines()),
                f"frontmatter 缺 {key}")
        self.assertIn(f"id: {tid}", fm)
        self.assertIn("project_dir: /repo", fm)
        self.assertIn(f"env_dir: /tmp/envs/{tid}", fm)
        self.assertIn(f"dispatcher_sid: {ROOT}", fm)
        self.assertIn(f"worker_sid: {WORKER}", fm)
        self.assertIn(f"goal: {goal}", text)  # goal 全文
        self.assertIn("verify: registered - true", text)  # verify 行

    def test_b_cancel_and_done_update_state_line(self):  # Req: F259
        tid_c = self._mk(goal="cancel 例")
        self.stack.tasks.cancel(tid_c, ROOT, "root")
        self._wait_page(tid_c, cond=lambda t: "state: cancelled" in t)
        tid_d = self._mk(goal="done 例")
        self._dispatch(tid_d)
        self._wait_page(tid_d, cond=lambda t: "state: dispatched" in t)
        self.stack.tasks.transition(tid_d, "running")
        self._wait_page(tid_d, cond=lambda t: "state: running" in t)
        self.stack.tasks.transition(tid_d, "done")
        self._wait_page(tid_d, cond=lambda t: "state: done" in t)

    def test_c_gate_projection_section(self):  # Req: F259
        tid = self._mk(goal="门投影")
        self._dispatch(tid)
        art = str(self.home.path / "state" / "gate-artifacts" / tid
                  / "20260101T000000-verify-0001")
        with self.stack.repo.uow():
            t = self.stack.storage.get_task(tid)
            self.stack.storage.upsert_task(dataclasses.replace(
                t, gate=dataclasses.replace(
                    t.gate,
                    gate_resource={"waiting": True, "resource": "/repo",
                                   "limit": 1},
                    gate_artifact=Artifact(task_id=tid, phase="verify",
                                           path=art, rc=1,
                                           failure_kind="content_failed",
                                           duration_s=2.5, bytes=1234))))
        text = self._wait_page(tid, cond=lambda t: "## 状态投影" in t)
        self.assertIn("gate_resource: waiting=True resource=/repo limit=1",
                      text)
        self.assertIn(f"path=state/gate-artifacts/{tid}/", text)

    def test_d_relations_after_and_child(self):  # Req: F259
        tid_a = self._mk(goal="前驱")
        self._dispatch(tid_a)  # B7：after 前驱须先终态成功，后继才可派发
        self.stack.tasks.transition(tid_a, "running")
        self.stack.tasks.transition(tid_a, "done")
        self.stack.tasks.transition(tid_a, "merged")
        tid_b = self._mk(goal="本单", execution={"after": tid_a})
        wsid = self._dispatch(tid_b)
        with self.stack.repo.uow():
            self.stack.storage.upsert_task(Task(
                id="ag-pagekid", state="running", dispatcher_sid=wsid,
                created_ms=self.clock.ms, updated_ms=self.clock.ms))
        text = self._wait_page(
            tid_b, cond=lambda t: "## 关联" in t and "ag-pagekid" in t)
        self.assertIn(f"- after: {tid_a}", text)
        self.assertIn("- 子: ag-pagekid", text)

    def test_e_rebuild_backfills_open_only(self):  # Req: F259
        keep = self._mk(goal="在飞存活")
        dead = self._mk(goal="终态不补")
        self.stack.tasks.cancel(dead, ROOT, "root")
        self._wait_page(dead, cond=lambda t: "state: cancelled" in t)
        self.stack.close()
        # 重建现场（派发方实机：$AGORA_HOME/wiki/tasks 不存在——页不随
        # journal 存续，恢复归启动补渲染）
        shutil.rmtree(self.home.path / "wiki" / "tasks")
        self.stack = self._stack()
        self._wait_page(keep)  # 未再变更的非终态页由启动补渲染恢复
        self.assertFalse(self._page(dead).exists(), "终态任务不应补渲染")

    def test_f_render_failure_trace_not_blocking(self):  # Req: F259
        tid = self._mk(goal="必败桩")
        self._wait_page(tid)  # 初始渲染成功（页已在）

        def boom(*a, **k):
            raise RuntimeError("page render exploded")

        err = io.StringIO()
        with mock.patch.object(compose, "write_task_page", boom):
            with mock.patch("sys.stderr", err):
                self.stack.tasks.transition(tid, "cancelled")  # 不抛＝记账照常
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline \
                        and "page render exploded" not in err.getvalue():
                    time.sleep(0.01)
        self.assertIn("page render exploded", err.getvalue())  # 留痕 stderr
        self.assertEqual(self.stack.storage.get_task(tid).state,
                         "cancelled")  # 记账已提交


if __name__ == "__main__":
    unittest.main()
