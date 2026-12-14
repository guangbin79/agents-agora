"""agorad.workflows.approval — ApprovalWorkflow 对账/级联/过期/outbox
（Req: F364，P2C-4；不接生产，扫描执行侧为库模块）。

sweep 六相独立 op（mutate 内禁嵌套 execute/uow）：reconcile_resolving→
sweep_orphans→expire_due→continue_cascades→sweep_stale→outbox。reply 恢
复单源归 ApprovalService.resume_reply（settle 派生 op id 单源共用）；
resolving 缺 attempted→approval-requeue-<id>-v<version> 回 pending 显式
清 attempted；非法 attempted 毒行入 sweep.manual_review 不自动决不阻塞。
sibling 按 requester_principal 跨 task（reject/expire 终态折叠
cascade_member_ids 冻结成员集＋首批 ≤32，continue_cascades 按 cursor 续
扫，成员冻结时 resolving/后续 requeue 者不追加——F364 边界）。orphan 三
因优先级 task_cancel→worker_rebind→session_deleted（identity=None 仅判
task_cancel；root 豁免 rebind 不豁免 session_deleted；reason 不进
canonical、mutate 按当前数据重算）。expire 每 primary 独立 op，mutate 权
威重读 pending＋deadline<=now，过期与 sibling/消息同 UoW，后续 primary
见终态跳过；sweep_stale 仅 pending 且 created+180s<=now、deadline 未
到、无 stale_nagged_at_ms marker、task owner 非空——expiry 在 stale 前
防同轮双拍。outbox 只扫 channel=task、kind=approval、wake=True 且无
expired_at_ms 墓碑的消息（Timer 绝不混入）；probe-first，wake 在所有
UoW 外（成功/no_session 后记账，Recoverable/缺配置不记账下轮重试），
crash 在 wake 后记账前允许 at-least-once inject、消息恰一不重建，接收
方按消息首行 id 去重。terminal 无出边，marker/op 均持久。
"""
import dataclasses
import time
from typing import Protocol, runtime_checkable

from agorad.access.effect_runner import (
    RecoverableEffectError,
    UnrecoverableEffectError,
    wake_session,
)
from agorad.api import ApiError
from agorad.domain import FROZEN_TASK_STATES
from agorad.application.approval import (
    _outcome_body,
    _put_message,
    _transition_row,
    approval_to_data,
    data_to_approval,
    fold_cascade_first_batch,
)
from agorad.model.approval import ApprovalState, transition_approval
from agorad.workflows.registry import SYSTEM_PRINCIPAL

__all__ = ["SYSTEM", "ApprovalIdentity", "ApprovalWorkflow"]

SYSTEM = SYSTEM_PRINCIPAL
_BATCH = 32                            # cascade/outbox 单批上限
_STALE_MS = 180_000                    # stale nag 龄阈（3 分钟）
_TASK_TERMINAL = FROZEN_TASK_STATES  # 门端追认收编（既有字面量，Req: F365）
_CASCADE_PRIMARY = frozenset(("rejected", "expired"))


class _Abort(Exception):
    """mutate 内漂移壳：UoW 回滚零账（禁 frozen ApiError 穿 CM，F317
    同款），外层改判 skip 零写。"""


class WakePending(Exception):
    """wake 未完成（缺配置/绑定 session 不 alive/网关瞬断）——消息保留
    outbox pending 待下轮重试；args[0]∈{"recoverable","no_config"}。"""


@runtime_checkable
class ApprovalIdentity(Protocol):
    """orphan 判定身份最小面（真实注入适配归装配侧，本层鸭子类型）。"""

    def get_principal(self, principal_id): ...

    def has_live_credential(self, principal_id) -> bool: ...


class ApprovalWorkflow:
    """approval sweep 执行体：六相独立 op（各相一行一 op，毒行/漂移零写
    跳过不阻塞）；identity/sessions 缺省 None＝缺配置。"""

    def __init__(self, store, operations, approvals, *, identity=None,
                 sessions=None, clock=None):
        """approvals＝ApprovalService 注入（resume_reply/settle 单源）。"""
        self._store = store
        self._operations = operations
        self._approvals = approvals
        self._identity = identity
        self._sessions = sessions
        self._clock = clock or (lambda: int(time.time() * 1000))

    # ---- sweep（六相顺序固定）----

    def sweep(self, now=None) -> dict:
        now = self._clock() if now is None else now
        out = {"resumed": [], "requeued": [], "expired": [], "orphaned": [],
               "cascade": [], "stale_nagged": [], "woken": [],
               "wake_pending": [], "manual_review": [], "skipped": []}
        self._phase_reconcile(out)
        self._phase_orphans(out, now)
        self._phase_expire(out, now)
        self._phase_cascades(out, now)
        self._phase_stale(out, now)
        self._phase_outbox(out)
        return out

    @staticmethod
    def _bucket(out, res):
        """approval 行结果分桶（outbox 另走自桶——此处无消息键）。"""
        if res.get("manual_review"):
            out["manual_review"].append(res["approval_id"])
        elif res.get("skipped"):
            out["skipped"].append(res["approval_id"])
        elif res.get("requeued"):
            out["requeued"].append(res["approval_id"])
        elif res.get("resumed"):
            out["resumed"].append(res["approval_id"])
        elif res.get("state") == "expired":
            out["expired"].append(res["approval_id"])
        elif res.get("orphaned"):
            out["orphaned"].append(res["approval_id"])
        elif res.get("nagged"):
            out["stale_nagged"].append(res["approval_id"])
        elif res.get("cascade") is not None:
            out["cascade"].append(res["approval_id"])
        else:
            out["skipped"].append(res.get("approval_id", "?"))

    # ---- 相 1：reconcile_resolving（恢复单源在 service）----

    def _phase_reconcile(self, out):
        for row in self._store.approvals_v4_all():
            if row["state"] != "resolving":
                continue
            try:
                res = self._approvals.resume_reply(row["id"])
            except ApiError:
                out["skipped"].append(row["id"])  # 单行毒不阻塞其他行
                continue
            self._bucket(out, res)

    # ---- 相 2：sweep_orphans ----

    def _orphan_reason(self, row):
        """三因优先级（entry 预判与 mutate 重算同一谓词——reason 不进
        canonical）：task 缺席/终态→task_cancel；requester 在册且非 root
        且非当前 assignee/owner→worker_rebind；principal 缺席或无 live
        credential→session_deleted。root 豁免 rebind 不豁免
        session_deleted；identity=None 仅判 task_cancel。"""
        task = self._store.get_task_v4(row["task_id"])
        if task is None or task["state"] in _TASK_TERMINAL:
            return "task_cancel"
        if self._identity is None:
            return None  # 身份面缺席：原因 2/3 不可判——零写跳过
        requester = row["requester_principal_id"]
        principal = self._identity.get_principal(requester)
        role = principal.get("role") if principal else None
        if principal is not None and role != "root" \
                and task.get("assignee_principal_id") != requester \
                and task.get("owner_principal_id") != requester:
            return "worker_rebind"
        if principal is None \
                or not self._identity.has_live_credential(requester):
            return "session_deleted"
        return None

    def _phase_orphans(self, out, now):
        for row in self._store.approvals_v4_all():
            if row["state"] != "pending" or self._orphan_reason(row) is None:
                continue
            self._bucket(out, self._orphan_commit(row["id"], now))

    def _orphan_commit(self, aid, now) -> dict:
        try:
            stored = self._operations.execute(
                action="approval_orphan", principal_id=SYSTEM,
                operation_id=f"approval-orphan-{aid}",
                payload={"approval_id": aid}, expected_version=None,
                current_version=lambda: None,
                mutate=lambda: self._orphan_mutate(aid, now)).result
        except _Abort as a:
            return {"approval_id": aid, "skipped": True,
                    "detail": str(a)}
        return {"approval_id": aid, "orphaned": True,
                "reason": stored["metadata"].get("orphan_reason")}

    def _orphan_mutate(self, aid, now):
        row = self._store.get_approval_v4(aid)
        reason = self._orphan_reason(row) if row is not None else None
        if row is None or row["state"] != "pending" or reason is None:
            raise _Abort("orphan drift")  # 窗内已裁决/已重绑：零写回滚
        a = transition_approval(data_to_approval(row),
                                ApprovalState.ORPHANED, now)
        a = dataclasses.replace(
            a, metadata={**a.metadata, "orphan_reason": reason})
        stored = self._store.put_approval_v4(approval_to_data(a))
        _put_message(self._store, aid, row["task_id"],
                     row["requester_principal_id"],
                     _outcome_body(aid, "orphaned", reason), now)
        return stored

    # ---- 相 3：expire_due ----

    def _phase_expire(self, out, now):
        rows = [r for r in self._store.approvals_v4_all()
                if r["state"] == "pending" and r["deadline_at_ms"] <= now]
        rows.sort(key=lambda r: (r["deadline_at_ms"], r["id"]))
        for row in rows:
            self._bucket(out, self._expire_commit(row["id"], now))

    def _expire_commit(self, aid, now) -> dict:
        try:
            self._operations.execute(
                action="approval_expire", principal_id=SYSTEM,
                operation_id=f"approval-expire-{aid}",
                payload={"approval_id": aid}, expected_version=None,
                current_version=lambda: None,
                mutate=lambda: self._expire_mutate(aid, now))
        except _Abort:
            return {"approval_id": aid, "skipped": True}  # 终态见跳过
        return {"approval_id": aid, "state": "expired"}

    def _expire_mutate(self, aid, now):
        row = self._store.get_approval_v4(aid)
        if row is None or row["state"] != "pending" \
                or row["deadline_at_ms"] > now:
            raise _Abort("expire drift")  # 窗内终态/未到期：零写回滚
        a = transition_approval(data_to_approval(row),
                                ApprovalState.EXPIRED, now)
        a = fold_cascade_first_batch(self._store, a, now)
        stored = self._store.put_approval_v4(approval_to_data(a))
        _put_message(self._store, aid, row["task_id"],
                     row["requester_principal_id"],
                     _outcome_body(aid, "expired", None), now)
        return stored

    # ---- 相 4：continue_cascades ----

    def _phase_cascades(self, out, now):
        for row in self._store.approvals_v4_all():
            meta = row.get("metadata") or {}
            if row["state"] in _CASCADE_PRIMARY and meta.get(
                    "cascade_pending"):
                self._bucket(out, self._cascade_commit(
                    row["id"], meta.get("cascade_cursor"), now))

    def _cascade_commit(self, primary_id, cursor, now) -> dict:
        op_tail = cursor if cursor else "start"
        try:
            return self._operations.execute(
                action="approval_cascade", principal_id=SYSTEM,
                operation_id=f"approval-cascade-{primary_id}-{op_tail}",
                payload={"approval_id": primary_id, "cursor": cursor},
                expected_version=None, current_version=lambda: None,
                mutate=lambda: self._cascade_mutate(primary_id, cursor,
                                                    now)).result
        except _Abort:
            return {"approval_id": primary_id, "skipped": True}

    def _cascade_mutate(self, primary_id, entry_cursor, now):
        row = self._store.get_approval_v4(primary_id)
        meta = (row or {}).get("metadata") or {}
        if row is None or row["state"] not in _CASCADE_PRIMARY \
                or not meta.get("cascade_pending") \
                or meta.get("cascade_cursor") != entry_cursor:
            raise _Abort("cascade drift")  # marker 缺/已推进：零写回滚
        sib = (ApprovalState.REJECTED_SIBLING
               if row["state"] == "rejected"
               else ApprovalState.EXPIRED_SIBLING)
        members = meta.get("cascade_member_ids") or []
        advanced = entry_cursor
        transitions = 0
        for mid in members:
            if mid <= (advanced or ""):
                continue
            srow = self._store.get_approval_v4(mid)
            if srow is not None and srow["state"] == "pending":
                _transition_row(self._store, srow, sib, now)
                _put_message(self._store, mid, srow["task_id"],
                             srow["requester_principal_id"],
                             _outcome_body(mid, sib.value, None), now)
                transitions += 1
            advanced = mid  # 检查位推进（resolving/终态跳过不占批位）
            if transitions >= _BATCH:
                break
        remaining = any(
            mid > (advanced or "")
            and (self._store.get_approval_v4(mid) or {}).get("state")
            == "pending" for mid in members)
        stored = {**row, "version": 0,
                  "metadata": {**meta, "cascade_cursor": advanced,
                               "cascade_pending": remaining}}
        self._store.put_approval_v4(stored)
        return {"approval_id": primary_id, "cascade": transitions,
                "done": not remaining}

    # ---- 相 5：sweep_stale（expiry 之后——防同轮双拍）----

    def _stale_match(self, row, now):
        """全谓词（entry 预判与 mutate 复核同一函数）：pending、
        created+180s<=now、deadline 未到、无 stale_nagged_at_ms marker、
        task owner 非空。"""
        if row is None or row["state"] != "pending":
            return False
        if row["created_at_ms"] + _STALE_MS > now \
                or row["deadline_at_ms"] <= now:
            return False
        if (row.get("metadata") or {}).get("stale_nagged_at_ms") is not None:
            return False
        task = self._store.get_task_v4(row["task_id"])
        return bool(task and task.get("owner_principal_id"))

    def _phase_stale(self, out, now):
        for row in self._store.approvals_v4_all():
            if row["state"] == "pending" and self._stale_match(row, now):
                self._bucket(out, self._stale_commit(row["id"], now))

    def _stale_commit(self, aid, now) -> dict:
        try:
            self._operations.execute(
                action="approval_stale_nag", principal_id=SYSTEM,
                operation_id=f"approval-stale-nag-{aid}",
                payload={"approval_id": aid}, expected_version=None,
                current_version=lambda: None,
                mutate=lambda: self._stale_mutate(aid, now))
        except _Abort:
            return {"approval_id": aid, "skipped": True}
        return {"approval_id": aid, "nagged": True}

    def _stale_mutate(self, aid, now):
        row = self._store.get_approval_v4(aid)
        if not self._stale_match(row, now):
            raise _Abort("stale drift")  # 全谓词复核不过：零写回滚
        task = self._store.get_task_v4(row["task_id"])
        stored = {**row, "version": 0,
                  "metadata": {**row["metadata"],
                               "stale_nagged_at_ms": now}}
        self._store.put_approval_v4(stored)
        _put_message(self._store, aid, row["task_id"],
                     task["owner_principal_id"],
                     f"[agora] approval {aid} stale reminder\n"
                     f"question: {row['question']}", now)
        return stored

    # ---- 相 6：outbox（probe-first，wake 恒在 UoW 外）----

    def _outbox_rows(self):
        return [m for m in self._store.messages_v4_all()
                if m["channel"] == "task" and m["kind"] == "approval"
                and m["wake"] and "expired_at_ms" not in m]

    def _phase_outbox(self, out):
        for msg in self._outbox_rows():
            try:
                res = self.wake_one(msg["id"])
            except WakePending:
                out["wake_pending"].append(msg["id"])  # 不记账下轮重试
                continue
            if res.get("woken"):
                out["woken"].append(msg["id"])
            else:
                out["skipped"].append(msg["id"])

    def wake_one(self, message_id) -> dict:
        """单消息 outbox：probe-first（记账在案即回放零重 inject）；wake
        在所有 UoW 外——成功/no_session 后记账，Recoverable/缺配置不记
        账下轮重试；crash 在 wake 后记账前＝at-least-once inject（接收
        方按首行 id 去重，消息不重建）。"""
        msg = self._store.get_message_v4(message_id)
        if msg is None or "expired_at_ms" in msg:
            return {"message_id": message_id, "woken": False,
                    "skipped_reason": "tombstone"}
        payload = {"message_id": message_id}
        op_id = f"approval-wake-{message_id}"
        probe = self._operations.replay(action="approval_wake",
                                        principal_id=SYSTEM,
                                        operation_id=op_id, payload=payload,
                                        expected_version=None)
        if probe is not None:
            return {"message_id": message_id, "woken": True,
                    "replayed": True}
        try:  # UoW 外注入（Timer 同款 at-least-once）
            out = wake_session(self._sessions, self._identity,
                               msg["to_principal_id"], text=msg["body"])
        except RecoverableEffectError:
            raise WakePending("recoverable") from None
        except UnrecoverableEffectError:
            raise WakePending("no_config") from None
        except Exception as e:  # 网关裸异常（daemon 瞬断等）＝本轮未投递
            raise WakePending("recoverable") from e
        receipt = {"message_id": message_id,
                   "to_principal": msg["to_principal_id"],
                   "outcome": out["outcome"]}
        self._operations.execute(
            action="approval_wake", principal_id=SYSTEM, operation_id=op_id,
            payload=payload, expected_version=None,
            current_version=lambda: None, mutate=lambda: receipt)
        return {"message_id": message_id, "woken": True, "replayed": False,
                "outcome": out["outcome"]}
