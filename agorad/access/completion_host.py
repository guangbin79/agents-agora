"""agorad.access.completion_host — 生产完成宿主（Req: F380）。

access 孤岛：仅 stdlib＋agorad.access 兄弟模块（禁 import gateverify——
GATE_ENV_STRIP 剥离口径本地复制；DiskArtifactSink/notifier/gitx/store
全构造注入）。ProductionCompletionHost＝CompletionGate 生产宿主端口，
实现 verify_env/verify_integration/deliver/notify 四效果。

_off_guard（helper 线程 join）：GitStore UoW 持锁线程守卫禁
subprocess/socket（gitstore._BLOCKED），而四效果真面（verify 子进程、
merge_ff、oc inject、gate_resources.acquire 的 repo 锁路径 git 探针）
全是子进程/socket——统一进 helper 线程，结果盒传值/异常回主线程；主
线程只做 store 账面（UoW owner 读＋ambient 写）与 join 等待。gate_
resources 每效果独立 acquire(row.project_dir)→finally release；goal
「主线程等 flock 合法」被实证收窄：纯 flock 合法、GateResources.acquire
内含 git 子进程不合法（评审实测 UnitOfWorkViolation）——acquire 与真
效果同段进 helper，锁语义零变化。

结果矩阵：verify cmd rc!=0/超时（killpg 收杀记 124）→outcome=failed 并
记 artifact（extra 携 effect_id）；spawn OSError（cwd/env 病）与 dispatch
build_env 记录缺失/非法、cmd 未登记→outcome=infra_error 带 error；
notify 网关注入瞬断→RecoverableGateError（穿 UoW 回滚零记录，重试重执
行）；OOB 交付 head=None→跳 git 返 outcome=delivered。managed 集成相位
（F430）：目标支 tip（local_branch_sha 权威定基）建 detached 集成检出
＋rebase_onto 重放 env 提交——冲突→outcome=conflict（清单 notify_body
出参取证，由 gate 记账相位经 announce 两步送达 worker——F431 命令相位
锁外零 store 写面）；干净→重放 tip 上跑验收（cwd=集成检出）。managed 交付（F430/终闸 C1）：交付源＝verify_integration 效果记录的重放
tip（账面，worker 不可写）——经 workflow plan 线入宿主，ff_sha 快进
（ok→delivered、non-ff→head_changed——主支在验证后又动了，退回 worker
不判死）；集成记录缺失/非法→failed integration_missing fail-closed，
绝不回退 env 直并（盘面 worker 同 uid 可写：检出可挪可删、env 分支可改
写）；交付/退回后回收集成检出；git 机械病→infra_error。宿主
不建去重表——重放幂等靠 gate probe-first＋ff already-up-to-date
幂等＋ambient 消息 id 由 (task,to,body) 确定性派生。

notifier＝ambient 适配器（AmbientNotifier）：store.put_message_v4 直写
落当前事务（禁经 MailboxService——嵌套 UoW），返回 to 的活绑定 sid 供
host 统一经 _off_guard 注入。store/sessions/gate_resources 为组合根迟
绑属性（V4Stack 单源构造 GitStore/GateResources/SessionAdapter——构造
顺序 chicken-egg，main 组合后即接同实例）。
"""
import atexit
import contextlib
import hashlib
import os
import re
import signal
import subprocess
import sys
import threading
import time

from agorad.access.completion_gate import RecoverableGateError
from agorad.access.effect_runner import recorded_env

__all__ = ["AmbientNotifier", "ProductionCompletionHost"]

_TAIL = 2000        # 通知面输出尾截断（v3 同口径）
_KILL_GRACE = 2     # 超时杀组后收尸宽限（逃逸后代持管道弃读）
_JOIN_SLACK = 10    # helper join 预算＝verify_timeout＋slack（子进程杀组
# ＋收尸宽限后仍须归位；逾时＝底层挂死——Recoverable 让位，防 t.join()
# 无界楔死 store 单写者锁（B 册 R1）；僵尸 helper 持 repo flock 待进程
# 重启由内核回收，恢复需重启）
_SHA40 = re.compile(r"[0-9a-f]{40}\Z")  # F430 交付源形状闸
_BODY_CAP = 500     # F430/C2 冲突清单进消息 body 的长度帽


def _conflict_body(files):
    """F430/C2：冲突清单进消息 body 前消毒——控制符/换行以 repr 形转义
    （防经 system 署名消息注入 worker 回合/伪造任务通道），整体截断；
    账面记录保持原值（取证面不动）。"""
    parts = [p if p.isprintable() and not any(c in p for c in "\n\r\t")
             else repr(p) for p in files]
    return (", ".join(parts) or "（取证缺席）")[:_BODY_CAP]
# 与 v3 gateverify.GATE_ENV_STRIP 同口径的历史副本（Req: F420 原件已删，
# 本地副本即唯一口径——两处同步改的纪律不再适用，改动即本文件自审）
_ENV_STRIP = frozenset({"AGORA_HOME", "AGORAD_URL", "AGORA_OC_URL",
                        "AGORA_OC_PASSWORD"})
_SYS_PRINCIPAL = "system-agorad"

# 在飞 verify 进程组登记（B 册 R1 退出收杀）：SIGTERM/INT/HUP 经 main
# handler SystemExit→解释器退出→atexit 整组 SIGKILL，孤儿不再持 env
# git index.lock 至自然结束；SIGKILL 窗口无法兜底（内核不跑 atexit）
# ＝接受面（shortcut）。只杀本进程 spawn 的组（同机多 daemon 互不误杀）
_LIVE_PGIDS = set()


def _reap_live_pgids():
    for pgid in list(_LIVE_PGIDS):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass  # 与正常退出竞速：组已消失即无需补杀


atexit.register(_reap_live_pgids)


class AmbientNotifier:
    """ambient 通知适配器：直写 store.put_message_v4 落当前事务。"""

    def __init__(self, clock=None):
        self._clock = clock or (lambda: int(time.time() * 1000))

    def post(self, store, task_id, to_principal_id, body):
        """当前 UoW 内落 task 通道 result 消息；返回 to 的活绑定 sid 或
        None（inject 归 host 统一 helper 线程执行）。id 由 (task,to,body)
        确定性派生——重试重写同 id 被 store 幂等收敛，零重复。"""
        mid = "msg-" + hashlib.sha256(
            f"{task_id}\n{to_principal_id}\n{body}".encode()
        ).hexdigest()[:12]
        store.put_message_v4({
            "id": mid, "sequence": 0, "channel": "task", "kind": "result",
            "task_id": task_id, "repo": None,
            "from_principal_id": _SYS_PRINCIPAL,
            "to_principal_id": to_principal_id, "body": body, "tag": None,
            "created_at_ms": self._clock(), "wake": True})
        binding = store.get_session_binding(to_principal_id)
        if binding is not None and binding.get("active") is True:
            return binding.get("session_id")
        return None


class ProductionCompletionHost:
    """CompletionGate 生产宿主：四效果结果矩阵（模块 docstring 全录）。"""

    def __init__(self, gitx, artifact_sink, notifier, *, store=None,
                 verify_timeout=300, sessions=None, clock=None):
        self.gitx = gitx
        self.artifact_sink = artifact_sink
        self.notifier = notifier
        self.verify_timeout = verify_timeout
        self._clock = clock or (lambda: int(time.time() * 1000))
        # 组合根迟绑（V4Stack 单源构造；main 组合后即接同实例）
        self.store = store
        self.sessions = sessions
        self.gate_resources = None  # None＝免锁（测试直构；生产必接）

    # ---- helper 线程执行（UoW 守卫下真效果唯一通道） ----

    def _off_guard(self, fn, timeout=None):
        """timeout 秒内 helper 未归＝底层挂死（join 无界会楔死 store 单写
        者锁——B 册 R1）→RecoverableGateError 让位；僵尸 daemon 线程与
        其所持 repo flock 待进程重启内核回收（shortcut 见 _JOIN_SLACK）。"""
        box = {}

        def _run():
            try:
                box["value"] = fn()
            except BaseException as e:  # noqa: BLE001 ——原样穿回主线程
                box["error"] = e

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        t.join(timeout)
        if t.is_alive():
            raise RecoverableGateError(
                f"效果 helper 线程逾 {timeout:g}s 未归（git/子进程挂死疑）"
                "——让位重试，恢复需重启")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _join_budget(self):
        return (self.verify_timeout + _JOIN_SLACK
                if self.verify_timeout and self.verify_timeout > 0
                else None)

    def _repo_effect(self, row, fn):
        """repo 效果段：gate_resources.acquire（含 git 锁路径探针）→
        fn→finally release 整段进 helper（见模块 docstring 实证注记）。
        无闸/无 project_dir＝仍走 helper（verify/merge 恒含子进程）。"""
        res = self.gate_resources
        repo = (row or {}).get("project_dir")

        def run():
            if res is None or not repo:
                return fn()
            handle = res.acquire(repo)
            try:
                return fn()
            finally:
                handle.release()

        return self._off_guard(run, self._join_budget())

    # ---- dispatch 证据解析（env 权威＝build_env effect 记录） ----

    def _resolve_env(self, task_id):
        """返回 (env_dir, error)；缺失/非法 fail-soft 落 infra_error
        （读面 fail-closed 分工在 CompletionGate，宿主不抛）。Req: F410
        回退：recorded_env 派发记录之后认最新 succeeded recovery run 的
        create_session 记录——确实重建过之后，验证与 deliver 解析到新
        路径，merge_ff 快进新分支。"""
        env, _base, err = recorded_env(self.store, task_id)
        if err is not None:
            return None, err
        return env, None

    # ---- verify_env / verify_integration ----

    def verify_env(self, task_id, *, head, base, effect_id):
        return self._verify(task_id, "verify_env", effect_id)

    def verify_integration(self, task_id, *, head, base, effect_id):
        row = self.store.get_task_v4(task_id)
        if row is None:
            return {"outcome": "infra_error",
                    "error": f"task 不存在: {task_id}"}
        if (row.get("delivery") or {}).get("deliverable", "managed") \
                != "managed":  # OOB/external 无合并面——照旧 env 内复跑
            return self._verify(task_id, "verify_integration", effect_id)
        return self._verify_integration_managed(row, task_id, effect_id)

    def _verify_integration_managed(self, row, task_id, effect_id):
        """F430 集成一步：目标支 tip（local_branch_sha 权威定基，非
        build_integration 的 baseline）建 detached 集成检出，rebase_onto
        把 env 分支提交重放上去（env 分支不被改写）。冲突→outcome=
        conflict（conflicts 出参取证，F105）＋清单 notify_body 由 gate
        记账相位经 announce 两步送达 worker（F431——命令相位锁外零
        store 写面）；干净→以重放 tip 跑验收（cwd=集成检出，不再 env
        复跑），检出留盘交付相位 ff 快进用（deliver 尾回收）。"""
        cmd = (row.get("verify") or {}).get("cmd")
        env, err = self._resolve_env(task_id)
        if err is not None:
            return {"outcome": "infra_error", "error": err}
        if not isinstance(cmd, str) or not cmd.strip():
            return {"outcome": "infra_error",
                    "error": f"task {task_id} verify cmd 未登记"}
        target = row.get("project_dir")
        if not target:
            return {"outcome": "infra_error",
                    "error": f"task {task_id} project_dir 缺失"}
        branch = row.get("target_branch")
        started = self._clock()

        def run():
            integ = f"{env}__gate"  # v3 惯例（F137）：env 路径 +__gate
            t1 = self.gitx.local_branch_sha(
                target, branch or self.gitx.symref(target))
            self.gitx.build_integration_at(target, integ, t1)
            conflicts: list = []
            r = self.gitx.rebase_onto(env, integ, conflicts)
            if r == "conflict":
                with contextlib.suppress(Exception):  # 回收尽力而为——残留由复跑重建收敛
                    self.gitx.remove_integration(integ, target)
                return {"outcome": "conflict", "conflict_files": conflicts,
                        "integration_dir": integ}
            rc, out = self._run_cmd(integ, cmd)
            if rc != 0:  # 质量红＝无交付相位：回收后再退（重建收敛）
                with contextlib.suppress(Exception):
                    self.gitx.remove_integration(integ, target)
            return {"outcome": "passed" if rc == 0 else "failed",
                    "integration_sha": r, "integration_dir": integ,
                    "rc": rc, "output": out}

        try:
            out = self._repo_effect(row, run)
        except (OSError, RuntimeError) as e:  # spawn/cwd 族与 git 机械病
            self._record(task_id, "verify_integration", env, cmd, None, "",
                         started, effect_id, error=e)
            return {"outcome": "infra_error", "error": str(e)}
        integ = out["integration_dir"]
        if out["outcome"] == "conflict":
            files = out.get("conflict_files") or []
            shown = _conflict_body(files)
            self._record(task_id, "verify_integration", integ, cmd, None,
                         "", started, effect_id,
                         error=f"rebase_conflict: {shown}")
            # Req: F431 命令相位锁外零 store 写面——清单经 notify_body
            # 由 gate 记账相位（UoW 内）经 announce 两步送达 worker。
            return {"outcome": "conflict", "conflict_files": files,
                    "notify_body": f"任务 {task_id} 交付冲突（主支已前移，"
                                   f"重放冲突）——任务退回重做；冲突文件: "
                                   f"{shown}"}
        self._record(task_id, "verify_integration", integ, cmd,
                     out["rc"], out["output"], started, effect_id)
        return {"outcome": out["outcome"],
                "integration_sha": out["integration_sha"],
                "integration_dir": integ}

    def _verify(self, task_id, phase, effect_id):
        row = self.store.get_task_v4(task_id)
        if row is None:
            return {"outcome": "infra_error",
                    "error": f"task 不存在: {task_id}"}
        cmd = (row.get("verify") or {}).get("cmd")
        env, err = self._resolve_env(task_id)
        if err is not None:
            return {"outcome": "infra_error", "error": err}
        if not isinstance(cmd, str) or not cmd.strip():
            return {"outcome": "infra_error",
                    "error": f"task {task_id} verify cmd 未登记"}
        started = self._clock()

        def run():
            return self._run_cmd(env, cmd)

        try:
            rc, out = self._repo_effect(row, run)
        except (OSError, RuntimeError) as e:  # spawn/cwd 族与 git 机械病
            self._record(task_id, phase, env, cmd, None, "", started,
                         effect_id, error=e)
            return {"outcome": "infra_error", "error": str(e)}
        self._record(task_id, phase, env, cmd, rc, out, started, effect_id)
        return {"outcome": "passed" if rc == 0 else "failed"}

    def _run_cmd(self, env_dir, cmd):
        """verify 真执行（start_new_session 自立进程组＋超时 killpg 整组；
        env 剥离 daemon 旋钮/凭据变量——GATE_ENV_STRIP 同口径）。进程组
        在册 _LIVE_PGIDS：daemon 退出路径 atexit 整组收杀（B 册 R1）。"""
        child_env = {k: v for k, v in os.environ.items()
                     if k not in _ENV_STRIP}
        proc = subprocess.Popen(cmd, shell=True, cwd=env_dir, env=child_env,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                start_new_session=True)
        _LIVE_PGIDS.add(proc.pid)
        try:
            try:
                out, _ = proc.communicate(timeout=self.verify_timeout)
            except subprocess.TimeoutExpired:
                self._kill_group(proc.pid)
                try:
                    out, _ = proc.communicate(timeout=_KILL_GRACE)
                except subprocess.TimeoutExpired:
                    out = ""
                return 124, out or ""  # 124＝overrun 惯例位
            return proc.returncode, out or ""
        finally:
            _LIVE_PGIDS.discard(proc.pid)

    @staticmethod
    def _kill_group(pgid):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:  # 与正常退出竞速：组已消失即无需补杀
            pass

    def _record(self, task_id, phase, env, cmd, rc, output, started,
                effect_id, error=None):
        """产物落盘尽力而为（留痕失败不置换效果结果——F54 口径）；
        extra 恒携 effect_id（重放对账键）。"""
        try:
            self.artifact_sink.record(
                task_id, phase, env, cmd, rc, (output or "")[-_TAIL:],
                started, self._clock(), error=error,
                extra={"effect_id": effect_id})
        except Exception as e:  # noqa: BLE001 ——sink 病不回滚门效果
            print(f"agorad-v4 artifact record failed on {task_id}: {e}",
                  file=sys.stderr, flush=True)  # stderr：daemon stdout 恒 ready 单行

    # ---- deliver ----

    def deliver(self, task_id, *, head, base, effect_id,
                integration_sha=None):
        if head is None:  # OOB：workflow 侧决定，宿主跳 git 直达
            return {"outcome": "delivered"}
        row = self.store.get_task_v4(task_id)
        if row is None:
            return {"outcome": "infra_error",
                    "error": f"task 不存在: {task_id}"}
        env, err = self._resolve_env(task_id)
        if err is not None:
            return {"outcome": "infra_error", "error": err}
        target = row.get("project_dir")
        if not target:
            return {"outcome": "infra_error",
                    "error": f"task {task_id} project_dir 缺失"}
        branch = row.get("target_branch")
        if not isinstance(integration_sha, str) \
                or not _SHA40.fullmatch(integration_sha):
            # F430/终闸C1：managed 交付源＝验证记录的重放 tip（账面，
            # worker 不可写）——集成记录缺失 fail-closed，绝不回退 env
            # 直并（盘面 worker 同 uid 可写：检出可挪可删、env 分支可被
            # 改写，均不可作交付源）
            return {"outcome": "failed", "error": "integration_missing"}

        def merge():
            ff = self.gitx.ff_sha(target, integration_sha, branch)
            with contextlib.suppress(Exception):  # 交付/退回后回收（尽力而为；复跑重建收敛）
                self.gitx.remove_integration(f"{env}__gate", target)
            return ff

        try:
            ff = self._repo_effect(row, merge)
        except (OSError, RuntimeError) as e:
            return {"outcome": "infra_error", "error": str(e)}
        if ff == "ok":
            return {"outcome": "delivered"}
        if ff == "non-ff":
            # F430 主支在集成验证后又动了：head_changed 收口退回 worker，
            # 不判死不门内重走（workflow 映射 _settle_head_changed reopened）
            return {"outcome": "head_changed", "error": "non_ff"}
        return {"outcome": "failed", "error": f"ff_sha: {ff}"}

    # ---- notify ----

    def notify(self, task_id, *, effect_id):
        row = self.store.get_task_v4(task_id)
        if row is None:
            return {"sent": False}
        delivery = row.get("delivery") or {}
        if row.get("state") == "closed":
            body = f"任务 {task_id} 已交付（closed）"
        elif delivery.get("status") == "awaiting_external":
            body = (f"任务 {task_id} 全绿驻留 awaiting_external"
                    "——外部交付确认走 task.deliver")
        else:
            body = f"任务 {task_id} 完成推进（{row.get('state')}）"
        self._push(row, task_id, body)
        return {"sent": True}

    def _push(self, row, task_id, body):
        """两步通知面（F430 冲突清单与 notify 共用）：post 落当前事务＋
        inject 注入会话（helper 线程）。注入瞬断＝RecoverableGateError
        （效果回滚零记录，重试重执行；post 确定性 id 防重复落账）。"""
        to = (row.get("assignee_principal_id")
              or row.get("owner_principal_id"))
        sid = self.notifier.post(self.store, task_id, to, body)
        if sid is not None and self.sessions is not None:
            try:
                self._off_guard(lambda: self.sessions.inject(sid, body),
                                self._join_budget())
            except RecoverableGateError:
                raise  # join 逾时让位语义保持（重试待恢复）
            except Exception as e:  # 网关瞬断＝可重试（Recoverable 穿 UoW）
                raise RecoverableGateError(
                    f"notify inject 瞬时失败: {e}") from e

    def announce(self, task_id, body):
        """F431 记账相位的两步通知：gate 在 UoW 内补投 verify 效果延后
        的 store 写面（冲突清单）——调用方保证身处 UoW（post 落当前
        事务；inject 走 helper 线程不触守卫）。"""
        self._push(self.store.get_task_v4(task_id), task_id, body)
