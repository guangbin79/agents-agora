"""Req: F184 — dsh 适配器（mock JSON-RPC 传输）＋harness 分流双代测试。

三段（对齐任务页断言 B1/B2）：
  A. Dsh 适配器本体：_FakeProc（进程内假 JSON-RPC 服务端，注入 spawn 桩）
     驱动真适配器逻辑——握手时序（initialize 应答落地前不得 prompt，RC
     实证口径）/sid 形态/inject 三通道映射（silent 偏差同通道落地）/
     alive/session busy 口径/last_message＋messages 投影/RPC 拒与收口。
  B. HarnessRouter：create 按 harness 路由、注入/探活按 sid 路由、
     model kwarg 兼容（v3 oc 两参面不被 v2 专属 kwarg 打爆）。
  C. 分流（Req: F218——v2 真栈段已随 v2 删）：v3（TaskService 桩件）——
     nested DTO harness、worker 继承/拒、路由。
"""
import json
import hashlib
import os
import queue
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock  # Req: F231 create 清残名锚（AGORA_DSH_DOCKER 注入）

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agorad.access import worker_home  # Req: F409 暂存 home
from agorad.access.dsh import (  # noqa: E402  # payload_root: Req: F417
    Dsh, DshUnavailable, HarnessRouter, payload_root)


# ---- A 段基件：进程内假 JSON-RPC 服务端 ----

class _FakeServer:
    """协议应答器：记录请求序；可注入失败模式与通知流。"""

    def __init__(self, out):
        self.out = out
        self.requests = []          # (method, params) 按到达序
        self.fail_init = False
        self.prompt_error = None

    def handle(self, line):
        frame = json.loads(line)
        rid, method = frame.get("id"), frame.get("method")
        params = frame.get("params") or {}
        self.requests.append((method, params))
        if method == "initialize":
            if self.fail_init:
                self.out.push({"jsonrpc": "2.0", "id": rid,
                               "error": {"code": -32603, "message": "boom"}})
            else:
                self.out.push({"jsonrpc": "2.0", "id": rid, "result": {
                    "serverInfo": {"name": "deepseek-harness-sdk-runtime",
                                   "version": "0.0.1"}}})
        elif method == "session/prompt":
            if self.prompt_error is not None:
                self.out.push({"jsonrpc": "2.0", "id": rid, "error": {
                    "code": -32603, "message": self.prompt_error}})
            else:
                self.out.push({"jsonrpc": "2.0", "id": rid,
                               "result": {"messageId": f"m-{rid}"}})
        elif method == "shutdown":
            self.out.push({"jsonrpc": "2.0", "id": rid, "result": {}})

    def emit_status(self, sid, status):
        self.out.push({"jsonrpc": "2.0", "method": "session.status",
                       "params": {"sessionId": sid, "status": status}})

    def emit_event(self, sid, ev):
        self.out.push({"jsonrpc": "2.0", "method": "session.event",
                       "params": {"sessionId": sid, "event": ev}})


class _FakeStdout:
    """行源：服务端推帧入队，Dsh 读者线程迭代消费；close 收尾。"""

    def __init__(self):
        self._q = queue.Queue()

    def push(self, frame):
        self._q.put(json.dumps(frame) + "\n")

    def close(self):
        self._q.put(None)

    def __iter__(self):
        while True:
            item = self._q.get()
            if item is None:
                return
            yield item


class _FakeStdin:
    def __init__(self, server):
        self._server, self._buf = server, ""
        self.closed = False

    def write(self, text):
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._server.handle(line)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class _FakeProc:
    """Popen 形桩：stdin 写→服务端同步应答；stdout 队列行源。"""

    def __init__(self, argv, stdin=None, stdout=None, stderr=None, text=None,
                 encoding=None, errors=None, env=None, cwd=None):
        self.argv = argv
        self.out = _FakeStdout()
        self.server = _FakeServer(self.out)
        self.stdin = _FakeStdin(self.server)
        self.stderr = []
        self._alive = True
        self.terminated = False

    @property
    def stdout(self):
        return self.out

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self.terminated = True
        self._alive = False
        self.out.close()

    def kill(self):
        self.terminate()

    def wait(self, timeout=None):
        return 0


def _event(etype, seq, ts, data):
    return {"type": etype, "seq": seq, "time": ts, "data": data}


_SVC = {"backend": "v4", "api_version": 4, "url": "http://127.0.0.1:9",
        "port": 9, "pid": 1, "version": "t", "started_at_ms": 0}

_DIGEST = hashlib.sha256(b"tok").hexdigest()[:16]  # 暂存测试牌摘要段

_SVC = {"backend": "v4", "api_version": 4, "url": "http://127.0.0.1:9",
        "port": 9, "pid": 1, "version": "t", "started_at_ms": 0}


def _write_svc(home):
    """七键 v4 service.json（F384 发现面恰键形；F409 暂存基座前置）。"""
    p = Path(home) / ".agora" / "service.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(_SVC) + "\n", encoding="utf-8")
    os.chmod(p, 0o600)
    return p


class TestDshAdapter(unittest.TestCase):
    """A 段：真适配器逻辑＋假传输（Req: F184 B1）。"""

    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix="dsh-adapter-t-"))
        self.home = self.tmp / "agora-home"
        self.home.mkdir()
        _write_svc(self.home)  # Req: F409 create 前置：暂存基座读 service.json
        self.env_dir = self.tmp / "env"
        self.env_dir.mkdir()
        self.proc_holder = {}

        def spawn(argv, **kw):
            proc = _FakeProc(argv, **kw)
            self.proc_holder["proc"] = proc
            return proc

        self.dsh = Dsh(repo_root=str(self.tmp), image="test-img",
                       home=str(self.home), spawn=spawn)
        self._old_key = os.environ.get("GLM_API_KEY")
        os.environ["GLM_API_KEY"] = "test-key"

    def tearDown(self):
        if self._old_key is None:
            os.environ.pop("GLM_API_KEY", None)
        else:
            os.environ["GLM_API_KEY"] = self._old_key
        self.dsh.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _proc(self):
        return self.proc_holder["proc"]

    def test_create_reaps_stale_container_name(self):  # Req: F231（ocr 轮2）
        """create 前清前代残名：非 running 残名（exited 蹲占确定性名）幂等
        收割——docker run --name 硬冲突面不设回收则 reinject 车道逐 tick
        名冲突永久失败。"""
        args_path = self.tmp / "docker-args"
        script = self.tmp / "fake-docker"
        script.write_text(
            "#!/bin/sh\necho \"$@\" > '" + str(args_path) + "'\n"
            "echo exited\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)
        with mock.patch.dict(os.environ,
                             {"AGORA_DSH_DOCKER": str(script)}):
            sid = self.dsh.create(str(self.env_dir), "BOOT-TEXT")
        self.assertTrue(sid.startswith("session-"))
        calls = args_path.read_text(encoding="utf-8").split()
        self.assertEqual(calls[:2], ["rm", "-f"])  # 残名收割先于 run
        name = calls[2]
        self.assertTrue(name.startswith("agora-dsh-"))
        argv = self._proc().argv  # run 侧挂同名（判死探针/收割共判据）
        self.assertEqual(argv[argv.index("--name") + 1], name)

    def test_create_no_reap_when_container_absent_or_alive(self):
        """无名容器（rc!=0）＝免判零收割——create 直落 spawn。"""
        script = self.tmp / "fake-docker"
        script.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        script.chmod(0o755)
        with mock.patch.dict(os.environ,
                             {"AGORA_DSH_DOCKER": str(script)}):
            sid = self.dsh.create(str(self.env_dir), "BOOT-TEXT")
        self.assertTrue(sid.startswith("session-"))  # 无残名照常建
        self.assertFalse((self.tmp / "docker-args").exists())

    def test_create_handshake_and_sid(self):
        sid = self.dsh.create(str(self.env_dir), "BOOT-TEXT")
        self.assertTrue(sid.startswith("session-"))  # SDK 侧 sid 单值来源
        methods = [m for m, _ in self._proc().server.requests]
        self.assertEqual(methods[:2], ["initialize", "session/prompt"])
        init = self._proc().server.requests[0][1]
        self.assertEqual(init["cwd"], "/work/task-env")  # 容器挂载位
        self.assertEqual(init["provider"], "glm-gptload")
        prompt = self._proc().server.requests[1][1]
        self.assertEqual(prompt["sessionId"], sid)
        self.assertEqual(prompt["contentBlocks"],
                         [{"type": "text", "text": "BOOT-TEXT"}])
        argv = self._proc().argv  # dsh_bin 形态：sdk profile＋worker patch
        self.assertIn("--profile", argv)
        self.assertEqual(argv[argv.index("--profile") + 1], "sdk")
        patch = argv[argv.index("--patch") + 1]
        self.assertTrue(patch.endswith("dsh-shim/cordis.worker.yml"))
        mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
        targets = {m.split(":")[1] for m in mounts if ":" in m}
        self.assertIn("/work/task-env", targets)
        self.assertIn("/work/repo", targets)
        self.assertIn("/work/agora-home", targets)
        self.assertIn("/work/dsh-home", targets)

    def test_create_argv_carries_worker_env_gate(self):  # Req: F406
        """容器 worker 环境闸：docker argv 携 -e AGORA_WORKER=1——容器只读挂
        AGORA_HOME 可达生产 root.json（提权洞面），worker 侧必须禁 root 回退。"""
        self.dsh.create(str(self.env_dir), "boot")
        argv = self._proc().argv
        self.assertIn("AGORA_WORKER=1", argv)
        self.assertEqual(argv[argv.index("AGORA_WORKER=1") - 1], "-e")

    def test_create_mounts_staged_worker_home(self):  # Req: F409
        """容器挂载收窄：/work/agora-home 只挂暂存 home（恰两样基座，0700），
        真实 home 不再出现在挂载面；挂载计数与挂载点不变。"""
        sid = self.dsh.create(str(self.env_dir), "boot")
        self.assertTrue(sid.startswith("session-"))
        argv = self._proc().argv
        mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
        staged = str(worker_home.staged_dir(self.home, self.env_dir))
        self.assertIn(f"{staged}:/work/agora-home:ro", mounts)
        self.assertNotIn(f"{self.home}:/work/agora-home:ro", mounts)
        self.assertEqual(sum(1 for m in mounts
                             if m.split(":")[1:2] == ["/work/agora-home"]), 1)
        self.assertEqual(oct(os.stat(staged).st_mode & 0o777), "0o700")
        svc = Path(staged) / ".agora" / "service.json"
        self.assertEqual(json.loads(svc.read_text(encoding="utf-8")), _SVC)
        self.assertEqual(oct(os.stat(svc).st_mode & 0o777), "0o600")

    def test_create_recopies_service_json_on_respawn(self):  # Req: F409
        """daemon 重启换口覆盖面：真实 home service.json 变化在下一次 create
        被拾取（暂存副本重拷）。"""
        self.dsh.create(str(self.env_dir), "boot")
        self.dsh.close()
        p = self.home / ".agora" / "service.json"
        p.write_text(json.dumps(dict(_SVC, port=8123)) + "\n", encoding="utf-8")
        self.dsh.create(str(self.env_dir), "boot2")
        staged = worker_home.staged_dir(self.home, self.env_dir)
        svc = json.loads(
            (staged / ".agora" / "service.json").read_text(encoding="utf-8"))
        self.assertEqual(svc["port"], 8123)

    def test_create_fails_without_service_json(self):  # Req: F409
        """service.json 缺失＝暂存基座不可达（容器 lift 必败面）→诚实早拒。"""
        (self.home / ".agora" / "service.json").unlink()
        with self.assertRaises(DshUnavailable):
            self.dsh.create(str(self.env_dir), "boot")

    def test_create_waits_initialize_receipt_before_prompt(self):
        """RC 实证口径：prompt 先于 initialize 应答＝协议拒（竞发被
        「SDK server is not initialized」打回）——适配器必须串行等待。"""
        # FakeStdin 同步应答＝请求天然串行；此处断言构造序本身：
        # initialize 帧已应答后 prompt 才可发（requests 序）＋prompt 应答
        # message id 回填成功（create 正常返回即证）。
        sid = self.dsh.create(str(self.env_dir), "b")
        self.assertEqual(self._proc().server.requests[0][0], "initialize")

    def test_create_mounts_main_gitdir_same_path(self):
        """Req: F187——env/.git gitdir 指针→主仓 .git 同绝对路径 rw 挂载。
        防投毒（评审环 C 册 F1 回归锚）：指针内容在 worker 可写面——仅当
        注册区回指（worktrees/<n>/gitdir）解析后等于本 env 才挂载；毒指针
        （socket/根路径/他仓注册区/悬空）与普通仓（.git 为目录）零追加。"""
        fake = self.tmp / "fakerepo" / ".git"
        admin = fake / "worktrees" / "ag-t"
        admin.mkdir(parents=True)
        # 回指＝git worktree add 落册原值：<env>/.git 文件路径（非 env 目录）
        (admin / "gitdir").write_text(f"{self.env_dir}/.git\n",
                                      encoding="utf-8")
        dot = self.env_dir / ".git"
        dot.write_text(f"gitdir: {admin}\n", encoding="utf-8")
        self.dsh.create(str(self.env_dir), "boot")
        self.assertIn(f"{fake}:{fake}", self._mounts())
        # 毒指针：无 .git 祖先（socket/任意路径）→零追加
        dot.write_text("gitdir: /var/run/docker.sock\n", encoding="utf-8")
        self.dsh.create(str(self.env_dir), "boot2")
        self.assertEqual(len(self._mounts()), 4)
        # 毒指针：他仓注册区（回指他处的 .git≠本 env）→零追加
        other = self.tmp / "otherrepo" / ".git" / "worktrees" / "ow"
        other.mkdir(parents=True)
        (other / "gitdir").write_text(f"{self.tmp / 'other-wt'}/.git\n",
                                      encoding="utf-8")
        dot.write_text(f"gitdir: {other}\n", encoding="utf-8")
        self.dsh.create(str(self.env_dir), "boot3")
        self.assertEqual(len(self._mounts()), 4)
        # 毒指针：回指悬空（注册区不存在）→零追加
        gone = self.tmp / "gone" / ".git" / "worktrees" / "x"
        dot.write_text(f"gitdir: {gone}\n", encoding="utf-8")
        self.dsh.create(str(self.env_dir), "boot4")
        self.assertEqual(len(self._mounts()), 4)
        # 毒指针：in-env 伪造（ocr 环 TOCTOU 锚——main 落 env 可换源）→零追加
        inenv = self.env_dir / "sub" / ".git" / "worktrees" / "z"
        inenv.mkdir(parents=True)
        (inenv / "gitdir").write_text(f"{self.env_dir}/.git\n",
                                      encoding="utf-8")
        dot.write_text(f"gitdir: {inenv}\n", encoding="utf-8")
        self.dsh.create(str(self.env_dir), "boot6")
        self.assertEqual(len(self._mounts()), 4)
        # 毒指针：.git 为 FIFO（ocr 环 DoS 锚——open 永久阻塞面）→零追加
        dot.unlink()
        os.mkfifo(str(dot))
        try:
            self.dsh.create(str(self.env_dir), "boot7")
            self.assertEqual(len(self._mounts()), 4)
        finally:
            dot.unlink()
        # 普通仓（.git 为目录）→零追加
        dot.mkdir()
        self.dsh.create(str(self.env_dir), "boot5")
        self.assertEqual(len(self._mounts()), 4)

    def _mounts(self):
        argv = self.proc_holder["proc"].argv
        return [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]

    def test_inject_three_channels_same_wire(self):
        """三通道映射：inject/inject_notify→session/prompt（唤醒）；
        inject_silent→同通道落地（SDK 协议无免唤醒面——偏差在模块注）。"""
        sid = self.dsh.create(str(self.env_dir), "boot")
        self._proc().server.requests.clear()
        self.assertTrue(self.dsh.inject(sid, "wake1"))
        self.assertTrue(self.dsh.inject_notify(sid, "notify1"))
        self.assertTrue(self.dsh.inject_silent(sid, "silent1"))
        frames = [p for m, p in self._proc().server.requests
                  if m == "session/prompt"]
        self.assertEqual([f["contentBlocks"][0]["text"] for f in frames],
                         ["wake1", "notify1", "silent1"])
        self.assertTrue(all(f["sessionId"] == sid for f in frames))

    def test_inject_unknown_or_dead_session_false(self):
        self.assertFalse(self.dsh.inject("session-none", "x"))
        sid = self.dsh.create(str(self.env_dir), "boot")
        proc = self._proc()
        proc.server.prompt_error = "SDK server is not initialized"
        self.assertFalse(self.dsh.inject(sid, "x"))  # RPC 拒＝死会话 False
        self.assertFalse(self.dsh.inject("session-other", "y"))

    def test_alive_and_session_busy(self):
        sid = self.dsh.create(str(self.env_dir), "boot")
        self.assertTrue(self.dsh.alive(sid))
        srv = self._proc().server
        srv.emit_status(sid, "running")
        srv.emit_event(sid, _event("assistant/message", 3, 2000, {}))
        self._wait_for(lambda: (self.dsh.session(sid) or {}).get(
            "time", {}).get("idle", -1) is not None
            and self.dsh.session(sid)["time"]["idle"] == 0)
        s = self.dsh.session(sid)
        self.assertEqual(s["id"], sid)
        self.assertGreater(s["time"]["updated"], s["time"]["idle"])  # busy
        srv.emit_status(sid, "idle")  # idle 转换后不 busy
        self._wait_for(
            lambda: self.dsh.session(sid) is not None
            and self.dsh.session(sid)["time"]["idle"] > 0)
        s = self.dsh.session(sid)
        self.assertLessEqual(s["time"]["updated"], s["time"]["idle"])
        self._proc().terminate()
        self.assertFalse(self.dsh.alive(sid))
        self.assertIsNone(self.dsh.session(sid))  # 进程死＝会话死

    @staticmethod
    def _wait_for(pred, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if pred():
                return
            time.sleep(0.01)
        raise AssertionError("等待适配器消费通知超时")

    def test_last_message_and_messages_projection(self):
        sid = self.dsh.create(str(self.env_dir), "boot")
        srv = self._proc().server
        srv.emit_event(sid, _event(
            "user/message", 8, 1000,
            {"content": ["收到指令"], "role": "user"}))
        srv.emit_event(sid, _event(
            "assistant/message", 14, 2000,
            {"message": {"role": "assistant", "content": [
                {"type": "reasoning", "text": "思考"},
                {"type": "text", "text": "答复"}],
                "usage": {"inputTokens": 10, "outputTokens": 5,
                          "totalTokens": 15}}}))
        srv.emit_event(sid, _event(
            "tool/call", 15, 3000,
            {"callId": "c1", "name": "bash"}))
        srv.emit_event(sid, _event(
            "tool/result", 16, 4000,
            {"message": {"role": "tool", "toolCallId": "c1",
                         "content": [{"type": "text", "text": "ok"}]}}))
        self._wait_for(lambda: len(self.dsh.messages(sid)) >= 3)
        msgs = self.dsh.messages(sid)
        self.assertEqual([m["type"] for m in msgs],
                         ["user", "assistant", "tool"])
        self.assertEqual(msgs[0]["content"][0]["text"], "收到指令")
        self.assertEqual(msgs[1]["usage"]["totalTokens"], 15)
        self.assertEqual(msgs[2]["content"][0]["name"], "bash")
        last = self.dsh.last_message(sid)
        self.assertEqual(last["type"], "tool")
        self.assertEqual(last["time"]["created"], 4000)

    def test_create_rpc_error_rolls_back(self):
        def bad_spawn(argv, **kw):
            proc = _FakeProc(argv, **kw)
            proc.server.fail_init = True
            self.proc_holder["proc"] = proc
            return proc
        self.dsh._spawn = bad_spawn
        with self.assertRaises(DshUnavailable):
            self.dsh.create(str(self.env_dir), "boot")
        self.assertTrue(self._proc().terminated)  # 失败即回收

    def test_close_terminates_workers(self):
        sid = self.dsh.create(str(self.env_dir), "boot")
        proc = self._proc()
        self.dsh.close()
        self.assertFalse(self.dsh.has(sid))
        self.assertTrue(proc.terminated)

    def test_shape_drift_frame_never_kills_reader(self):
        """评审 B 册 W2 回归锚：JSON 合法但字段形状漂移的帧只丢帧——
        读线程存活、后续帧照常入账（僵尸态禁入）。"""
        sid = self.dsh.create(str(self.env_dir), "boot")
        srv = self._proc().server
        srv.emit_event(sid, {"type": "assistant/message",
                             "time": "2026-11-28T00:00:00Z",  # ISO 串
                             "data": []})  # truthy 非 dict
        srv.emit_event(sid, {"type": "tool/call", "time": True,
                             "data": {"callId": "c9", "name": 123}})  # 非串名
        srv.emit_event(sid, _event(
            "user/message", 20, 12345, {"content": ["好帧"], "role": "user"}))
        self._wait_for(
            lambda: any(m.get("content") for m in self.dsh.messages(sid)))
        msgs = self.dsh.messages(sid)
        self.assertEqual(len(msgs), 1)  # 两坏帧被跳过、好帧入账
        self.assertEqual(msgs[0]["content"][0]["text"], "好帧")
        self.assertTrue(self.dsh.alive(sid))
        # 坏帧后注入通道照常（读线程活着）
        self._proc().server.requests.clear()
        self.assertTrue(self.dsh.inject(sid, "still-alive"))

    def test_create_refuses_credential_payload_root(self):  # Req: F417
        """拒绝闸（本单最要紧钉子）：repo_root 含 root.json 即拒——任何
        容器参数存在之前（spawn 桩零调用）；.agora 即 root 凭据本身，
        布局漂移不得把凭据只读挂进走宿主网络的容器。"""
        (self.tmp / "root.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(DshUnavailable):
            self.dsh.create(str(self.env_dir), "boot")
        self.assertEqual(self.proc_holder, {})  # 容器参数未构造


class TestPayloadRootResolution(unittest.TestCase):
    """Req: F417 三布局解析（先红：解析函数尚不存在）。

    同形钉四枚：仓库检出→仓根；pipx 安装→sys.prefix/share/agents-agora；
    安装态部署 daemon→worker-share（绝非 .agora）；未知布局→回退
    parents[2]（响亮失败与今日同款）。getuserbase 一层经 PYTHONUSERBASE
    env 注入（site.getuserbase 逐调用读 env）。"""

    MARKER = Path("dsh-shim") / "cordis.worker.yml"  # dsh 适配器钉的载荷件

    def _tmp(self):
        import shutil
        import tempfile
        root = Path(tempfile.mkdtemp(prefix="f417-dsh-t-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        return root

    def _start(self, root):
        """注入起点＝<root>/agorad/access/dsh.py 形（parents[2]＝root）。"""
        (root / "agorad" / "access").mkdir(parents=True)
        (root / "agorad" / "access" / "dsh.py").write_text(
            "# stub\n", encoding="utf-8")
        return root / "agorad" / "access" / "dsh.py"

    def _sandbox(self):
        """候选 3/4 沙箱：sys.prefix 与 PYTHONUSERBASE 全指空目录（解析
        判定与宿主安装态解耦）；site.USER_BASE 重置＝getuserbase 缓存
        （模块全局，首调后固化）不吞本次 env。"""
        import site
        venv, ubase = self._tmp(), self._tmp()
        return (mock.patch("sys.prefix", str(venv)),
                mock.patch.dict(os.environ, {"PYTHONUSERBASE": str(ubase)}),
                mock.patch.object(site, "USER_BASE", None))

    def test_repo_layout_resolves_to_repo_root(self):
        root = self._tmp()
        start = self._start(root)
        (root / self.MARKER).parent.mkdir(parents=True)
        (root / self.MARKER).write_text("x", encoding="utf-8")
        self.assertEqual(payload_root(start), root)

    def test_installed_layout_resolves_to_worker_share_not_agora(self):
        root = self._tmp()
        start = self._start(root)
        share = root / "worker-share"
        (share / self.MARKER).parent.mkdir(parents=True)
        (share / self.MARKER).write_text("x", encoding="utf-8")
        (root / "root.json").write_text("{}", encoding="utf-8")  # .agora 同构
        (root / "credential.token").write_text("t", encoding="utf-8")
        self.assertEqual(payload_root(start), share)  # 绝不落凭据所在

    def test_pipx_layout_resolves_to_share_agents_agora(self):
        venv = self._tmp()
        start = self._start(venv / "site-packages")  # parents[2]＝site-packages
        share = venv / "share" / "agents-agora"
        (share / self.MARKER).parent.mkdir(parents=True)
        (share / self.MARKER).write_text("x", encoding="utf-8")
        ubase = self._tmp()
        with mock.patch("sys.prefix", str(venv)), \
                mock.patch.dict(os.environ, {"PYTHONUSERBASE": str(ubase)}):
            self.assertEqual(payload_root(start), share)

    def test_userbase_layout_resolves_to_userbase_share(self):
        import site
        venv, ubase = self._tmp(), self._tmp()
        start = self._start(venv / "site-packages")
        share = ubase / "share" / "agents-agora"
        (share / self.MARKER).parent.mkdir(parents=True)
        (share / self.MARKER).write_text("x", encoding="utf-8")
        with mock.patch("sys.prefix", str(venv)), \
                mock.patch.dict(os.environ, {"PYTHONUSERBASE": str(ubase)}), \
                mock.patch.object(site, "USER_BASE", None):  # 缓存重置
            self.assertEqual(payload_root(start), share)

    def test_unknown_layout_falls_back_to_parents2(self):
        root = self._tmp()
        start = self._start(root)  # 零候选在位＝回退 parents[2]
        patch_prefix, patch_env, patch_ub = self._sandbox()
        with patch_prefix, patch_env, patch_ub:
            self.assertEqual(payload_root(start), root)


class TestWorkerHome(unittest.TestCase):
    """Req: F409 暂存 home 模块单测：恰两样/0700/0600/登记行/清扫。"""

    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix="worker-home-t-"))
        self.home = self.tmp / "home"
        _write_svc(self.home)
        self.addCleanup(lambda: __import__("shutil").rmtree(
            self.tmp, ignore_errors=True))

    def _env(self, name="env"):
        d = self.tmp / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _real_token(self, pid, sid, token="tok"):
        """真实 home bootstrap 牌（服务端签发形；digest 派生目录）。返回 s 目录。"""
        d = self.home / "bootstrap" / pid / sid / f"s{_DIGEST}"
        d.mkdir(parents=True, exist_ok=True)
        tf = d / "credential.token"
        tf.write_text(token, encoding="utf-8")
        os.chmod(tf, 0o600)
        (d / "credential.json").write_text("{}", encoding="utf-8")
        return d

    def test_prepare_layout_and_modes(self):
        env = self._env()
        staged = worker_home.prepare(str(self.home), str(env))
        self.assertEqual(staged, str(worker_home.staged_dir(self.home, env)))
        self.assertEqual(oct(os.stat(staged).st_mode & 0o777), "0o700")
        svc = Path(staged) / ".agora" / "service.json"
        self.assertEqual(json.loads(svc.read_text(encoding="utf-8")), _SVC)
        self.assertEqual(oct(os.stat(svc).st_mode & 0o777), "0o600")
        (self.home / ".agora" / "service.json").unlink()
        with self.assertRaises(OSError):
            worker_home.prepare(str(self.home), str(self._env()))

    def test_stage_token_copies_only_token_0600(self):
        env = self._env()
        worker_home.prepare(str(self.home), str(env))
        self._real_token("pr-worker-t1", "session-x")
        self.assertTrue(worker_home.stage_token(
            str(self.home), str(env), "pr-worker-t1", "session-x"))
        d = worker_home.staged_dir(self.home, env)
        copies = list(d.glob("bootstrap/pr-worker-t1/session-x/s*/credential.token"))
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0].read_text(encoding="utf-8"), "tok")
        self.assertEqual(oct(os.stat(copies[0]).st_mode & 0o777), "0o600")
        self.assertFalse((copies[0].parent / "credential.json").exists())
        # 暂存基座缺席（未 prepare 的另一 env）＝no-op False
        self.assertFalse(worker_home.stage_token(
            str(self.home), str(self._env("env-unprepared")),
            "pr-worker-t1", "session-x"))

    def test_staged_home_exactly_two_files(self):
        env = self._env()
        worker_home.prepare(str(self.home), str(env))
        self._real_token("pr-worker-t1", "session-x")
        worker_home.stage_token(str(self.home), str(env), "pr-worker-t1", "session-x")
        rel = sorted(
            str(p.relative_to(worker_home.staged_dir(self.home, env)))
            for p in worker_home.staged_dir(self.home, env).rglob("*")
            if p.is_file())
        self.assertEqual(
            rel, [".agora/service.json",
                  f"bootstrap/pr-worker-t1/session-x/s{_DIGEST}/credential.token"])

    def test_record_session_and_env_lookup(self):
        env = self._env()
        worker_home.record_session(str(self.home), str(env), "session-x")
        self.assertEqual(worker_home.session_env(str(self.home), "session-x"),
                         os.path.realpath(env))
        self.assertIsNone(worker_home.session_env(str(self.home), "session-y"))

    def test_sweep_removes_vanished_env_entries(self):
        import shutil
        env1, env2 = self._env("env1"), self._env("env2")
        worker_home.prepare(str(self.home), str(env1))
        worker_home.prepare(str(self.home), str(env2))
        worker_home.record_session(str(self.home), str(env1), "session-1")
        worker_home.record_session(str(self.home), str(env2), "session-2")
        shutil.rmtree(env2)
        swept = worker_home.sweep(str(self.home))
        self.assertEqual([os.path.basename(e) for e in swept], ["env2"])
        self.assertFalse(worker_home.staged_dir(self.home, env2).exists())
        self.assertTrue(worker_home.staged_dir(self.home, env1).exists())
        self.assertEqual(worker_home.session_env(str(self.home), "session-1"),
                         os.path.realpath(env1))
        self.assertEqual(worker_home.sweep(str(self.home)), [])  # 在盘 env 零误删

    def test_sweep_tolerates_bad_lines_without_compaction(self):
        """坏行逐行容错（撕裂行不禁用清扫）；registry 追加式不压缩重写
        （B 册 W1/S1 修复：压缩竞窗吞新 env 唯一行＝暂存目录永不可清扫）。"""
        import shutil
        env = self._env()
        worker_home.prepare(str(self.home), str(env))
        worker_home.record_session(str(self.home), str(env), "session-1")
        reg = self.home / ".agora" / "worker-home" / "sessions.jsonl"
        with open(reg, "a", encoding="utf-8") as f:
            f.write('{"sid": "torn-1", "env": "/tm')  # 撕裂半行
        shutil.rmtree(env)
        self.assertEqual(worker_home.sweep(str(self.home)),
                         [os.path.realpath(env)])
        self.assertFalse(worker_home.staged_dir(self.home, env).exists())
        self.assertEqual(worker_home.session_env(str(self.home), "session-1"),
                         os.path.realpath(env))  # 在盘行保留（追加式无压缩）


# ---- B 段：HarnessRouter ----

class _OcLike:
    def __init__(self):
        self.created, self.injects = [], []
        self.two_arg_only = False  # v3 oc 两参面拨杆

    def create(self, env, boot, title=None, model=None):
        sid = "ses-oc1"
        self.created.append((env, boot, title, model))
        return sid

    def inject(self, sid, text, model=None):
        if self.two_arg_only and model is not None:
            raise TypeError("v3 oc inject 无 model 形参")
        self.injects.append((sid, text, model))
        return True

    def inject_silent(self, sid, text):
        self.injects.append((sid, text, "silent"))
        return True

    def inject_notify(self, sid, text):
        self.injects.append((sid, text, "notify"))
        return True

    def alive(self, sid):
        return sid == "ses-oc1"

    def session(self, sid):
        return {"id": sid} if sid == "ses-oc1" else None

    def last_message(self, sid):
        return None

    def messages(self, sid):
        return []

    def probe(self):
        return {"ok": True, "oc_version": "v"}

    def models(self):
        return ["p/m"]


class _DshLike:
    """dsh 桩：注册表语义（has）＋调用记录。"""

    def __init__(self, sid="session-d1"):
        self.sid = sid
        self.created, self.injects = [], []

    def has(self, sid):
        return sid == self.sid

    def create(self, env, boot, title=None, model=None):
        self.created.append((env, boot, title, model))
        return self.sid

    def inject(self, sid, text, model=None):
        self.injects.append(("inject", sid, text))
        return True

    def inject_silent(self, sid, text):
        self.injects.append(("silent", sid, text))
        return True

    def inject_notify(self, sid, text):
        self.injects.append(("notify", sid, text))
        return True

    def alive(self, sid):
        return sid == self.sid

    def session(self, sid):
        return {"id": sid, "dsh": True} if sid == self.sid else None

    def last_message(self, sid):
        return None

    def messages(self, sid):
        return []


class TestHarnessRouter(unittest.TestCase):
    """B 段：harness/sid 双路由（Req: F184 B2 前件）。"""

    def test_create_routes_by_harness(self):
        oc, dsh = _OcLike(), _DshLike()
        r = HarnessRouter(oc, dsh)
        self.assertEqual(r.create("/e", "b1", harness="dsh"), "session-d1")
        self.assertEqual(dsh.created, [("/e", "b1", None, None)])
        self.assertEqual(r.create("/e", "b2"), "ses-oc1")
        self.assertEqual(oc.created, [("/e", "b2", None, None)])

    def test_create_dsh_without_adapter_rejected(self):
        r = HarnessRouter(_OcLike(), None)
        with self.assertRaises(DshUnavailable):
            r.create("/e", "b", harness="dsh")

    def test_sid_routing_for_inject_and_probes(self):
        oc, dsh = _OcLike(), _DshLike()
        r = HarnessRouter(oc, dsh)
        self.assertTrue(r.inject("session-d1", "hi"))
        self.assertEqual(dsh.injects, [("inject", "session-d1", "hi")])
        self.assertEqual(oc.injects, [])
        r.inject_silent("ses-oc1", "s")
        r.inject_notify("ses-oc1", "n")
        self.assertEqual([i[2] for i in oc.injects], ["silent", "notify"])
        self.assertTrue(r.alive("session-d1"))
        self.assertEqual(r.session("session-d1")["dsh"], True)
        self.assertEqual(r.session("ses-oc1"), {"id": "ses-oc1"})

    def test_model_kwarg_forwarded_only_when_given(self):
        oc = _OcLike()
        oc.two_arg_only = True
        r = HarnessRouter(oc, None)
        self.assertTrue(r.inject("ses-oc1", "t"))  # 无 model＝两参面安全
        oc2 = _OcLike()
        r2 = HarnessRouter(oc2, None)
        self.assertTrue(r2.inject("ses-oc1", "t", model="p/m"))
        self.assertEqual(oc2.injects[-1][2], "p/m")  # 显式携带才透传

    def test_probe_models_always_oc(self):
        r = HarnessRouter(_OcLike(), _DshLike())
        self.assertEqual(r.probe()["oc_version"], "v")
        self.assertEqual(r.models(), ["p/m"])


# ---- C 段：dispatch 分流 ----
class TestV3HarnessRouting(unittest.TestCase):
    """v3 tasksvc（桩件直构）：nested DTO harness／worker 继承与拒／路由。"""

    def setUp(self):
        import shutil
        import tempfile
        from agorad.gitstore import GitStore
        from agorad.tasksvc import TaskService
        from tests.test_v3_task_service import GitxStub, OcStub
        self.tmp = Path(tempfile.mkdtemp(prefix="dsh-v3-t-"))
        self.storage = GitStore(self.tmp / "state")
        self.gitx = GitxStub()
        self.oc = OcStub()
        self.dsh = _DshLike()
        self.router = HarnessRouter(self.oc, self.dsh)
        self.svc = TaskService(self.storage, self.gitx, self.router,
                               home=str(self.tmp))

    def tearDown(self):
        self.storage.close()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _spec(self, goal="g", harness=None, worker=False):
        execution = {"model": None, "after": None, "req_id": None,
                     "project_dir": "/repo", "client_key": None,
                     "quick": None}
        if harness is not None:
            execution["harness"] = harness
        nested = {
            "goal": goal, "title": None,
            "execution": execution,
            "verify": {"cmd": None if worker else "true",
                       "review_cmd": None, "verify_pending": None,
                       "verify_base_exempt": None, "timeout": None},
            "delivery": {"deliverable": None, "target_branch": None}}
        return nested

    def test_create_and_dispatch_route_to_dsh(self):
        spec = self._spec(harness="dsh")
        tid = self.svc.create("disp", "dispatcher", spec)
        t = self.storage.get_task(tid)
        self.assertEqual(t.harness, "dsh")
        self.dsh.created.clear()
        self.svc.dispatch(tid, "disp", "dispatcher")
        self.assertEqual(len(self.dsh.created), 1)
        t = self.storage.get_task(tid)
        self.assertEqual(t.worker_sid, "session-d1")
        self.assertEqual(t.state, "dispatched")
        self.assertEqual(self.oc.created, [])  # opencode 面零触碰

    def test_default_harness_is_opencode(self):
        tid = self.svc.create("disp", "dispatcher", self._spec())
        self.assertEqual(self.storage.get_task(tid).harness, "opencode")
        self.svc.dispatch(tid, "disp", "dispatcher")
        self.assertEqual(len(self.oc.created), 1)  # 路由到 oc
        self.assertEqual(self.dsh.created, [])

    def test_worker_inherits_and_explicit_rejected(self):
        tid = self.svc.create("disp", "dispatcher", self._spec(harness="dsh"))
        self.svc.dispatch(tid, "disp", "dispatcher")
        from agorad.contracts import ContractError
        spec = self._spec(goal="child", harness="opencode", worker=True)
        with self.assertRaises(ContractError) as cm:
            self.svc.create("session-d1", "worker", spec)
        self.assertIn("harness", cm.exception.message)
        child = self.svc.create("session-d1", "worker",
                                self._spec(goal="c2", worker=True))
        self.assertEqual(self.storage.get_task(child).harness, "dsh")


if __name__ == "__main__":
    unittest.main()
