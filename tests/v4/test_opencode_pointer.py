"""Req: F399 — OpenCode 插件 v4 双态 boot 打真 v4 栈（临时 home＋serve_forever_v4）。

服务端派发效果链在派发时即绑定并消费指针（effect_runner._do_bind 无条件调
identity.bind_pointer，operation_id=f"bind-pointer-<s<sha16> 目录名>"）——
worker 启动常态＝指针已不在、只剩同目录 credential.token。本测试打真 v4 HTTP
栈断言：消费后 token 文件仍在且 0600、指针已消失；插件侧规则（TS 无法
import，本测试按 F399.md 契约镜像约 30 行校验）接受服务端所写；另一
session 的 worker 不可复用已消费指针或绑定；state_conflict 指针保留可重试
（重试复用同一 operation_id）。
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
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from agorad.access.completion_host import ProductionCompletionHost
from agorad.compose_v4 import V4Stack
from agorad.serverv4 import serve_forever_v4

READY = "agorad-v4 ready port="
POINTER_KEYS = {"version", "principal_id", "session_id", "token_file",
                "expires_at_ms"}


# ---- 插件侧规则镜像（agora-plugin/core/cred.ts validatePointer／locateBootstrap
# ——TS 无法 import，逐条同闸镜像；漂移由本测试红脸） ----

def plugin_safe_rel(path) -> bool:
    """home 相对白名单：非空 str、禁绝对路径/..段/空段/反斜杠。"""
    return (isinstance(path, str) and path and not path.startswith("/")
            and "\\" not in path
            and all(seg not in ("", ".", "..") for seg in path.split("/")))


def plugin_validate_pointer(raw: str, pointer_file: str, now_ms: int):
    """插件侧指针校验：恰五键/version=1/非空归属字段/token_file 逐字＝
    指针同目录 credential.token/未过期。通过回 principal_id，拒绝回 None。"""
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(d, dict) or set(d) != POINTER_KEYS:
        return None
    if d["version"] != 1 or not isinstance(d["principal_id"], str) \
            or not d["principal_id"] or not isinstance(d["session_id"], str) \
            or not d["session_id"]:
        return None
    if not isinstance(d["expires_at_ms"], int) \
            or d["expires_at_ms"] <= now_ms:
        return None
    if not plugin_safe_rel(d["token_file"]):
        return None
    expected = os.path.join(os.path.dirname(pointer_file), "credential.token")
    if d["token_file"] != expected:
        return None
    return d["principal_id"]


def plugin_locate(home: Path, sid: str):
    """插件侧 bootstrap 定位镜像：bootstrap/<pid>/<sid>/s*/ 下找本 session
    凭据对。回 (pid_dir, s_dir, pointer_present)。"""
    root = home / "bootstrap"
    if not root.is_dir():
        return None
    for pid in sorted(p.name for p in root.iterdir()):
        sess = root / pid / sid
        if not sess.is_dir():
            continue
        for d in sorted(p.name for p in sess.iterdir()
                        if p.is_dir() and p.name.startswith("s")):
            return pid, d, (sess / d / "credential.json").exists()
    return None


class _Server:
    """真 v4 栈：临时 home＋V4Stack＋serve_forever_v4 后台线程，ready 后解析口。"""

    def __init__(self):
        self.home = Path(tempfile.mkdtemp(prefix="agora-ocptr-"))
        self.stack = V4Stack(self.home, host=ProductionCompletionHost(
            None, None, None))
        out = io.StringIO()
        done = threading.Event()

        def _serve():
            with redirect_stdout(out):
                serve_forever_v4(self.stack, 0, health_interval=300,
                                 timer_interval=30)
            done.set()

        t = threading.Thread(target=_serve, daemon=True)
        t.start()
        deadline = time.time() + 30
        while time.time() < deadline and READY not in out.getvalue():
            time.sleep(0.05)
        assert READY in out.getvalue(), out.getvalue()
        line = next(l for l in out.getvalue().splitlines() if READY in l)
        self.port = int(line.split("port=")[1].split()[0])
        self.thread = t

    def post(self, path, body, token=None, session_id=None):
        """POST /api/v4/*：回 (http_status, envelope)。"""
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if session_id:
            headers["X-Agora-Session-Id"] = session_id
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode("utf-8"), headers=headers,
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")

    def close(self):
        """收摊：清临时 home。serve_forever_v4 在本进程 daemon 线程内——
        不可 os.kill（service.json pid＝pytest 自身，杀即自杀），线程随
        pytest 进程退出自然消亡；端口残留仅测试进程生命期。"""
        shutil.rmtree(self.home, True)


class TestOpenCodePointer(unittest.TestCase):
    """插件 v4 双态 boot × 真 v4 栈（Req: F399）。"""

    def setUp(self):
        self.srv = _Server()
        self.addCleanup(self.srv.close)

    def _issue(self, task_id, sid):
        return self.srv.stack.identity.create_worker_identity(task_id, sid)

    def _plugin_boot_rule(self, sid, *, do_bind):
        """插件双态 boot 镜像：①指针在→零 bearer bind（operation_id 与服务端
        bind_pointer 逐字一致）；②指针已消费→直读同目录 token 跳过 bind。
        回 (reason, token, binds)。"""
        home = self.srv.home
        loc = plugin_locate(home, sid)
        self.assertIsNotNone(loc)
        pid_dir, s_dir, pointer_present = loc
        pointer_rel = f"bootstrap/{pid_dir}/{sid}/{s_dir}/credential.json"
        token_rel = pointer_rel.replace("credential.json", "credential.token")
        binds = 0
        if pointer_present:
            self.assertTrue(do_bind, "①态须经 bind（本探针传 False 即违契约）")
            raw = (home / pointer_rel).read_text(encoding="utf-8")
            pid = plugin_validate_pointer(raw, pointer_rel,
                                          int(time.time() * 1000))
            self.assertIsNotNone(pid, "插件侧规则须接受服务端所写指针")
            code, env = self.srv.post("/api/v4/session/bind", {
                "request_id": "ocptr-bind-1",
                "operation_id": f"bind-pointer-{s_dir}",  # 服务端 bind_pointer 同派生
                "params": {"principal_id": pid, "session_id": sid,
                           "expected_binding_version": 0,
                           "pointer_file": pointer_rel},
            })  # 零 bearer——指针自证路径
            self.assertEqual(code, 200, env)
            self.assertTrue(env.get("ok"), env)
            binds += 1
        token = (home / token_rel).read_text(encoding="utf-8").strip()
        self.assertTrue(token)
        return ("worker" if do_bind or not pointer_present else "unknown",
                token, binds)

    def _heartbeat_ok(self, token, sid):
        code, env = self.srv.post("/api/v4/session/heartbeat",
                                  {"request_id": "ocptr-hb-1", "params": {}},
                                  token=token, session_id=sid)
        self.assertEqual(code, 200, env)
        self.assertTrue(env.get("ok"), env)

    def test_state2_dispatch_normal_token_survives_pointer_consumed(self):
        """②态常态：服务端效果链（bind_pointer 同缝）绑定并消费指针→token 文件
        仍在且 0600、指针消失；插件直读 token 跳过 bind；读得的牌真可认证。"""
        view = self._issue("ag-ocptr-a", "ses-ocptr-a")  # Req: F399
        pointer_path = self.srv.home / view.pointer_file
        token_path = self.srv.home / view.token_file
        self.assertTrue(pointer_path.exists())  # 前置：签发后指针在
        # 派发效果链同缝：effect_runner._do_bind 无条件调 identity.bind_pointer
        self.srv.stack.identity.bind_pointer(
            view.principal_id, view.session_id, view.pointer_file)
        self.assertFalse(pointer_path.exists())  # 指针已消费消失
        self.assertTrue(token_path.is_file())  # token 文件仍在
        self.assertEqual(stat.S_IMODE(os.stat(token_path).st_mode), 0o600)
        # 插件②态规则：直读 token、跳过 bind（零 bind 调用）
        _, token, binds = self._plugin_boot_rule("ses-ocptr-a",
                                                 do_bind=False)
        self.assertEqual(binds, 0)  # ②态零 bind
        self.assertEqual(token, token_path.read_text(encoding="utf-8").strip())
        # 读得的牌真：服务端认证接受（heartbeat 200）
        self._heartbeat_ok(token, "ses-ocptr-a")

    def test_state1_plugin_binds_pointer_and_retry_reuses_operation_id(self):
        """①态：指针在→插件零 bearer bind 成功（指针消费、token 残留 0600）；
        state_conflict（token 被篡改→摘要不符指针保留）→可重试且重试复用同一
        operation_id。"""
        view = self._issue("ag-ocptr-b", "ses-ocptr-b")
        token_path = self.srv.home / view.token_file
        original = token_path.read_bytes()
        # 先证 state_conflict 面：篡改 token 文件→摘要不符→409 指针保留
        token_path.write_bytes(b"tampered")
        loc = plugin_locate(self.srv.home, "ses-ocptr-b")
        pid_dir, s_dir, pointer_present = loc
        self.assertTrue(pointer_present)
        pointer_rel = f"bootstrap/{pid_dir}/ses-ocptr-b/{s_dir}/credential.json"
        op_id = f"bind-pointer-{s_dir}"
        code, env = self.srv.post("/api/v4/session/bind", {
            "request_id": "ocptr-bind-conflict",
            "operation_id": op_id,
            "params": {"principal_id": view.principal_id,
                       "session_id": "ses-ocptr-b",
                       "expected_binding_version": 0,
                       "pointer_file": pointer_rel},
        })
        self.assertEqual(code, 409, env)  # state_conflict：指针保留可重试
        self.assertTrue((self.srv.home / pointer_rel).exists())  # 指针保留
        # 还原 token→插件①态规则重试：同一 operation_id→成功
        token_path.write_bytes(original)
        _, token, binds = self._plugin_boot_rule("ses-ocptr-b", do_bind=True)
        self.assertEqual(binds, 1)
        self.assertFalse((self.srv.home / pointer_rel).exists())  # 消费
        self.assertEqual(stat.S_IMODE(os.stat(token_path).st_mode), 0o600)
        self._heartbeat_ok(token, "ses-ocptr-b")

    def test_isolation_other_session_cannot_reuse_consumed_pointer(self):
        """另一 session 的 worker 不可复用已消费指针或绑定：glob 按 sessionID
        段隔离——他 sid 定位不到本目录。"""
        view = self._issue("ag-ocptr-c", "ses-ocptr-c")
        self.srv.stack.identity.bind_pointer(
            view.principal_id, view.session_id, view.pointer_file)
        self.assertIsNone(plugin_locate(self.srv.home, "ses-ocptr-other"))

    def test_plugin_rules_reject_forged_pointer(self):
        """插件侧规则拒绝越白名单所写（token_file 键位越轨＝服务端 _validated_
        pointer 同闸镜像；真服务端不会写此形——防御面在插件侧独立成立）。"""
        view = self._issue("ag-ocptr-d", "ses-ocptr-d")
        pointer_path = self.srv.home / view.pointer_file
        forged = json.loads(pointer_path.read_text(encoding="utf-8"))
        forged["token_file"] = "other/place/credential.token"
        pointer_path.write_text(json.dumps(forged), encoding="utf-8")
        self.assertIsNone(plugin_validate_pointer(
            pointer_path.read_text(encoding="utf-8"), view.pointer_file,
            int(time.time() * 1000)))
