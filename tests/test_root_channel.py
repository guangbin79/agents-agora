"""Req: F260 — root-only 能力生产可达：CLI enforce 入口＋换号愈合经 root 通道触发。

插件附牌面只附会话牌：enforce（roles=("root",)）经 MCP 恒 403；F21 换号愈合
唯一调用点在 _message_post 且要求 root——生产接线下均不可达。断言清单
（任务页 ag-c97f83，逐条机械判定；HTTP 面用真实服务夹具）：
a. `agora enforce off|on`：服务端 enforce_on 翻转、分别落 enforce_off/enforce_on
   审计行、退出 0；环境无 OPENCODE_SESSION_ID 时同样成立。
b. 服务拒（坏牌）或不可达（死端口）：退出 2，stderr 带因。
c. root 牌＋X-Agora-Sid 调 task_dispatch，登记 dispatcher 会话已死（探活桩
   返回死）⇒ dispatcher_sid 改绑＋dispatcher_rebind 审计；随后该 sid 持
   dispatcher 牌对同一任务 task_update 成功。
d. 登记 dispatcher 仍活 ⇒ 零改写、无 rebind 审计，原语义不变。
e. dispatcher 牌携 X-Agora-Sid 调同样工具 ⇒ 不愈合，仍按归属细判拒。
f. 不带 X-Agora-Sid 的 root 调用行为与现状一致（test_v3_server、
   test_v3_health_auth 全绿即证）。
g. CLI 三动词（dispatch/cancel/reverify）带会话头的请求形状锚（取数缝桩
   断言请求头）。
"""
import contextlib
import http.server
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent

_loader = importlib.machinery.SourceFileLoader("agora_cli", str(ROOT / "agora"))
_spec = importlib.util.spec_from_loader("agora_cli", _loader)
agora = importlib.util.module_from_spec(_spec)
_loader.exec_module(agora)

from tests import v3_harness as harness  # noqa: F401  _Base 装配面复用
from tests.test_v3_server import _Base

OLD, NEW = "ses-old-main", "ses-new-main"


def _dead_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _cli_home(port, token, owner=None):
    """CLI 发现面夹具：$AGORA_HOME/.agora/{service.json,root.token}。
    owner（unittest.TestCase）传定时清理（评审环 B-S1：mkdtemp 不泄漏）。"""
    home = Path(tempfile.mkdtemp(prefix="agora-f260-"))
    if owner is not None:
        owner.addCleanup(shutil.rmtree, home, True)
    (home / ".agora").mkdir(parents=True)
    (home / ".agora" / "service.json").write_text(json.dumps({"port": port}))
    (home / ".agora" / "root.token").write_text(token + "\n")
    return str(home)


def _run_cli(argv, env_over):
    """in-process CLI 运行：rc＝退出码，out/err＝输出（env 定向注入，
    OPENCODE_SESSION_ID 缺省清出）。"""
    env = {k: v for k, v in os.environ.items() if k != "OPENCODE_SESSION_ID"}
    env.update(env_over)
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env, clear=True), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = agora.main(argv)
    return rc, out.getvalue(), err.getvalue()


class _HdrStubSrv:
    """取数缝桩（断言 g）：记录各路径请求头；/board 回终态（dispatch 等
    待体即刻收束）。"""

    def __init__(self, tid="ag-f260t1"):
        self.seen = []  # (path, X-Agora-Sid|None)
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                path = self.path.strip("/")
                outer.seen.append((path, self.headers.get("X-Agora-Sid")))
                if path == "board":
                    body = {"task": {"state": "merged"}, "events": [],
                            "done_body": None}
                elif path == "task_cancel":
                    body = {"cancelled": 1}
                else:  # task_dispatch / reverify
                    body = {"task": tid}
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def port(self):
        return self.srv.server_address[1]

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


class TestHealingPrecheck(_Base):
    """断言 c/d/e：愈合判定前移为任务类工具公共前置（真实服务夹具）。"""

    def _chain(self, dead=False):
        """OLD 会话建单＋派发的既有链（dispatcher_sid=OLD）；dead＝探活判死。"""
        tok_old, _ = self.stack.auth.issue(OLD, "dispatcher")
        s, b = self.call("task_create",
                         {"goal": "heal",
                          "execution": {"project_dir": "/repo"},
                          "verify": {"cmd": "true"}},
                         self.root, sid=OLD)
        self.assertEqual(s, 200, b)
        tid = b["task"]
        s, b = self.call("task_dispatch", {"task": tid}, self.root, sid=OLD)
        self.assertEqual(s, 200, b)
        self.assertEqual(self.stack.storage.get_task(tid).dispatcher_sid, OLD)
        if dead:
            self.oc.dead.add(OLD)
        return tok_old, tid

    def test_dead_dispatcher_heals_on_task_dispatch(self):  # Req: F260 c
        tok_old, tid = self._chain(dead=True)
        s, b = self.call("task_dispatch", {"task": tid}, self.root, sid=NEW)
        # 愈合前置先于工具语义改绑（dispatch 本身因 state=dispatched 409，
        # 愈合效果照落——与 _message_post 愈合先于 kind 分流同构）
        row = self.stack.storage.get_task(tid)
        self.assertEqual(row.dispatcher_sid, NEW)
        self.assertIn("dispatcher_rebind", self.events(tid))
        # 改绑后该 sid 持 dispatcher 牌（牌文本不变、sid 迁移）task_update 成功
        self.assertEqual(self.stack.auth.identify(tok_old), (NEW, "dispatcher"))
        s, b = self.call("task_update", {"task": tid, "verify_cmd": "true"},
                         tok_old)
        self.assertEqual(s, 200, b)

    def test_alive_dispatcher_no_rewrite(self):  # Req: F260 d
        tok_old, tid = self._chain(dead=False)
        s, b = self.call("task_update", {"task": tid, "verify_cmd": "true"},
                         self.root, sid=NEW)
        self.assertEqual(s, 200, b)  # root 通道原语义不变
        self.assertEqual(self.stack.storage.get_task(tid).dispatcher_sid, OLD)
        self.assertNotIn("dispatcher_rebind", self.events(tid))
        self.assertEqual(self.stack.auth.identify(tok_old), (OLD, "dispatcher"))

    def test_dispatcher_credential_with_header_no_heal(self):  # Req: F260 e
        tok_old, tid = self._chain(dead=True)
        tok_x, _ = self.stack.auth.issue("ses-other", "dispatcher")
        s, b = self.call("task_update", {"task": tid, "verify_cmd": "x"},
                         tok_x, sid="ses-yet-another")
        self.assertEqual(s, 403, b)  # 归属细判拒，不愈合
        self.assertEqual(self.stack.storage.get_task(tid).dispatcher_sid, OLD)
        self.assertNotIn("dispatcher_rebind", self.events(tid))

    def test_concurrent_heal_winner_keeps_row(self):  # Req: F260 评审环 B-W2
        # 并发接盘竞态：先到者已把凭据 OLD→ses-B 搬走（authsvc.rebind＝纯凭据
        # 搬移，等价其 uow 已提交），行仍记 OLD（快照窗）；后到者 root＋ses-C
        # 调 task_dispatch ⇒ _rebind_locked 返回 None 须零覆写——行不绑 ses-C
        # （无凭据 sid＝_own 恒拒、愈合永不复发的链卡死），审计零假链。
        tok_old, tid = self._chain(dead=True)
        ses_b = "ses-race-winner"
        self.assertEqual(self.stack.auth.rebind(OLD, ses_b), tok_old)
        self.call("task_dispatch", {"task": tid}, self.root, sid="ses-race-loser")
        row = self.stack.storage.get_task(tid)
        # 行不被后到者夺走（保持先到者 ses-b——凭据所在），零 rebind 审计
        self.assertEqual(row.dispatcher_sid, OLD)
        self.assertNotIn("dispatcher_rebind", self.events(tid))
        self.assertEqual(self.stack.auth.identify(tok_old), (ses_b, "dispatcher"))

    # ---- Req: F286 换号愈合覆盖 todo 态 ----

    def _todo(self, dead=False):
        """OLD 建单不派发（todo，dispatcher_sid=OLD）；dead＝探活判死。"""
        tok_old, _ = self.stack.auth.issue(OLD, "dispatcher")
        s, b = self.call("task_create",
                         {"goal": "heal-todo",
                          "execution": {"project_dir": "/repo"},
                          "verify": {"cmd": "true"}},
                         self.root, sid=OLD)
        self.assertEqual(s, 200, b)
        tid = b["task"]
        self.assertEqual(self.stack.storage.get_task(tid).state, "todo")
        if dead:
            self.oc.dead.add(OLD)
        return tok_old, tid

    def test_dead_dispatcher_heals_todo_row(self):  # Req: F286 a/b
        tok_old, tid = self._todo(dead=True)
        s, b = self.call("task_dispatch", {"task": tid}, self.root, sid=NEW)
        self.assertEqual(s, 200, b)  # todo→dispatched 本轮成立，愈合同轮落地
        row = self.stack.storage.get_task(tid)
        self.assertEqual(row.dispatcher_sid, NEW)
        self.assertIn("dispatcher_rebind", self.events(tid))
        self.assertEqual(self.stack.auth.identify(tok_old), (NEW, "dispatcher"))
        # b：worker 发 question 投给 NEW（不是死号 OLD）
        s, b = self.call("cred_for_sid", {"sid": row.worker_sid})
        self.assertEqual(s, 200, b)
        s, b = self.call("message_post", {"task": tid, "kind": "question",
                                  "body": "开工知会"}, b["token"])
        self.assertEqual((s, b.get("state", "")), (200, ""))
        self.assertEqual(self.stack.storage.get_task(tid).state, "running")
        self.assertEqual(self.stack.storage.messages_all()[-1].to_sid, NEW)

    def test_alive_dispatcher_todo_no_heal(self):  # Req: F286 c
        tok_old, tid = self._todo(dead=False)
        s, b = self.call("task_dispatch", {"task": tid}, self.root, sid=NEW)
        self.assertEqual(s, 200, b)  # todo→dispatched 照常，零愈合
        self.assertEqual(self.stack.storage.get_task(tid).dispatcher_sid, OLD)
        self.assertNotIn("dispatcher_rebind", self.events(tid))
        self.assertEqual(self.stack.auth.identify(tok_old), (OLD, "dispatcher"))

    def test_frozen_rows_todo_no_heal(self):  # Req: F286 d
        tok_old, tid = self._todo(dead=True)
        s, b = self.call("task_cancel", {"task": tid}, self.root)
        self.assertEqual(s, 200, b)  # 冻结三态仍不触发改绑
        s, b = self.call("task_dispatch", {"task": tid}, self.root, sid=NEW)
        self.assertEqual(s, 409, b)
        self.assertEqual(self.stack.storage.get_task(tid).dispatcher_sid, OLD)
        self.assertNotIn("dispatcher_rebind", self.events(tid))
        self.assertEqual(self.stack.auth.identify(tok_old), (OLD, "dispatcher"))


class TestCliEnforce(_Base):
    """断言 a/b：`agora enforce on|off`——root 通道薄代理既有 /enforce。"""

    def _cli_env(self):
        return {"AGORA_HOME": _cli_home(self.port, self.root, owner=self)}

    def test_flip_and_audit(self):  # Req: F260 a
        env = self._cli_env()
        rc, out, err = _run_cli(["enforce", "off"], env)
        self.assertEqual((rc, out.strip(), err), (0, "enforce off", ""))
        self.assertFalse(self.stack.enforce_on())
        self.assertIn("enforce_off",
                      [e.event for e in self.stack.storage.events_all()])
        rc, out, err = _run_cli(["enforce", "on"], env)
        self.assertEqual((rc, out.strip(), err), (0, "enforce on", ""))
        self.assertTrue(self.stack.enforce_on())
        self.assertIn("enforce_on",
                      [e.event for e in self.stack.storage.events_all()])

    def test_flip_without_session_env(self):  # Req: F260 a（无会话 id 环境）
        rc, out, err = _run_cli(["enforce", "off"], self._cli_env())
        self.assertEqual(rc, 0)
        self.assertFalse(self.stack.enforce_on())

    def test_bad_token_exit_two(self):  # Req: F260 b
        home = _cli_home(self.port, self.root, owner=self)
        (Path(home) / ".agora" / "root.token").write_text("wrong-token\n")
        rc, out, err = _run_cli(["enforce", "off"], {"AGORA_HOME": home})
        self.assertEqual(rc, 2)
        self.assertIn("401", err)  # 坏牌＝认牌失败（无牌或牌无效）

    def test_unreachable_exit_two(self):  # Req: F260 b
        home = _cli_home(self.port, self.root, owner=self)
        (Path(home) / ".agora" / "service.json").write_text(
            json.dumps({"port": _dead_port()}))
        rc, out, err = _run_cli(["enforce", "off"], {"AGORA_HOME": home})
        self.assertEqual(rc, 2)
        self.assertTrue(err.strip())


class TestCliSessionHeader(unittest.TestCase):
    """断言 g：四动词带 OPENCODE_SESSION_ID 时请求附 X-Agora-Sid（取数缝桩）。"""

    SID = "ses-cli-f260"

    def test_three_verbs_carry_session_header(self):  # Req: F260 g; F295 c 补 enforce
        for argv, path in ((["dispatch", "ag-f260t1"], "task_dispatch"),
                           (["cancel", "ag-f260t1"], "task_cancel"),
                           (["reverify", "ag-f260t1"], "task_reverify"),
                           (["enforce", "on"], "enforce")):
            with self.subTest(verb=argv[0]):
                srv = _HdrStubSrv()
                self.addCleanup(srv.stop)
                env = {"AGORA_HOME": _cli_home(srv.port, "tok", owner=self),
                       "OPENCODE_SESSION_ID": self.SID}
                rc, out, err = _run_cli(argv, env)
                self.assertEqual(rc, 0, err)
                self.assertIn((path, self.SID), srv.seen,
                              f"{path} 请求缺会话头（seen={srv.seen}）")

    def test_no_session_env_no_header(self):  # Req: F260 g（缺省不带头）
        srv = _HdrStubSrv()
        self.addCleanup(srv.stop)
        env = {"AGORA_HOME": _cli_home(srv.port, "tok", owner=self)}
        rc, out, err = _run_cli(["cancel", "ag-f260t1"], env)
        self.assertEqual(rc, 0, err)
        self.assertIn(("task_cancel", None), srv.seen)

    def test_whitespace_session_env_no_header(self):  # Req: F260 评审环 B-3
        # 纯空白 sid 视为无头（脏值不入改绑面；authsvc _check_name 漏空白可打印）
        with mock.patch.dict(os.environ, {"OPENCODE_SESSION_ID": "   "}):
            self.assertEqual(agora._session_headers(), {})
        with mock.patch.dict(os.environ, {"OPENCODE_SESSION_ID": "  x  "}):
            self.assertEqual(agora._session_headers(), {"X-Agora-Sid": "x"})

    def test_cancel_reverify_use_dispatch_budget(self):  # Req: F260 评审环 B-2
        # 愈合前置探活最坏 ~20s：cancel/reverify 预算须对齐 dispatch（30s）
        for argv in (["cancel", "ag-f260t1"], ["reverify", "ag-f260t1"]):
            with self.subTest(verb=argv[0]):
                srv = _HdrStubSrv()
                self.addCleanup(srv.stop)
                called = {}
                orig = agora._call

                def spy(base, token, path, body,
                        timeout=agora._HTTP_TIMEOUT, headers=None,
                        _orig=orig, _called=called):
                    _called["timeout"] = timeout
                    return _orig(base, token, path, body,
                                 timeout=timeout, headers=headers)

                with mock.patch.object(agora, "_call", spy):
                    rc, out, err = _run_cli(
                        argv, {"AGORA_HOME": _cli_home(srv.port, "tok",
                                                       owner=self)})
                self.assertEqual(rc, 0, err)
                self.assertEqual(called.get("timeout"), agora._DISPATCH_TIMEOUT)
