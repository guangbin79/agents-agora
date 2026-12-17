#!/usr/bin/env python3
"""agora_mcp_v4 — API v4 MCP stdio 薄代理（Req: F323）。

仅 stdlib＋agorad.api.errors.ERROR_MCP 单源；HTTP 薄代理（AGORAD_URL 注入
优先，缺席时 service.json 自动发现——恰七键且 backend=="v4" 才收，
fail-closed；无 sleep 工具）。stdio 按行 JSON-RPC：
initialize/tools/list/tools/call；params._meta.agora={token,session_id}
带外鉴权（调用前剥离）；structuredContent 回完整信封；服务端 error.code→
ERROR_MCP 单源映射，timeout/unavailable 由本壳映射 -32000；无永久工具
缓存（即拉即用，未知 action 刷新一次再报错）。
Req: F398——tools 面冷启动容忍（v3 壳 F230 移植）：首败属「daemon 未就绪」
类（连接拒/service.json 缺失·半写）才自 lift 至多一次＋_COLD_START_BACKOFF
退避重试（每试重读 service.json，lift 换口自愈），耗尽回末因帧附 data
code="unreachable"（同 client_v4 对 OSError 的收口名）；HTTP 失败信封/
4xx/非 v4 body/超时仍 fail-closed 立即返回（F323 无重试语义不变）。
AGORA_MCP_V4_NO_COLD_START 非空（仅测试）关闭：零 sleep 零 lift 立即报。
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

from agorad.api.errors import ERROR_MCP

PROTOCOL_VERSION = "2024-11-05"
_VERSION = "4.0.0"  # Req: F384/F420 对齐 pyproject 单源（同 serverv4 字面量防再漂移）
_TIMEOUT_S = 10
_SHELL_CODES = {"timeout": -32000, "unavailable": -32000}
_COLD_START_BACKOFF = (0.5, 1.0, 2.0)
_LIFTED = False  # Req: F398——本壳进程至多自 lift 一次（v3 F230 同款）


class _RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data
        self.not_ready = False  # Req: F398「daemon 未就绪」类（退避判别）


def _home():
    # shortcut: home 解析是 v4 第三份副本（main.py/client_v4 同式），F381 合并后统一
    env = os.environ.get("AGORA_HOME")
    if env:
        return env
    try:
        with open(os.path.expanduser("~/.agora-home"), encoding="utf-8") as f:
            first = f.readline().strip()
        if first:
            return first
    except (OSError, ValueError):  # ValueError＝坏字节（UnicodeDecodeError 非 OSError 族，同 main.pointer_home）
        pass
    return os.path.expanduser("~/.agents-agora-plaza")


def _url():
    base = os.environ.get("AGORAD_URL", "").rstrip("/")
    if base:
        return base
    # Req: F384 service.json 自动发现：恰七键且 backend=="v4" 才收（fail-closed，
    # 不读 root.json/token_file——鉴权恒走 _meta.agora 带外）；每调重读＝daemon 换口自愈
    path = os.path.join(_home(), ".agora", "service.json")
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        # 缺失/不可读/半写＝daemon 未就绪类（Req: F398 退避＋自 lift 面）
        err = _RpcError(-32603, f"服务发现失败：{path} 不可读（{e}）"
                                "——agorad 未运行或 AGORA_HOME 指错；"
                                "可改注入 AGORAD_URL")
        err.not_ready = True
        raise err from None
    if not (isinstance(doc, dict) and set(doc) == {
            "backend", "api_version", "url", "port", "pid", "version",
            "started_at_ms"} and doc["backend"] == "v4"):
        raise _RpcError(-32603, f"{path} 非 v4 service.json"
                                "（须恰七键且 backend==\"v4\"）"
                                "——请升级/重启 agorad 后重试") from None
    url = doc["url"]
    if not (isinstance(url, str) and url.rstrip("/")):
        raise _RpcError(-32603, f"{path} url 字段须为非空字符串"
                                "——请升级/重启 agorad 后重试") from None
    return url.rstrip("/")


def _http(method, path, payload=None, token=None, session_id=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + str(token)
    if session_id:
        headers["X-Agora-Session-Id"] = str(session_id)
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(_url() + path, data=data,
                                 headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:  # 先于 URLError（子类）
        try:
            envelope = json.loads(e.read() or b"{}")
        except ValueError:
            envelope = None
        if isinstance(envelope, dict) and "error" in envelope:
            return e.code, envelope  # 错误信封：优先读服务端 error.code
        raise _RpcError(-32603, f"HTTP {e.code} 非 v4 信封") from None
    except (urllib.error.URLError, OSError) as e:  # 含 socket 超时
        # 连接拒＝daemon 未就绪类（Req: F398 退避面）；超时等其他连接面故障
        # 保持 fail-closed 立即返回（F323 不变）
        err = _RpcError(-32000, f"服务不可达: {e}")
        err.not_ready = isinstance(getattr(e, "reason", e),
                                   ConnectionRefusedError)
        raise err
    try:
        return 200, json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise _RpcError(-32603, "响应非 JSON 信封") from None


def _maybe_lift():
    """Req: F398 冷启动自 lift（v3 壳 F230/lift.ts 同款）：tools 面首败信号
    ＝daemon 未就绪时 detached 拉起 AGORA_HOME 载荷位 agorad（goal 契约：
    「该 home 载荷下的 agorad/main.py」——仅载荷位，不带 v3 的同仓 dev 布局
    回退，防空 home 场景对源仓真拉起；install.sh 注册必装载荷位）。daemon
    flock 单例保与 systemd/插件 lift 并发只活一个，多 lift 无害 exit 0；
    AGORAD_URL 显式定位面（测试/远程）不越权代拉。脚本解析序：AGORAD_SCRIPT
    env 逐字生效（/dev/null＝F182 worker 隔离毒丸防拉契约，存在性过滤会
    击穿回退真脚本），其后载荷位须在盘才算；lift 目标与发现共用 _home()。"""
    global _LIFTED
    if _LIFTED or os.environ.get("AGORAD_URL") \
            or os.environ.get("AGORA_MCP_V4_NO_COLD_START"):
        return
    _LIFTED = True
    script = os.environ.get("AGORAD_SCRIPT")
    if not script:
        cand = os.path.join(_home(), ".agora", "agorad", "main.py")
        if os.path.isfile(cand):
            script = cand
    if not script:
        print("[agora_mcp_v4] self-lift: agorad 载荷未发现（"
              + os.path.join(_home(), ".agora", "agorad", "main.py")
              + " 缺）", file=sys.stderr)
        return
    try:
        subprocess.Popen(  # 故意不 wait（v3 F230 同款：每壳恰一、零 fd）
            ["python3", script], start_new_session=True,  # detached
            env={**os.environ, "AGORA_HOME": _home()},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
    except OSError as e:  # 诊断留痕：最终帧只含连接层因，lift 因在此不丢
        print(f"[agora_mcp_v4] self-lift 失败: {e}", file=sys.stderr)


def _fetch_catalog_once():
    """单次 GET catalog：错误帧映射单源（_RpcError.not_ready 随因
    穿透，供冷启动退避判别）。"""
    try:
        _, doc = _http("GET", "/api/v4/catalog")
    except _RpcError as e:
        out = _RpcError(-32000 if e.code == -32000 else -32603,
                        f"catalog 拉取失败: {e.message}")
        out.not_ready = e.not_ready
        raise out from None
    err = doc.get("error") if isinstance(doc, dict) else None
    if err is not None or not isinstance(doc, dict) \
            or "actions" not in doc:
        # 目录面失败/非 v4 文档：报错帧，绝不伪装成空工具集（B 册 F2）
        code = (err or {}).get("code", "internal")
        raise _RpcError(ERROR_MCP.get(code, _SHELL_CODES.get(code, -32603)),
                        "catalog 拉取失败: "
                        + str((err or {}).get("message", "非 v4 目录文档")))
    return doc


def _fetch_catalog():
    """Req: F398 tools 面冷启动容忍：未就绪类首败自 lift 至多一次＋退避重试
    （每试重读 service.json＝lift 换口自愈）；其余（HTTP 失败信封/4xx/非 v4
    body/超时）fail-closed 立即返回（F323 无重试语义不变）。开关
    AGORA_MCP_V4_NO_COLD_START 非空（仅测试）＝单试即返，零 sleep 零 lift。"""
    fast = bool(os.environ.get("AGORA_MCP_V4_NO_COLD_START"))
    last = None
    for i, wait in enumerate((0.0,) + (() if fast else _COLD_START_BACKOFF)):
        time.sleep(wait)  # 首轮 0：首试成功零新增延迟
        try:
            return _fetch_catalog_once()
        except _RpcError as e:
            if not e.not_ready:
                raise  # 非未就绪类：fail-closed 立即返回
            last = e
            if i == 0 and not fast:
                _maybe_lift()
    raise _RpcError(last.code, last.message,  # 末因帧（码与因如实）
                    data={"code": "unreachable"}) from None  # 确定名


def _find(doc, name):
    for a in doc.get("actions", []):
        if a["resource"] + "_" + a["action"] == name:
            return a
    return None


def _tools_document(doc):
    tools = []
    for a in doc.get("actions", []):
        schema = a.get("request_schema") or {}
        props = dict(schema.get("properties") or {})
        required = list(schema.get("required") or [])
        props["_meta"] = {"type": "object",
                          "description": "agora={token,session_id} 带外鉴权"}
        if a.get("mutation"):
            props["operation_id"] = {"type": "string"}
            if "operation_id" not in required:
                required.append("operation_id")
        tools.append({
            "name": a["resource"] + "_" + a["action"],
            "description": (f"{a['resource']}.{a['action']}"
                            f"（entry={a['entry']} mutation={a['mutation']}"
                            f" telemetry={a['telemetry']}）"),
            "inputSchema": {"type": "object", "properties": props,
                            "required": required,
                            "additionalProperties": False},
        })
    return {"tools": tools}


def _call_tool(params):
    if not isinstance(params, dict):
        raise _RpcError(-32602, "tools/call params 须为对象")
    name, arguments = params.get("name"), params.get("arguments")
    if not isinstance(name, str) or not name:
        raise _RpcError(-32602, "tools/call 缺工具名")
    if not isinstance(arguments, dict):
        raise _RpcError(-32602, "arguments 须为对象")
    spec = _find(_fetch_catalog(), name)
    if spec is None:
        # 未知 action：刷新 catalog 一次再报错（无永久缓存下的契约语义）
        spec = _find(_fetch_catalog(), name)
    if spec is None:
        raise _RpcError(-32602, f"未知工具: {name}")
    agora = {}
    meta = arguments.get("_meta")
    if isinstance(meta, dict) and isinstance(meta.get("agora"), dict):
        agora = meta["agora"]  # 带外鉴权位：剥离后业务 params 保持规范形
    body_params = {k: v for k, v in arguments.items() if k != "_meta"}
    body = {"request_id": "mcp-" + uuid.uuid4().hex,
            "operation_id": body_params.pop("operation_id", None),
            "params": body_params}
    _, envelope = _http("POST", f"/api/v4/{spec['resource']}/{spec['action']}",
                        body, agora.get("token"), agora.get("session_id"))
    if envelope.get("ok") is True:
        return {"content": [{"type": "text",
                             "text": json.dumps(envelope,
                                                ensure_ascii=False)}],
                "structuredContent": envelope}
    err = envelope.get("error") or {}
    code = err.get("code", "internal")
    rpc = ERROR_MCP.get(code, _SHELL_CODES.get(code, -32603))
    raise _RpcError(rpc, str(err.get("message", code)), data=envelope)


def _dispatch(method, params):
    if method == "initialize":
        return {"protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "agora-mcp-v4",
                               "title": "agora",
                               "version": _VERSION}}
    if method == "tools/list":
        return _tools_document(_fetch_catalog())
    if method == "tools/call":
        return _call_tool(params)
    raise _RpcError(-32601, f"未知方法: {method}")


def _emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            _emit({"jsonrpc": "2.0", "id": None,
                   "error": {"code": -32700, "message": "解析错误"}})
            continue
        mid = msg.get("id") if isinstance(msg, dict) else None
        if mid is None:
            continue  # 通知/畸形帧：零响应（id 回显仅限请求帧）
        try:
            result = _dispatch(msg.get("method"), msg.get("params"))
            _emit({"jsonrpc": "2.0", "id": mid, "result": result})
        except _RpcError as e:
            err = {"code": e.code, "message": e.message}
            if e.data is not None:
                err["data"] = e.data
            _emit({"jsonrpc": "2.0", "id": mid, "error": err})
        except Exception as e:  # 兜底：带因不静默断
            _emit({"jsonrpc": "2.0", "id": mid,
                   "error": {"code": -32603, "message": f"内部错误: {e}"}})


if __name__ == "__main__":
    main()
