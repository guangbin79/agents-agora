"""agorad.api.catalog — API v4 动作目录（Req: F313）。

frozen ActionSpec＋去重注册；document 携 api_version=4、单调 catalog_version、
内容 SHA-256 与 resource.action 排序动作表。render_identity_markdown
（Req: F324）＝身份面文档渲染器：动作表/参数/schema/roles/scope/versioned
＋ERROR_HTTP/ERROR_MCP 节由 catalog_document 单源生成。
"""
import hashlib
import json
from dataclasses import dataclass, field

from agorad.api.errors import ERROR_HTTP, ERROR_MCP, ApiError

API_VERSION = 4


@dataclass(frozen=True)
class ActionSpec:
    """动作登记：dict 默认经 default_factory 防实例共享。"""

    resource: str
    action: str
    entry: str
    mutation: bool
    telemetry: bool = False
    roles: tuple = ()
    scope: str = "global"
    request_schema: dict = field(default_factory=dict)
    response_schema: dict = field(default_factory=dict)
    versioned: bool = False
    errors: tuple = ()


class ApiCatalog:
    """进程内动作注册表：重复 resource/action 拒绝（conflict）。"""

    def __init__(self):
        self._actions = {}
        self._version = 0

    def register(self, spec: ActionSpec) -> None:
        key = (spec.resource, spec.action)
        if key in self._actions:
            raise ApiError(code="conflict",
                           message=f"动作已注册: {spec.resource}.{spec.action}")
        self._actions[key] = spec
        self._version += 1

    def catalog_document(self) -> dict:
        actions = [self._project(spec)
                   for _, spec in sorted(self._actions.items())]
        return {"api_version": API_VERSION, "catalog_version": self._version,
                "content_hash": hashlib.sha256(json.dumps(
                    actions, sort_keys=True, ensure_ascii=False,
                    separators=(",", ":")).encode("utf-8")).hexdigest(),
                "actions": actions}

    @staticmethod
    def _project(spec: ActionSpec) -> dict:
        return {"resource": spec.resource, "action": spec.action,
                "entry": spec.entry, "mutation": spec.mutation,
                "telemetry": spec.telemetry, "roles": list(spec.roles),
                "scope": spec.scope, "request_schema": spec.request_schema,
                "response_schema": spec.response_schema,
                "versioned": spec.versioned, "errors": list(spec.errors)}


def _type_str(v):
    t = v.get("type", "string")
    return t if isinstance(t, str) else "|".join(t)


def render_identity_markdown(catalog_document: dict) -> str:
    """身份面文档渲染器（Req: F324）：版本头、动作表与 ERROR_HTTP/MCP 节
    由 catalog_document 单源生成；「信封」与「pointer/token 生命周期」为
    静态规范段（不谎称目录生成）。输入形同 catalog_document()，输出可
    diff。"""
    lines = [
        "# Agora API v4 身份面（生成文档）",
        "",
        "> 由 `agorad.api.catalog.render_identity_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「pointer/token 生命周期」为静态规范段（非目录生成）。",
        "",
        "## 版本",
        "",
        f"- api_version: {catalog_document.get('api_version', API_VERSION)}"
        f"；catalog_version: {catalog_document.get('catalog_version', 0)}"
        "（每次注册 +1，单调）",
        f"- content_hash: {catalog_document.get('content_hash', '')}",
        "",
        "## 信封（静态规范）",
        "",
        '- 请求 `{"request_id": str, "operation_id": str?, "params": object}`：request_id 必填且任何后续成功/失败信封 meta 原样回显（解析成功后永不丢失）；mutation=True 动作必带 operation_id。',
        '- 成功 `{"ok": true, "result", "meta": {"request_id", "replayed"}}`；失败 `{"ok": false, "error": {"code", "message", "details"}, "meta": {...}}`——code 取自下方错误映射表。',
        "",
        "## 动作表",
        "",
        "| 动作 | roles | scope | entry | mutation | telemetry | versioned | 必填参数 | 参数 schema |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for a in catalog_document.get("actions", []):
        schema = a.get("request_schema") or {}
        required = list(schema.get("required", ()))
        props = schema.get("properties", {})
        req = "；".join(f"{k}:{_type_str(props[k])}（必填）" for k in required)
        opt = "；".join(f"{k}:{_type_str(v)}（可选）" for k, v in props.items()
                        if k not in required)
        schema = "；".join(x for x in (req, opt) if x) or "（无参数）"
        lines.append(
            f"| {a['resource']}.{a['action']} | {', '.join(a['roles'])} "
            f"| {a['scope']} | {a['entry']} | {a['mutation']}"
            f"（{'operation_id 必填' if a['mutation'] else '可省'}） "
            f"| {a['telemetry']} | {a['versioned']} | "
            f"{', '.join(required) or '（无）'} | {schema} |")
    lines += [
        "",
        "## 错误映射（ERROR_HTTP / ERROR_MCP 单源；timeout/unavailable 不入"
        " ERROR_MCP——MCP 壳按传输层故障统一映射 -32000，HTTP 侧 408/503）",
        "",
        "| code | http | mcp |",
        "| --- | --- | --- |",
    ]
    lines += [f"| {code} | {status} | {ERROR_MCP.get(code, '-32000（MCP 壳）')} |"
              for code, status in ERROR_HTTP.items()]
    lines += [
        "",
        "## pointer/token 生命周期（静态规范）",
        "",
        "- 签发（credential.issue/内部 create_worker_identity）在 home 的 `s<token_sha256[:16]>` 摘要目录写 `credential.json`（pointer）与 `credential.token`（token 明文，0600）；pointer 一次性消费。",
        "- session.bind 持 pointer 先做摘要对账（无 live credential 或摘要不符一律 state_conflict 且指针保留，可重试），提交后 consume（删指针、token 文件保留）；重放零文件读；换绑经探活闸（目标 session 须 alive、旧号须不 alive），同事务删旧 credential（旧 token 即刻失效）；消费失败不回滚（pointer_consumed=False，重放安全）。",
        "- revoke/rotate_root 撤销 credential 并清理 secret 目录；rotate 只换签发者本人，其他 root 不受影响。token 明文只存在于 token 文件：任何 HTTP/MCP 响应与 journal blob 零 token 明文、零摘要键。",
    ]
    return "\n".join(lines) + "\n"
