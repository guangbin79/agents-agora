"""agorad.installer v4 判据/服务面体检/安装探针单测（Req: F413）。

夹具全临时目录＋回环假 HTTP 服务（catalog/status 双端点桩），零真机零真
systemctl；探针走真 agora_mcp_v4.py 壳（package 模式同形）。lazy import：
base 无新符号时逐用例红（不炸收集）。
"""
import contextlib
import http.server
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

V3_DOC = {"pid": 1, "port": 1, "started": 1.0, "version": "0", "oc_version": "x",
          "api_version": 3, "storage_version": 3, "backend": "git"}
V3_LINE = "v3 残留：不在原地升级——把目录改名挪开，或把 AGORA_HOME 指到全新目录"


def _v4_doc(port, pid=None):
    return {"backend": "v4", "api_version": 4, "url": f"http://127.0.0.1:{port}",
            "port": port, "pid": os.getpid() if pid is None else pid,
            "version": "1.0.0", "started_at_ms": 1}


class _FakeV4(http.server.BaseHTTPRequestHandler):
    ok = True  # 类级开关：坏信封测试翻转

    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        assert self.path == "/api/v4/catalog", self.path
        self._send({"actions": [{"resource": "system", "action": "status",
                                 "entry": "read", "mutation": False,
                                 "telemetry": False,
                                 "request_schema": {"properties": {},
                                                    "required": []}}]})

    def do_POST(self):
        if self.path == "/api/v4/system/status" and _FakeV4.ok:
            self._send({"ok": True, "result": {"api_version": 4, "health": "ok",
                                               "enforce": {"value": False,
                                                           "source": "default",
                                                           "restart_required": False,
                                                           "version": 0}}})
        else:
            self._send({"ok": False, "error": {"code": "unauthorized",
                                               "message": "bad token"}}, code=401)


class _Server:
    def __enter__(self):
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeV4)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return self.srv.socket.getsockname()[1]

    def __exit__(self, *exc):
        self.srv.shutdown()
        self.srv.server_close()
        return False


def _seed_v4_home(home, port):
    os.makedirs(os.path.join(home, ".agora"))
    with open(os.path.join(home, ".agora", "service.json"), "w") as f:
        json.dump(_v4_doc(port), f)
    with open(os.path.join(home, ".agora", "root.json"), "w") as f:
        json.dump({"version": 1, "principal_id": "p", "session_id": None,
                   "role": "root", "token_file": "credential.token"}, f)
    os.chmod(os.path.join(home, ".agora", "root.json"), 0o600)
    with open(os.path.join(home, "credential.token"), "w") as f:
        f.write("tok-xyz")
    os.chmod(os.path.join(home, "credential.token"), 0o600)


def _write(path, text):
    with open(path, "w") as f:
        f.write(text)


class IsV4ShapeTest(unittest.TestCase):
    """Req: F413 v4 形判据＝恰七键且 backend==v4（与写面/读面同键集）。"""

    def test_matrix(self):
        from agorad.installer import is_v4_service_json
        with _Server() as port:
            self.assertTrue(is_v4_service_json(_v4_doc(port)))
        self.assertFalse(is_v4_service_json(dict(V3_DOC)))
        d = _v4_doc(1)
        d.pop("started_at_ms")
        self.assertFalse(is_v4_service_json(d))
        d = _v4_doc(1)
        d["extra"] = 1
        self.assertFalse(is_v4_service_json(d))
        d = _v4_doc(1)
        d["backend"] = "git"
        self.assertFalse(is_v4_service_json(d))
        self.assertFalse(is_v4_service_json(None))
        self.assertFalse(is_v4_service_json([]))


class ServiceHomeProblemsTest(unittest.TestCase):
    """Req: F413 checkup v4 服务面体检（零副作用）＋v3 单行。"""

    def test_missing_service_json_single_problem(self):
        from agorad.installer import service_home_problems
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            ps = service_home_problems(tmp, user_home=tmp)
            self.assertEqual(len(ps), 1, ps)
            self.assertIn("服务探活", ps[0])

    def test_v3_residue_exactly_one_line(self):
        from agorad.installer import service_home_problems
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            os.makedirs(os.path.join(tmp, ".agora"))
            with open(os.path.join(tmp, ".agora", "service.json"), "w") as f:
                json.dump(V3_DOC, f)
            self.assertEqual(service_home_problems(tmp, user_home=tmp), [V3_LINE])

    def test_v4_dead_daemon_problem_no_probe(self):
        from agorad.installer import service_home_problems
        with _Server() as port, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as user:
            _seed_v4_home(tmp, port)
            doc = _v4_doc(port)
            doc["pid"] = 2 ** 22  # Linux pid_max 上限＝必不存在
            with open(os.path.join(tmp, ".agora", "service.json"), "w") as f:
                json.dump(doc, f)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                ps = service_home_problems(tmp, user_home=user)
            self.assertTrue(any("进程不在" in q for q in ps), ps)
            self.assertEqual(out.getvalue(), "")  # 死 daemon 不探针不报告

    def test_v4_healthy_zero_problems_and_report(self):
        from agorad.installer import service_home_problems
        with _Server() as port, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as user:
            _seed_v4_home(tmp, port)
            os.makedirs(os.path.join(tmp, "bin"))
            _write(os.path.join(tmp, "bin", "agora-checkup.py"), "#")
            os.makedirs(os.path.join(user, ".config", "opencode"))
            with open(os.path.join(user, ".config", "opencode", "opencode.json"), "w") as f:
                json.dump({"mcp": {"agora": {"type": "local", "command": ["x"]}}}, f)
            wants = os.path.join(user, ".config", "systemd", "user", "default.target.wants")
            os.makedirs(wants)
            _write(os.path.join(wants, "agorad.path"), "")
            os.makedirs(os.path.join(user, ".local", "bin"))
            _write(os.path.join(user, ".local", "bin", "agora"), "#")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                ps = service_home_problems(tmp, user_home=user)
            self.assertEqual(ps, [], ps)
            self.assertIn("api_version=4", out.getvalue())
            self.assertIn("enforce=False", out.getvalue())  # 报告 enforce 值（不翻转）

    def test_v4_root_json_loose_perms_problem(self):
        from agorad.installer import service_home_problems
        with _Server() as port, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as user:
            _seed_v4_home(tmp, port)
            os.chmod(os.path.join(tmp, ".agora", "root.json"), 0o644)
            ps = service_home_problems(tmp, user_home=user)
            self.assertTrue(any("0600" in q for q in ps), ps)

    def test_v4_missing_optional_payloads_reported(self):
        from agorad.installer import service_home_problems
        with _Server() as port, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as user:
            _seed_v4_home(tmp, port)
            ps = service_home_problems(tmp, user_home=user)
            self.assertTrue(any("可选载荷缺失" in q for q in ps), ps)

    def test_v4_bad_type_fields_no_crash(self):
        # 评审环 R1（B-F1/C-W1）：pid/port 坏形＝死类问题行，体检不崩
        from agorad.installer import service_home_problems
        with _Server() as port, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as user:
            _seed_v4_home(tmp, port)
            for bad in ({"pid": None}, {"port": "x"}, {"pid": 2 ** 70}):
                doc = _v4_doc(port)
                doc.update(bad)
                with open(os.path.join(tmp, ".agora", "service.json"), "w") as f:
                    json.dump(doc, f)
                ps = service_home_problems(tmp, user_home=user)
                self.assertTrue(any("进程不在" in q for q in ps), (bad, ps))

    def test_v4_non_dict_root_json_no_crash(self):
        # 评审环 R1（B-F2）：root.json 合法 JSON 非对象 → 问题行不 AttributeError
        from agorad.installer import service_home_problems
        with _Server() as port, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as user:
            _seed_v4_home(tmp, port)
            with open(os.path.join(tmp, ".agora", "root.json"), "w") as f:
                json.dump([1], f)
            ps = service_home_problems(tmp, user_home=user)
            self.assertTrue(any("非法 descriptor" in q for q in ps), ps)

    def test_v4_non_dict_opencode_json_no_crash(self):
        # 评审环 R1（B-F2）：opencode.json 顶层/mcp 非对象 → 问题行不崩
        from agorad.installer import service_home_problems
        with _Server() as port, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as user:
            _seed_v4_home(tmp, port)
            os.makedirs(os.path.join(user, ".config", "opencode"))
            for bad in ("[1]", '{"mcp": []}'):
                with open(os.path.join(user, ".config", "opencode",
                                       "opencode.json"), "w") as f:
                    f.write(bad)
                ps = service_home_problems(tmp, user_home=user)
                self.assertTrue(any("MCP 注册缺失" in q for q in ps), (bad, ps))

    def test_v4_suspect_token_file_skips_probe(self):
        # 评审环 R1（C-W2）：token_file 绝对路径/FIFO → 跳过读牌出问题行，不挂死
        from agorad.installer import service_home_problems
        with _Server() as port, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp, \
                tempfile.TemporaryDirectory(dir="/tmp/opencode") as user:
            _seed_v4_home(tmp, port)
            rj = os.path.join(tmp, ".agora", "root.json")
            with open(rj) as f:
                d = json.load(f)
            d["token_file"] = "/etc/passwd"  # 绝对路径视同非法
            with open(rj, "w") as f:
                json.dump(d, f)
            os.chmod(rj, 0o600)
            ps = service_home_problems(tmp, user_home=user)
            self.assertTrue(any("token_file" in q for q in ps), ps)
            d["token_file"] = "fifo.token"
            with open(rj, "w") as f:
                json.dump(d, f)
            os.chmod(rj, 0o600)
            os.mkfifo(os.path.join(tmp, "fifo.token"))
            ps = service_home_problems(tmp, user_home=user)  # 不挂死即过
            self.assertTrue(any("credential.token 非普通文件" in q for q in ps), ps)


class ProbeShellV4Test(unittest.TestCase):
    """Req: F413 安装探针：真 v4 壳＋假服务端；牌只进 stdin 不进 argv。"""

    def setUp(self):
        os.environ.pop("AGORAD_URL", None)
        os.environ.pop("AGORA_MCP_V4_NO_COLD_START", None)

    def test_probe_ok_real_shell(self):
        from agorad.installer import probe_shell_v4
        with _Server() as port:
            home = tempfile.mkdtemp(dir="/tmp/opencode")
            _seed_v4_home(home, port)
            rc = probe_shell_v4(home, [sys.executable,
                                       os.path.join(REPO, "agora_mcp_v4.py")])
        self.assertEqual(rc, 0)

    def test_probe_rejects_bad_envelope(self):
        from agorad.installer import probe_shell_v4
        _FakeV4.ok = False
        try:
            with _Server() as port:
                home = tempfile.mkdtemp(dir="/tmp/opencode")
                _seed_v4_home(home, port)
                rc = probe_shell_v4(home, [sys.executable,
                                           os.path.join(REPO, "agora_mcp_v4.py")])
        finally:
            _FakeV4.ok = True
        self.assertEqual(rc, 1)

    def test_probe_token_stdin_only(self):
        import agorad.installer as inst
        from agorad.installer import probe_shell_v4
        captured = {}
        real = subprocess.run

        def spy(cmd, **kw):
            captured["cmd"], captured["input"] = list(cmd), kw.get("input", "")
            return real(cmd, **kw)

        inst.subprocess.run = spy
        try:
            with _Server() as port:
                home = tempfile.mkdtemp(dir="/tmp/opencode")
                _seed_v4_home(home, port)
                self.assertEqual(probe_shell_v4(
                    home, [sys.executable, os.path.join(REPO, "agora_mcp_v4.py")]), 0)
        finally:
            inst.subprocess.run = real
        self.assertIn("tok-xyz", captured["input"])  # 帧经 stdin
        self.assertNotIn("tok-xyz", " ".join(captured["cmd"]))  # 不进 argv


if __name__ == "__main__":
    unittest.main()
