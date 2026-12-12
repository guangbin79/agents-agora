"""agorad.application — v4 应用服务包（Req: F317）。

服务依赖全经 Protocol 注入，公开名重导出于此，供后续 v4 端点消费。
"""
from agorad.application.operation import (
    OperationResult,
    OperationService,
    OperationStore,
)

__all__ = ["OperationResult", "OperationService", "OperationStore"]
