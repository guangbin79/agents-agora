"""Req: F440 — 简报不再静默截断：在飞与处置不受 task.list 首页限制。

真栈夹具（每进程一个，照 test_cli_v4.py _LiveStack）：25 张 dispatched
在飞任务（>缺省 20 行一页；建得最早那张 tid 排 id 序最末——旧首屏口径
必挤掉它）→ client_v4.briefing() tasks 逐页收齐 → briefing_model 在飞
行数 ≥25 且含建得最早那张、最早那张上的 question 进处置区；
render_briefing 缺省 10 行顶在飞节末印「另有 N 个未列」，--full 全量。
"""
import importlib.machinery
import importlib.util
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agorad.access.completion_host import ProductionCompletionHost
from agorad.client_v4 import ClientV4, discover
from agorad.compose_v4 import V4Stack
from agorad.serverv4 import serve_forever_v4

ROOT = Path(__file__).resolve().parents[2]

_loader = importlib.machinery.SourceFileLoader("agora_cli_f440",
                                               str(ROOT / "agora"))
_spec = importlib.util.spec_from_loader("agora_cli_f440", _loader)
agora = importlib.util.module_from_spec(_spec)
_loader.exec_module(agora)


class _LiveStack:
    """真栈夹具（每进程一个）：临时 home＋V4Stack 生产宿主＋serve 线程。"""

    def __init__(self):
        self.home = Path(tempfile.mkdtemp(prefix="agora-f440-"))
        self.stack = V4Stack(self.home, host=ProductionCompletionHost(
            None, None, None))
        done = {}

        def _serve():
            try:
                serve_forever_v4(self.stack, 0, health_interval=3600,
                                 timer_interval=3600)
            except Exception as e:  # noqa: BLE001 ——启动死因直送主线程
                done["err"] = f"{type(e).__name__}: {e}"
        threading.Thread(target=_serve, daemon=True).start()
        sj = self.home / ".agora" / "service.json"
        deadline = time.time() + 60
        while time.time() < deadline and not sj.exists():
            if "err" in done:
                raise RuntimeError(f"v4 stack 启动失败: {done['err']}")
            time.sleep(0.05)
        if not sj.exists():
            raise RuntimeError(f"v4 stack 60s 未就绪: {done.get('err')}")
        self.client = ClientV4(**discover(self.home))

    def close(self):
        self.stack.store.close()
        shutil.rmtree(self.home, ignore_errors=True)


_STACK = None


def _stack():
    global _STACK
    if _STACK is None:
        _STACK = _LiveStack()
    return _STACK


class TestBriefingWhole(unittest.TestCase):
    """A1 在飞/处置全量；A2 人读截断可见（另有 N 个未列／--full 全量）。"""

    def test_whole_inflight_and_actions(self):  # Req: F440 A1/A2
        st = _stack()
        now = int(time.time() * 1000)
        tids = [f"ag-aaa{i:03d}" for i in range(1, 25)]
        earliest = "ag-zze000"  # 建得最早且 id 序最末——旧首屏口径必挤掉
        rows = [(earliest, now - 25_000)] + [
            (t, now - i * 1000) for i, t in enumerate(tids, 1)]
        for tid, created in rows:
            with st.stack.store.uow():
                st.stack.store.put_task_v4({
                    "id": tid, "state": "dispatched", "title": "t",
                    "goal": "g", "owner_principal_id": "pr-root-bootstrap",
                    "assignee_principal_id": "pr-w", "version": 0,
                    "created_at_ms": created,
                    "updated_at_ms": now, "project_dir": str(st.home),
                    "model": "prov/m"})
        st.client.call("message", "create",
                       {"channel": "task", "kind": "question",
                        "task_id": earliest, "body": "卡住了，请裁决"},
                       operation_id="op-f440-question")
        # 事故前提自证：缺省首页（20 行 id 序）不含建得最早那张
        first_page = st.client.call("task", "list", {})["result"]["items"]
        self.assertEqual(len(first_page), 20)
        self.assertNotIn(earliest, [r["id"] for r in first_page])
        # 收齐：briefing() tasks 跨页无截断，键集镜像不变
        brief = st.client.briefing()
        self.assertEqual(set(brief),
                         {"tasks", "plans", "messages", "system"})
        self.assertEqual(len(brief["tasks"]["items"]), 25)
        self.assertIsNone(brief["tasks"]["next_page_token"])
        self.assertIn(earliest, [r["id"] for r in brief["tasks"]["items"]])
        # 模型：在飞 ≥25 且含建得最早那张；处置含最早那张上的 question
        cli, homef = agora._client, agora._home_from
        agora._client = lambda home=None: st.client
        agora._home_from = lambda a=None: str(st.home)
        try:
            m = agora.briefing_model(None, 7, time.time())
        finally:
            agora._client, agora._home_from = cli, homef
        self.assertGreaterEqual(len(m["inflight"]), 25)
        self.assertEqual(m["inflight"][0]["tid"], earliest)  # 建得最早排首
        self.assertEqual([a["tid"] for a in m["actions"]], [earliest])
        # 渲染：缺省 10 行顶＋「另有 N 个未列」；--full 全量无截断行
        out = agora.render_briefing(m)
        self.assertIn("在飞 (25)", out)
        self.assertIn("另有 15 个未列，加 --full 查看全量", out)
        full = agora.render_briefing(m, full=True)
        self.assertNotIn("个未列", full)
        for tid in [earliest] + tids:
            self.assertIn(tid, full)
