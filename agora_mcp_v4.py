#!/usr/bin/env python3
"""agora_mcp_v4 — API v4 MCP stdio 薄代理（Req: F323）。

仅 stdlib＋agorad.api.errors.ERROR_MCP 单源；HTTP 薄代理（AGORAD_URL 注入，
零 service.json 零生产、无 sleep 工具/重试退避）。stdio 按行 JSON-RPC：
initialize/tools/list/tools/call；params._meta.agora={token,session_id}
带外鉴权（调用前剥离）；structuredContent 回完整信封；服务端 error.code→
ERROR_MCP 单源映射，timeout/unavailable 由本壳映射 -32000；无永久工具
缓存（即拉即用，未知 action 刷新一次再报错）。
"""
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

from agorad.api.errors import ERROR_MCP

PROTOCOL_VERSION = "2024-11-05"
_TIMEOUT_S = 10
_SHELL_CODES = {"timeout": -32000, "unavailable": -32000}


class _RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def _url():
    base = os.environ.get("AGORAD_URL", "").rstrip("/")
    if not base:
        raise _RpcError(-32603, "AGORAD_URL 未注入（v4 壳零生产回退）")
    return base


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
        raise _RpcError(-32000, f"服务不可达: {e}") from None
    try:
        return 200, json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise _RpcError(-32603, "响应非 JSON 信封") from None


def _fetch_catalog():
    try:
        _, doc = _http("GET", "/api/v4/catalog")
    except _RpcError as e:
        raise _RpcError(-32000 if e.code == -32000 else -32603,
                        f"catalog 拉取失败: {e.message}") from None
    err = doc.get("error") if isinstance(doc, dict) else None
    if err is not None or not isinstance(doc, dict) \
            or "actions" not in doc:
        # 目录面失败/非 v4 文档：报错帧，绝不伪装成空工具集（B 册 F2）
        code = (err or {}).get("code", "internal")
        raise _RpcError(ERROR_MCP.get(code, _SHELL_CODES.get(code, -32603)),
                        "catalog 拉取失败: "
                        + str((err or {}).get("message", "非 v4 目录文档")))
    return doc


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
                               "title": "Agora API v4 identity face",
                               "version": "4.0.0"}}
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
