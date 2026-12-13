"""agorad.application.workflow — v4 WorkflowService（Req: F343）。

只读 workflow run 可观测面（get/list）：直读 store 最新版本快照，零写零
operation；scope 同 task 可见性（root 全量／dispatcher own＋parent/
after 后代闭包／worker assignee=self 或直接 own，task 缺席 fail-closed）；
get 缺席/foreign 同形 None 不漏存在性；list name/state 过滤＋run id
keyset 分页（limit 1..50）。规则全录 docs/reqs/entries/F343.md。
"""
from typing import Protocol, runtime_checkable

from agorad.api import ApiError
from agorad.model import Role, WorkflowName, WorkflowRunState

__all__ = ["WorkflowService", "WorkflowStore"]


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


@runtime_checkable
class WorkflowStore(Protocol):
    """workflow run 持久化最小面（真实存储同形子集，实例注入）。"""

    def get_workflow_run(self, run_id): ...
    def workflow_runs_all(self): ...
    def get_task_v4(self, task_id): ...
    def tasks_v4_all(self): ...


class WorkflowService:
    """workflow get/list 只读可观测面（零写零 operation）。"""

    def __init__(self, store: WorkflowStore):
        self._store = store

    # ---- 共用小闸（同 task/mailbox 口径） ----

    @staticmethod
    def _role(role):
        if isinstance(role, Role):
            return role
        try:
            return Role(role)
        except ValueError:
            raise _invalid(f"未知 role: {role!r}") from None

    @staticmethod
    def _seg(principal_id):
        if not isinstance(principal_id, str) or not principal_id:
            raise _invalid("principal_id 须非空 str")
        return principal_id

    # ---- 读取（scope 三级，只读零 operation） ----

    def get(self, actor_principal_id, actor_role, run_id):
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        if not isinstance(run_id, str) or not run_id:
            raise _invalid("run_id 须非空 str")
        row = self._store.get_workflow_run(run_id)
        if row is None or not self._visible(actor, role, row):
            return None  # 缺席与 scope 外同形——不漏存在性
        return row

    def list(self, actor_principal_id, actor_role, *, name=None,
             state=None, page_token=None, limit=20):
        role = self._role(actor_role)
        actor = self._seg(actor_principal_id)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise _invalid("limit 须 int 1..50（bool 拒）")
        if page_token is not None and (not isinstance(page_token, str)
                                       or not page_token):
            raise _invalid("page_token 须非空 str run id（或缺省）")
        for nm, v, enum in (("name", name, WorkflowName),
                            ("state", state, WorkflowRunState)):
            if v is None:
                continue
            if not isinstance(v, str):
                raise _invalid(f"{nm} 须 str 或缺省")
            try:
                enum(v)
            except ValueError:
                raise _invalid(f"未知 {nm}: {v!r}") from None
        # scope 集每调用一次（行不变量，同 mailbox 口径）
        task_vis = (self._dispatch_visible(actor)
                    if role is Role.DISPATCHER else None)
        rows = [r for r in self._store.workflow_runs_all()
                if (name is None or r["name"] == name)
                and (state is None or r["state"] == state)
                and self._visible(actor, role, r, task_vis=task_vis)]
        rest = [r for r in rows if r["id"] > page_token] \
            if page_token else rows
        page = rest[:limit]
        return {"items": page,
                "next_page_token": page[-1]["id"]
                if len(rest) > limit else None}

    def _visible(self, actor, role, row, *, task_vis=None):
        """run 可见性＝task 可见性（owner 语义）：root 全量；dispatcher
        任务闭包；worker assignee=self 或直接 own；task 缺席 fail-closed。"""
        if role is Role.ROOT:
            return True
        task = self._store.get_task_v4(row["task_id"])
        if task is None:
            return False  # task 缺席：非 root 不见（同形不漏存在性）
        if role is Role.DISPATCHER:
            vis = task_vis if task_vis is not None \
                else self._dispatch_visible(actor)
            return row["task_id"] in vis
        return (task.get("assignee_principal_id") == actor
                or task["owner_principal_id"] == actor)

    def _dispatch_visible(self, actor):
        """dispatcher 任务可见集：own ＋ parent/after 后代闭包（同 task）。"""
        rows = self._store.tasks_v4_all()
        vis = {r["id"] for r in rows if r["owner_principal_id"] == actor}
        changed = True
        while changed:
            changed = False
            for r in rows:
                if r["id"] in vis:
                    continue
                if r.get("parent_task_id") in vis \
                        or set(r.get("after") or ()) & vis:
                    vis.add(r["id"])
                    changed = True
        return vis
