"""agorad.application.system — v4 SystemService（Req: F377，P3-11 Task11）。

系统状态只投影＋root enforce 写入口。status() 零参零写零 operation（可
直作 transport status_provider）：固定 16 键白名单——api_version 取自
agorad.api.API_VERSION、config_version/enforce/dormant_repos/view_lag
服务自产，其余（health/quota/effective_config/verify_profiles/
verify_hygiene_findings/models/storage/env_orphans/env_activity/
ghost_summary/catalog_version）来自 provider，缺供 None 禁伪造、缺键
.get 容错、未知键不透传；provider 运行时配置折 {value,source,
restart_required} 三键；enforce={value,source,restart_required:false,
version} 与 config_version 同计数器，source 缺记录 "default"、落账后
"system_set_enforce"，缺记录不合成时间戳；view_lag 仅 provider 给 dict
（type(...) is dict）才透传，禁伪造 0、禁从 store head 重算或调
LedgerService；dormant_repos 仅 dormant=true 仓出现（repos_v4_all 同源）。
公开写走 OperationService（action=system_set_enforce，幂等 canonical＋
版本 CAS＋UoW 内 _Fail 壳复核 role/on/version，漂移回滚零账）：仅
Role.ROOT（外层拒零 operation）；on 严格 bool、expected_version 恒必填
int bool 拒；缺记录有效 version=0；同值（含缺记录 set false）零写零
bump 仅审计 operation；异值 store 派号 v+1 且 updated_at_ms=now；同 op
重放首结果。本单不接生产/transport/catalog/compose 装配。规则全录
docs/reqs/entries/F377.md。
"""
import time
from typing import Protocol, runtime_checkable

from agorad.api import API_VERSION, ApiError
from agorad.application.operation import OperationService
from agorad.model import Role
from agorad.model.system import (
    SYSTEM_ID,
    SYSTEM_TYPE,
    SystemConfig,
    data_to_system,
    system_to_data,
)

__all__ = ["SystemService", "SystemStore", "data_to_system", "system_to_data"]

# provider 运行时配置键（白名单出口：未知键/毒键不透传；缺供 None）
_PROVIDER_KEYS = ("health", "quota", "effective_config", "verify_profiles",
                  "verify_hygiene_findings", "models", "storage",
                  "env_orphans", "env_activity", "ghost_summary")
_ACTION = "system_set_enforce"


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


class _Fail(Exception):
    """mutate 内拒绝壳：frozen ApiError 不可穿 contextlib CM（同 repo）。"""

    def __init__(self, err: ApiError):
        super().__init__(err.message)
        self.err = err


@runtime_checkable
class SystemStore(Protocol):
    """system 持久化最小面（真实存储同形子集，实例注入）。"""

    def uow(self): ...

    def get_system_config_v4(self): ...

    def put_system_config_v4(self, data) -> dict: ...

    def repos_v4_all(self): ...


class SystemService:
    """系统状态读面＋root enforce 写入口（公开写经 OperationService）。"""

    def __init__(self, store: SystemStore, operations: OperationService,
                 status_provider, clock=None, *, model_rule=None,
                 models_provider=None):
        self._store = store
        self._operations = operations
        self._status_provider = status_provider
        self._clock = clock or (lambda: int(time.time() * 1000))
        # Req: F432 —— model_rule＝模型规则视图（组装根从
        # $AGORA_HOME/.agora/model-rule.json 装载）；models_provider＝可用
        # 名单回调（oc.models()，不可达回 None）。两者只填 provider 缺供位
        # ——provider 在供时原值优先，禁覆盖。
        self._model_rule = model_rule
        self._models_provider = models_provider

    # ---- 共用小闸（同 repo 服务款）----

    @staticmethod
    def _role(role):
        if isinstance(role, Role):
            return role
        try:
            return Role(role)
        except ValueError:
            raise _invalid(f"未知 role: {role!r}") from None

    @staticmethod
    def _seg(actor, name="actor"):
        if not isinstance(actor, str) or not actor:
            raise _invalid(f"{name} 须非空 str")
        return actor

    @staticmethod
    def _op_id(operation_id):
        if not isinstance(operation_id, str) or not operation_id \
                or ":" in operation_id:
            # ':' 禁入——store operation ident 段保留分隔符（单射不变量）
            raise _invalid("operation_id 须非空 str 且不含 ':'")
        return operation_id

    @staticmethod
    def _int_version(expected_version):
        if type(expected_version) is not int:
            raise _invalid("expected_version 须 int（bool 拒）")
        return expected_version

    @staticmethod
    def _bool(on):
        if type(on) is not bool:
            raise _invalid("on 须严格 bool")
        return on

    # ---- 读面（零参零写零 operation；可直作 transport status_provider）----

    def status(self) -> dict:
        """固定 16 键白名单投影：服务自产四键＋api_version＋provider 十一
        键（缺供 None 禁伪造、未知键不透传、运行时配置三键化）；零写零
        tx 零 operation，重复读一致。"""
        rec = self._store.get_system_config_v4()
        cfg_version = rec["version"] if rec is not None else 0
        raw = self._status_provider() if callable(self._status_provider) \
            else self._status_provider
        if not isinstance(raw, dict):  # provider 缺席/非 dict 全 None 容错
            raw = {}
        view_lag = raw.get("view_lag")
        out = {k: ({"value": raw[k], "source": "provider",
                    "restart_required": False} if raw.get(k) is not None
                   else None)  # 折三键；显式 None＝缺供禁伪造
               for k in _PROVIDER_KEYS}
        # Req: F432 —— 规则与可用名单只填 provider 缺供位（不新增顶层键）：
        # effective_config 带出规则（source=model_rule、改文件须重启）；
        # models 带出 oc 可用名单（取不到＝缺供 None 禁伪造）。
        eff = out["effective_config"]
        if eff is None and self._model_rule is not None:
            eff = {"value": {"model_rule": self._model_rule},
                   "source": "model_rule", "restart_required": True}
        models = out["models"]
        if models is None and self._models_provider is not None:
            avail = self._models_provider()
            if avail is not None:
                models = {"value": avail, "source": "provider",
                          "restart_required": False}
        return {"health": out["health"],
                "api_version": API_VERSION,
                "catalog_version": raw.get("catalog_version"),
                "config_version": cfg_version,
                "enforce": {
                    "value": rec["enforce"] if rec is not None else False,
                    "source": "system_set_enforce" if rec is not None
                    else "default",
                    "restart_required": False,
                    "version": cfg_version},  # 同计数器；不合成时间戳
                "quota": out["quota"],
                "effective_config": eff,
                "verify_profiles": out["verify_profiles"],
                "verify_hygiene_findings": out["verify_hygiene_findings"],
                "view_lag": view_lag if type(view_lag) is dict else None,
                "dormant_repos": sorted(r["path"] for r in
                                        self._store.repos_v4_all()
                                        if r["dormant"]),
                "models": models,
                "storage": out["storage"],
                "env_orphans": out["env_orphans"],
                "env_activity": out["env_activity"],
                "ghost_summary": out["ghost_summary"]}

    # ---- 写面（root 专属：外层判定零 operation，mutate 壳复核）----

    def set_enforce(self, actor, role, on, *, expected_version,
                    operation_id) -> dict:
        """root 专属 enforce 翻转：异值 store 派号 v+1（updated_at=now）；
        同值/缺记录 set false 零写零 bump 仅落审计。结果＝四键有效态投影
        （无时间戳可返——不合成；完整五键经 store get/status）。"""
        actor, op = self._seg(actor), self._op_id(operation_id)
        role, on = self._role(role), self._bool(on)
        self._int_version(expected_version)
        if role is not Role.ROOT:  # 外层拒零 operation
            raise ApiError(code="unauthorized",
                           message=f"{_ACTION} 仅 root: {actor}")
        try:
            out = self._operations.execute(
                action=_ACTION, principal_id=actor, operation_id=op,
                payload={"on": on}, expected_version=expected_version,
                current_version=lambda: self._effective_version(),
                mutate=lambda: self._mutate(role, on, expected_version))
        except _Fail as f:  # 窗内漂移（CAS 失守面）
            raise f.err from None
        return out.result

    # ---- 内部管道 ----

    def _effective_version(self) -> int:
        """CAS current_version 回调：缺记录有效 version=0。"""
        rec = self._store.get_system_config_v4()
        return rec["version"] if rec is not None else 0

    def _mutate(self, role, on, expected_version) -> dict:
        """UoW 内复核：role/on/version 重读漂移闸＋零写分支（同值/缺记录
        set false 不 put）→ 异值单次 put 派号。"""
        rec = self._store.get_system_config_v4()
        try:
            if role is not Role.ROOT:
                raise ApiError(code="unauthorized",
                               message=f"{_ACTION} 仅 root")
            if type(on) is not bool:
                raise _invalid("on 须严格 bool")
            effective = rec["version"] if rec is not None else 0
            if effective != expected_version:
                raise ApiError(code="version_conflict",
                               message=f"版本不等: "
                                       f"expected={expected_version} "
                                       f"current={effective}")
        except ApiError as err:
            raise _Fail(err) from None
        if rec is None and not on:  # 缺记录 set false＝零写
            return {"id": SYSTEM_ID, "type": SYSTEM_TYPE,
                    "enforce": False, "version": 0}
        if rec is not None and rec["enforce"] == on:  # 同值零写零 bump
            return {"id": rec["id"], "type": rec["type"],
                    "enforce": rec["enforce"], "version": rec["version"]}
        now = self._clock()
        try:  # 模型不变量复核：壳化防穿 CM
            c = SystemConfig(id=SYSTEM_ID, type=SYSTEM_TYPE, version=0,
                             enforce=on, updated_at_ms=now)
        except ApiError as err:
            raise _Fail(err) from None
        stored = self._store.put_system_config_v4(system_to_data(c))
        return {"id": stored["id"], "type": stored["type"],
                "enforce": stored["enforce"], "version": stored["version"]}
