"""agorad.application.read_model — v4 统一读模型（Req: F369）。

task.list 过滤/排序/分页纯函数＋worker 同仓协作 worker_env 派生＋
Briefing/Doctor 纯组合单源。零持久状态、零写、零 operation——只投影
既有服务查询；禁 import transport。投影键集从 TaskProjection 采样
（禁手抄，随投影单源自动同步）。
"""
import re

from agorad.access.effect_runner import EFFECT_ACTION, EFFECT_PRINCIPAL
from agorad.api import ApiError
from agorad.application.task_projection import TaskProjection
from agorad.model import TaskState

__all__ = ["Briefing", "Doctor", "parse_sort", "view_keys", "worker_env_map"]

# dispatch_effect operation_id 尾段（<run_id>-start-1-1；同 mailbox 单值，
# access 孤岛不自曝，对齐由测试钉死）
_OID_TAIL = "-start-1-1"
_SORT_FIELDS = ("id", "updated_at_ms", "state", "owner_principal_id")
_IN_FLIGHT = frozenset(s.value for s in (TaskState.DISPATCHED,
                                         TaskState.RUNNING,
                                         TaskState.VERIFY_FAILED,
                                         TaskState.REOPENED))
IN_FLIGHT = _IN_FLIGHT  # task.list 扩域谓词单源（Req: F369）
_SAMPLE_ROW = {"id": "ag-x", "state": "todo", "title": "t", "goal": "g",
               "owner_principal_id": "pr-x", "version": 0}


def _invalid(message: str) -> ApiError:
    return ApiError(code="invalid_argument", message=message)


def view_keys(view):
    """view→投影键集（投影单源采样）：marks 恰三键；detail＝模型字段＋
    completion_result＋classification；diagnostic＝summary＋三诊断键；
    summary/board 同 summary 键集。"""
    if view == "marks":
        return set(TaskProjection.marks([_SAMPLE_ROW])[0])
    if view == "diagnostic":
        return set(TaskProjection.diagnostic(_SAMPLE_ROW, 0))
    if view == "detail":
        return set(TaskProjection.detail(_SAMPLE_ROW))
    return set(TaskProjection.summary(_SAMPLE_ROW))


def parse_sort(sort):
    """sort→(字段, 降序?)："id|updated_at_ms|state|owner_principal_id"
    可前缀 - 降序；非法 invalid_argument。"""
    if not isinstance(sort, str):
        raise _invalid(f"sort 须 str: {sort!r}")
    desc = sort.startswith("-")
    field = sort[1:] if desc else sort
    if field not in _SORT_FIELDS:
        raise _invalid(f"sort 须 {'|'.join(_SORT_FIELDS)}（可前缀 -）: "
                       f"{sort!r}")
    return field, desc


def _key(row, field):
    """排序/游标键值：updated_at_ms 缺失按 0（int 面），其余恒在。"""
    return row.get(field, 0) if field == "updated_at_ms" else row[field]


def sort_rows(rows, field, desc):
    """恒 (sort_key, id) 排序：主键降序时 id 兜底仍升序（两趟稳定排序：
    先 id 升序，再主键 reverse——同主键保 id 升序）。"""
    rows.sort(key=lambda r: r["id"])
    rows.sort(key=lambda r: _key(r, field), reverse=desc)
    return rows


def parse_page_token(page_token, field):
    """page_token→(key 值, id) 起排位；None→None。opaque 形
    "<sort_key>:<id>"——rpartition 取值段（值段可含 ':' 不失真），id 段
    非空；updated_at_ms 值段须十进制 int（bool 面不涉——token 是 str）；
    其余值段保持 str。非法 invalid_argument。"""
    if page_token is None:
        return None
    if not isinstance(page_token, str):
        raise _invalid('page_token 须 "<sort_key>:<id>" 串')
    value, sep, tid = page_token.rpartition(":")
    if not sep or not value or not tid:
        raise _invalid('page_token 须 "<sort_key>:<id>" 串')
    if field == "updated_at_ms":
        if not re.fullmatch(r"-?[0-9]{1,18}", value):
            raise _invalid("page_token 值段须十进制 int"
                           f"（sort={field}）: {value!r}")
        return int(value), tid
    return value, tid


def keyset_slice(rows, field, desc, start):
    """keyset：严格排在 token 位次之后的行——升序 (key,id) 二元大于；
    降序 key 小于、同 key id 仍升序大于（id 恒升兜底）。"""
    if start is None:
        return rows
    value, tid = start
    if desc:
        return [r for r in rows if _key(r, field) < value
                or (_key(r, field) == value and r["id"] > tid)]
    return [r for r in rows if (_key(r, field), r["id"]) > (value, tid)]


def page_token_for(field, row):
    """末行→下一页 token（row 原始字段——peer 行投影前取）。"""
    return f"{_key(row, field)}:{row['id']}"


def peer_row(row, worker_env):
    """peer 协作行恰五键：id/title/state/project_dir/worker_env——
    无 goal/messages/events/verify 细节（untrusted env 不验存在）。"""
    return {"id": row["id"], "title": row["title"], "state": row["state"],
            "project_dir": row.get("project_dir"),
            "worker_env": worker_env}


def worker_env_map(store, task_ids):
    """task_id→worker_env（仅 dispatch 记录派生，untrusted 不作权威）：
    workflow_runs_all 一次拉取按 task_id 分组 succeeded dispatch run 取
    最新，逐 task get_operation 读 <run_id>-start-1-1 dispatch_effect
    result.env；记录缺席/env 非 str（含空）→None——不验存在、不读内容。
    store 缺只读面（fake）恒 None（宽容降级，不拒查询）。"""
    out = {tid: None for tid in task_ids}
    if not task_ids:
        return out
    try:
        runs_all = store.workflow_runs_all
        get_operation = store.get_operation
    except AttributeError:
        return out
    latest = {}
    for r in runs_all():
        tid = r.get("task_id")
        if (tid in out and r.get("name") == "dispatch"
                and r.get("state") == "succeeded"):
            cur = latest.get(tid)
            if cur is None or (r.get("updated_at_ms", 0),
                               r["id"]) > (cur.get("updated_at_ms", 0),
                                           cur["id"]):
                latest[tid] = r
    for tid, run in latest.items():
        rec = get_operation(EFFECT_PRINCIPAL, EFFECT_ACTION,
                            run["id"] + _OID_TAIL)
        if rec is None:
            continue
        result = (rec.result or {}).get("result")
        env = result.get("env") if isinstance(result, dict) else None
        if isinstance(env, str) and env:  # untrusted：非 str/缺席恒 None
            out[tid] = env
    return out


def _status(system_status):
    """system_status 零参 callable 或现成 dict。"""
    return system_status() if callable(system_status) \
        else dict(system_status)


class Briefing:
    """编排简报纯组合（Req: F369）：只组合 task.list/plan.list/
    message.list/system.status 四查询，零写零 operation。"""

    @staticmethod
    def compose(task_service, plan_service, mailbox_service, system_status,
                actor, role):
        return {"tasks": task_service.list(actor, role),
                "plans": plan_service.list(actor, role),
                "messages": mailbox_service.list(actor, role),
                "system": _status(system_status)}


class Doctor:
    """诊断纯组合（Req: F369）：classification/age_rank 映射自
    task.list(diagnostic)（不重算 service 诊断）、timers_overdue 直取
    timer.list(overdue=true)、其余 system.status；age_rank 最僵在前
    （age 降序，id 升序兜底）。诊断面逐页收拢禁静默截断（评审环 R1）。"""

    @staticmethod
    def _all_pages(list_fn):
        """list 查询逐页收拢（默认 limit=20——>20 行静默截断诊断面）。"""
        items, token = [], None
        while True:
            page = list_fn(page_token=token)
            items.extend(page["items"])
            token = page["next_page_token"]
            if token is None:
                return items

    @staticmethod
    def compose(task_service, timer_service, system_status, actor, role):
        items = Doctor._all_pages(lambda page_token: task_service.list(
            actor, role, view="diagnostic", page_token=page_token))
        ranked = sorted(items, key=lambda i: (-i["age_seconds"], i["id"]))
        return {"classification": {i["id"]: i["classification"]
                                   for i in items},
                "age_rank": [[i["id"], i["age_seconds"]] for i in ranked],
                "timers_overdue": Doctor._all_pages(lambda page_token:
                    timer_service.list(actor, role, overdue=True,
                                       page_token=page_token)),
                "system": _status(system_status)}
