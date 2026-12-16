#!/usr/bin/env python3
"""mock-agorad（Req: F182/F189→F399 v4 面）——容器级验证用的隔离可控 agorad 模拟面。

v4 面（对齐真实 agorad 的 shim/壳消费面）：
  GET  /api/v4/catalog → 最小目录（恰 message.pull 一动作——附牌证据面专用；
       真目录由 agorad.api.catalog 单源，此处 fixture 不复刻全量）
  POST /api/v4/system.status （Bearer root）→ {ok,result.enforce.value}
       enforce 旗经控制文件 <home>/mockctl/enforce_on 热切换（verify 两轮切换用）
  POST /api/v4/session/heartbeat （Bearer root/worker）→ {ok,...}（插件 boot 解析
       的服务端核对面——伪牌 401）
  POST /api/v4/session/bind （零 bearer）→ {ok,...}（①态自证；fixture 走②态不触）
  POST /api/v4/event/report （Bearer 任一已知牌）→ gate_deny 落账 JSONL
  POST /api/v4/<resource>/<action> （Bearer worker＋X-Agora-Session-Id）→ v4 壳
       工具转发面：落账 kind=tool（token/sid 实收证据），回 {ok,result} 信封
  POST /mock/stage-credential {sid} → 按 v4 契约投递 worker 凭据（bootstrap/
       pr-worker-mock/<sid>/s<digest>/credential.token——指针已消费②态形）

落盘：<home>/.agora/root.json 恰五键 descriptor＋credential.token（0600，v4
面零 root.token）；service.json 恰七键 backend=v4（agora_mcp_v4 发现面）。全部
状态隔离在 --home 目录内，不触碰真实 AGORA_HOME。日志 <home>/mock-agorad.jsonl
（每请求一行）。

用法：mock-agorad.py --home <dir> [--enforce on|off] [--env-dir <path>]
      [--not-worker] [--port N]（缺省 127.0.0.1:0 随机口）
"""
import argparse
import hashlib
import json
import os
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

args = None  # type: ignore[assignment]


def log(kind: str, **fields) -> None:
    rec = {"kind": kind, "ts": time.time(), **fields}
    line = json.dumps(rec, ensure_ascii=True)
    with open(os.path.join(args.home, "mock-agorad.jsonl"), "a", encoding="utf-8") as f:
        f.write(line + "\n")
    sys.stderr.write(line + "\n")


def enforce_on() -> bool:
    path = os.path.join(args.home, "mockctl", "enforce_on")
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip() != "off"
    except OSError:
        return True


def stage_credential(sid: str) -> str:
    """按 v4 契约投递 worker 凭据：bootstrap/<pid>/<sid>/s<digest>/ 只落
    credential.token（指针已消费＝插件②态直读形）；token＝worker_token。"""
    digest = hashlib.sha256(args.worker_token.encode()).hexdigest()[:16]
    d = os.path.join(args.home, "bootstrap", "pr-worker-mock", sid, f"s{digest}")
    os.makedirs(d, exist_ok=True)
    tf = os.path.join(d, "credential.token")
    with open(tf, "w", encoding="utf-8") as f:
        f.write(args.worker_token)
    os.chmod(tf, 0o600)
    return tf


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code: int, obj: dict) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _ok(self, result: dict) -> None:
        self._send(200, {"ok": True, "result": result,
                         "meta": {"request_id": "mock", "replayed": False}})

    def _err(self, code: str, message: str, status: int) -> None:
        self._send(status, {"ok": False,
                            "error": {"code": code, "message": message},
                            "meta": {"request_id": "mock", "replayed": False}})

    def _read_json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def _drain(self) -> dict:
        """读掉请求体再应答（keep-alive 铁律）：不排水的早应答会把 body 字节
        留在连接上被当下一条请求行解析 → 501 desync（F399 容器级 V1 实锤：
        heartbeat 成功应答不读体，下一请求必 501）。返回解析后的 body。"""
        body = self._read_json()
        if not body:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 0:
                try:
                    self.rfile.read(n)
                except OSError:
                    pass
        return body

    def _bearer(self) -> str:
        v = self.headers.get("Authorization", "")
        return v[7:] if v.startswith("Bearer ") else ""

    def do_GET(self):
        if self.path == "/api/v4/catalog":  # v4 壳发现面：最小单动作目录（fixture 专用）
            self._send(200, {"api_version": 4, "actions": [{
                "resource": "message", "action": "pull", "entry": "message",
                "mutation": False, "telemetry": False,
                "request_schema": {"properties": {}, "required": []},
            }]})
            return
        if self.path == "/v3/tools":  # Req: F277 存量（v3 壳面，shim 已切 v4 不再触）
            self._send(200, {"tools": []})
            return
        if self.path == "/":
            self._send(200, {"ok": True, "mock": "agorad"})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):
        body = self._drain()  # keep-alive 铁律：任何应答前先排水请求体
        if self.path == "/mock/stage-credential":  # 测试控制面：按 sid 投递 v4 凭据
            sid = body.get("sid")
            if not isinstance(sid, str) or not sid:
                self._send(400, {"error": "sid required"})
                return
            tf = stage_credential(sid)
            log("stage", sid=sid, token_file=tf.replace(args.home, ""))
            self._send(200, {"ok": True})
            return
        if self.path == "/api/v4/system/status":  # shim pullEnforce 面（root bearer）
            if self._bearer() != args.root_token:
                self._err("unauthenticated", "缺 bearer 或牌无效", 401)
                return
            self._ok({"enforce": {"value": enforce_on(),
                                  "source": "system_set_enforce",
                                  "restart_required": False, "version": 1}})
            return
        if self.path == "/api/v4/session/heartbeat":  # 插件 boot 解析核对面
            tok = self._bearer()
            if tok not in (args.root_token, args.worker_token):
                self._err("unauthenticated", "缺 bearer 或牌无效", 401)
                return
            self._ok({"principal_id": "pr-root-mock" if tok == args.root_token
                      else "pr-worker-mock", "last_contact": int(time.time() * 1000)})
            return
        if self.path == "/api/v4/session/bind":  # ①态自证（fixture 走②态不触）
            self._ok({"principal_id": "pr-worker-mock", "session_id": "s",
                      "version": 1, "active": True, "pointer_consumed": True})
            return
        if self.path == "/api/v4/event/report":  # shim 拒绝审计面
            if self._bearer() not in (args.root_token, args.worker_token):
                self._err("unauthenticated", "缺 bearer 或牌无效", 401)
                return
            params = body.get("params") or {}
            meta = params.get("metadata") or {}
            log("gate_deny", sid=meta.get("sid"), tool=meta.get("tool"),
                target=meta.get("target"), reason=params.get("body"))
            self._ok({})
            return
        if self.path.startswith("/api/v4/"):  # v4 壳工具转发面（resource/action）
            parts = [p for p in self.path.split("/") if p]  # api,v4,<r>,<a>
            tok = self._bearer()
            sid = self.headers.get("X-Agora-Session-Id")
            log("tool", tool=".".join(parts[2:]), x_agora_token=tok,
                x_agora_sid=sid, token_ok=tok == args.worker_token)
            self._ok({"tool": ".".join(parts[2:])})
            return
        if self.path == "/cred_for_sid":  # v3 存量端点（shim 已切 v4 不再触）
            self._send(404, {"error": "legacy v3 endpoint retired in mock"})
            return
        if self.path == "/gate_deny":  # v3 存量端点（同上）
            self._send(200, {"ok": True})
            return
        # v3 壳根级工具面（存量形态——shim 已切 v4 壳不再触）
        name = self.path.lstrip("/").split("?")[0]
        tok = self.headers.get("X-Agora-Token")
        sid = self.headers.get("X-Agora-Sid")
        log("tool", tool=name, x_agora_token=tok, x_agora_sid=sid, token_ok=tok == args.worker_token)
        self._send(200, {"ok": True, "tool": name})

    def log_message(self, fmt, *a):  # 静默默认访问日志（事件已结构化落账）
        pass


def main() -> int:
    global args
    p = argparse.ArgumentParser()
    p.add_argument("--home", required=True, help="隔离 AGORA_HOME（模拟面全部状态驻此）")
    p.add_argument("--env-dir", required=True, help="worker 凭据 env_dir（容器内路径）")
    p.add_argument("--enforce", choices=["on", "off"], default="on")
    p.add_argument("--not-worker", action="store_true", help="（v3 存量旗，保留兼容）")
    p.add_argument("--port", type=int, default=0)
    args = p.parse_args()

    ag = os.path.join(args.home, ".agora")
    os.makedirs(ag, exist_ok=True)
    os.makedirs(os.path.join(args.home, "mockctl"), exist_ok=True)
    args.root_token = "mock-root-" + secrets.token_hex(8)
    args.worker_token = "mock-worker-" + secrets.token_hex(8)
    # Req: F399 v4 面——root.json 恰五键 descriptor＋credential.token（0600；
    # 零 root.token）；service.json 恰七键 backend=v4（agora_mcp_v4 发现面）。
    tok_path = os.path.join(ag, "credential.token")
    with open(tok_path, "w", encoding="utf-8") as f:
        f.write(args.root_token)
    os.chmod(tok_path, 0o600)
    with open(os.path.join(ag, "root.json"), "w", encoding="utf-8") as f:
        json.dump({"version": 1, "principal_id": "pr-root-mock",
                   "session_id": None, "role": "root",
                   "token_file": ".agora/credential.token"}, f)
    os.chmod(os.path.join(ag, "root.json"), 0o600)
    with open(os.path.join(args.home, "mockctl", "enforce_on"), "w", encoding="utf-8") as f:
        f.write(args.enforce)

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    port = srv.server_address[1]
    with open(os.path.join(ag, "service.json"), "w", encoding="utf-8") as f:
        json.dump({"backend": "v4", "api_version": 4,
                   "url": f"http://127.0.0.1:{port}", "port": port,
                   "pid": os.getpid(), "version": "1.0.0",
                   "started_at_ms": int(time.time() * 1000)}, f)
    log("listening", port=port, env_dir=args.env_dir, enforce=args.enforce,
        not_worker=args.not_worker, home=args.home)
    sys.stderr.write(f"mock-agorad on 127.0.0.1:{port} home={args.home}\n")
    sys.stderr.flush()
    srv.serve_forever()  # 常驻应答直至被杀（bind 后必须进 accept 循环，否则连接只排队）
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
