"""Req: F400 — agora CLI 动词迁 client_v4 真栈契约（请求/响应/错误映射＋退出码）。

真栈夹具：临时 home 真 service.json 七键＋root.json 五键，
serve_forever_v4(V4Stack(home, host=ProductionCompletionHost(None, None, None)))
于 0 号口线程（每模块共享一个 stack）；状态用裸 store.uow() 播种；
agora 以子进程加 AGORA_HOME 驱动。orch 在线动词 fail-fast、未知动词
拒绝、零 v3 端点面同文件钉住。discover 解析链负例归 tests/v4/
test_client_v4.py（F381），本文件不重复。
"""
import argparse
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agorad.access.completion_host import ProductionCompletionHost
from agorad.compose_v4 import V4Stack
from agorad.model.task import TaskState
from agorad.serverv4 import serve_forever_v4

ROOT = Path(__file__).resolve().parent.parent

_loader = importlib.machinery.SourceFileLoader("agora_cli_f400",
                                               str(ROOT / "agora"))
_spec = importlib.util.spec_from_loader("agora_cli_f400", _loader)
agora = importlib.util.module_from_spec(_spec)
_loader.exec_module(agora)

SHA = "a" * 40


class _Face:
    """HarnessRouter 同形替身（compose_v4 测试同款）：create 出具名 sid
    （每次唯一——同 sid 二次 bind 撞「主体已被非 root 占用」闸）。"""

    def __init__(self):
        self.calls = []
        self._n = 0

    def create(self, env, boot, title=None, model=None, harness=None):
        self._n += 1
        self.calls.append({"env": env, "boot": boot})
        return f"sess-cli4-w{self._n}"

    def alive(self, sid):
        return True

    def inject(self, sid, text):
        self.calls.append({"inject": (sid, text)})
        return True

    def session(self, sid):
        return {"sid": sid}

    def messages(self, sid):
        return []


class _Gitx:
    """gitx 最小替身：build_env 返回项目目录、head/is_ancestor 恒定。"""

    def build_env(self, project_dir, tid, branch=None):
        return str(project_dir)

    def head(self, env):
        return "b" * 40

    def is_ancestor(self, repo_dir, base, commit):
        return True


class _LiveStack:
    """真栈夹具（每进程一个）：临时 home＋V4Stack 生产宿主＋serve 线程。
    就绪判据＝service.json 落盘（评审环 B-F3：stdout ready 行需进程级
    redirect、启动死因不可见——改文件判据＋线程异常盒）。"""

    def __init__(self):
        self.home = Path(tempfile.mkdtemp(prefix="agora-cli4-"))
        self.stack = V4Stack(self.home,
                             host=ProductionCompletionHost(None, None, None),
                             oc=_Face(), gitx=_Gitx())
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
        data = json.loads(sj.read_text(encoding="utf-8"))
        self.port = data["port"]

    def close(self):
        shutil.rmtree(self.home, ignore_errors=True)
        self.stack.store.close()


_STACK = None


def _stack():
    global _STACK
    if _STACK is None:
        _STACK = _LiveStack()
    return _STACK


def _dead_home(tag):
    """指死端口的 v4 形 home（七键＋五键＋token 三件齐）。"""
    home = Path(tempfile.mkdtemp(prefix=f"agora-cli4-{tag}-"))
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    (home / ".agora").mkdir(parents=True)
    (home / ".agora" / "service.json").write_text(json.dumps(
        {"backend": "v4", "api_version": 4,
         "url": f"http://127.0.0.1:{port}", "port": port, "pid": 0,
         "version": "1.0.0", "started_at_ms": 0}), encoding="utf-8")
    (home / ".agora" / "root.json").write_text(json.dumps(
        {"version": 1, "principal_id": "pr-root-bootstrap",
         "session_id": None, "role": "root",
         "token_file": ".agora/credential.token"}), encoding="utf-8")
    (home / ".agora" / "credential.token").write_text("tok\n",
                                                      encoding="utf-8")
    return home


def _seed(state="todo", assignee=None, tid=None, **over):
    """裸 store.uow() 播种任务（version 由 store 派号，v1 起）。"""
    st = _stack()
    tid = tid or "ag-" + os.urandom(3).hex()
    data = {"id": tid, "state": state, "title": "t", "goal": "g",
            "owner_principal_id": "pr-root-bootstrap", "version": 0,
            "created_at_ms": int(time.time() * 1000),
            "updated_at_ms": int(time.time() * 1000),
            "project_dir": str(st.home), "model": "prov/m"}
    if assignee:
        data["assignee_principal_id"] = assignee
    data.update(over)
    with st.stack.store.uow():
        st.stack.store.put_task_v4(data)
    return tid


def _seed_run(tid, name="completion", state="running"):
    """工作流 run 行（completion 在飞＝门内判定面；dispatch succeeded＝
    reverify 基线）。"""
    st = _stack()
    now = int(time.time() * 1000)
    with st.stack.store.uow():
        st.stack.store.put_workflow_run({
            "id": "wr-" + os.urandom(6).hex(), "name": name,
            "workflow_version": 1, "version": 0,
            "state": state, "step": "start",
            "attempt": 1, "task_id": tid,
            "created_at_ms": now, "updated_at_ms": now})


def _row(tid):
    return _stack().stack.store.get_task_v4(tid)


def _bindings():
    return _stack().stack.store.session_bindings_all()


def run_cli(args, home=None, timeout=90):
    env = dict(os.environ, AGORA_HOME=str(home or _stack().home))
    env.pop("OPENCODE_SESSION_ID", None)
    return subprocess.run([sys.executable, str(ROOT / "agora"), *args],
                          capture_output=True, text=True, env=env,
                          cwd=str(ROOT), timeout=timeout)


class _FakeClient:
    """进程内取数缝替身（wait/自愈逻辑单测）：按序回 result 或抛异常；
    耗尽后停在末个成功 result（stub 服务末态粘滞同口径）。"""

    def __init__(self, results):
        self.calls = []
        self.results = list(results)
        self.tail = {}

    def call(self, resource, action, params=None, operation_id=None, **kw):
        self.calls.append((resource, action, params, operation_id))
        if not self.results:
            return {"result": self.tail}
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        self.tail = r
        return {"result": r}


def _err(status, code="x", message="m"):
    from agorad.client_v4 import ClientV4Error
    return ClientV4Error(status, code, message, None, None)


def _run_cli_inproc(argv, env_over=None):
    """in-process CLI 运行（零网络面单测用；test_root_channel 同法）。"""
    env = {k: v for k, v in os.environ.items()
           if k != "OPENCODE_SESSION_ID"}
    env.update(env_over or {})
    out, err = io.StringIO(), io.StringIO()
    with unittest.mock.patch.dict(os.environ, env, clear=True), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = agora.main(argv)
    return rc, out.getvalue(), err.getvalue()


class TestSourceContract(unittest.TestCase):
    """源级守卫：零 v3 字面量＋状态集与 v4 模型互锁。"""

    def test_no_v3_literals_client_v4_present(self):  # Req: F400
        text = (ROOT / "agora").read_text(encoding="utf-8")
        self.assertNotIn("/v3/", text)
        self.assertNotIn("X-Agora-Token", text)
        self.assertNotIn("/task_create", text)
        self.assertIn("client_v4", text)

    def test_state_sets_match_v4_model(self):  # Req: F400
        server_terminal = {"merged", "closed", "cancelled"}
        self.assertEqual(set(agora.TERMINAL), server_terminal | {"blocked"})
        self.assertEqual(set(agora._AFTER_OK), server_terminal)  # 放行态＝v4 终态
        self.assertEqual(set(agora._LIVE),
                         {"dispatched", "running", "done", "verify_failed",
                          "reopened", "blocked"})  # 简报在飞行含 blocked
        self.assertEqual(set(agora._LIVE) | set(agora.TERMINAL) | {"todo"},
                         {s.value for s in TaskState})  # 十值全覆盖零遗漏


class TestWatch(unittest.TestCase):
    """watch：task.get 客户端轮询；出口集 exit 0／在飞 exit 1／错误 exit 2。"""

    def test_merged_with_commit_sha_projection(self):  # Req: F400
        tid = _seed("merged",
                    completion_result={"kind": "commit", "sha": SHA})
        p = run_cli(["watch", tid, "--once"])
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (0, "merged @" + SHA[:12]))

    def test_terminal_without_commit_prints_state_only(self):  # Req: F400
        tid = _seed("blocked")
        self.assertEqual(run_cli(["watch", tid, "--once"]).stdout.strip(),
                         "blocked")
        tid2 = _seed("cancelled")
        self.assertEqual(run_cli(["watch", tid2, "--once"]).stdout.strip(),
                         "cancelled")

    def test_inflight_once_exit_one(self):  # Req: F400
        tid = _seed("dispatched", assignee="pr-w")
        p = run_cli(["watch", tid, "--once"])
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (1, "in-flight: dispatched"))

    def test_timeout_expiry_exit_one(self):  # Req: F400
        tid = _seed("todo")
        p = run_cli(["watch", tid, "--timeout", "1"])
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (1, "in-flight: todo"))

    def test_unknown_task_exit_two(self):  # Req: F400
        p = run_cli(["watch", "ag-none", "--once"])
        self.assertEqual(p.returncode, 2)
        self.assertIn("404", p.stderr)
        self.assertIn("ag-none", p.stderr)  # 报因尾附 tid
        self.assertEqual(p.stdout, "")

    def test_unreachable_once_exit_two(self):  # Req: F400
        p = run_cli(["watch", "ag-x", "--once"], _dead_home("dead"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("不可达", p.stderr)

    def test_help_watch(self):  # Req: F400
        p = run_cli(["watch", "--help"])
        self.assertEqual(p.returncode, 0)
        for frag in ("agora watch", "task-id", "--timeout", "--once",
                     "退出码", "非 MCP agora sleep", "AGORA_WAIT_TIMEOUT"):
            self.assertIn(frag, p.stdout, frag)


class TestDispatch(unittest.TestCase):
    """dispatch：先 task.get 取 version，再 task.dispatch（operation_id
    缝），成功后 wait 阻塞至出口态。"""

    def test_dispatch_todo_then_waits_inflight(self):  # Req: F400
        st = _stack()
        tid = _seed("todo")
        with st.stack.store.uow():  # F341 语义闸：worker principal 在案
            st.stack.store.put_principal("pr-worker-" + tid, "worker")
        p = run_cli(["dispatch", tid, "--timeout", "2"])
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (1, "in-flight: dispatched"), p.stderr)
        self.assertEqual(_row(tid)["state"], "dispatched")  # 派发已落地

    def test_dispatch_cancel_race_reaches_terminal_zero(self):  # Req: F400
        st = _stack()
        tid = _seed("todo")
        with st.stack.store.uow():
            st.stack.store.put_principal("pr-worker-" + tid, "worker")
        box = {}

        def go():
            box["p"] = run_cli(["dispatch", tid, "--timeout", "60"],
                               timeout=120)
        t = threading.Thread(target=go)
        t.start()
        deadline = time.time() + 60
        while time.time() < deadline:  # 轮询取代固定 sleep（评审环 B-F1：慢环境假红）
            if _row(tid)["state"] == "dispatched":
                break
            time.sleep(0.2)
        c = run_cli(["cancel", tid])
        t.join(timeout=120)
        self.assertEqual(c.returncode, 0, c.stderr)
        self.assertEqual(box["p"].returncode, 0, box["p"].stderr)
        self.assertEqual(box["p"].stdout.strip(), "cancelled")
        self.assertEqual(_row(tid)["state"], "cancelled")

    def test_dispatch_unknown_task_exit_two(self):  # Req: F400
        p = run_cli(["dispatch", "ag-none"])
        self.assertEqual((p.returncode, p.stdout), (2, ""))
        self.assertIn("404", p.stderr)

    def test_dispatch_non_todo_state_conflict_exit_two(self):  # Req: F400
        tid = _seed("merged")
        p = run_cli(["dispatch", tid])
        self.assertEqual(p.returncode, 2)
        self.assertIn("state_conflict", p.stderr)  # 服务端 code 直达
        self.assertEqual(p.stdout, "")

    def test_dispatch_help(self):  # Req: F400
        p = run_cli(["dispatch", "--help"])
        self.assertEqual(p.returncode, 0)
        for frag in ("agora dispatch", "task-id", "--timeout", "退出码",
                     "AGORA_WAIT_TIMEOUT", "3600"):
            self.assertIn(frag, p.stdout, frag)


class TestWaitAndRedispatch(unittest.TestCase):
    """wait/自愈纯逻辑（假时钟＋取数缝替身）：出口判读、恰一次重发、
    同一 operation_id 复用。"""

    def _clock(self):
        t = [0.0]
        return (lambda: t[0]), (lambda dt: t.__setitem__(0, t[0] + dt))

    def test_polls_until_terminal(self):  # Req: F400
        c = _FakeClient([{"state": "running"}, {"state": "todo"},
                         {"state": "merged",
                          "completion_result": {"kind": "commit",
                                                "sha": SHA}}])
        clock, pause = self._clock()
        code, line = agora.wait("ag-x", c, timeout=100, clock=clock,
                                pause=pause)
        self.assertEqual((code, line), (0, "merged @" + SHA[:12]))
        self.assertTrue(all(x[0] == "task" and x[1] == "get" and
                            x[2] == {"task_id": "ag-x"}
                            for x in c.calls))  # 零 v3 面：task.get 单查

    def test_double_todo_redispatch_hook_fires_once(self):  # Req: F400
        c = _FakeClient([{"state": "todo"}, {"state": "todo"},
                         {"state": "dispatched"}])
        clock, pause = self._clock()
        sent = []
        code, line = agora.wait("ag-x", c, timeout=100, clock=clock,
                                pause=pause,
                                redispatch=lambda cl: sent.append(cl))
        self.assertEqual((code, line), (1, "in-flight: dispatched"))
        self.assertEqual(len(sent), 1)  # 恰一次
        self.assertNotIn("dispatch",
                         [x[1] for x in c.calls])  # wait 本体零派发——重发经回调

    def test_redispatch_reuses_operation_id_same_task_only(self):  # Req: F400（派发方 note #7193：operation_id 只对同一 task_id 复用）
        ok = _FakeClient([{"task": {"id": "ag-x"}, "run": {}}])
        go = agora._redispatch("ag-x", 3, "disp-op-1")
        go(ok)
        boom = _FakeClient([_err(None, "unreachable", "conn refused")])
        go(boom)  # 瞬态不外溢
        rej = _FakeClient([_err(403, "unauthorized", "no")])
        with self.assertRaises(agora.Fail):
            go(rej)  # 认牌/闸拒终局
        self.assertEqual(ok.calls[0][3], "disp-op-1")  # 同一 operation_id
        self.assertEqual(ok.calls[0][2],
                         {"task_id": "ag-x", "expected_version": 3})
        # 跨 task 复用结构性不可达：_redispatch 闭包把 operation_id 与 tid
        # 绑死（无显式 op 传入面）——任意次重发恒 task_id=ag-x ＋ 同 op，
        # 换任务必是新 run_dispatch 生成的新 op（disp-<hex>）
        ok2 = _FakeClient([{"task": {"id": "ag-x"}, "run": {}}])
        go(ok2)
        self.assertEqual(ok2.calls[0][3], "disp-op-1")  # 仍同 op 同任务
        self.assertEqual(ok2.calls[0][2]["task_id"], "ag-x")

    def test_dispatch_operation_id_unique_per_run(self):  # Req: F400（note #7193：缺省每次运行唯一，不同任务零复用）
        a1 = argparse.Namespace(task_id="ag-1", timeout=0)
        a2 = argparse.Namespace(task_id="ag-2", timeout=0)
        seen = []

        class _C:
            def call(self, resource, action, params=None, operation_id=None,
                     **kw):
                seen.append((params["task_id"], operation_id))
                if action == "dispatch":
                    return {"result": {"task": {"id": params["task_id"],
                                                "state": "merged"}}}
                return {"result": {"version": 1}}

        c = _C()
        import unittest.mock as mock
        with mock.patch.object(agora, "_client", lambda home=None: c), \
                mock.patch.object(agora, "wait",
                                  lambda tid, cl, **kw: (0, "merged")):
            agora.run_dispatch(a1)
            agora.run_dispatch(a2)
        ops = {t: o for t, o in seen if o}
        self.assertNotEqual(ops["ag-1"], ops["ag-2"])  # 不同任务零复用
        for t, o in seen:
            if o:
                self.assertTrue(o.startswith("disp-"))

    def test_auth_rejection_fatal_without_reread(self):  # Req: F400
        c = _FakeClient([_err(403, "unauthorized", "bad token")])
        clock, pause = self._clock()
        with self.assertRaises(agora.Fail) as cm:
            agora.wait("ag-x", c, timeout=100, clock=clock, pause=pause)
        self.assertIn("403", str(cm.exception))  # 认牌失败不跟随＝终局


class TestCancel(unittest.TestCase):
    """cancel：task.get 取 version → task.cancel；queued/cancelled 映射
    exit 0；服务端 state_conflict 映射 exit 2（code＋message 直达）。"""

    def test_cancel_todo_exit_zero(self):  # Req: F400
        tid = _seed("todo")
        p = run_cli(["cancel", tid])
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (0, f"cancel {tid}: cancelled"), p.stderr)
        self.assertEqual(_row(tid)["state"], "cancelled")

    def test_cancel_queued_in_gate_exit_zero(self):  # Req: F400 语义平移
        tid = _seed("done")
        _seed_run(tid)
        p = run_cli(["cancel", tid])
        self.assertEqual((p.returncode, "queued" in p.stdout,
                          "门走完由服务结算" in p.stdout), (0, True, True),
                         p.stderr)
        self.assertEqual(_row(tid)["cancel_state"], "queued")  # 门尾结算

    def test_cancel_cancelled_idempotent_exit_zero(self):  # Req: F400
        tid = _seed("cancelled")
        self.assertEqual(run_cli(["cancel", tid]).returncode, 0)

    def test_cancel_merged_state_conflict_exit_two(self):  # Req: F400
        tid = _seed("merged")
        p = run_cli(["cancel", tid])
        self.assertEqual((p.returncode, p.stdout), (2, ""))
        self.assertIn("state_conflict", p.stderr)   # 服务端 code
        self.assertIn("不可取消", p.stderr)          # 服务端 message 直达

    def test_cancel_force_passthrough(self):  # Req: F400
        tid = _seed("todo")
        p = run_cli(["cancel", tid, "--force"])
        self.assertEqual(p.returncode, 0, p.stderr)  # force 透传（busy 闸缺省关）

    def test_cancel_unknown_exit_two(self):  # Req: F400
        p = run_cli(["cancel", "ag-none"])
        self.assertEqual(p.returncode, 2)
        self.assertIn("404", p.stderr)

    def test_help_cancel(self):  # Req: F400
        p = run_cli(["cancel", "--help"])
        self.assertEqual(p.returncode, 0)
        for frag in ("agora cancel", "task-id", "--force", "退出码"):
            self.assertIn(frag, p.stdout, frag)


class TestReverify(unittest.TestCase):
    def test_reverify_done_requeues_inproc_mapping(self):  # Req: F400
        # 成功映射面（请求形状＋输出＋退出码）进程内钉；服务端工作流语义
        # 归 tests/v4/test_reverify_recovery.py（真栈重放需完整 dispatch
        # effect 记录，非本单 CLI 面）。
        ok = _FakeClient([{"version": 7},
                          {"task": {"id": "ag-x"}, "run": {},
                           "outcome": "requeued"}])
        import unittest.mock as mock
        with mock.patch.object(agora, "_client", lambda home=None: ok):
            rc, out, err = _run_cli_inproc(["reverify", "ag-x"])
        self.assertEqual((rc, out.strip(), err),
                         (0, "reverify ag-x: requeued", ""))
        self.assertEqual(ok.calls,
                         [("task", "get", {"task_id": "ag-x"}, None),
                          ("task", "reverify",
                           {"task_id": "ag-x", "expected_version": 7},
                           ok.calls[1][3])])  # operation_id 随调用生成
        self.assertTrue(ok.calls[1][3].startswith("revy-"))

    def test_reverify_unknown_exit_two(self):  # Req: F400
        p = run_cli(["reverify", "ag-none"])
        self.assertEqual(p.returncode, 2)
        self.assertIn("404", p.stderr)

    def test_reverify_wrong_state_exit_two(self):  # Req: F400
        tid = _seed("todo")
        p = run_cli(["reverify", tid])
        self.assertEqual(p.returncode, 2)


class TestEnforce(unittest.TestCase):
    def test_flip_on_off_reads_system_status_version(self):  # Req: F400
        st = _stack()
        p = run_cli(["enforce", "on"])
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "enforce on"),
                         p.stderr)
        self.assertTrue(st.stack.store.get_system_config_v4()["enforce"])
        p = run_cli(["enforce", "off"])
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (0, "enforce off"), p.stderr)
        self.assertFalse(st.stack.store.get_system_config_v4()["enforce"])

    def test_unreachable_exit_two(self):  # Req: F400
        p = run_cli(["enforce", "off"], _dead_home("dead2"))
        self.assertEqual(p.returncode, 2)
        self.assertTrue(p.stderr.strip())


class TestRotateRootAndRevoke(unittest.TestCase):
    def test_rotate_root_rereads_new_token(self):  # Req: F400
        st = _stack()
        old = json.loads((st.home / ".agora" / "root.json").read_text())
        old_tok = (st.home / old["token_file"]).read_text().strip()
        p = run_cli(["rotate-root"])
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (0, "rotate-root: rotated"), p.stderr)
        root_toks = list((st.home / "bootstrap" / "pr-root-bootstrap"
                          / "root").glob("*/credential.token"))
        self.assertEqual(len(root_toks), 1)  # 旧目录已清，恰存新牌
        self.assertNotEqual(root_toks[0].read_text().strip(),
                            old_tok)  # 旧牌即废，新牌落盘
        # 修夹具态：root.json 不随轮换重写（服务端既有缺口，见 run_rotate_root
        # shortcut）——手工指回新牌文件，同栈后续用例继续可用
        old["token_file"] = str(root_toks[0].relative_to(st.home))
        (st.home / ".agora" / "root.json").write_text(json.dumps(old),
                                                      encoding="utf-8")

    def test_revoke_dispatched_session_then_idempotent(self):  # Req: F400
        st = _stack()
        tid = _seed("todo")
        with st.stack.store.uow():
            st.stack.store.put_principal("pr-worker-" + tid, "worker")
        self.assertEqual(run_cli(["dispatch", tid, "--timeout", "1"]).returncode,
                         1)
        sid = next(b["session_id"] for b in _bindings()
                   if b["principal_id"] == "pr-worker-" + tid)
        p = run_cli(["revoke", sid])
        self.assertEqual((p.returncode, p.stdout.strip()),
                         (0, f"revoke {sid}: revoked"), p.stderr)
        p = run_cli(["revoke", sid])  # 牌已废＝revoked=false → exit 1
        self.assertEqual((p.returncode, "no such credential" in p.stdout),
                         (1, True))
        p = run_cli(["revoke", "ses-never-bound"])  # 绑定不在案 → exit 2
        self.assertEqual(p.returncode, 2)
        self.assertIn("不在案", p.stderr)

    def test_revoke_bad_shape_zero_http(self):  # Req: F400
        boom = _FakeClient([])
        import unittest.mock as mock
        with mock.patch.object(agora, "_client", lambda home=None: boom):
            rc, out, err = _run_cli_inproc(["revoke", "ses/a"])
        self.assertEqual(rc, 2)
        self.assertEqual(boom.calls, [])  # 客户端形态校验先行，零 HTTP
        self.assertIn("ses/a", err)

    def test_help_lists_root_verbs(self):  # Req: F400
        p = run_cli(["--help"])
        self.assertEqual(p.returncode, 0)
        for frag in ("rotate-root", "revoke", "enforce", "briefing"):
            self.assertIn(frag, p.stdout, frag)


class TestStatus(unittest.TestCase):
    """status：task.get＋doctor（classification 服务端单源）；客户端推导
    分支已删。"""

    def test_fresh_row_text_and_json(self):  # Req: F400
        tid = _seed("running", assignee="pr-w")
        p = run_cli(["status", tid])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("state=running class=fresh", p.stdout)
        v = json.loads(run_cli(["status", tid, "--json"]).stdout)
        self.assertEqual(v, {"task": tid, "state": "running",
                             "class": "fresh"})

    def test_classification_server_single_source(self):  # Req: F400
        tid = _seed("todo")  # 无 assignee → 服务端分类 None
        p = run_cli(["status", tid, "--json"])
        self.assertIsNone(json.loads(p.stdout)["class"])

    def test_unknown_task_exit_two_with_tid(self):  # Req: F400
        p = run_cli(["status", "ag-lost"])
        self.assertEqual(p.returncode, 2)
        self.assertIn("404", p.stderr)
        self.assertIn("ag-lost", p.stderr)

    def test_why_evidence_from_view_messages(self):  # Req: F400（离线 view 面）
        tid = _seed("running", assignee="pr-w")
        st = _stack()
        d = st.home / "view" / "messages"
        d.mkdir(parents=True, exist_ok=True)
        (d / "1.md").write_text(
            "id: 1\nfrom: system-agorad\nkind: verify_reject\n"
            f"task: {tid}\nto: pr-root-bootstrap\nts: 10\n\nrejected:body-x\n",
            encoding="utf-8")
        p = run_cli(["status", tid, "--why"])
        self.assertEqual((p.returncode, "rejected:body-x" in p.stdout),
                         (0, True), p.stderr)
        v = json.loads(run_cli(["status", tid, "--why", "--json"]).stdout)
        self.assertEqual(v["evidence"][0]["kind"], "verify_reject")


class TestBriefing(unittest.TestCase):
    def test_briefing_v4_faces(self):  # Req: F400
        # ag-0000xx 低序 tid：task.list 首屏按 id 升序——共享栈累积行超屏
        # 时本用例行仍必在屏内
        run = _seed("running", assignee="pr-w", tid="ag-0000b1")
        merged = _seed("merged", tid="ag-0000b2",
                       completion_result={"kind": "commit", "sha": SHA})
        _seed("cancelled", tid="ag-0000b3")
        st = _stack()
        now = int(time.time() * 1000)
        with st.stack.store.uow():
            st.stack.store.put_message_v4({
                "id": "msg-cli4-e1", "sequence": 0, "channel": "task",
                "kind": "escalate", "task_id": run, "repo": None,
                "from_principal_id": "system-agorad",
                "to_principal_id": "pr-root-bootstrap",
                "body": "停手待裁", "tag": None,
                "created_at_ms": now, "wake": True})
        p = run_cli(["briefing"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("需要你处置 (1)", p.stdout)  # escalate 进处置区
        self.assertIn(f"  {run} running fresh", p.stdout)  # 在飞行（服务端判读）
        m = json.loads(run_cli(["briefing", "--json"]).stdout)
        self.assertGreaterEqual(m["terminal"]["merged"], 1)
        self.assertEqual(m["terminal"]["recent"][0],
                         [merged, SHA[:7]])  # 最近合并＝completion_result 投影
        self.assertEqual(m["events"][0]["task"], run)

    def test_lineage_keeps_parent_from_detail_read(self):  # Req: F400（终审钉）
        # 原始缺陷形态回归钉：summary 首屏行无 parent_task_id——lineage 须经
        # task.get 明细补读才不丢血统（depth 缩进非 0 即证明补读生效）。
        parent = _seed("running", assignee="pr-w", tid="ag-0000c1")
        _seed("running", assignee="pr-w", tid="ag-0000c2",
              parent_task_id=parent)
        m = json.loads(run_cli(["briefing", "--json"]).stdout)
        depth = {r["tid"]: r["depth"] for r in m["inflight"]}
        self.assertEqual((depth.get(parent), depth.get("ag-0000c2")),
                         (0, 1))  # 子行 depth 1＝parent_task_id 未丢

    def test_briefing_unreachable_exit_two(self):  # Req: F400
        p = run_cli(["briefing"], _dead_home("dead3"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("看板不可达", p.stderr)


class TestOrchSurface(unittest.TestCase):
    """orch 面（F401）：bind 退役、离线校验先于在线调用、lint 恒离线。"""

    def test_bind_retired_unknown_orch_verb_rejected(self):  # Req: F401
        p = run_cli(["orch", "bind", "pl-" + "0" * 16, "a=ag-111111"],
                    _dead_home("orch"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("invalid choice", p.stderr)  # argparse 拒退役动词

    def test_offline_validation_precedes_online_call(self):  # Req: F401
        p = run_cli(["orch", "new", "../x", "--date", "20261204"],
                    _dead_home("orch2"))
        self.assertEqual(p.returncode, 2)
        self.assertIn("topic 须为小写短名", p.stderr)  # 离线校验在取数前
        p = run_cli(["orch", "relate", "pl-" + "0" * 16, "a", "也许", "b"],
                    _dead_home("orch2"))
        self.assertIn("关系值非法", p.stderr)
        p = run_cli(["orch", "new", "ok", "--date", "20261204"],
                    _dead_home("orch2"))
        self.assertEqual(p.returncode, 2)
        self.assertTrue(p.stderr.strip())  # 在线调用走 v4 discover（拒连真因直达）

    def test_lint_still_offline(self):  # Req: F400
        d = Path(tempfile.mkdtemp()) / "wiki" / "orch"
        d.mkdir(parents=True)
        (d / "p.md").write_text(
            "<!-- orch:begin -->\n"
            "| label | repo | paths | model | verify | tid |\n"
            "|---|---|---|---|---|---|\n"
            "<!-- orch:end -->\n\n## goals\n\n## 留痕\n", encoding="utf-8")
        p = run_cli(["orch", "lint", "p", "--home", str(d.parent.parent)])
        self.assertEqual(p.returncode, 0, p.stderr)


class TestThinVerbs(unittest.TestCase):
    """Req: F401 — 28 个薄透传动词：client_v4.call 直通＋JSON 输出＋退出码
    0/2。请求/响应/两跳映射进程内钉（零网络）；错误信封形状真栈钉。"""

    def test_thin_requests_two_hop_and_output(self):  # Req: F401
        sha = SHA
        argvs = {
            "task.start": ("ag-111111",),
            "task.complete": ("ag-111111",
                              "--result", '{"kind": "out_of_band"}'),
            "task.deliver": ("ag-111111", "delivered", sha,
                             "--base", "b" * 40, "--reason", "r"),
            "task.nudge": ("ag-111111",),
            "task.escalate": ("ag-111111",),
            "timer.create": ("ag-111111", "worker", "b",
                             "--after-ms", "100"),
            "timer.get": ("tm-11111111",),
            "timer.list": ("--task-id", "ag-111111", "--overdue", "false",
                           "--limit", "5", "--page-token", "p1",
                           "--state", "pending"),
            "timer.cancel": ("tm-11111111",),
            "approval.create": ("ag-111111", "q?", "--reason", "r",
                                "--timeout-ms", "3000",
                                "--spec", '{"tool": "git.push", "input": {"cmd": "v.sh"}}'),
            "approval.get": ("ap-11111111",),
            "approval.list": ("--task-id", "ag-111111", "--state", "pending",
                              "--limit", "5"),
            "approval.reply": ("ap-11111111", "approve", "--reason", "r"),
            "approval.cancel": ("ap-11111111",),
            "approval.check": ("ap-11111111", "ag-111111",
                               '{"tool": "git.push", "input": {"cmd": "v.sh"}}'),
            "approval.execute": ("ap-11111111", "ag-111111",
                                 '{"tool": "git.push", "input": {"cmd": "v.sh"}}'),
            "wiki.get": ("notes/x.md",),
            "wiki.write": ("notes/x.md", "replace",
                           "--content", "hello"),
            "wiki.delete": ("notes/x.md",),
            "repo.get": ("/repo/x",),
            "repo.list": ("--limit", "5", "--page-token", "p1"),
            "repo.set_dormant": ("/repo/x", "false"),
            "artifact.get": ("ar-1111111111111111", "--tail-bytes", "10"),
            "artifact.list": ("--task-id", "ag-111111", "--phase", "gate",
                              "--result", "ok", "--limit", "5"),
            "event.report": ("gate_deny", "b", "--task-id", "ag-111111",
                             "--metadata", '{"k": 1}'),
            "event.list": ("--task-id", "ag-111111", "--kind", "gate_deny",
                           "--cursor", "0", "--limit", "5"),
            "system.status": (),
            "system.set_enforce": ("true",),
        }
        finals = {  # name → (action params, getter call or None)
            "task.start": ({"task_id": "ag-111111", "expected_version": 7},
                           ("task", "get", {"task_id": "ag-111111"})),
            "task.complete": ({"task_id": "ag-111111", "expected_version": 7,
                               "result": {"kind": "out_of_band"}},
                              ("task", "get", {"task_id": "ag-111111"})),
            "task.deliver": ({"task_id": "ag-111111", "expected_version": 7,
                              "outcome": "delivered", "commit": sha,
                              "base": "b" * 40, "reason": "r"},
                             ("task", "get", {"task_id": "ag-111111"})),
            "task.nudge": ({"task_id": "ag-111111"}, None),
            "task.escalate": ({"task_id": "ag-111111"}, None),
            "timer.create": ({"task_id": "ag-111111", "target": "worker",
                              "body": "b", "after_ms": 100}, None),
            "timer.get": ({"timer_id": "tm-11111111"}, None),
            "timer.list": ({"task_id": "ag-111111", "overdue": False,
                            "limit": 5, "page_token": "p1",
                            "state": "pending"}, None),
            "timer.cancel": ({"timer_id": "tm-11111111",
                              "expected_version": 7},
                             ("timer", "get", {"timer_id": "tm-11111111"})),
            "approval.create": ({"task_id": "ag-111111", "question": "q?",
                                 "reason": "r", "timeout_ms": 3000,
                                 "spec": {"tool": "git.push",
                                          "input": {"cmd": "v.sh"}}}, None),
            "approval.get": ({"approval_id": "ap-11111111"}, None),
            "approval.list": ({"task_id": "ag-111111", "state": "pending",
                               "limit": 5}, None),
            "approval.reply": ({"approval_id": "ap-11111111",
                                "decision": "approve", "expected_version": 7,
                                "reason": "r"},
                               ("approval", "get",
                                {"approval_id": "ap-11111111"})),
            "approval.cancel": ({"approval_id": "ap-11111111",
                                 "expected_version": 7},
                                ("approval", "get",
                                 {"approval_id": "ap-11111111"})),
            "approval.check": ({"approval_id": "ap-11111111",
                                "task_id": "ag-111111",
                                "spec": {"tool": "git.push",
                                         "input": {"cmd": "v.sh"}}}, None),
            "approval.execute": ({"approval_id": "ap-11111111",
                                  "task_id": "ag-111111",
                                  "spec": {"tool": "git.push", "input": {"cmd": "v.sh"}},
                                  "expected_version": 7},
                                 ("approval", "get",
                                  {"approval_id": "ap-11111111"})),
            "wiki.get": ({"path": "notes/x.md"}, None),
            "wiki.write": ({"path": "notes/x.md", "mode": "replace",
                            "content": "hello", "expected_version": 7},
                           ("wiki", "get", {"path": "notes/x.md"})),
            "wiki.delete": ({"path": "notes/x.md", "expected_version": 7},
                            ("wiki", "get", {"path": "notes/x.md"})),
            "repo.get": ({"path": "/repo/x"}, None),
            "repo.list": ({"limit": 5, "page_token": "p1"}, None),
            "repo.set_dormant": ({"path": "/repo/x", "dormant": False,
                                  "expected_version": 0},
                                 ("repo", "get", {"path": "/repo/x"})),
            "artifact.get": ({"artifact_id": "ar-1111111111111111",
                              "tail_bytes": 10}, None),
            "artifact.list": ({"task_id": "ag-111111", "phase": "gate",
                               "result": "ok", "limit": 5}, None),
            "event.report": ({"kind": "gate_deny", "body": "b",
                              "task_id": "ag-111111", "metadata": {"k": 1}},
                             None),
            "event.list": ({"task_id": "ag-111111", "kind": "gate_deny",
                            "cursor": 0, "limit": 5}, None),
            "system.status": ({}, None),
            "system.set_enforce": ({"on": True, "expected_version": 2},
                                   ("system", "status", None)),
        }
        getrows = {"task": {"version": 7}, "timer": {"version": 7},
                   "approval": {"version": 7}, "wiki": {"version": 7},
                   "repo": None, "system": {"enforce": {"version": 2}}}
        for name, resource, action, mutation, hop, pos, flags in agora._THIN_VERBS:
            with self.subTest(verb=name):
                client = _FakeClient([getrows[hop],
                                      {"sentinel": name}] if hop
                                     else [{"sentinel": name}])
                import unittest.mock as mock
                with mock.patch.object(agora, "_client",
                                       lambda home=None: client):
                    rc, out, err = _run_cli_inproc([name, *argvs[name]])
                self.assertEqual((rc, err), (0, ""), out)
                self.assertEqual(json.loads(out), {"sentinel": name})
                final_call = client.calls[-1]
                self.assertEqual(final_call[:3],
                                 (resource, action, finals[name][0]), name)
                if mutation:
                    self.assertTrue(final_call[3].startswith("thin-"), name)
                else:
                    self.assertIsNone(final_call[3], name)
                if hop:  # 两跳：getter 先行且恰一次
                    self.assertEqual(client.calls[0][:3], finals[name][1])
                    self.assertEqual(len(client.calls), 2, name)
                    self.assertIsNone(client.calls[0][3], name)
                else:
                    self.assertEqual(len(client.calls), 1, name)

    def test_thin_bad_payload_rejected_zero_http(self):  # Req: F401
        boom = _FakeClient([])
        import unittest.mock as mock
        cases = (["task.complete", "ag-1", "--result", "not-json"],
                 ["wiki.write", "notes/x.md", "replace"],
                 ["wiki.write", "notes/x.md", "replace", "--from", "x"],
                 ["wiki.write", "notes/x.md", "replace",
                  "--content", "x", "--from", "-"])
        for argv in cases:
            with self.subTest(argv=argv[0]):
                with mock.patch.object(agora, "_client",
                                       lambda home=None: boom):
                    rc, out, err = _run_cli_inproc(argv)
                self.assertEqual(rc, 2)
                self.assertTrue(err.strip(), argv)
                self.assertEqual(boom.calls, [])  # 客户端闸先行，零 HTTP

    def test_task_start_root_forbidden_envelope(self):  # Req: F401
        tid = _seed("todo")
        p = run_cli(["task.start", tid])
        self.assertEqual(p.returncode, 2)
        self.assertIn("403", p.stderr)  # root 牌 403 信封，不伪造成功
        self.assertEqual(_row(tid)["state"], "todo")  # 零副作用

    def test_error_mapping_live(self):  # Req: F401
        tid = _seed("todo")
        p = run_cli(["task.complete", "ag-none00", "--result", "{}"])
        self.assertEqual((p.returncode, "404" in p.stderr), (2, True))
        p = run_cli(["task.deliver", tid, "delivered", SHA])
        self.assertEqual((p.returncode, "409" in p.stderr), (2, True))
        p = run_cli(["wiki.get", "no/such-page.md"])
        self.assertEqual((p.returncode, "404" in p.stderr), (2, True))

    def test_timer_and_approval_lifecycle(self):  # Req: F401
        tid = _seed("todo")
        p = run_cli(["timer.create", tid, "worker", "催一下",
                     "--after-ms", "100"])
        self.assertEqual(p.returncode, 0, p.stderr)
        tmr = json.loads(p.stdout)
        p = run_cli(["timer.get", tmr["id"]])
        self.assertEqual(json.loads(p.stdout)["id"], tmr["id"])
        self.assertIn("version", json.loads(p.stdout))
        p = run_cli(["timer.list", "--task-id", tid])
        self.assertIn(tmr["id"],
                      [i["id"] for i in json.loads(p.stdout)["items"]])
        self.assertEqual(run_cli(["timer.cancel", tmr["id"]]).returncode, 0)
        p = run_cli(["timer.create", tid, "worker", "双窗",
                     "--after-ms", "1", "--due-at-ms", "2"])
        self.assertEqual((p.returncode, "400" in p.stderr), (2, True))
        p = run_cli(["approval.create", tid, "需要裁决吗", "--reason", "r"])
        self.assertEqual(p.returncode, 0, p.stderr)
        app = json.loads(p.stdout)
        p = run_cli(["approval.check", app["id"], tid,
                     '{"tool": "git.push", "input": {"cmd": "v.sh"}}'])
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run_cli(["approval.reply", app["id"], "approve",
                     "--reason", "同意"])
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run_cli(["approval.list", "--task-id", tid])
        self.assertIn(app["id"],
                      [i["id"] for i in json.loads(p.stdout)["items"]])
        p = run_cli(["approval.execute", app["id"], tid,
                     '{"tool": "git.push", "input": {"cmd": "v.sh"}}'])
        # requester（root 自建自执）恒 403——execute 仅非 requester 可调
        self.assertEqual((p.returncode, "403" in p.stderr), (2, True))
        p = run_cli(["approval.create", tid, "第二条"])
        app2 = json.loads(p.stdout)
        self.assertEqual(run_cli(["approval.cancel", app2["id"]]).returncode,
                         0)

    def test_wiki_repo_lifecycle(self):  # Req: F401
        p = run_cli(["wiki.write", "notes/f401.md", "create",
                     "--content", "hello"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(run_cli(["wiki.get",
                                             "notes/f401.md"]).stdout)
                         ["content"], "hello")
        p = run_cli(["wiki.write", "notes/f401.md", "replace",
                     "--content", "world"])  # 两跳 replace
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(run_cli(["wiki.get",
                                             "notes/f401.md"]).stdout)
                         ["content"], "world")
        p = run_cli(["wiki.write", "notes/f401.md", "create",
                     "--content", "again"])
        self.assertEqual((p.returncode, "409" in p.stderr), (2, True))
        self.assertEqual(run_cli(["wiki.delete", "notes/f401.md"]).returncode,
                         0)
        p = run_cli(["wiki.get", "notes/f401.md"])
        self.assertEqual((p.returncode, "404" in p.stderr), (2, True))
        p = run_cli(["repo.get", "/no/such/repo"])
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "null"))
        self.assertEqual(run_cli(["repo.list"]).returncode, 0)
        home = str(_stack().home)
        p = run_cli(["repo.set_dormant", home, "true"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(run_cli(["repo.get", home]).stdout)
                        ["dormant"])

    def test_artifact_event_system_faces(self):  # Req: F401
        p = run_cli(["artifact.get", "art-" + "0" * 16])
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "null"))
        self.assertEqual(run_cli(["artifact.list"]).returncode, 0)
        p = run_cli(["event.report", "gate_deny", "预检未过",
                     "--metadata", '{"code": "x"}'])
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run_cli(["event.list", "--kind", "gate_deny", "--limit", "5"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertGreaterEqual(len(json.loads(p.stdout)["items"]), 1)
        p = run_cli(["system.status"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("enforce", json.loads(p.stdout))
        self.assertEqual(run_cli(["system.set_enforce", "true"]).returncode,
                         0)
        self.assertTrue(_stack().stack.store.get_system_config_v4()
                        ["enforce"])
        p = run_cli(["task.nudge", _seed("todo")])
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run_cli(["task.escalate", _seed("todo")])
        self.assertEqual(p.returncode, 0, p.stderr)


class TestUnknownVerb(unittest.TestCase):
    def test_unknown_verb_and_flag_rejected_exit_two(self):  # Req: F400
        self.assertEqual(run_cli(["bogus"]).returncode, 2)
        self.assertEqual(run_cli(["watch", "ag-x", "--bogus"]).returncode, 2)
        self.assertEqual(run_cli([]).returncode, 2)


if __name__ == "__main__":
    unittest.main()
