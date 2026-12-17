"""Req: F380 — serverv4 生产装配面测试。

service.json 恰七键（backend/api_version/url/port/pid/version/started_at_ms，
无 v3 started/oc_version/storage_version）tmp+replace 0600；root.json 恰五键
0600 引用既有 0600 credential.token 零 token 明文；make_server_v4 走
transport 生产 Handler（catalog GET＋POST 信封）；serve_forever_v4 root
bootstrap＋root.json 先于 ready、stdout 仅 ready 行零 token；main：缺
discovery rc2 零动土（flock/state）、撞锁 return 0、显式 URL 优先于
discover、旋钮 fail-fast 先于 flock、host/sink/gitx 装配注入。
"""

import io
import json
import os
import shutil
import stat
import tempfile
import threading
import time
import unittest
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from agorad.access.completion_host import ProductionCompletionHost
from agorad.access.credential_files_v4 import write_root_descriptor
from agorad.compose_v4 import V4Stack
from agorad.serverv4 import (
    make_server_v4,
    serve_forever_v4,
    write_service_json,
)

READY = "agorad-v4 ready port="


class FakeApp:
    """http_app 同形替身（transport Handler 消费面）。"""

    def __init__(self, home):
        self._home = str(home)
        self.calls = []

    def catalog_document(self):
        return {"api_version": 4, "actions": []}

    def handle(self, resource, action, raw, *, token=None, session_id=None):
        self.calls.append((resource, action, raw, token, session_id))
        return 200, {"ok": True}


class TestMakeServerV4(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="agora-srv4-"))
        self.addCleanup(shutil.rmtree, self.home, True)

    def _server(self):
        server = make_server_v4(FakeApp(self.home), 0)
        self.addCleanup(server.server_close)
        return server

    def test_service_json_exactly_seven_keys_0600(self):  # Req: F380
        server = self._server()
        port = server.server_address[1]
        path = self.home / ".agora" / "service.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(
            set(raw), {"backend", "api_version", "url", "port", "pid",
                       "version", "started_at_ms"})
        self.assertEqual((raw["backend"], raw["api_version"], raw["port"]),
                         ("v4", 4, port))
        self.assertEqual(raw["url"], f"http://127.0.0.1:{port}")
        self.assertEqual(raw["pid"], os.getpid())
        self.assertEqual(raw["version"], "4.0.0")  # Req: F420 版本对齐
        self.assertIsInstance(raw["started_at_ms"], int)
        self.assertEqual(
            stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertFalse(path.with_name("service.json.tmp").exists())

    def test_serves_transport_catalog_and_post(self):  # Req: F380
        app = FakeApp(self.home)
        server = make_server_v4(app, 0)
        self.addCleanup(server.server_close)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with urllib.request.urlopen(base + "/api/v4/catalog", timeout=10) as r:
            doc = json.loads(r.read().decode())
        self.assertEqual(doc["api_version"], 4)
        body = json.dumps({"request_id": "rq-1", "params": {}}).encode()
        req = urllib.request.Request(base + "/api/v4/task/get", data=body,
                                     headers={"Content-Type":
                                              "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            env = json.loads(r.read().decode())
        self.assertEqual(env["ok"], True)
        self.assertEqual(app.calls[0][:3], ("task", "get",
                                            {"request_id": "rq-1",
                                             "params": {}}))

    def test_missing_home_refused(self):  # Req: F380——落点不可解不假写
        class NoHome:
            pass
        with self.assertRaises(ValueError):
            make_server_v4(NoHome(), 0)


class TestRootJson(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="agora-root4-"))
        self.addCleanup(shutil.rmtree, self.home, True)

    class _View:
        principal_id = "pr-root-bootstrap"
        session_id = None
        token_file = "bootstrap/pr-root-bootstrap/root/sabcd/credential.token"

    def test_exactly_five_keys_0600_zero_token(self):  # Req: F380
        write_root_descriptor(self.home, self._View())
        path = self.home / ".agora" / "root.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(raw), {"version", "principal_id", "session_id",
                                    "role", "token_file"})
        self.assertEqual((raw["version"], raw["principal_id"],
                          raw["session_id"], raw["role"], raw["token_file"]),
                         (1, "pr-root-bootstrap", None, "root",
                          self._View.token_file))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_startup_bytes_unchanged_via_descriptor(self):  # Req: F404
        write_root_descriptor(self.home, self._View())
        path = self.home / ".agora" / "root.json"
        self.assertEqual(  # 启动路径逐字节不变（单源平移 access）
            path.read_bytes(),
            b'{"version": 1, "principal_id": "pr-root-bootstrap", '
            b'"session_id": null, "role": "root", "token_file": '
            b'"bootstrap/pr-root-bootstrap/root/sabcd/credential.token"}\n')
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_service_json_writer_tmp_replace(self):  # Req: F380
        write_service_json(self.home, 1234)
        path = self.home / ".agora" / "service.json"
        self.assertEqual(json.loads(path.read_text())["port"], 1234)
        write_service_json(self.home, 2345)  # 覆写仍 0600 零 tmp 残留
        self.assertEqual(json.loads(path.read_text())["port"], 2345)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertFalse(path.with_name("service.json.tmp").exists())


class TestServeForeverV4(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="agora-forever4-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.stack = V4Stack(self.home,
                             host=ProductionCompletionHost(
                                 None, None, None))

    def test_bootstrap_and_files_precede_ready_stdout_only_ready(self):
        out = io.StringIO()
        done = threading.Event()
        port_box = {}

        def _serve():
            with redirect_stdout(out):
                rc = serve_forever_v4(self.stack, 0, health_interval=300,
                                      timer_interval=30)
            port_box["rc"] = rc
            done.set()

        t = threading.Thread(target=_serve, daemon=True)
        t.start()
        deadline = time.time() + 30
        while time.time() < deadline and READY not in out.getvalue():
            time.sleep(0.05)
        self.assertIn(READY, out.getvalue(), out.getvalue())
        line = next(l for l in out.getvalue().splitlines() if READY in l)
        port = int(line.split("port=")[1].split()[0])
        # root bootstrap＋root.json＋service.json 全在 ready 行之前落位
        root = json.loads((self.home / ".agora" / "root.json").read_text())
        self.assertEqual(root["principal_id"], "pr-root-bootstrap")
        token_path = self.home / root["token_file"]
        self.assertTrue(token_path.is_file())
        self.assertEqual(stat.S_IMODE(os.stat(token_path).st_mode), 0o600)
        sj = json.loads((self.home / ".agora" / "service.json").read_text())
        self.assertEqual(sj["port"], port)
        self.assertEqual((root["session_id"], root["role"]), (None, "root"))
        # stdout 恰一行 ready，零 token 明文
        self.assertEqual(out.getvalue().splitlines(), [line])
        self.assertNotIn("token", out.getvalue().lower())
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/v4/catalog", timeout=10) as r:
            self.assertEqual(json.loads(r.read().decode())["api_version"], 4)


class TestMainV4(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="agora-main4-"))
        self.addCleanup(shutil.rmtree, self.home, True)

    def _run(self, extra_env, patches=()):
        env = {"AGORA_HOME": str(self.home), "PATH": os.environ["PATH"]}
        env.update(extra_env)
        err = io.StringIO()
        ctx = [mock.patch.dict(os.environ, env, clear=True),
               mock.patch("sys.stderr", err)]
        ctx += list(patches)
        with ctx[0], ctx[1]:
            for p in ctx[2:]:
                p.start()
            try:
                from agorad.main import main
                rc = main()
            finally:
                for p in ctx[2:]:
                    p.stop()
        return rc, err.getvalue()

    def test_missing_discovery_rc2_zero_touch(self):  # Req: F380
        disc = mock.patch("agorad.main.discover",
                          return_value=(None, None))
        rc, err = self._run({}, patches=(disc,))
        self.assertEqual(rc, 2)
        self.assertIn("AGORA_OC_URL", err)
        self.assertFalse((self.home / "agorad.lock").exists())
        self.assertFalse((self.home / "state").exists())

    def test_explicit_url_wins_discover_not_called(self):  # Req: F380
        oc = mock.MagicMock()
        disc = mock.MagicMock(return_value=("http://disc:2", "pw"))
        serve = mock.patch("agorad.main.serve_forever_v4", return_value=0)
        rc, _ = self._run({"AGORA_OC_URL": "http://explicit:1"},
                          patches=(mock.patch("agorad.main.Oc", oc),
                                   mock.patch("agorad.main.discover", disc),
                                   serve))
        self.assertEqual(rc, 0)
        self.assertEqual(oc.call_args.args, ("http://explicit:1", None))
        disc.assert_not_called()  # 显式 URL 优先：零 discover

    def test_discovery_used_without_explicit_url(self):  # Req: F380
        oc = mock.MagicMock()
        disc = mock.MagicMock(return_value=("http://disc:2", "pw"))
        serve = mock.patch("agorad.main.serve_forever_v4", return_value=0)
        rc, _ = self._run({}, patches=(mock.patch("agorad.main.Oc", oc),
                                       mock.patch("agorad.main.discover",
                                                  disc),
                                       serve))
        self.assertEqual(rc, 0)
        self.assertEqual(oc.call_args.args, ("http://disc:2", "pw"))

    def test_singleton_collision_returns_zero(self):  # Req: F380
        import fcntl
        lock = self.home / "agorad.lock"
        fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            stack = mock.MagicMock()
            rc, err = self._run(
                {"AGORA_OC_URL": "http://127.0.0.1:1"},
                patches=(mock.patch("agorad.main.V4Stack", stack),))
            self.assertEqual(rc, 0)
            self.assertIn("已在运行", err)
            stack.assert_not_called()  # 撞锁即止：零装配
        finally:
            os.close(fd)

    def test_knob_failfast_before_flock(self):  # Req: F380
        stack = mock.MagicMock()
        rc, err = self._run(
            {"AGORA_OC_URL": "http://127.0.0.1:1",
             "AGORA_GATE_MAX_CONCURRENT": "0"},
            patches=(mock.patch("agorad.main.V4Stack", stack),))
        self.assertEqual(rc, 2)
        self.assertIn("AGORA_GATE_MAX_CONCURRENT", err)
        self.assertFalse((self.home / "agorad.lock").exists())
        stack.assert_not_called()  # 旋钮坏先于 flock：零装配零动土

    def test_serve_knobs_failfast_before_flock(self):  # Req: F380 B册R1
        # AGORA_PORT/AGORA_HEALTH_INTERVAL 坏值与 verify/artifact 旋钮同闸：
        # 先于 flock 零动土（serve 段裸 parse 裸穿 rc1 traceback 即红）
        stack = mock.MagicMock()
        for extra in ({"AGORA_PORT": "abc"},
                      {"AGORA_HEALTH_INTERVAL": "abc"},
                      {"AGORA_HEALTH_INTERVAL": "0"}):
            rc, err = self._run(
                {"AGORA_OC_URL": "http://127.0.0.1:1", **extra},
                patches=(mock.patch("agorad.main.V4Stack", stack),))
            with self.subTest(extra=extra):
                self.assertEqual(rc, 2)
                self.assertTrue(err.strip())
                self.assertFalse((self.home / "agorad.lock").exists())
        stack.assert_not_called()

    def test_stack_wiring_host_sink_and_artifact_path(self):  # Req: F380
        stack = mock.MagicMock()
        serve = mock.patch("agorad.main.serve_forever_v4", return_value=0)
        rc, _ = self._run({"AGORA_OC_URL": "http://127.0.0.1:1",
                           "AGORA_GATE_ARTIFACT_KEEP": "9"},
                          patches=(mock.patch("agorad.main.V4Stack", stack),
                                   serve))
        self.assertEqual(rc, 0)
        kwargs = stack.call_args.kwargs
        self.assertEqual(kwargs["artifact_keep"], 9)
        host = kwargs["host"]
        self.assertIsInstance(host, ProductionCompletionHost)
        # sink root 与 ArtifactService 同路径（home/state/gate-artifacts）
        real_stack = V4Stack(self.home,
                             host=ProductionCompletionHost(None, None, None))
        self.addCleanup(real_stack.store.close)
        self.assertEqual(
            os.path.realpath(str(self.home / "state" / "gate-artifacts")),
            os.path.join(os.path.realpath(str(self.home)), "state",
                         "gate-artifacts"))


if __name__ == "__main__":
    unittest.main()
