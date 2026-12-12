"""agorad.api.envelope — API v4 canonical request/success/failure 信封（Req: F313）。"""
from dataclasses import dataclass

from agorad.api.errors import ApiError

_ALLOWED_KEYS = ("request_id", "operation_id", "params")


@dataclass(frozen=True, kw_only=True)
class Request:
    """规范化请求：读操作 operation_id 可缺省，变更必填（parse_request 把关）。"""

    request_id: str
    params: dict
    operation_id: str | None = None


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


def parse_request(raw: dict, mutation: bool) -> Request:
    """顶面校验并投影 Request；未知键/缺字段/型不符一律 invalid_argument。"""
    if not isinstance(raw, dict):
        raise _invalid("request 须为对象")
    unknown = set(raw) - set(_ALLOWED_KEYS)  # 不排序：键可能非 str（混合键禁 sorted 比较）
    if unknown:
        raise _invalid(f"未知顶层键: {', '.join(map(str, unknown))}")
    request_id = raw.get("request_id")
    if not isinstance(request_id, str):
        raise _invalid("request_id 必填且须为字符串")
    params = raw.get("params")
    if not isinstance(params, dict):
        raise _invalid("params 必填且须为对象")
    operation_id = raw.get("operation_id")
    if operation_id is not None and not isinstance(operation_id, str):
        raise _invalid("operation_id 须为字符串")
    if mutation and operation_id is None:
        raise _invalid("变更操作须带 operation_id")
    return Request(request_id=request_id, params=params,
                   operation_id=operation_id)


def success(request_id: str, result: dict, *, replayed: bool = False) -> dict:
    """成功信封；重放由调用方传首次 result＋replayed=True——meta 回显本次 request_id。"""
    return {"ok": True, "result": result,
            "meta": {"request_id": request_id, "replayed": replayed}}


def failure(error: ApiError, request_id: str | None = None) -> dict:
    """失败信封：code/message/details 投影；解析失败（无 request_id）meta 置 None。"""
    return {"ok": False,
            "error": {"code": error.code, "message": error.message,
                      "details": error.details},
            "meta": {"request_id": request_id, "replayed": False}}
