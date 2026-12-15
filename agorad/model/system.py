"""agorad.model.system — 纯 SystemConfig 域模型（Req: F377）。

零 I/O，依赖仅 stdlib＋agorad.api；version 0＝待 store 分配。系统级
配置恰一条记录：type 恒 system、id 恒 system，无 created_at_ms（首笔
落账即 updated_at）、无 deleted/tombstone 面（历史不可变追加，enforce
翻转即新版本）。本模块只定义词汇表与不变式，服务（SystemService）归
application 层。
"""
from dataclasses import asdict, dataclass

from agorad.api import ApiError


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


SYSTEM_TYPE = "system"
SYSTEM_ID = "system"


@dataclass(frozen=True)
class SystemConfig:
    """系统级配置资源：store 全版本持久化的纯数据形（version 0＝待
    store 分派）。id/type 恒 system（全账本恰一条）；enforce 严格 bool；
    version/updated_at_ms int bool 拒；无 created_at_ms/deleted/
    tombstone。"""

    id: str
    type: str
    version: int
    enforce: bool
    updated_at_ms: int

    def __post_init__(self):
        if self.type != SYSTEM_TYPE:
            raise _invalid(f"type 恒 '{SYSTEM_TYPE}'")
        if self.id != SYSTEM_ID:
            raise _invalid(f"id 恒 '{SYSTEM_ID}'")
        if type(self.enforce) is not bool:
            raise _invalid("enforce 须严格 bool")
        if type(self.version) is not int or self.version < 0:
            raise _invalid("version 须非负 int（bool 拒；0＝待 store 分配）")
        if type(self.updated_at_ms) is not int:
            raise _invalid("updated_at_ms 须 int 毫秒时间戳（bool 拒）")


def system_to_data(c: SystemConfig) -> dict:
    """SystemConfig → store dict（version=0 待 store 派号）。"""
    d = asdict(c)
    d["version"] = 0
    return d


def data_to_system(d: dict) -> SystemConfig:
    """store dict → SystemConfig（缺键/错型折 ApiError，同 repo 款）。"""
    try:
        return SystemConfig(
            id=d["id"], type=d["type"], version=d["version"],
            enforce=d["enforce"], updated_at_ms=d["updated_at_ms"])
    except (KeyError, TypeError, ValueError) as exc:  # ApiError 不在元组
        raise ApiError(code="invalid_argument",
                       message=f"system data 形状不符: {exc}") from exc
