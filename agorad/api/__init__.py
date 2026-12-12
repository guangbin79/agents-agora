"""agorad.api — API v4 canonical 信封/错误/目录（Req: F313）。"""
from agorad.api.catalog import API_VERSION, ActionSpec, ApiCatalog
from agorad.api.envelope import Request, failure, parse_request, success
from agorad.api.errors import ERROR_HTTP, ApiError

__all__ = ["API_VERSION", "ERROR_HTTP", "ActionSpec", "ApiCatalog",
           "ApiError", "Request", "failure", "parse_request", "success"]
