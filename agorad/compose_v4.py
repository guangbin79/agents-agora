"""Req: F379 — V4 生产装配栈（组合根）：P3 终态 69 动作面全接线。

只做组合根：从 home 建 GitStore→服务/工作流全构造；构造期零网络监听/
零后台线程/零 flock（GateResources 仅记路径，取锁在 acquire）。不切
main 生产入口；依赖全构造注入（oc/gitx/clock/status_provider 可注桩）。

host＝CompletionGate 生产宿主注入缝（必填关键字）：Task2 落
ProductionCompletionHost 接 verify/integration/deliver 真效果；本单
（F379）测试注桩——缺 host 即拒，禁缺省伪造宿主。

SessionAdapter：DispatchEffectRunner/Recovery 网关鸭子面按 create(env,
boot,model,harness) 四位置参调用（access.effect_runner 顶部契约注记），
而 HarnessRouter.create 第三位置参是 title——直喂必错位；适配层对位
（model/harness 转关键字），alive/inject/session/messages 直通。同一
identity/适配器注入 IdentityService/Dispatch/Recovery/Response/Timer/
Approval/Review 七处。

status_provider 两层：构造 kwarg 只透传 P3OpsHttpV4（缺省 None＝http
面落 system.status 完整 P3 形状）；SystemService 第三位 runtime
provider 恒 None（缺供 None 禁伪造）——禁把 stack provider 错喂
SystemService。

V4Stack 生命周期：start() 仅 identity.bootstrap_root()（幂等）＋
started 旗——零线程/零监听/零 flock，禁再动 registry（dispatch/
recovery/response/completion 四 workflow 构造器已在构造期 register/
activate）。health_tick() 扫 running 任务 dead 会话恢复（版本入
operation id，逐任务 ApiError 竞态跳过）＋timer catch_up＋approval
sweep 同 tick 驱动，禁时间/空闲启发。

评审环修正（2026-12-15，三分册＋ocr 实证）：①health_tick 逐任务隔离
由 except ApiError 放宽为 except Exception——UnrecoverableEffectError
（project_dir 失踪落 failed run）与网关 infra 错（OcUnavailable）穿
透 ApiError 且每轮复发，炸掉整轮 tick（v3 health 扫描同口径「网关不
可达≠会话死」）；②approval identity 走 _ApprovalIdentityFace 对位
（ApprovalIdentity Protocol 注记「真实注入适配归装配侧」——真实
IdentityService 无 get_principal/has_live_credential，直喂则首个
pending approval 即 AttributeError 炸每轮 sweep）；③oc/gitx 缺省
None＝装配留空合法（goal 签名即缺省），首次真实 dispatch/recover/
alive 才缺件错；dispatch 驱动的 identity.bind_pointer 缝已闭合
（Req: F382——identity 直喂真件，effect uow 内 join 单事务）。
"""

import contextlib
import os
import signal
import threading
import time

from agorad.access import worker_home  # Req: F409 暂存 home 组合根缝
from agorad.access.completion_gate import CompletionGate
from agorad.access.dsh import Dsh, DshUnavailable, HarnessRouter
from agorad.access.effect_runner import (
    UnrecoverableEffectError,
    recorded_env,  # Req: F410 权威读面
)
from agorad.access.env_reclaim import EnvReclaimer  # Req: F410 终态回收
from agorad.access.gate_resources import GateResources
from agorad.access.model_rule import load as load_model_rule  # Req: F432
from agorad.access.pi import Pi, PiUnavailable  # Req: F411 容器宿主面
from agorad.application.approval import ApprovalService
from agorad.application.artifact import ArtifactService
from agorad.application.event import EventService
from agorad.application.identity import IdentityService
from agorad.application.ledger import LedgerService
from agorad.application.mailbox import MailboxService
from agorad.application.operation import OperationService
from agorad.application.plan import PlanService
from agorad.application.repo import RepoService
from agorad.application.review import ReviewService
from agorad.application.system import SystemService
from agorad.application.task import TaskService
from agorad.application.timer import TimerService
from agorad.application.wiki import WikiService
from agorad.application.workflow import WorkflowService
from agorad.gitstore import GitStore

# 经 transport 白名单面取 P3OpsHttpV4（compose_v4 许可域：access/application/
# workflows/gitstore/transport——禁直 import agorad.api，架构守卫锁）
from agorad.transport.http_v4 import P3OpsHttpV4
from agorad.workflows.approval import ApprovalWorkflow
from agorad.workflows.completion import CompletionWorkflow
from agorad.workflows.dispatch import DispatchWorkflow
from agorad.workflows.recovery import RecoveryWorkflow
from agorad.workflows.registry import WorkflowRegistry
from agorad.workflows.response import ResponseWorkflow
from agorad.workflows.timer import TimerWorkflow

ROOT_PRINCIPAL_ID = (
    "pr-root-bootstrap"  # identity.bootstrap_root 固定 pid（escalate 兜底收件人）
)

# Req: F411 面注入哨兵：显式 None＝面缺席缝（缺席派发落 failed，契约3）；未注入＝缺省构造。
_UNSET = object()


def gate_max_concurrent_from_env():
    """Req: F206 F116 全局 gate 并行槽上限（同一 home 下异仓 gate 并行
    数，AGORA_GATE_MAX_CONCURRENT 正整数）；缺省 1；坏值启动 fail-fast
    （错误带变量名与原值，合法域可判读）。同仓并发恒 1 不可配，旋钮只
    放宽异仓并行数。compose_v4 平移自 compose.gate_max_concurrent_from_env
    （禁 import agorad.compose——v3 删除后本模块单源，行为零变化）。"""
    raw = os.environ.get("AGORA_GATE_MAX_CONCURRENT", "1")
    try:
        v = int(raw)
    except ValueError:
        raise ValueError(
            f"AGORA_GATE_MAX_CONCURRENT 须为正整数（收到 {raw!r}）"
        ) from None
    if v <= 0:
        raise ValueError(f"AGORA_GATE_MAX_CONCURRENT 须为正整数（收到 {raw!r}）")
    return v


class SessionAdapter:
    """create 四位置参→face 关键字对位（Req: F379）。

    DispatchEffectRunner/Recovery 按 create(env,boot,model,harness) 四
    位置参调网关，HarnessRouter.create 第三位置参是 title——适配层把
    model/harness 归位关键字；alive/inject/session/messages 直通
    （IdentityService 换绑闸/response 唤醒/review attestation 消费面）。"""

    def __init__(self, face):
        self._face = face

    def create(self, env, boot, model=None, harness=None):
        return self._face.create(env, boot, model=model, harness=harness)

    def alive(self, session_id):
        return self._face.alive(session_id)

    def terminate(self, session_id):
        # F430 会话终止直通：HarnessRouter 按 sid 路由——dsh/pi 注册命中
        # 即 AttributeError（容器收割面未建，F223 v1＝oc 宿主），调用方
        # 留痕降级；oc 宿主为现成删除面。
        return self._face.terminate(session_id)

    def inject(self, session_id, text):
        return self._face.inject(session_id, text)

    def session(self, session_id):
        return self._face.session(session_id)

    def messages(self, session_id):
        return self._face.messages(session_id)


class _Spawns:
    """spawn 簿（Req: F418）：gitx spawn_tracker 协议（add/discard，pgid 即
    pid——子进程 start_new_session）自持；到期 killpg 全组 SIGKILL——helper
    子进程不活过预算。窄窗注记：回收路径若收杀落在分支删除完成之后，重试
    仍会再落一次 reclaim_failed（磁盘已净、任务状态不动）——remove_env
    容忍已删目录/残留注册、不容忍已删分支，F410 契约禁改它。
    残余注记（R1 B 册 F1）：单簿全杀为契约指定形状——gitx 实例级 tracker
    使各调用域子进程同簿，任一 OffGuard 到期 kill_all 会连带杀掉同实例
    其它域在飞 git（重试收敛兜底、与 gitx 自身超时 killpg 同级暴露）；
    分域簿归后续单（gateverify.SpawnTracker owner/gen 先例）。"""

    def __init__(self):
        self._pgids = set()
        self._lock = threading.Lock()

    def add(self, pid):
        with self._lock:
            self._pgids.add(pid)

    def discard(self, pid):
        with self._lock:
            self._pgids.discard(pid)

    def kill_all(self):
        with self._lock:  # 快照即清：收杀窗口内的新 spawn 不再入本簿
            pgids, self._pgids = list(self._pgids), set()
        for pgid in pgids:
            with contextlib.suppress(OSError):  # 已自退即无需补杀；一组失手（如 EPERM）不停其余（Req: F419）
                os.killpg(pgid, signal.SIGKILL)


class _OffGuard:
    """effect uow 守卫豁免代理（组合根装配缝）：GitStore UoW 守卫按线程
    换装禁 subprocess/socket，而真网关面（gitx 的 git Popen／oc 的 HTTP）
    恰是这两类——ProductionCompletionHost._off_guard 同构：调用在 helper
    线程（非 UoW 属主）执行 join 传值、异常原样回穿。固定 join 预算防
    楔死 store 单写者锁；face=None 直通（装配留空合法，Req: F403 生产
    接线——F382/F341 效果面真件此前仅在 stub 下验证）。"""

    _JOIN_TIMEOUT = 300.0  # 须覆盖 dsh create 固有链 探针15+握手180+应答30+收尸wait10=235s——慢宿主不再被切（Req: F418）

    def __init__(self, face, spawns=None):
        self._face = face
        self._spawns = spawns

    def __getattr__(self, name):
        attr = getattr(self._face, name)
        if not callable(attr):
            return attr

        def run(*args, **kwargs):
            box = {}

            def work():
                try:
                    box["value"] = attr(*args, **kwargs)
                except BaseException as e:  # noqa: BLE001 ——原样回穿主线程
                    box["error"] = e

            t = threading.Thread(target=work, daemon=True)
            t.start()
            t.join(self._JOIN_TIMEOUT)
            if t.is_alive():
                if self._spawns is not None:
                    # 收杀自身抛错不得淹没预算异常
                    with contextlib.suppress(Exception):
                        self._spawns.kill_all()
                raise RuntimeError(
                    f"off-guard helper 逾 {self._JOIN_TIMEOUT:g}s 未归"
                    f"（{name} 挂死疑）——让位重试，已终止其子进程"
                )
            if "error" in box:
                raise box["error"]
            return box.get("value")

        return run


class _JoinUowStore:
    """同线程 active uow 时 join 外层事务的 store 代理（Req: F379 组合根缝）。

    Dispatch/Recovery 逐效果在 dispatch_effect/recovery_effect operation
    的 uow 内调 identity（F341/F342 effect 管道），而真实 IdentityService
    的 create_worker_identity/bind 各自开 uow——GitStore 单写者禁嵌套
    （既有 workflow 测试以 FakeIdentity 掩盖此冲突）。仅对 identity（及
    其专用 OperationService）注入本代理：同线程已有 active uow 即 join
    （identity 写随 effect 单事务提交/回滚——「效果＋记录同事务」同语
    义）；无 active uow 时直通原 uow。仅装配缝使用，业务服务禁仿。"""

    def __init__(self, store):
        self._store = store

    def uow(self):
        if self._store._in_uow():  # 只读谓词——join 而非嵌套
            return contextlib.nullcontext(self._store)
        return self._store.uow()

    def __getattr__(self, name):
        if name == "_store":  # copy/deepcopy 重建空实例时防递归
            raise AttributeError(name)
        return getattr(self._store, name)


class _ApprovalIdentityFace:
    """ApprovalIdentity Protocol＋F344 唤醒面对位（Req: F379 组合根缝）。

    ApprovalWorkflow orphan 判定需 get_principal/has_live_credential
    （Protocol 注记「真实注入适配归装配侧」——真实 IdentityService 无此
    二方法），唤醒另需 current_session；principal/live 读面直通裸 store
    （零写面，join 代理无必要）。"""

    def __init__(self, identity, store):
        self._identity = identity
        self._store = store

    def current_session(self, principal_id):
        return self._identity.current_session(principal_id)

    def get_principal(self, principal_id):
        return self._store.get_principal(principal_id)

    def has_live_credential(self, principal_id) -> bool:
        return any(
            rec.principal_id == principal_id and rec.revoked_at_ms is None
            for rec in self._store.credentials_v4_all()
        )


class _WorkerHomeSessions:
    """sessions 面包装：create 登记 sid→env（内存映射＋worker_home 注册行）
    并清扫 env 已消失的暂存条目（Req: F409 组合根缝）。清扫判据注入
    gitx.env_on_disk（缺省同语义 is_dir）。alive/inject 等消费面
    __getattr__ 直通（identity/response/review/timer/approval 同款共享）。"""

    def __init__(self, inner, home, on_disk=None):
        self._inner = inner
        self._home = str(home)
        self._on_disk = on_disk
        self._map = {}
        self._lock = threading.Lock()

    def create(self, env, boot, model=None, harness=None):
        with contextlib.suppress(OSError):  # 清扫 best-effort（不拦 dispatch）
            worker_home.sweep(self._home, self._on_disk)
        try:
            sid = self._inner.create(env, boot, model=model, harness=harness)
        except (DshUnavailable, PiUnavailable) as e:
            raise UnrecoverableEffectError(str(e)) from e  # Req: F411 契约3
        except RuntimeError as e:
            # W-1（F411 R1 B 册）：Dsh.create 225s 超时链越 _OffGuard 180s
            # join 预算——翻译须在本层（RuntimeError 于代理外层抛，内层看不见）；
            # 仅 dsh/pi 转译，oc 路径零改动（契约4）。
            if harness not in ("dsh", "pi"):
                raise
            raise UnrecoverableEffectError(str(e)) from e
        with contextlib.suppress(OSError):  # 登记失败只退化跨重启回退缝
            worker_home.record_session(self._home, env, sid)
        with self._lock:
            self._map[sid] = os.path.realpath(env)
        return sid

    def env_of(self, sid):
        with self._lock:
            return self._map.get(sid)

    def __getattr__(self, name):
        if name == "_inner":  # copy/deepcopy 重建空实例时防递归
            raise AttributeError(name)
        return getattr(self._inner, name)


class _WorkerHomeIdentityFace:
    """bind 成功后补拷 worker 牌进暂存 home 的 identity 面（Req: F409 组合根
    缝，_ApprovalIdentityFace 同构）。拦两缝：bind_pointer（dispatch bind 效果）
    与 redispatch_worker_identity（recovery 重派内部 bind）；其余 __getattr__
    透传（current_session/create_worker_identity 等 effect 消费面）。补拷
    best-effort：bind 已提交账（operation 在案、重放零重执行——补拷失败再抛
    只会炸掉已成功的 run），OSError 吞＝该 worker 解析落空走既有节流与
    recovery 重派收敛。env 缺失回退 worker_home 注册行（跨重启重放缝）。"""

    def __init__(self, identity, home, sessions_face, store=None):
        self._identity = identity
        self._home = str(home)
        self._sessions_face = sessions_face
        self._store = store  # Req: F410 fail-closed 权威校验读面

    def bind_pointer(self, principal_id, session_id, pointer_file) -> dict:
        out = self._identity.bind_pointer(principal_id, session_id, pointer_file)
        self._stage(principal_id, session_id)
        return out

    def redispatch_worker_identity(self, task_id, new_session_id) -> dict:
        out = self._identity.redispatch_worker_identity(task_id, new_session_id)
        self._stage(out["credential"].principal_id, new_session_id)
        return out

    def _journal_staged(self, principal_id, env):
        """Req: F410 fail-closed：journal 有权威 env 记录时，注册 env 须与
        之一致才暂存——发散行绝不暂存，杜绝把 token 暂存进别的 env。无
        任务行／无权威记录（未 dispatch、run 在飞缝）无从比对＝沿用
        F409 行为放行。"""
        if self._store is None:
            return True
        rows = [r for r in self._store.tasks_v4_all()
                if r.get("assignee_principal_id") == principal_id]
        if len(rows) != 1:
            return True
        journal, _base, err = recorded_env(self._store, rows[0]["id"])
        return err is not None or journal == os.path.realpath(env)

    def _stage(self, principal_id, session_id):
        env = self._sessions_face.env_of(session_id) \
            or worker_home.session_env(self._home, session_id)
        if env is None:
            return
        if not self._journal_staged(principal_id, env):
            return  # 发散行 fail-closed：不暂存 token
        with contextlib.suppress(OSError):
            worker_home.stage_token(self._home, env, principal_id, session_id)

    def __getattr__(self, name):
        if name == "_identity":
            raise AttributeError(name)
        return getattr(self._identity, name)


class V4Stack:
    """v4 全栈组合根（P3 终态面）：单实例＝单 home；零常驻线程。"""

    def __init__(
        self,
        home,
        *,
        host,
        oc=None,
        gitx=None,
        clock=None,
        status_provider=None,
        artifact_keep=50,
        dsh=_UNSET,
        pi=_UNSET,
        spawns=None,  # Req: F418 spawn 簿——只灌 gitx 侧代理，向后兼容
    ):
        if host is None:  # 生产宿主缝禁缺省伪造（Task2 落真件）
            raise ValueError(
                "host 须注入（CompletionGate 宿主缝；Task2 "
                "ProductionCompletionHost，本单测试注桩）"
            )
        if home is None or not str(home).strip():
            raise ValueError("home 须非空（AGORA_HOME 配置缺失）")
        self.home = os.fspath(home)
        # 旋钮先读（坏值 fail-fast 于开 journal 前任何动土——v3 compose 同位）
        self.max_concurrent = gate_max_concurrent_from_env()
        if (
            isinstance(artifact_keep, bool)
            or not isinstance(artifact_keep, int)
            or artifact_keep <= 0
        ):
            raise ValueError(f"artifact_keep 须为正整数（收到 {artifact_keep!r}）")
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.host = host
        self.oc, self.gitx = oc, gitx
        # Req: F432 模型规则：启动装载一次（操作者文件 daemon 只读，改后
        # 重启生效）；缺文件＝代码现值，坏文件装载即拒（fail-fast 旋钮口径）。
        self.model_rule = load_model_rule(self.home)
        # Req: F411 未注入即构造（home=栈 home，v3 先例）；显式 None＝面缺席。
        self.dsh = Dsh(home=self.home) if dsh is _UNSET else dsh
        self.pi = Pi(home=self.home) if pi is _UNSET else pi
        self.store = GitStore(os.path.join(self.home, "state"), clock=self.clock)
        self.operations = OperationService(self.store, clock=self.clock)
        self.gate_resources = GateResources(self.home, self.max_concurrent)
        # Req: F411 三面进路由器：dsh/pi create 到容器面，opencode 仍到 oc（契约4）。
        face = HarnessRouter(oc, self.dsh, self.pi)
        # F403 生产接线：sessions 适配器整体 off-guard（UoW 守卫按线程换装，
        # 真网关 oc HTTP 须在 helper 线程跑——单实例包装保 identity/
        # dispatch/recovery/response/review/timer/approval 七处 assertIs 共享）
        # Req: F409 外层再包 worker-home 缝：create 登记 sid→env＋清扫消失 env
        self.sessions = _WorkerHomeSessions(
            _OffGuard(SessionAdapter(face)), self.home,
            on_disk=(getattr(gitx, "env_on_disk", None)
                     if gitx is not None else None))
        # identity 走 join 代理＋专用 OperationService——effect uow 内真实
        # identity 调用（create_worker_identity/bind 各自开 uow）join 外层
        # 单事务而非嵌套（其余服务仍共享裸 store／同一 operations）
        identity_store = _JoinUowStore(self.store)
        self.identity = IdentityService(
            identity_store,
            OperationService(identity_store, clock=self.clock),
            home=self.home,
            clock=self.clock,
            sessions=self.sessions,
        )
        self.review = ReviewService(
            self.store, self.operations, clock=self.clock, sessions=self.sessions
        )
        gate = CompletionGate(
            self.store, self.operations, gitx=gitx, host=host, clock=self.clock
        )
        self.registry = WorkflowRegistry(self.store, clock=self.clock)
        # Req: F410 终态 env 回收：DELIVERED 结算位＋closed 重入/取消直迁/
        # 门尾取消/external 确认各挂点共享单实例（挂点在 UoW 外但多持
        # task_lock——gitx 经 _OffGuard 封顶 join 预算，挂死转 RuntimeError
        # 让锁；gitx 缺省 None＝装配留空合法，reclaimer=None 零效果）。
        # Req: F411 terminate 回调同经 _OffGuard——容器回收先停容器再删盘。
        reclaimer = (
            EnvReclaimer(_OffGuard(gitx, spawns), self.store, self.operations,
                         home=self.home,
                         terminate=_OffGuard(face).terminate_env)
            if gitx is not None else None
        )
        self.completion = CompletionWorkflow(
            self.registry, self.operations, self.review, gate,
            reclaimer=reclaimer, clock=self.clock
        )
        self.tasks = TaskService(
            self.store,
            self.operations,
            clock=self.clock,
            gate_state=gate.in_gate,
            completion=self.completion,
            ancestry=(gitx.is_ancestor if gitx is not None else None),
            root_principal_id=ROOT_PRINCIPAL_ID,
            reclaimer=reclaimer,
        )
        self.mailbox = MailboxService(self.store, self.operations, clock=self.clock)
        self.timer_service = TimerService(
            self.store, self.operations, tasks=self.tasks, clock=self.clock
        )
        self.approval_service = ApprovalService(
            self.store, self.operations, tasks=self.tasks, clock=self.clock
        )
        self.response = ResponseWorkflow(
            self.registry,
            self.operations,
            identity=self.identity,
            sessions=self.sessions,
            clock=self.clock,
        )
        # Req: F382——identity 直喂 dispatch 的 bind 效果经 bind_pointer 缝
        # （identity 走 _JoinUowStore＋专用 OperationService：effect uow 内
        # create_worker_identity/bind_pointer join 单事务，零嵌套 UoW）。
        # Req: F409——bind 面走 worker-home 包装：bind 成功后补拷 worker 牌
        # 进暂存 home（dispatch 与 recovery 共一包装实例）；F410 发散行
        # fail-closed。
        self.dispatch = DispatchWorkflow(
            self.registry,
            self.tasks,
            self.operations,
            gitx=_OffGuard(gitx, spawns) if gitx is not None else None,
            sessions=self.sessions,
            identity=_WorkerHomeIdentityFace(self.identity, self.home,
                                             self.sessions, self.store),
            model_rule=self.model_rule,  # Req: F432 落定规则
            clock=self.clock,
        )
        self.recovery = RecoveryWorkflow(
            self.registry,
            self.tasks,
            self.operations,
            gitx=_OffGuard(gitx, spawns) if gitx is not None else None,
            sessions=self.sessions,
            identity=_WorkerHomeIdentityFace(self.identity, self.home,
                                             self.sessions, self.store),
            model_rule=self.model_rule,  # Req: F432 落定规则
            clock=self.clock,
        )
        self.timer_workflow = TimerWorkflow(
            self.store,
            self.operations,
            identity=self.identity,
            sessions=self.sessions,
            clock=self.clock,
        )
        self.approval_workflow = ApprovalWorkflow(
            self.store,
            self.operations,
            self.approval_service,
            identity=_ApprovalIdentityFace(self.identity, self.store),
            sessions=self.sessions,
            clock=self.clock,
        )
        self.plan_service = PlanService(
            self.store, self.operations, tasks=self.tasks, clock=self.clock
        )
        self.wiki_service = WikiService(self.store, self.operations, clock=self.clock)
        self.repo_service = RepoService(self.store, self.operations, clock=self.clock)
        self.artifact_service = ArtifactService(
            os.path.join(self.home, "state", "gate-artifacts"),
            self.tasks,
            keep=artifact_keep,
            clock=self.clock,
        )
        self.event_service = EventService(
            self.store, self.operations, tasks=self.tasks, clock=self.clock
        )
        self.ledger_service = LedgerService(
            self.store, self.home, self.operations, clock=self.clock
        )
        # runtime status provider 缺供 None 禁伪造（stack provider 只透传 http 面）
        # Req: F432 —— 规则视图进 effective_config、可用名单经 oc 取进
        # models（只填 provider 缺供位；oc 缺席/不可达＝缺供 None 禁伪造）。
        self.system_service = SystemService(
            self.store, self.operations, None, clock=self.clock,
            model_rule=self.model_rule,
            models_provider=self._models_available,
        )
        self.workflow_service = WorkflowService(self.store)
        self.http_app = P3OpsHttpV4(
            service=self.identity,
            task_service=self.tasks,
            mailbox=self.mailbox,
            review=self.review,
            completion=self.completion,
            workflow_service=self.workflow_service,
            timer=self.timer_service,
            approval=self.approval_service,
            plan=self.plan_service,
            wiki=self.wiki_service,
            repo=self.repo_service,
            artifact=self.artifact_service,
            event=self.event_service,
            ledger=self.ledger_service,
            system=self.system_service,
            store=self.store,
            home=self.home,
            status_provider=status_provider,
            response=self.response,
            dispatch=self.dispatch,
        )
        self.started = False

    def start(self):
        """仅 bootstrap root（幂等，已有 live 原样返回）＋started 旗：
        零线程/零监听/零 flock，禁再动 registry（workflow 构造器已在
        构造期 register/activate）。"""
        view = self.identity.bootstrap_root()
        self.started = True
        return view

    def _models_available(self):
        """Req: F432 可用名单（system.status models 缺供位）：oc 缺席、
        无 models 面、任何取败（OcUnavailable/形状漂移 AttributeError 等
        ——F56 实证 oc 端点形状漂移史）＝None 缺供禁伪造，不合成空表；
        缺陷面在本方新接的读面捕获宽度，oc.models() 自身加固另行单。
        shortcut: 每 status 活调 2×HTTP（oc 半死最坏 ~20s 拖诊断面），
        短 TTL 缓存待后续单（评审轮2 o5 缓修裁决）。"""
        fn = getattr(self.oc, "models", None) if self.oc is not None else None
        if not callable(fn):
            return None
        try:
            return fn()
        except Exception:  # noqa: BLE001 —— 取败＝缺供（读面禁 500）
            return None

    def health_tick(self) -> dict:
        """扫 tasks_v4_all 中 running 行：绑定 session 缺席（未 bind）或
        alive 即跳过；仅 dead 才 recover（expected_version＝行版本、版本
        入 operation id）；逐任务隔离——ApiError 竞态（窗口内终态化/漂
        移）＋effect 族（Unrecoverable/Recoverable，如 project_dir 失踪
        落 failed run）＋网关 infra 错（OcUnavailable 等，网关不可达≠会
        话死）一律跳过本任务不炸整轮（v3 health 扫描同口径）。timer
        catch_up 与 approval sweep 同 tick 驱动。禁时间/空闲启发。"""
        recovered, skipped, skip_reasons = [], [], []
        for row in self.store.tasks_v4_all():
            if row.get("state") != "running":
                continue
            tid = row["id"]
            try:
                old = self.identity.current_session(row.get("assignee_principal_id"))
                if old is None or self.sessions.alive(old):
                    continue
                self.recovery.recover(
                    tid,
                    "session_dead",
                    expected_version=row["version"],
                    operation_id=f"health-{tid}-v{row['version']}",
                )
                recovered.append(tid)
            except Exception as e:  # noqa: BLE001 — 逐任务隔离（见 docstring）；v3 health 扫描同口径
                skipped.append(tid)
                # 留痕可观测（v3 无痕即失察同戒）：竞态/infra/永久坏行可区分
                skip_reasons.append(f"{tid}: {type(e).__name__}: {str(e)[:200]}")
        return {
            "recovered": recovered,
            "skipped": skipped,
            "skip_reasons": skip_reasons,
            "timer": self.timer_workflow.catch_up(),
            "approval": self.approval_workflow.sweep(),
        }
