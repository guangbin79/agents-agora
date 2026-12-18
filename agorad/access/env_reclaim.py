"""agorad.access.env_reclaim — 终态 env 回收 helper（Req: F410）。

access 孤岛：仅 stdlib＋agorad.access 兄弟模块。EnvReclaimer(task_id,
site)＝终态挂点单入口：recorded_env 解析 env→env_removed 确定性 oid
replay 探针（已回收重放零重执行——remove_env 非幂等：分支已删时
branch -D 会抛）→校验闸→remove_env（调用方保证 UoW 外执行——F403
教训：持 UoW 线程禁 subprocess）→worker_home.drop_env 随行清扫→
env_removed 记账。失败语义：校验不过或 remove_env 抛异常→落
reclaim_failed 带原因（error 入 result 不入 payload——canonical 稳定，
重放不炸 idempotency_conflict），永不触碰任务状态、不重开任务；记账
本身失败 stderr 留痕（F54 尽力而为）。

校验闸（记录里的 env 路径按不可信处理）：leaf 名须含 __wt-{task_id}、
realpath parent 须等于主检出 parent、lstat 不是符号链接、realpath 不
等于主检出路径；env 不在盘（lstat FileNotFoundError）视为过闸——
remove_env 自身收注册元数据与残留分支。__call__ 异常零穿出——回收
永不置换终态结果（挂点在终态提交之后）。
shortcut: 终态只回收当前权威记录的 env 及其分支，重建后遗留的旧 env
与旧分支不修（v3 F71 口径），历史残值归清扫类后续单。
shortcut: 校验闸与 remove_env 之间存在 TOCTOU 残窗（swap 成 symlink 后
resolve() 解引用删除）——前提是对 repo.parent 有本地写权（该权限本就
可不经此路径直接毁主检出），真修需 remove_env 走 O_NOFOLLOW（F410 契约
禁改 gitx.remove_env），归后续单；读面（verify/deliver/复用）对 journal
env 零闸＝信任模型边界——journal 污染等同 store/daemon 级妥协，对称闸
会破坏 fake-env 流（compose 夹具 /envs/{tid} 无命名约定）。
"""
import contextlib
import os
import pathlib
import stat
import sys

from agorad.access import worker_home
from agorad.access.effect_runner import recorded_env

__all__ = ["SYSTEM_PRINCIPAL", "EnvReclaimer"]

SYSTEM_PRINCIPAL = "system-agorad"  # 与 workflows.registry 同值（孤岛禁 import）


class EnvReclaimer:
    """终态回收单实例（closed/取消直迁/门尾取消三挂点共享）。"""

    def __init__(self, gitx, store, operations, *, home=None, terminate=None):
        self._gitx = gitx
        self._store = store
        self._operations = operations
        self._home = home
        # Req: F411 容器终止回调（组合根以路由器 terminate_env 填入）；
        # 缺省 None＝零效果，行为与本参数缺席时完全一致（F410 原语义）。
        self._terminate = terminate

    def __call__(self, task_id, site):
        """挂点入口：异常零穿出（回收永不置换终态结果）。"""
        try:
            return self.reclaim(task_id, site)
        except Exception as e:  # noqa: BLE001 ——记账/读面病同收口
            print(f"agorad-v4 env reclaim failed on {task_id}: {e}",
                  file=sys.stderr, flush=True)
            return None

    def reclaim(self, task_id, site):
        env, _base, err = recorded_env(self._store, task_id)
        if err is not None:
            return None  # 无权威记录＝无回收面，零效果
        payload = {"task_id": task_id, "env": env, "site": site}
        oid = f"{task_id}-env-reclaim-{pathlib.Path(env).name}"
        if self._operations.replay("env_removed", SYSTEM_PRINCIPAL, oid,
                                   payload, None) is not None:
            return None  # 已回收：确定性键重放零重执行
        reason = self._reject_reason(task_id, env)
        if reason is None:
            try:
                harness = (self._store.get_task_v4(task_id) or {}).get(
                    "harness")
                if (self._terminate is not None and harness in ("dsh", "pi")
                        and not self._terminate(harness, env)):
                    # Req: F411 容器先停再删盘（docker 子进程在挂点 UoW
                    # 外，经 _OffGuard 封顶预算）；异常走 reclaim_failed。
                    # W-2（F411 R1 B 册）：False＝从未 spawn（常态）或
                    # daemon 不可达（残余窗）——留痕不楔正常回收。
                    print(f"agorad-v4 env reclaim terminate failed "
                          f"({harness}) on {task_id}: {env}",
                          file=sys.stderr, flush=True)

                self._gitx.remove_env(env)  # UoW 外（挂点契约）
                with contextlib.suppress(Exception):
                    # F430/A册：集成检出随行回收（cancel 窗留盘残面；
                    # 失败不置换终态，重建收敛兜底）
                    row = self._store.get_task_v4(task_id) or {}
                    main = row.get("project_dir")
                    if main:
                        self._gitx.remove_integration(
                            f"{env}__gate", main)
                self._record("env_removed", oid, payload, None)  # 先落账后清扫
                if self._home is not None:
                    with contextlib.suppress(Exception):
                        worker_home.drop_env(self._home, env)  # 暂存随行清扫
                return env
            except Exception as e:  # noqa: BLE001 ——失败如实落账不置换终态
                reason = f"{type(e).__name__}: {e}"
        self._record("reclaim_failed", oid, payload, reason)
        return None

    def _reject_reason(self, task_id, env):
        """校验闸：不过闸返回拒因（记录路径不可信——宁拒不盲删）。"""
        p = pathlib.Path(env)
        if f"__wt-{task_id}" not in p.name:
            return f"env 名不在命名约定内: {p.name!r}"
        row = self._store.get_task_v4(task_id) or {}
        main = row.get("project_dir")
        if main:
            try:
                real, main_real = os.path.realpath(env), os.path.realpath(
                    str(main))
                if real == main_real:
                    return "env 等于主检出路径，拒绝删除"
                if (pathlib.Path(real).parent
                        != pathlib.Path(main_real).parent):
                    return (f"env parent 非主检出同级: "
                            f"{pathlib.Path(real).parent} != "
                            f"{pathlib.Path(main_real).parent}")
            except OSError as e:
                return f"路径解析失败: {e}"
        try:
            st = os.lstat(env)
        except FileNotFoundError:
            return None  # 已不在盘：remove_env 自身收注册与残留分支
        except OSError as e:
            return f"lstat 失败: {e}"
        if stat.S_ISLNK(st.st_mode):
            return "env 是符号链接，拒绝删除"
        return None

    def _record(self, action, oid, payload, error):
        """operation 记账：确定性 oid＋稳定 payload（error 入 result——
        canonical 稳定，重试原因不同也不炸重放）。"""

        def mutate():
            return {**payload, "error": error} if error else dict(payload)

        try:
            self._operations.execute(action, SYSTEM_PRINCIPAL, oid, payload,
                                     expected_version=None,
                                     current_version=lambda: None,
                                     mutate=mutate)
        except Exception as e:  # noqa: BLE001 ——审计尽力而为（F54）
            print(f"agorad-v4 env reclaim record failed ({action}): {e}",
                  file=sys.stderr, flush=True)
