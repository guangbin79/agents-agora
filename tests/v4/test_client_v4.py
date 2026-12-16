"""Req: F381 — client_v4 纯 stdlib 客户端与读模型组合测试。

discover 指针链（AGORA_HOME env > ~/.agora-home 首行 > ~/.agents-agora-plaza，
main.resolve_home 本地几行复刻——漂移靠夹具钉住）＋service.json 恰七键
backend=="v4"／root.json 恰五键形状闸零 v3 回退；真生产路径＝临时 home＋
V4Stack(host=ProductionCompletionHost(None,None,None))＋serve_forever_v4
0 号口线程（照 test_server_v4.py:144-176），discover(home) 走真 F380 工件；
call canonical 信封/Bearer 恒发/session 条件头/4xx·5xx 失败信封、
all_pages 重复 token raise／None 终止/int token 单页边界、board 恰一次
调用＋跨页 summary 恒同、briefing/doctor 镜像键集与 (-age_seconds,id) 排序、
ledger head 前后相等（零写）、token 不入异常文本与 stdout。
"""

import http.server
import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agorad.access.completion_host import ProductionCompletionHost
from agorad.access.credential_files_v4 import write_root_descriptor
from agorad.client_v4 import ClientV4, ClientV4Error, discover
from agorad.compose_v4 import V4Stack
from agorad.serverv4 import serve_forever_v4, write_service_json

READY = "agorad-v4 ready port="

_TOKEN = "tk-fixture-secret"


class _View:
    """write_root_descriptor 的替身（session_id 恒 None＝生产形）。"""

    principal_id = "pr-root-bootstrap"
    session_id = None
    token_file = "bootstrap/credential.token"


def _fabricate(home, port=4711):
    """真 serverv4 写入器摆 F380 工件（discover-only 用例，零进程零账本）。
    write_root_descriptor 恒 session_id=None（root descriptor 生产形）。"""
    write_service_json(home, port)
    write_root_descriptor(home, _View)
    path = home / _View.token_file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_TOKEN, encoding="utf-8")
    return path


def _v3_service_json(home):
    """v3 形状 service.json（恰八键 backend="sqlite"——serverv3 同形）。"""
    path = home / ".agora" / "service.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "pid": 1, "port": 1, "started": 1.0, "version": "1",
        "oc_version": "1", "api_version": 3, "storage_version": 3,
        "backend": "sqlite"}), encoding="utf-8")


class TestDiscoverPointerChain(unittest.TestCase):
    """指针链发现：HOME 沙箱＋AGORA_HOME 摘除——禁触真 ~/.agora-home。"""

    def setUp(self):
        self.sandbox = Path(tempfile.mkdtemp(prefix="agora-cli-ptr-"))
        self.addCleanup(shutil.rmtree, self.sandbox, True)
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.sandbox)},
                                  clear=True)  # 沙箱即摘 AGORA_HOME
        patcher.start()
        self.addCleanup(patcher.stop)

    def _home(self, name, port):
        home = self.sandbox / name
        home.mkdir()
        _fabricate(home, port)
        return home

    def test_env_over_pointer_over_default(self):  # Req: F381
        h_env = self._home("h-env", 4100)
        h_ptr = self._home("h-ptr", 4200)
        (self.sandbox / ".agora-home").write_text(f"{h_ptr}\n垃圾第二行",
                                                  encoding="utf-8")
        os.environ["AGORA_HOME"] = str(h_env)
        self.assertEqual(discover()["base_url"], "http://127.0.0.1:4100")
        del os.environ["AGORA_HOME"]  # 指针层（首行取 home，余行不内嵌）
        self.assertEqual(discover()["base_url"], "http://127.0.0.1:4200")
        (self.sandbox / ".agora-home").unlink()  # 缺省层
        h_def = self.sandbox / ".agents-agora-plaza"
        h_def.mkdir()
        _fabricate(h_def, 4300)
        self.assertEqual(discover()["base_url"], "http://127.0.0.1:4300")

    def test_explicit_home_overrides_env(self):  # Req: F381
        h_env = self._home("h-env", 4100)
        h_exp = self._home("h-explicit", 4400)
        os.environ["AGORA_HOME"] = str(h_env)
        self.assertEqual(discover(home=h_exp)["base_url"],
                         "http://127.0.0.1:4400")

    def test_discover_picks_refreshed_descriptor(self):  # Req: F404
        home = self._home("h-rot", 4900)
        new_rel = "bootstrap/pr-root-bootstrap/root/srot/credential.token"
        (home / new_rel).parent.mkdir(parents=True, exist_ok=True)
        (home / new_rel).write_text("tk-new-after-rotate", encoding="utf-8")
        os.chmod(home / new_rel, 0o600)
        write_root_descriptor(home, SimpleNamespace(  # 轮换同款原子重写
            principal_id="pr-root-bootstrap", token_file=new_rel))
        disc = discover(home=home)  # 轮换后即取新牌（_fabricate 是旧牌）
        self.assertEqual(disc["token"], "tk-new-after-rotate")
        self.assertIsNone(disc["session_id"])

    def test_service_json_gate_names_file(self):  # Req: F381
        home = self.sandbox / "h-gate"
        home.mkdir()
        with self.assertRaises(ValueError) as cm:  # 缺失
            discover(home=home)
        self.assertIn(str(home / ".agora" / "service.json"), str(cm.exception))
        _v3_service_json(home)
        with self.assertRaises(ValueError) as cm:  # v3 形状（八键 sqlite）
            discover(home=home)
        self.assertIn("service.json", str(cm.exception))
        path = home / ".agora" / "service.json"
        path.write_text(json.dumps(
            {"backend": "v3", "api_version": 4, "url": "u", "port": 1,
             "pid": 1, "version": "1", "started_at_ms": 1}), encoding="utf-8")
        with self.assertRaises(ValueError) as cm:  # 七键但 backend 非 v4
            discover(home=home)
        self.assertIn("service.json", str(cm.exception))

    def test_root_json_gate_no_v3_fallback(self):  # Req: F381
        home = self.sandbox / "h-root"
        home.mkdir()
        write_service_json(home, 4500)
        (home / ".agora" / "root.json").write_text(json.dumps(
            {"version": 1, "principal_id": "pr-x", "session_id": None,
             "role": "root"}),  # v3 时代四键——token 在 root.token
            encoding="utf-8")
        (home / ".agora" / "root.token").write_text("tk-v3-legacy",
                                                    encoding="utf-8")
        with self.assertRaises(ValueError) as cm:
            discover(home=home)
        self.assertIn("root.json", str(cm.exception))  # 零 v3 root.token 回退
        self.assertNotIn("tk-v3-legacy", str(cm.exception))
        (home / ".agora" / "root.json").write_text(json.dumps(
            {"version": 1, "principal_id": "pr-x", "session_id": None,
             "role": "root", "token_file": "bootstrap/absent.token"}),
            encoding="utf-8")
        with self.assertRaises(ValueError) as cm:  # token 文件缺席点名
            discover(home=home)
        self.assertIn("bootstrap/absent.token", str(cm.exception))
        for bad in ("/etc/hostname", "a/../../etc/hostname",
                    "bootstrap\\win.path", "./rel.token"):
            (home / ".agora" / "root.json").write_text(json.dumps(
                {"version": 1, "principal_id": "pr-x", "session_id": None,
                 "role": "root", "token_file": bad}), encoding="utf-8")
            with self.assertRaises(ValueError) as cm:  # F321 同款禁用段闸
                discover(home=home)  #（评审环 R1 C1：绝对/..段拒）
            self.assertIn("root.json", str(cm.exception))

    def test_token_trailing_whitespace_stripped(self):  # Req: F381 评审环R1 C2
        home = self.sandbox / "h-ws"
        home.mkdir()
        _fabricate(home, 4700)
        (home / _View.token_file).write_text(_TOKEN + "\r\n",
                                             encoding="utf-8")
        self.assertEqual(discover(home=home)["token"], _TOKEN)  # strip 后合法
        (home / _View.token_file).write_text("tk-se\ncret\n",
                                             encoding="utf-8")  # R2 C1
        with self.assertRaises(ValueError) as cm:  # 内嵌换行 fail-closed
            discover(home=home)  # （防 Bearer 头病→token 入异常文本）
        self.assertIn("token", str(cm.exception))

    def test_session_id_passthrough_and_home_relative_token(self):  # Req: F381
        home = self.sandbox / "h-sess"
        home.mkdir()
        _fabricate(home, 4600)
        root_path = home / ".agora" / "root.json"
        root = json.loads(root_path.read_text(encoding="utf-8"))
        root["session_id"] = "sess-42"  # dispatcher descriptor 形（root 恒 None）
        root_path.write_text(json.dumps(root), encoding="utf-8")
        disc = discover(home=home)
        self.assertEqual(
            (disc["base_url"], disc["token"], disc["session_id"]),
            ("http://127.0.0.1:4600", _TOKEN, "sess-42"))
        self.assertFalse(disc["token"].startswith(".agora"))


_CAPTURED = []  # 线级捕获盒（模块级替身状态，setUp 清）


class _CaptureHandler(http.server.BaseHTTPRequestHandler):
    """线级信封捕获替身（恒 200 成功信封——头/体观察专用）。"""

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        _CAPTURED.append(
            {"headers": {k.lower(): v for k, v in self.headers.items()},
             "body": body})
        if self.path.endswith("/boom-scalar"):  # JSON 非 dict 失败体
            status, raw = 503, "null"
        elif self.path.endswith("/boom-errstr"):  # error 键非 dict
            status, raw = 503, json.dumps({"error": "plain-str",
                                           "meta": None})
        elif self.path.endswith("/boom-etl"):  # F397 M1：错误体读断（500＋谎报）
            self.send_response(500)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"x" * 10)  # e.read() 半途 EOF→IncompleteRead
            self.close_connection = True
            return
        elif self.path.endswith("/boom-details"):  # F397 L2：details 携带体
            status, raw = 500, json.dumps(
                {"ok": False,
                 "error": {"code": "invalid_argument",
                           "message": "boom-details",
                           "details": {"field": "task_id"}},
                 "meta": {"request_id": "rq-details", "replayed": False}})
        elif self.path.endswith("/boom-truncate"):  # Content-Length 谎报短读
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"x" * 10)  # 提前 EOF→IncompleteRead（非 OSError）
            self.close_connection = True
            return
        else:
            status, raw = 200, json.dumps(
                {"ok": True, "result": {"echo": True},
                 "meta": {"request_id": body.get("request_id"),
                          "replayed": False}})
        payload = raw.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # 测试静默
        pass


class TestWireEnvelope(unittest.TestCase):
    """线级面：Bearer 恒发、session 条件头、canonical 信封键与 id 缺省。"""

    def setUp(self):
        _CAPTURED.clear()
        self.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), _CaptureHandler)
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()
        self.addCleanup(self.server.server_close)  # LIFO＝先 shutdown 后 close
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def test_bearer_always_session_header_conditional(self):  # Req: F381
        client = ClientV4(self.base, "tk-wire", session_id=None)
        client.call("task", "list", {})
        client.call("task", "list", {}, token="tk-override")  # 覆写
        client.call("task", "list", {}, session_id="sid-override")  # 覆写
        headers = [r["headers"] for r in _CAPTURED]
        self.assertEqual(headers[0]["authorization"], "Bearer tk-wire")
        self.assertNotIn("x-agora-session-id", headers[0])
        self.assertEqual(headers[1]["authorization"], "Bearer tk-override")
        self.assertEqual(headers[2]["x-agora-session-id"], "sid-override")
        inst = ClientV4(self.base, "tk-wire", session_id="sid-9")
        inst.call("task", "list", {})
        self.assertEqual(
            _CAPTURED[3]["headers"]["x-agora-session-id"],
            "sid-9")

    def test_canonical_envelope_and_operation_fallback(self):  # Req: F381
        client = ClientV4(self.base, "tk-wire")
        client.call("task", "create", {"goal": "g"})
        body = _CAPTURED[-1]["body"]
        self.assertEqual(set(body),
                         {"request_id", "operation_id", "params"})
        self.assertEqual(body["operation_id"], body["request_id"])  # 缺省回退
        self.assertEqual(body["params"], {"goal": "g"})
        client.call("task", "create", {"goal": "g"}, request_id="rq-x",
                    operation_id="op-y")
        body = _CAPTURED[-1]["body"]
        self.assertEqual((body["request_id"], body["operation_id"]),
                         ("rq-x", "op-y"))

    def test_non_envelope_bodies_degrade_not_attributeerror(self):  # Req: F381
        client = ClientV4(self.base, "tk-wire")  # 评审环 R1（A-F1/ocr/B-F2）
        for path in ("task", "boom-scalar"), ("task", "boom-errstr"):
            with self.assertRaises(ClientV4Error) as cm:
                client.call(*path)
            self.assertEqual((cm.exception.status, cm.exception.code),
                             (503, "http-503"))

    def test_connection_refused_wrapped_client_v4_error(self):  # Req: F381
        client = ClientV4("http://127.0.0.1:1", "tk-dead")  # 评审环 R1 B-F1
        with self.assertRaises(ClientV4Error) as cm:  # 端口 1 拒连（本机 RST）
            client.call("task", "list", {})
        self.assertEqual((cm.exception.status, cm.exception.code,
                          cm.exception.request_id),
                         (None, "unreachable", None))
        self.assertNotIn("tk-dead", str(cm.exception))  # 异常文本零 token

    def test_truncated_body_wrapped_client_v4_error(self):  # Req: F381 R2-F1
        client = ClientV4(self.base, "tk-wire")  # 读断 EOF 形收口
        with self.assertRaises(ClientV4Error) as cm:
            client.call("task", "boom-truncate", {})
        self.assertEqual((cm.exception.status, cm.exception.code),
                         (None, "unreachable"))

    def test_truncated_error_body_degrades_http_placeholder(self):  # Req: F397
        client = ClientV4(self.base, "tk-wire")  # M1：错误体读断≠unreachable
        with self.assertRaises(ClientV4Error) as cm:  #（HTTP 状态已知，占位）
            client.call("task", "boom-etl", {})
        e = cm.exception
        self.assertEqual((e.status, e.code, e.request_id, e.details),
                         (500, "http-500", None, None))
        self.assertEqual(e.message, "Internal Server Error")  # reason 口径

    def test_failure_envelope_details_preserved(self):  # Req: F397
        client = ClientV4(self.base, "tk-wire")  # L2：error.details 原样保留
        with self.assertRaises(ClientV4Error) as cm:
            client.call("task", "boom-details", {})
        e = cm.exception
        self.assertEqual(e.details, {"field": "task_id"})
        self.assertEqual((e.code, e.message, e.request_id),
                         ("invalid_argument", "boom-details", "rq-details"))


class TestClientV4RealStack(unittest.TestCase):
    """真生产路径夹具（照 test_server_v4.py:144-176）：真 F380 工件＋真账本。"""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="agora-cli4-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.stack = V4Stack(self.home, host=ProductionCompletionHost(
            None, None, None))
        out = io.StringIO()
        box = {}
        orig = serve_forever_v4.__globals__["make_server_v4"]

        def _spy(app, port=0):
            box["server"] = orig(app, port)  # 捕获内部 server 供干净收口
            return box["server"]

        patcher = mock.patch("agorad.serverv4.make_server_v4", _spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        box["error"] = None

        def _serve():
            try:  # 线程死因入盒（READY 前死≠空转 30s 无诊断）
                with redirect_stdout(out):
                    serve_forever_v4(self.stack, 0, health_interval=300,
                                     timer_interval=30)
            except BaseException as e:  # noqa: BLE001 ——夹具诊断面
                box["error"] = e

        thread = threading.Thread(target=_serve, daemon=True)
        thread.start()

        def _cleanup():  # 断言失败路径也收口（先注册先保底）
            server = box.get("server")
            if server is not None:
                server.shutdown()  # serve_forever 退出→finally 收 server/store
            thread.join(timeout=10)
            self.stack.store.close()  # 幂等 no-op——goal 钦定显式收口
        self.addCleanup(_cleanup)
        deadline = time.time() + 30
        while (time.time() < deadline and READY not in out.getvalue()
               and thread.is_alive()):
            time.sleep(0.05)
        line = next((l for l in out.getvalue().splitlines() if READY in l),
                    None)
        self.assertIsNotNone(line, f"serve 线程未就绪/夭折: {box['error']!r} "
                                   f"{out.getvalue()!r}")
        self.port = int(line.split("port=")[1].split()[0])
        self.client = ClientV4(**discover(self.home))

    def _mk_tasks(self, n):
        for i in range(n):
            self.client.call("task", "create",
                             {"goal": f"g{i}", "title": f"t{i}"},
                             request_id=f"rq-seed-{i}")

    def test_discover_reads_real_f380_artifacts(self):  # Req: F381
        root = json.loads((self.home / ".agora" / "root.json").read_text())
        self.assertEqual(
            set(root), {"version", "principal_id", "session_id", "role",
                        "token_file"})
        self.assertFalse(root["token_file"].startswith(".agora"))
        self.assertTrue((self.home / root["token_file"]).is_file())
        disc = discover(self.home)
        self.assertEqual(disc["base_url"], f"http://127.0.0.1:{self.port}")
        self.assertEqual(disc["session_id"], None)
        self.assertEqual(disc["token"],
                         (self.home / root["token_file"]).read_text())
        self.assertTrue(self.client.call("system", "status", {})["ok"])

    def test_request_operation_id_echo_and_replay_fallback(self):  # Req: F381
        r1 = self.client.call("task", "create", {"goal": "g"},
                              request_id="rq-echo-1")
        self.assertEqual((r1["ok"], r1["meta"]["request_id"]),
                         (True, "rq-echo-1"))
        # op 缺省回退 request_id：同 request_id 重发＝同 operation 重放
        # （首执行结果原样回，零新任务——传输面 meta.replayed 恒 False）
        r2 = self.client.call("task", "create", {"goal": "g"},
                              request_id="rq-echo-1")
        self.assertEqual(r2["result"]["id"], r1["result"]["id"])
        self.assertEqual(r2["meta"]["replayed"], False)  # 信封形状自检
        self.assertEqual(len(self.client.all_pages("task", "list", {})), 1)
        r3 = self.client.call("task", "create", {"goal": "g2"},
                              request_id="rq-echo-2",
                              operation_id="op-explicit-1")
        r4 = self.client.call("task", "create", {"goal": "g2"},
                              request_id="rq-echo-3",
                              operation_id="op-explicit-1")
        self.assertEqual(r4["result"]["id"], r3["result"]["id"])  # 显式 op 主导
        r5 = self.client.call("task", "create", {"goal": "g2"},
                              request_id="rq-echo-2",
                              operation_id="op-explicit-2")
        self.assertNotEqual(r5["result"]["id"], r3["result"]["id"])  # 异 op 不撞

    def test_failure_envelopes_4xx_5xx(self):  # Req: F381
        token = discover(self.home)["token"]
        with self.assertRaises(ClientV4Error) as cm:
            self.client.call("task", "get", {}, request_id="rq-4xx")
        err = cm.exception
        self.assertEqual((err.status, err.code, err.request_id),
                         (400, "invalid_argument", "rq-4xx"))
        self.assertIn("task_id", err.message)
        self.assertNotIn(token, str(err))  # 异常文本零 token
        with (mock.patch.object(self.stack.tasks, "list",
                                side_effect=RuntimeError("boom-5xx")),
              self.assertRaises(ClientV4Error) as cm):
            self.client.call("task", "list", {}, request_id="rq-5xx")
        err = cm.exception
        self.assertEqual((err.status, err.code, err.message, err.request_id),
                         (500, "internal", "boom-5xx", "rq-5xx"))
        self.assertNotIn(token, str(err))

    def test_all_pages_none_terminate_and_guards(self):  # Req: F381
        self._mk_tasks(25)  # 默认 limit=20 → 两页
        items = self.client.all_pages("task", "list", {})
        self.assertEqual(len(items), 25)
        self.assertEqual(len({i["id"] for i in items}), 25)  # 无重复无截断
        self.assertEqual(self.client.all_pages(
            "timer", "list", {"overdue": True}), [])  # 空面单页 None 终止
        pages = iter([{"result": {"items": [1],
                                  "next_page_token": "dup"}},
                      {"result": {"items": [2],
                                  "next_page_token": "dup"}}])
        client = ClientV4("http://127.0.0.1:1", "tk")
        client.call = lambda *a, **k: next(pages)  # 替身：重复 token
        with self.assertRaises(ValueError) as cm:
            client.all_pages("task", "list")
        self.assertIn("重复", str(cm.exception))
        pages = iter([{"result": {"items": [1], "next_page_token": 3}}])
        client.call = lambda *a, **k: next(pages)
        with self.assertRaises(ValueError) as cm:  # int token＝单页面（message）
            client.all_pages("task", "list")
        self.assertIn("page_token", str(cm.exception))

    def test_board_single_call_and_summary_stable(self):  # Req: F381
        self._mk_tasks(25)
        calls = []
        orig = self.client.call

        def _spy(resource, action, params=None, **kw):
            calls.append((resource, action, params))
            return orig(resource, action, params, **kw)

        self.client.call = _spy
        board = self.client.board()
        self.assertEqual(calls, [("task", "list", {"view": "board"})])  # 恰一次
        self.assertEqual(set(board),
                         {"items", "next_page_token", "summary"})
        self.assertEqual(len(board["items"]), 20)
        self.assertIsInstance(board["next_page_token"], str)
        page2 = self.client.call(
            "task", "list",
            {"view": "board", "page_token": board["next_page_token"]})["result"]
        self.assertEqual(page2["summary"], board["summary"])  # 服务端恒全局
        self.assertEqual(len(page2["items"]), 5)

    def test_briefing_doctor_mirror_keys_and_order(self):  # Req: F381
        self._mk_tasks(3)
        brief = self.client.briefing()
        self.assertEqual(set(brief),
                         {"tasks", "plans", "messages", "system"})
        self.assertEqual(len(brief["tasks"]["items"]), 3)
        self.assertEqual(brief["plans"]["items"], [])
        self.assertIsInstance(brief["system"], dict)
        doctor = self.client.doctor()
        self.assertEqual(set(doctor),
                         {"classification", "age_rank", "timers_overdue",
                          "system"})
        rows = self.client.all_pages("task", "list", {"view": "diagnostic"})
        self.assertEqual(doctor["classification"],
                         {r["id"]: r["classification"] for r in rows})
        expected_rank = [[i["id"], i["age_seconds"]]
                         for i in sorted(rows,
                                         key=lambda i: (-i["age_seconds"],
                                                        i["id"]))]
        self.assertEqual(doctor["age_rank"], expected_rank)  # 镜像排序
        self.assertEqual(doctor["timers_overdue"], [])
        self.assertIn("age_seconds", rows[0])  # diagnostic 行携诊断键
        self.assertEqual(doctor["system"], brief["system"])

    def test_zero_write_ledger_head_stable(self):  # Req: F381
        def head():
            return self.client.call("ledger", "get", {})["result"]["head"]

        h0 = head()
        self._mk_tasks(1)
        h1 = head()
        self.assertNotEqual(h1, h0)  # 探针非空转：mutation 确实推 head
        self.client.board()
        self.client.briefing()
        self.client.doctor()
        self.assertEqual(head(), h1)  # 读模型组合零写

    def test_token_never_in_stdout(self):  # Req: F381
        self._mk_tasks(2)
        token = discover(self.home)["token"]
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.client.board()
            self.client.briefing()
            self.client.doctor()
            try:
                self.client.call("task", "get", {"task_id": "ag-absent"})
            except ClientV4Error:
                pass
        self.assertNotIn(token, buf.getvalue())  # 客户端零 stdout 泄漏


if __name__ == "__main__":
    unittest.main()
