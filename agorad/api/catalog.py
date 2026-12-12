"""agorad.api.catalog — API v4 动作目录（Req: F313）。

frozen ActionSpec＋去重注册；document 携 api_version=4、单调 catalog_version、
内容 SHA-256 与 resource.action 排序动作表。
"""
import hashlib
import json
from dataclasses import dataclass, field

from agorad.api.errors import ApiError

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
