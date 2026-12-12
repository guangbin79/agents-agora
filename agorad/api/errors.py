"""agorad.api.errors — API v4 canonical 错误模型（Req: F313）。

11 业务码 → HTTP 状态单点映射（v4 新词汇表：unauthenticated=401、
unauthorized=403，与 v3 contracts.ERROR_TABLE 有意不同源、不互导）；
timeout＝服务端动作预算内未完成。
"""
from dataclasses import dataclass, field

ERROR_HTTP = {
    "invalid_argument": 400,
    "unauthenticated": 401,
    "unauthorized": 403,
    "not_found": 404,
    "timeout": 408,
    "conflict": 409,
    "version_conflict": 409,
    "idempotency_conflict": 409,
    "state_conflict": 409,
    "unavailable": 503,
    "internal": 500,
}

# Req: F323——MCP JSON-RPC 单源映射（timeout/unavailable 不在表内：
# 由 MCP 壳按传输层故障统一映射 -32000，服务端两码不出 HTTP 面）。
ERROR_MCP = {
    "invalid_argument": -32602,
    "unauthenticated": -32001,
    "unauthorized": -32003,
    "not_found": -32004,
    "conflict": -32009,
    "version_conflict": -32009,
    "idempotency_conflict": -32009,
    "state_conflict": -32009,
    "internal": -32603,
}


@dataclass(frozen=True)
class ApiError(Exception):
    """业务错误：code 必在 ERROR_HTTP；http_status 只读投影。"""

    code: str
    message: str
    details: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.code not in ERROR_HTTP:  # fail-fast：错误路径自身不许 KeyError
            raise ValueError(f"未知错误码: {self.code}")
        super().__init__(self.message)  # str(e)＝message

    @property
    def http_status(self) -> int:
        return ERROR_HTTP[self.code]
