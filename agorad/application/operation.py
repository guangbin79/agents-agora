"""agorad.application.operation — UoW-authoritative OperationService（Req: F317）。

operation 幂等/版本比较/并发防双写/崩溃重试的统一管道：canonical payload
判定（expected_version 入 canonical）、外层快速重放（零副作用）、UoW 内
二次查重收敛、版本闸零副作用、mutate 单次执行与 record 同 UoW 落账。
存储经 OperationStore Protocol 注入——本层零具体存储类依赖；
OperationRecord 为共享词汇数据类（store 实例仍全注入）。
"""
import dataclasses
import json
import time
from typing import (Any, Callable, Optional, Protocol,
                    runtime_checkable)

from agorad.api import ApiError
from agorad.gitstore import OperationRecord

__all__ = ["OperationResult", "OperationStore", "OperationService"]


@dataclasses.dataclass(frozen=True)
class OperationResult:
    """execute 结果：result＝业务结果（重放＝首执行结果）；effect_count
    新执行=1、重放/已应用=0。meta.request_id 归 transport 回显，不经此层。"""

    result: dict
    replayed: bool
    effect_count: int


class _Reject(Exception):
    """UoW 内业务拒绝的中转：frozen ApiError 不可穿 contextlib CM
    （__exit__ 平赋 __traceback__ 触发 FrozenInstanceError）——CM 内抛
    本壳（事务照常回滚），CM 外再转真 ApiError。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class OperationStore(Protocol):
    """operation 持久化最小面（真实存储同形子集，实例注入）。"""

    def uow(self): ...

    def get_operation(self, principal_id, action, operation_id): ...

    def put_operation(self, rec: OperationRecord) -> OperationRecord: ...


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


def _canonical(payload: Any, expected_version: Optional[int]) -> str:
    """canonical payload：{'payload','expected_version'} 双键入串——同
    operation 改 expected_version 亦判异载荷。仅 JSON 多元结构＋str key；
    True/1/1.0 经 dumps 自然分型不混同；非法值 fail-closed。"""
    def check(v):
        if type(v) is dict:
            for k, x in v.items():
                if type(k) is not str:
                    raise _invalid(f"payload dict 键须 str: {k!r}")
                check(x)
        elif type(v) is list:
            for x in v:
                check(x)
        elif type(v) not in (str, bool, int, float, type(None)):
            raise _invalid(f"payload 含非 JSON 值: {type(v).__name__}")

    check(payload)
    try:
        return json.dumps({"payload": payload,
                           "expected_version": expected_version},
                          sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as e:  # inf/nan 等 dumps 侧拒值
        raise _invalid(f"payload 不可 canonical 序列化: {e}") from e


class OperationService:
    """operation 统一入口：幂等重放→UoW 查重→版本闸→mutate→落账。"""

    def __init__(self, store: OperationStore, *, clock=None):
        self._store = store
        self._clock = clock or (lambda: int(time.time() * 1000))

    def _probe(self, action, principal_id, operation_id,
               canonical) -> Optional[OperationResult]:
        """外层快速读共享体：无记录 None（零 UoW 零 mutate）。"""
        hit = self._store.get_operation(principal_id, action, operation_id)
        if hit is None:
            return None
        return self._replay(hit, canonical)

    def replay(self, action: str, principal_id: str, operation_id: str,
               payload: Any, expected_version: Optional[int]
               ) -> Optional[OperationResult]:
        """只读重放探针（Req: F320）：复用同一 canonical 与外层快速读；
        无记录返回 None（不调 mutate、不进 UoW）；同键同 canonical 返首
        result/replayed=True/effect_count=0，不同抛 idempotency_conflict。"""
        return self._probe(action, principal_id, operation_id,
                           _canonical(payload, expected_version))

    def execute(self, action: str, principal_id: str, operation_id: str,
                payload: Any, expected_version: Optional[int],
                current_version: Callable[[], Optional[int]],
                mutate: Callable[[], dict]) -> OperationResult:
        """同键同 canonical 直接重放（复用 replay，不触 mutate）；否则
        UoW 内复核后单次 mutate＋put_operation 同事务落账。"""
        canonical = _canonical(payload, expected_version)
        pre = self._probe(action, principal_id, operation_id, canonical)
        if pre is not None:
            return pre
        try:
            with self._store.uow():
                return self._run(action, principal_id, operation_id,
                                 canonical, expected_version,
                                 current_version, mutate)
        except _Reject as r:  # 已出 CM：事务回滚毕，转真 ApiError
            raise r.err from None

    def _run(self, action, principal_id, operation_id, canonical,
             expected_version, current_version, mutate) -> OperationResult:
        rec = self._store.get_operation(principal_id, action, operation_id)
        if rec is not None:  # UoW 内二次查重：并发外层读交错的收敛面
            if rec.payload != canonical:
                raise _Reject(ApiError(
                    code="idempotency_conflict",
                    message="同 operation_id 载荷不同（幂等判据："
                            "canonical payload 含 expected_version）"))
            return OperationResult(result=rec.result, replayed=True,
                                   effect_count=0)
        if expected_version is not None:
            cur = current_version()
            if cur != expected_version:
                raise _Reject(ApiError(
                    code="version_conflict",
                    message=f"版本不等: expected={expected_version} "
                            f"current={cur!r}"))
        result = mutate()
        if not isinstance(result, dict):
            raise _Reject(_invalid("mutate 须返回 dict"))
        saved = self._store.put_operation(OperationRecord(
            principal_id=principal_id, action=action,
            operation_id=operation_id, payload=canonical,
            result=result, version=0, created_at_ms=self._clock()))
        return OperationResult(result=saved.result, replayed=False,
                               effect_count=1)

    @staticmethod
    def _replay(rec: OperationRecord, canonical: str) -> OperationResult:
        if rec.payload != canonical:
            raise ApiError(
                code="idempotency_conflict",
                message="同 operation_id 载荷不同（幂等判据：canonical "
                        "payload 含 expected_version）")
        return OperationResult(result=rec.result, replayed=True,
                               effect_count=0)
