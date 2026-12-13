"""agorad.application.task_projection — v4 统一投影与分类单源（Req: F331）。

TaskProjection 从 application.task 拆出（旧 import 面兼容——task.py
re-export 同一对象，本模块可独立导入）。分类词汇统一为 None/queued/
stale_candidate/busy_round/fresh：F328 自定义 ready/attention/dispatched
与 F329 stalled 旧口径 dropped/superseded（替代关系见
docs/reqs/entries/F331.md）。classify 为唯一分类入口，五视图共用；
history/diff 响应经 redact 递归脱敏。投影层零存储依赖（AST 锁）。
"""
import dataclasses

from agorad.model import TaskResource, TaskState

__all__ = ["TaskProjection", "redact"]

DEFAULT_REVIEW = {"mode": "verify_only", "policy_version": 1}
_FRESH_MAX_MS = 20 * 60 * 1000  # fresh/stale_candidate 阈（v3 同款 20min）
_BUCKETS = {"active": frozenset({"todo", "dispatched", "running", "reopened"}),
            "attention": frozenset({"blocked", "verify_failed"}),
            "done": frozenset({"done"}), "merged": frozenset({"merged",
                                                              "closed"}),
            "cancelled": frozenset({"cancelled"})}
_TERMINAL = frozenset(s.value for s in (TaskState.MERGED, TaskState.CLOSED,
                                        TaskState.CANCELLED))  # 单源派生
_REDACT_KEYS = frozenset({"token", "token_sha256", "credential", "secret"})


def redact(obj):
    """递归脱敏 token/token_sha256/credential/secret 键（键名大小写不敏
    感；F331：history/diff 响应不得含 token）。"""
    if isinstance(obj, dict):
        return {k: redact(v) for k, v in obj.items()
                if k.casefold() not in _REDACT_KEYS}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


class TaskProjection:
    """v4 list 投影（Req: F328/F331）：classify 单源；summary/detail/
    board/diagnostic/marks 五视图共用。终态或无 assignee 分类恒 None。"""

    @staticmethod
    def classify(row, tasks_map, now_ms, *, worker_busy=None,
                 gate_state=None):
        """统一分类（Req: F331）：终态/无 assignee→None；done 且本任务
        不在门内且任一其他任务在门内→queued；worker_busy→busy_round；
        否则按 max(updated_at_ms, created_at_ms) 活动龄——超 20min→
        stale_candidate、≤→fresh；未来时间龄 clamp 0（缺失面按
        created_at_ms）；now_ms 缺省不虚构时钟（直调面恒 fresh）。"""
        if row["state"] in _TERMINAL or not row.get("assignee_principal_id"):
            return None
        busy = worker_busy or (lambda task: False)
        gate = gate_state or (lambda task_id: False)
        tid = row["id"]
        if row["state"] == "done" and not gate(tid) and any(
                other != tid and gate(other) for other in tasks_map):
            return "queued"
        if busy(row):
            return "busy_round"
        if now_ms is None:
            return "fresh"
        base = max(row.get("updated_at_ms") or 0,  # v4 活动面（无 env 面）
                   row.get("created_at_ms") or 0)  # 缺失按 created_at_ms
        age = max(0, now_ms - base)  # 未来时间 clamp 0
        return "stale_candidate" if age > _FRESH_MAX_MS else "fresh"

    @staticmethod
    def summary(row):
        return {"id": row["id"], "state": row["state"], "title": row["title"],
                "owner_principal_id": row["owner_principal_id"],
                "assignee_principal_id": row.get("assignee_principal_id"),
                "created_at_ms": row.get("created_at_ms", 0),
                "updated_at_ms": row.get("updated_at_ms", 0),
                "project_dir": row.get("project_dir"), "model": row.get("model"),
                "delivery": row.get("delivery"),
                "waiting_on": row.get("waiting_on")}  # Req: F357 从 row 读

    @staticmethod
    def detail(row, now_ms=None, *, tasks_map=None, worker_busy=None,
               gate_state=None):
        fill = {"after": (), "review_policy": DEFAULT_REVIEW, "verify": {},
                "delivery": {}}
        out = {}
        for f in dataclasses.fields(TaskResource):
            v = row.get(f.name)
            if v is None:
                v = fill.get(f.name, v)
            out[f.name] = list(v) if f.name == "after" else (
                dict(v) if isinstance(v, dict) else v)
        out["classification"] = TaskProjection.classify(
            row, tasks_map or {}, now_ms, worker_busy=worker_busy,
            gate_state=gate_state)
        return out

    @staticmethod
    def diagnostic(row, now_ms, *, tasks_map=None, worker_busy=None,
                   gate_state=None):
        return {**TaskProjection.summary(row),
                "classification": TaskProjection.classify(
                    row, tasks_map or {}, now_ms, worker_busy=worker_busy,
                    gate_state=gate_state),
                "age_seconds": max(0, (now_ms
                                       - (row.get("created_at_ms") or 0))
                                   // 1000),
                "env_active_seconds_ago": None}  # v4 无 env 面

    @staticmethod
    def marks(rows):
        """marks 视图（Req: F331 第五视图）：仅非终态任务，字段恰三键。"""
        return [{"id": r["id"], "state": r["state"],
                 "owner_principal_id": r["owner_principal_id"]}
                for r in rows if r["state"] not in _TERMINAL]

    @staticmethod
    def board_summary(rows, now_ms=None):
        buckets = {k: [] for k in _BUCKETS}
        counts = {}
        for r in sorted(rows, key=lambda r: r["id"]):
            for name, states in _BUCKETS.items():
                if r["state"] in states:
                    buckets[name].append(r["id"])
                    break
            counts[r["state"]] = counts.get(r["state"], 0) + 1
        return {"buckets": buckets, "counts": counts,
                "forest": TaskProjection.forest(rows)}

    @staticmethod
    def forest(rows):
        """parent_task_id 森林（缺父/父不在可见集→根；id 排序稳定；
        after 只作依赖闭包可见性、不作为森林边——Req: F331）。"""
        nodes = {r["id"]: {"id": r["id"], "children": []}
                 for r in sorted(rows, key=lambda r: r["id"])}
        roots = []
        for r in sorted(rows, key=lambda r: r["id"]):
            p = r.get("parent_task_id")
            (roots if p not in nodes else nodes[p]["children"]).append(
                nodes[r["id"]])
        return roots
