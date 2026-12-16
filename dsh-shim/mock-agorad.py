#!/usr/bin/env python3
"""mock-agorad（Req: F182/F189→F399 v4 面）——容器级验证用的隔离可控 agorad 模拟面。

v4 面（对齐真实 agorad 的 shim/壳消费面；Req: F406 账本与审批桩补齐，
F407 task.complete 目录项）：
  GET  /api/v4/catalog → 最小目录（message.pull＋approval 三动作＋task.
       complete——附牌证据面与审批桩/完成链路直调专用；真目录由
       agorad.api.catalog 单源，fixture 不复刻全量）
  POST /api/v4/system.status （Bearer root/worker）→ {ok,result.enforce.value}
       enforce 旗经控制文件 <home>/mockctl/enforce_on 热切换（verify 两轮切换用）；
       Req: F409 容器 worker 牌读 enforce（root 路径留给宿主会话），落账 kind=status
  POST /api/v4/session/heartbeat （Bearer root/worker）→ {ok,...}（插件 boot 解析
       的服务端核对面——伪牌 401）
  POST /api/v4/session/bind （零 bearer）→ {ok,...}（①态自证；落账 kind=bind）
  POST /api/v4/approval/check|get|execute （Bearer worker）→ 判定经
       <home>/mockctl/approval_<id> 两字段「state match|mismatch」文件可控
       （缺席＝pending fail-closed；落账 kind=approval）
  POST /api/v4/event/report （Bearer 任一已知牌）→ gate_deny 落账 JSONL
  POST /api/v4/<resource>/<action> （Bearer worker＋X-Agora-Session-Id）→ v4 壳
       工具转发面：落账 kind=tool（token_role/token_ok 实收证据），非 worker 牌
       401（与真服务端 MCP 面同向），回 {ok,result} 信封
  POST /mock/stage-credential {sid, form} → 按 v4 契约投递 worker 凭据：
       form=token 只落 credential.token（指针已消费②态直读形）；
       form=pointer（缺省）credential.json 恰五键＋token 同落、不预消费
       （插件①态零 bearer session.bind 自证；bootstrap/pr-worker-mock/<sid>/s<digest>/）

落盘：<home>/.agora/root.json 恰五键 descriptor＋credential.token（0600，v4
面零 root.token）；service.json 恰七键 backend=v4（agora_mcp_v4 发现面）。
全部状态隔离在 --home 目录内，不触碰真实 AGORA_HOME。日志 <home>/mock-agorad.jsonl
（每请求一行 kind=http 含 path；账本零裸 token——牌值只写
<home>/mockctl/{root,worker}.token，0600）。

用法：mock-agorad.py --home <dir> [--enforce on|off] [--env-dir <path>]
      [--not-worker] [--port N]（缺省 127.0.0.1:0 随机口）
"""
import argparse
import hashlib
import json
import os
import re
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


def approval_verdict(aid):
    """mockctl/approval_<id> 两字段「state match|mismatch」（Req: F406 判定文件
    可控）；缺席/坏形＝pending fail-closed。返回 (state, match)。
    aid 白名单（评审 C 册：请求可控名直接拼路径＝读 oracle/穿越面，验签后只用
    单段安全字符）。"""
    if not isinstance(aid, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", aid):
        return "pending", False
    try:
        with open(os.path.join(args.home, "mockctl", f"approval_{aid}"),
                  encoding="utf-8") as f:
            parts = f.read().split()
    except OSError:
        return "pending", False
    if not parts:
        return "pending", False
    return parts[0], len(parts) > 1 and parts[1] == "match"


def stage_credential(sid: str, form: str = "pointer") -> str:
    """按 v4 契约投递 worker 凭据：bootstrap/<pid>/<sid>/s<digest>/。
    form=token：只落 credential.token（指针已消费＝插件②态直读形）；
    form=pointer：credential.json 恰五键＋token 同落、不预消费（插件①态
    零 bearer session.bind 自证，bind 落账）。principal 恒 pr-worker-mock。
    --stage-home 在案时同步补拷进暂存 home（Req: F409 服务端替身写暂存面
    ——容器只读挂载可见；①态形指针＋token 同拷保投递场景覆盖，②态只拷
    token＝生产 bind 后暂存形）。"""
    digest = hashlib.sha256(args.worker_token.encode()).hexdigest()[:16]
    d = os.path.join(args.home, "bootstrap", "pr-worker-mock", sid, f"s{digest}")
    os.makedirs(d, exist_ok=True)
    tf = os.path.join(d, "credential.token")
    with open(tf, "w", encoding="utf-8") as f:
        f.write(args.worker_token)
    os.chmod(tf, 0o600)
    if form == "pointer":
        with open(os.path.join(d, "credential.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "principal_id": "pr-worker-mock",
                       "session_id": sid, "token_file": os.path.relpath(tf, args.home),
                       "expires_at_ms": int((time.time() + 3600) * 1000)}, f)
        os.chmod(os.path.join(d, "credential.json"), 0o600)
    if args.stage_home:
        sd = os.path.join(args.stage_home, "bootstrap", "pr-worker-mock",
                          sid, f"s{digest}")
        os.makedirs(sd, exist_ok=True)
        os.chmod(sd, 0o700)
        stf = os.path.join(sd, "credential.token")
        with open(stf, "w", encoding="utf-8") as f:
            f.write(args.worker_token)
        os.chmod(stf, 0o600)
        if form == "pointer":
            with open(os.path.join(sd, "credential.json"), "w",
                      encoding="utf-8") as f:
                json.dump({"version": 1, "principal_id": "pr-worker-mock",
                           "session_id": sid,
                           "token_file": os.path.relpath(stf, args.stage_home),
                           "expires_at_ms": int((time.time() + 3600) * 1000)}, f)
            os.chmod(os.path.join(sd, "credential.json"), 0o600)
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

    def _drain(self) -> dict:
        """读掉请求体再应答（keep-alive 铁律）：不排水的早应答会把 body 字节
        留在连接上被当下一条请求行解析 → 501 desync（F399 容器级 V1 实锤：
        heartbeat 成功应答不读体，下一请求必 501）。精确读 n 字节后解析——
        禁二次读（复审 F1：falsy body {} 走二读分支在已排干流上永久阻塞）。
        返回解析后的 body（坏形/空体＝{}）。"""
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        raw = self.rfile.read(n)
        try:
            d = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return d if isinstance(d, dict) else {}  # 非对象体（array/str/num）按空体安全向——
        # 桩面 body.get 不再 AttributeError 断连（评审 B 册）

    def _bearer(self) -> str:
        v = self.headers.get("Authorization", "")
        return v[7:] if v.startswith("Bearer ") else ""

    def do_GET(self):
        log("http", method="GET", path=self.path)  # Req: F406 每请求一行账
        if self.path == "/api/v4/catalog":  # v4 壳发现面：message.pull＋approval 三动作
            self._send(200, {"api_version": 4, "actions": [
                {"resource": "message", "action": "pull", "entry": "message",
                 "mutation": False, "telemetry": False,
                 "request_schema": {"properties": {}, "required": []}},
                {"resource": "approval", "action": "check", "entry": "approval",
                 "mutation": False, "telemetry": False,
                 "request_schema": {"properties": {
                     "approval_id": {"type": "string"},
                     "task_id": {"type": "string"},
                     "spec": {"type": "object"}},
                     "required": ["approval_id", "task_id", "spec"]}},
                {"resource": "approval", "action": "get", "entry": "approval",
                 "mutation": False, "telemetry": False,
                 "request_schema": {"properties": {
                     "approval_id": {"type": "string"}},
                     "required": ["approval_id"]}},
                {"resource": "approval", "action": "execute", "entry": "approval",
                 "mutation": True, "telemetry": False,
                 "request_schema": {"properties": {
                     "approval_id": {"type": "string"},
                     "expected_version": {"type": "number"},
                     "task_id": {"type": "string"},
                     "spec": {"type": "object"}},
                     "required": ["approval_id", "expected_version",
                                  "task_id", "spec"]}},
                {"resource": "task", "action": "complete", "entry": "task",
                 "mutation": True, "telemetry": False,
                 "request_schema": {"properties": {
                     "task_id": {"type": "string"},
                     "expected_version": {"type": "number"},
                     "result": {"type": "object"}},
                     "required": ["task_id", "expected_version",
                                  "result"]}},  # Req: F407 verify_only 完成面
                # （worker 侧完成链路：result={kind:"out_of_band",reference} 仅
                # verify_only；mutation 动作壳面强检 operation_id 由调用方携；
                # 落账走下方 /api/v4/ 通用转发桩 kind=tool）
            ]})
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
        log("http", method="POST", path=self.path)  # Req: F406 每请求一行账
        if self.path == "/mock/stage-credential":  # 测试控制面：按 sid 投递 v4 凭据
            sid = body.get("sid")
            # sid 白名单（评审 C 册：请求可控段拼路径＝定点落盘穿越面；纯点段
            # 会作独立组件上溯——ocr 回验补刀，一并拒）
            if (not isinstance(sid, str) or sid in (".", "..")
                    or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", sid)):
                self._send(400, {"error": "sid required"})
                return
            form = body.get("form") or "pointer"
            tf = stage_credential(sid, form)
            log("stage", sid=sid, form=form, token_file=tf.replace(args.home, ""))
            self._send(200, {"ok": True})
            return
        if self.path == "/api/v4/system/status":  # shim pullEnforce 面（root/worker
            # bearer——Req: F409 容器 worker 牌读 enforce，root 路径留给宿主会话）
            tok = self._bearer()
            if tok not in (args.root_token, args.worker_token):
                self._err("unauthenticated", "缺 bearer 或牌无效", 401)
                return
            log("status", token_ok=tok == args.worker_token)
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
        if self.path == "/api/v4/session/bind":  # ①态自证（Req: F406 bind 落账）
            params = body.get("params") or {}
            log("bind", principal_id=params.get("principal_id"),
                session_id=params.get("session_id"),
                operation_id=body.get("operation_id") or "",
                pointer_file=params.get("pointer_file") or "")
            self._ok({"principal_id": "pr-worker-mock", "session_id": "s",
                      "version": 1, "active": True, "pointer_consumed": True})
            return
        if self.path in ("/api/v4/approval/check", "/api/v4/approval/get",
                         "/api/v4/approval/execute"):  # Req: F406 三桩（判定 mockctl 可控）
            tok = self._bearer()
            params = body.get("params") or {}
            aid = params.get("approval_id")
            state, match = approval_verdict(aid)
            op = self.path.rsplit("/", 1)[1]
            log("approval", op=op, approval_id=aid, state=state,
                allowed=bool(state == "approved" and match),
                task=params.get("task_id"), token_ok=tok == args.worker_token)
            if tok != args.worker_token:  # 与真服务端 MCP 面同向：worker 牌鉴权
                self._err("unauthenticated", "缺 bearer 或牌非 worker", 401)
                return
            if op == "check":
                if state == "not_found":  # foreign 与缺席同形（F365 scoped 语义镜像）
                    self._send(404, {"ok": False,
                                     "error": {"code": "not_found",
                                               "message": "approval 不存在"},
                                     "meta": {"request_id": "mock", "replayed": False}})
                    return
                self._ok({"approval": aid, "state": state,
                          "task": str(params.get("task_id") or ""),
                          "allowed": state == "approved" and match})
            elif op == "get":
                self._ok({"approval": aid, "state": state, "version": 1,
                          "task_id": "t-mock"})
            else:
                self._ok({})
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
            role = ("worker" if tok == args.worker_token
                    else "root" if tok == args.root_token else "")
            log("tool", tool=".".join(parts[2:]), token_role=role,
                x_agora_sid=sid, token_ok=tok == args.worker_token)
            if tok != args.worker_token:  # 与真服务端同向：MCP 转发面 worker 牌
                self._err("unauthenticated", "缺 bearer 或牌非 worker", 401)
                return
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
        log("tool", tool=name, x_agora_sid=sid, token_ok=tok == args.worker_token)
        self._send(200, {"ok": True, "tool": name})

    def log_message(self, fmt, *a):  # 静默默认访问日志（事件已结构化落账）
        pass


def main() -> int:
    global args
    p = argparse.ArgumentParser()
    p.add_argument("--home", required=True, help="隔离 AGORA_HOME（模拟面全部状态驻此）")
    p.add_argument("--stage-home", default=None,
                   help="Req: F409 暂存 home（stage-credential 同步补拷 token 面）")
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
    # Req: F406 牌值唯一落盘位（0600）——账本零裸 token，泄漏守卫从此读值 grep。
    for name, val in (("root.token", args.root_token),
                      ("worker.token", args.worker_token)):
        p = os.path.join(args.home, "mockctl", name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(val)
        os.chmod(p, 0o600)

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
