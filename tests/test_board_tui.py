"""board_tui v4 数据面契约（Req: F383）：build_rows 渲染模型＋handle_key
键位（纯函数）＋client_v4 注入数据面（鸭子假 client，真栈契约归 F381
test_client_v4 与 Task8）。curses 壳薄不可测，smoke 走 `--selftest` 一帧
渲染（stub agorad 真 v4 信封进程）。
"""
import fcntl
import http.server
import json
import os
import pty
import select
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import types
import typing
import unittest
import unittest.mock
from pathlib import Path

import board_tui
from board_tui import (
    Action,
    Row,
    _flat,
    _row_text,
    build_rows,
    clamp_view,
    detail_page,
    doctor_page,
    draw_board,
    draw_page,
    handle_key,
    load_board,
    rel_time,
    run,
    session_titles,
    try_cancel,
    try_escalate,
    try_nudge,
)

ROOT = Path(__file__).resolve().parent.parent
NOW = 1000.0


def trow(state="running", owner="pr-root", assignee="pr-w1", title="目标",
         updated_at_ms=940_000, tid="t1", **kw):
    """v4 summary 行形（tests/v4/test_read_model.py SUMMARY_KEYS 投影）。"""
    t = {"id": tid, "state": state, "title": title, "owner_principal_id": owner,
         "assignee_principal_id": assignee, "created_at_ms": 0,
         "updated_at_ms": updated_at_ms, "project_dir": None, "model": None,
         "delivery": None, "waiting_on": None}
    t.update(kw)
    return t


def buckets(active=(), attention=(), done=(), merged=(), cancelled=()):
    """服务端五键桶（TaskProjection.board_summary 键位顺序）。"""
    return {"active": list(active), "attention": list(attention),
            "done": list(done), "merged": list(merged),
            "cancelled": list(cancelled)}


def esc_msg(tid="t1", kind="escalate"):
    """真实 v4 escalate 记录形（TaskService.escalate 写入面，
    agorad/application/task.py system 通道 escalate 消息——词表真源）。"""
    return {"id": "msg-" + tid, "sequence": 1, "channel": "system",
            "kind": kind, "task_id": tid, "repo": None,
            "from_principal_id": "pr-system", "to_principal_id": "pr-root",
            "body": f"escalate：任务 {tid} 需 owner 处置", "tag": None,
            "created_at_ms": 940_000, "wake": True}


def snap(**tasks):
    """load_board 产物形：tasks/chain/parents/buckets/sessions。"""
    return {"tasks": tasks, "chain": list(tasks), "parents": {},
            "buckets": buckets(), "sessions": {}}


def model(rows=(), sel=0, **kw):
    m = {"rows": list(rows), "sel": sel, "view": "board", "confirm": None,
         "input": None, "buf": "", "filter": "", "bucket": None,
         "proj": False, "gexpanded": set(), "prompt": False,
         "prompt_task": None}
    m.update(kw)
    return m


def task_rows(rows):
    return [r for r in rows if r.kind == "task"]


class Envelope(Exception):
    """v4 失败信封形（鸭子 ClientV4Error：code/message/details）。"""

    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details


class FakeClient:
    """鸭子类型 v4 client：记录取数序列，回 v4 形 {result: …} 信封。
    results 值＝信封 dict／Exception（抛出）／callable(params)（动态）。"""

    def __init__(self, results=None, base_url="http://127.0.0.1:1"):
        self.calls = []
        self._results = dict(results or {})
        self.base_url = base_url

    def call(self, resource, action, params=None, **kw):
        self.calls.append((resource, action, params))
        out = self._results[(resource, action)]
        if isinstance(out, Exception):
            raise out
        return out(params) if callable(out) else out

    def doctor(self):
        self.calls.append(("doctor",))
        return self._results[("doctor",)]


def board_env(items, bkts=None, forest=None):
    """v4 board 信封：task.list(view=board) 恰 {items,next_page_token,
    summary}（summary＝buckets/forest/counts）。"""
    if forest is None:
        forest = [{"id": t.get("id"), "children": []} for t in items]
    return {"result": {"items": items, "next_page_token": None,
                       "summary": {"buckets": bkts if bkts is not None
                                   else buckets(), "counts": {},
                                   "forest": forest}}}


def std_results(extra=None, items=None, bkts=None, forest=None, bindings=()):
    """run() 全帧缺省信封组：board＋session 绑定＋escalate 单页。"""
    r = {("task", "list"): board_env(items if items is not None else [trow()],
                                    bkts=bkts, forest=forest),
         ("session", "list"): {"result": {"bindings": list(bindings)}},
         ("message", "list"): {"result": {"items": [esc_msg()],
                                          "next_page_token": None}}}
    r.update(extra or {})
    return r


def task_wire(state="running", **kw):
    """v4 task.get wire（TaskResource 键集）。"""
    t = {"id": "t1", "version": 3, "state": state, "title": "目标",
         "goal": "g", "owner_principal_id": "pr-root",
         "assignee_principal_id": "pr-w1", "after": [], "project_dir": None,
         "target_branch": None, "model": None, "group": None,
         "review_policy": {"mode": "verify_only", "policy_version": 1},
         "verify": {}, "delivery": {}, "created_at_ms": 0,
         "updated_at_ms": 0, "harness": None, "req_id": None,
         "parent_task_id": None, "create_operation_id": None,
         "cancel_state": None, "cancel_reason": None,
         "completion_result": None, "waiting_on": None}
    t.update(kw)
    return t


class TestBuildRows(unittest.TestCase):
    def test_chain_tree_indent(self):  # Req: F10/F383
        s = snap(t1=trow(), t2=trow(), t3=trow())
        s["parents"] = {"t2": "t1", "t3": "t2"}  # forest 拍平映射
        rows = build_rows(s, [], now=NOW, expanded={"t1", "t2"})  # 全展开看缩进
        self.assertEqual([(r.tid, r.depth) for r in task_rows(rows)],
                         [("t1", 0), ("t2", 1), ("t3", 2)])

    def test_five_bucket_rows_server_keys(self):  # Req: F383
        """桶行＝服务端五键 active/attention/done/merged/cancelled 配中文
        标签，键位顺序跟服务端；计数恒服务端口径（零本地分类兜底）。"""
        s = snap(t1=trow())
        s["buckets"] = buckets(active=["a1", "a2", "a3", "a4", "a5"],
                               attention=["n1"], done=["d1"],
                               merged=["m1", "m2"], cancelled=["c1"])
        buckets_ = [r for r in build_rows(s, [], now=NOW) if r.kind == "bucket"]
        self.assertEqual([r.title for r in buckets_],
                         ["1 在飞 5", "2 需关注 1", "3 已完成 1",
                          "4 已合并 2", "5 已取消 1"])

    def test_color_domain_from_server_bucket_members(self):  # Req: F383
        """_domain 着色按服务端桶成员查（TUI 零分类逻辑）。"""
        s = snap(t1=trow(tid="t1"), t2=trow(tid="t2"), t3=trow(tid="t3"),
                 t4=trow(tid="t4"), t5=trow(tid="t5"))
        s["buckets"] = buckets(active=["t1"], attention=["t2"],
                               done=["t3"], merged=["t4"], cancelled=["t5"])
        dom = {r.tid: r.domain for r in task_rows(build_rows(s, [], now=NOW))}
        self.assertEqual(dom, {"t1": "fly", "t2": "blocked", "t3": "fly",
                               "t4": "merged", "t5": "gone"})

    def test_note_priority_escalate_over_wait(self):  # Req: F125/F383
        """note 列：escalate > wait；v4 无 in_gate/gate_artifact 投影
        （dropped 记 F383）。"""
        s = snap(t1=dict(trow(), waiting_on="t9"),
                 t2=dict(trow(), waiting_on="t9"))
        ev = [esc_msg("t1")]
        rows = {r.tid: r for r in task_rows(build_rows(s, ev, now=NOW))}
        self.assertEqual(rows["t1"].note, "escalate")  # escalate 最高
        self.assertEqual(rows["t2"].note, "wait:t9")   # wait 次之

    def test_done_row_note_projects_waiting_on_only(self):  # Req: F383
        """done 行 note 投影 waiting_on；classification 不入 TUI（v4
        summary 行无 classification 键，SUMMARY_KEYS 钉死——F383 记修正）。"""
        s = snap(t1=dict(trow("done"), waiting_on="t9"))
        s["buckets"] = buckets(done=["t1"])
        rows = {r.tid: r for r in task_rows(build_rows(s, [], now=NOW))}
        self.assertEqual(rows["t1"].note, "wait:t9")
        self.assertNotIn("class", rows["t1"].note)

    def test_escalate_messages_highlight(self):  # Req: F5/F383
        """system/escalate 单页消息按 kind 过滤：仅 escalate 亮；非升级
        kind 与板外任务不亮；kind 词表＝esc_msg 真源钉死。"""
        ev = [esc_msg("t1"), esc_msg("t1"),
              esc_msg("t2"),
              esc_msg("t1", kind="note"),          # 非 escalate 不亮
              esc_msg("t9")]                        # 板外任务不亮
        rows = build_rows(snap(t1=trow(tid="t1"), t2=trow(tid="t2")),
                          ev, now=NOW)
        events = [r for r in rows if r.kind == "event"]
        self.assertEqual([r.note for r in events],
                         ["escalate", "escalate", "escalate"])
        self.assertTrue(all(r.domain == "warn" for r in events))
        self.assertEqual(events[0].tid, "t1")  # 紧随其任务行

    def test_last_seen_relative(self):  # Req: F5/F383
        self.assertEqual(rel_time(None, NOW), "-")
        self.assertEqual(rel_time(NOW - 5, NOW), "5s")
        self.assertEqual(rel_time(NOW - 90, NOW), "1m")
        self.assertEqual(rel_time(NOW - 7200, NOW), "2h")
        self.assertEqual(rel_time(NOW - 172800, NOW), "2d")
        s = snap(t1=trow(updated_at_ms=940_000))
        self.assertEqual(task_rows(build_rows(s, [], now=NOW))[0].last_seen,
                         "1m")  # updated_at_ms/1000 喂 rel_time

    def test_task_line_fixed_columns(self):  # Req: F10/F383
        s = snap(t1=trow(updated_at_ms=int(NOW * 1000) - 5000),
                 t2=trow(updated_at_ms=None))
        s["tasks"]["t1"]["project_dir"] = "/home/u/r1"
        s["tasks"]["t2"]["project_dir"] = "/home/u/r2"
        lines = [_row_text(r) for r in task_rows(build_rows(s, [], now=NOW))]
        self.assertEqual(lines[0].index("r1"), lines[1].index("r2"))  # repo 列起点与 last_seen 宽度无关
        c1 = lines[1].index("r2")
        self.assertEqual(lines[1][c1 - 7:c1 - 2], "-    ")  # 缺失 updated 定宽 5

    def test_buckets_server_global_counts(self):  # Req: gt-6def73/F383
        """桶计数恒服务端全局口径（含本地 tasks 外的 t9）；本地兜底分支
        已删除（F383）。"""
        s = snap(t1=trow("merged", tid="t1"))
        s["buckets"] = buckets(merged=["t1", "t9"])
        buckets_ = [r for r in build_rows(s, [], now=NOW) if r.kind == "bucket"]
        self.assertEqual([r.title for r in buckets_],
                         ["1 在飞 0", "2 需关注 0", "3 已完成 0",
                          "4 已合并 2", "5 已取消 0"])

    def test_forest_multi_root_default_folded(self):  # Req: gt-6def73/F383
        s = snap(A=trow(tid="A"), B=trow(tid="B"), A1=trow(tid="A1"))
        s["parents"] = {"A1": "A"}
        rows = build_rows(s, [], now=NOW)  # 默认折叠只显所有根行
        self.assertEqual([r.tid for r in task_rows(rows)], ["A", "B"])
        rows = build_rows(s, [], now=NOW, expanded={"A"})
        self.assertEqual([r.tid for r in task_rows(rows)], ["A", "A1", "B"])

    def test_repo_column_from_project_dir(self):  # Req: gt-6def73
        s = snap(t1=trow(), t2=trow())
        s["tasks"]["t1"]["project_dir"] = "/home/u/myrepo"
        s["tasks"]["t2"]["project_dir"] = "/x/agents-agora__wt-1"
        repo = {r.tid: r.repo for r in task_rows(build_rows(s, [], now=NOW))}
        self.assertEqual(repo, {"t1": "myrepo",
                                "t2": "agents-agora__wt-1"})  # Path 尾段
        s["tasks"]["t2"].pop("project_dir")
        repo = {r.tid: r.repo for r in task_rows(build_rows(s, [], now=NOW))}
        self.assertEqual(repo["t2"], "")  # 缺失空串

    def test_detail_page_shows_project_dir(self):  # Req: gt-6def73/F383
        d = {"task": task_wire(project_dir="/home/u/myrepo"), "history": []}
        self.assertIn("project_dir: /home/u/myrepo", detail_page(d))

    def test_filter_substring(self):  # Req: F10
        s = snap(t1=trow(title="登录页"), t2=trow(title="支付网关",
                                                 state="blocked"),
                 t3=trow(title="账务"))
        rows = build_rows(s, [], filt="支付", now=NOW)
        self.assertEqual([r.tid for r in task_rows(rows)], ["t2"])
        self.assertTrue(any(r.kind == "bucket" for r in rows))  # 桶行恒在
        rows = build_rows(s, [], filt="t3", now=NOW)
        self.assertEqual([r.tid for r in task_rows(rows)], ["t3"])

    def test_bucket_view_filters_by_server_members(self):  # Req: gt-6a26e5/F383
        s = snap(t1=trow(tid="t1"), t2=trow(tid="t2"), t3=trow(tid="t3"),
                 t4=trow(tid="t4"))
        s["buckets"] = buckets(merged=["t1", "t2"], active=["t3"],
                               cancelled=["t4"])
        rows = build_rows(s, [], now=NOW, bucket="merged")
        self.assertEqual([r.tid for r in task_rows(rows)], ["t1", "t2"])
        self.assertEqual([r.tid for r in task_rows(
            build_rows(s, [], now=NOW, bucket="active"))], ["t3"])
        self.assertEqual([r.tid for r in task_rows(
            build_rows(s, [], now=NOW, bucket="cancelled"))], ["t4"])

    def test_bucket_view_and_filter_overlap(self):  # Req: gt-6a26e5/F383
        s = snap(t1=trow(title="登录页"), t2=trow(title="登录重试"),
                 t3=trow(title="账务"))
        s["buckets"] = buckets(attention=["t2", "t3"])
        rows = build_rows(s, [], filt="登录", now=NOW, bucket="attention")
        self.assertEqual([r.tid for r in task_rows(rows)], ["t2"])  # AND

    def test_bucket_view_keeps_counts_and_marks_active(self):  # Req: gt-6a26e5/F383
        s = snap(t1=trow(tid="t1"), t2=trow(tid="t2"), t3=trow(tid="t3"))
        s["buckets"] = buckets(merged=["t1"], active=["t2"], attention=["t3"])
        rows = build_rows(s, [], now=NOW, bucket="active")  # 计数行不受视图切换影响
        self.assertEqual([r.title for r in rows if r.kind == "bucket"],
                         ["*1 在飞 1", "2 需关注 1", "3 已完成 0",
                          "4 已合并 1", "5 已取消 0"])
        rows = build_rows(s, [], now=NOW)
        self.assertEqual([r.title for r in rows if r.kind == "bucket"],
                         ["1 在飞 1", "2 需关注 1", "3 已完成 0",
                          "4 已合并 1", "5 已取消 0"])

    def test_bucket_view_penetrates_fold(self):  # Req: gt-6a26e5/F383
        s = snap(A=trow(tid="A"), A1=trow(tid="A1"))
        s["parents"] = {"A1": "A"}
        s["buckets"] = buckets(merged=["A1"])
        rows = build_rows(s, [], now=NOW, bucket="merged")  # 折叠下命中深层同行
        self.assertEqual([r.tid for r in task_rows(rows)], ["A1"])


class TestHandleKey(unittest.TestCase):
    ROWS: typing.ClassVar[list] = [
        Row("bucket", title="在飞 1", domain="bucket"),
        Row("task", "t1", 0, "running", "目标", "ses-9", "1m", "", "fly")]

    def test_motion_jk_gG_clamped(self):  # Req: F10
        m = model(self.ROWS, sel=0)
        self.assertEqual(handle_key(m, "j").op, "move")
        self.assertEqual(m["sel"], 1)
        handle_key(m, "j")
        self.assertEqual(m["sel"], 1)  # 底钳制
        handle_key(m, "g")
        self.assertEqual(m["sel"], 1)  # g 跳顶落首任务行，不停桶头
        self.assertEqual(handle_key(m, "G").op, "move")
        self.assertEqual(m["sel"], 1)
        handle_key(m, "k")
        handle_key(m, "k")
        self.assertEqual(m["sel"], 1)  # 首任务行上方全桶头：原地不动不停桶头

    def test_jk_skip_bucket_headers(self):  # Req: F10
        rows = self.ROWS + [Row("bucket", title="失败 0", domain="bucket"),
                            Row("task", "t2", 0, "failed", "二", "ses-8",
                                "2m", "", "fly")]
        m = model(rows, sel=1)
        handle_key(m, "j")                 # 越过"失败"桶头直达 t2
        self.assertEqual(m["sel"], 3)
        self.assertEqual(rows[m["sel"]].kind, "task")
        handle_key(m, "k")                 # 回程同样越过桶头
        self.assertEqual(m["sel"], 1)
        m = model([self.ROWS[0]])          # 纯桶列表：无行动行，钳端点不越界
        handle_key(m, "j")
        self.assertEqual(m["sel"], 0)

    def test_k_at_first_task_stays_on_bucket_void(self):  # Req: F10
        rows = [Row("bucket", title=f"桶 {i} 0", domain="bucket")
                for i in range(5)] + [
                Row("task", "t1", 0, "running", "目标", "ses-9", "1m", "", "fly"),
                Row("task", "t2", 0, "done", "二", "ses-8", "2m", "", "fly")]
        m = model(rows, sel=5)             # 首个任务行
        handle_key(m, "k")                 # 上方全为桶头：原地不动，不停桶头
        self.assertEqual(m["sel"], 5)
        handle_key(m, "k")
        handle_key(m, "k")
        self.assertEqual(m["sel"], 5)      # 连按多次仍不变（光标不隐身）
        handle_key(m, "j")
        self.assertEqual(m["sel"], 6)      # 常规移动不回归
        handle_key(m, "k")
        self.assertEqual(m["sel"], 5)

    def test_enter_detail_h_back(self):  # Req: F10
        m = model(self.ROWS, sel=1)
        a = handle_key(m, "\n")
        self.assertEqual((a.op, a.task), ("detail", "t1"))
        self.assertEqual(m["view"], "detail")
        a = handle_key(m, "h")
        self.assertEqual((a.op, m["view"]), ("back", "board"))
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "\n").op, "noop")

    def test_l_tail_lowercase(self):  # Req: F132/F383
        m = model(self.ROWS, sel=1)
        a = handle_key(m, "l")
        self.assertEqual((a.op, a.arg), ("tail", "ses-9"))  # arg＝会话绑定 sid
        self.assertEqual(m["view"], "tail")

    def test_l_without_binding_enters_tail_with_none_arg(self):  # Req: F383
        """无会话绑定也进 tail 页（降级提示行由 run 渲染），arg＝None。"""
        m = model([Row("bucket", title="在飞 1", domain="bucket"),
                   Row("task", "t1", 0, "running", "目标", None, "1m",
                       "", "fly")], sel=1)
        a = handle_key(m, "l")
        self.assertEqual((a.op, a.arg), ("tail", None))
        self.assertEqual(m["view"], "tail")
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "l").op, "noop")

    def test_L_retired_noop(self):  # Req: F133
        self.assertEqual(handle_key(model(self.ROWS, sel=1), "L").op, "noop")
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "L").op, "noop")

    def test_d_doctor_r_refresh_q_quit(self):  # Req: F10
        m = model(self.ROWS)
        self.assertEqual((handle_key(m, "d").op, m["view"]), ("doctor", "doctor"))
        self.assertEqual(handle_key(m, "r").op, "refresh")
        self.assertEqual(handle_key(m, "q").op, "quit")

    def test_p_and_P_prompt_selected_task(self):  # Req: F73
        """p 直发内置 nudge；P 进自定义输入，Enter 带 arg、Esc 清空取消。"""
        m = model(self.ROWS, sel=1)
        self.assertEqual(handle_key(m, "p"),
                         Action("nudge", "t1", None))
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "p").op, "noop")

        m = model(self.ROWS, sel=1)
        self.assertEqual(handle_key(m, "P").op, "noop")  # 先武装输入，不发送
        self.assertIs(m["prompt"], True)
        self.assertEqual((m["input"], m["buf"]), ("", ""))
        self.assertEqual(m["prompt_task"], "t1")
        handle_key(m, "先")
        handle_key(m, " ")
        for c in "check":
            handle_key(m, c)
        a = handle_key(m, "\r")
        self.assertEqual(a, Action("nudge", "t1", "先 check"))
        self.assertIs(m["prompt"], False)
        self.assertIsNone(m["input"])
        self.assertIsNone(m["prompt_task"])

        m = model(self.ROWS, sel=1)
        handle_key(m, "P")
        handle_key(m, "x")
        self.assertEqual(handle_key(m, "\x1b"), Action("noop", None, None))
        self.assertIs(m["prompt"], False)
        self.assertIsNone(m["input"])
        self.assertIsNone(m["prompt_task"])

    def test_prompt_input_locks_target_across_reflow(self):  # Req: F73
        """P 时锁定目标任务：行序重排/选中漂移不换目标；目标消失则取消。"""
        m = model(self.ROWS, sel=1)
        handle_key(m, "P")
        for c in "check":
            handle_key(m, c)
        m["rows"] = [Row("bucket", title="在飞 1", domain="bucket"),
                     Row("task", "t2", 0, "running", "二", "ses-8", "2m",
                         "", "fly"),
                     Row("task", "t1", 0, "blocked", "目标", "ses-9", "3m",
                         "", "blocked")]
        m["sel"] = 1
        a = handle_key(m, "\r")
        self.assertEqual(a, Action("nudge", "t1", "check"))

        m = model(self.ROWS, sel=1)
        handle_key(m, "P")
        for c in "check":
            handle_key(m, c)
        m["rows"] = [Row("bucket", title="在飞 0", domain="bucket")]
        m["sel"] = 0
        self.assertEqual(handle_key(m, "\r").op, "noop")
        self.assertIs(m["prompt"], False)
        self.assertIsNone(m["prompt_task"])

    def test_prompt_keys_ignored_off_task_or_fullscreen(self):  # Req: F73
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "P").op, "noop")
        m = model(self.ROWS, sel=1, view="detail")
        self.assertEqual(handle_key(m, "p").op, "noop")
        self.assertEqual(handle_key(m, "P").op, "noop")
        self.assertIs(m.get("prompt"), False)

    def test_bang_escalate_selected_task(self):  # Req: F77/F383
        """! 手动升级选中任务（try_alarm 更名 try_escalate 随迁）；桶头/
        全屏页不武装（p/P 同款守卫）。"""
        m = model(self.ROWS, sel=1)
        self.assertEqual(handle_key(m, "!"), Action("escalate", "t1", None))
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "!").op, "noop")
        self.assertEqual(
            handle_key(model(self.ROWS, sel=1, view="detail"), "!").op,
            "noop")

    def test_x_needs_confirm_then_y_cancels(self):  # Req: F11/F10
        m = model(self.ROWS, sel=1)
        a = handle_key(m, "x")
        self.assertEqual(a.op, "confirm")          # 第一击不动手，只出确认行
        self.assertEqual(m["confirm"], "t1")
        a = handle_key(m, "y")
        self.assertEqual((a.op, a.task), ("cancel", "t1"))
        self.assertIsNone(m["confirm"])
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "x").op, "noop")

    def test_confirm_n_aborts_and_stray_y_ignored(self):  # Req: F11/F10
        m = model(self.ROWS, sel=1)
        handle_key(m, "x")
        self.assertEqual(handle_key(m, "n").op, "noop")
        self.assertIsNone(m["confirm"])
        self.assertEqual(handle_key(model(self.ROWS), "y").op, "noop")  # 无确认不动作

    def test_slash_input_mode_enter_applies_esc_aborts(self):  # Req: F10
        m = model(self.ROWS)
        handle_key(m, "/")
        self.assertIsNotNone(m["input"])
        handle_key(m, "支")
        self.assertEqual(handle_key(m, "j").op, "noop")  # 输入态下 j 是字符不是移动
        self.assertEqual(m["buf"], "支j")
        a = handle_key(m, "\r")
        self.assertEqual(a.op, "apply")
        self.assertEqual((m["filter"], m["input"]), ("支j", None))
        m = model(self.ROWS)
        handle_key(m, "/")
        handle_key(m, "x")
        self.assertEqual(handle_key(m, "\x1b").op, "noop")
        self.assertEqual((m["filter"], m["input"]), ("", None))
        m = model(self.ROWS)
        handle_key(m, "/")
        handle_key(m, "a")
        handle_key(m, "b")
        handle_key(m, "KEY_BACKSPACE")
        self.assertEqual(m["buf"], "a")

    def test_pages_ignore_x_and_slash_guard(self):  # Req: F11/F10
        m = model(self.ROWS, sel=1, view="detail")
        self.assertEqual(handle_key(m, "x").op, "noop")  # 全屏页不武装确认
        self.assertIsNone(m["confirm"])
        self.assertEqual(handle_key(m, "y").op, "noop")  # y 盲发被拒
        self.assertEqual(handle_key(model(self.ROWS, sel=1, view="doctor"), "x").op, "noop")
        m = model(self.ROWS, sel=1, view="tail")
        handle_key(m, "/")
        self.assertIsNone(m["input"])

    def test_unknown_key_ignored(self):  # Req: F10
        m = model(self.ROWS, sel=1)
        self.assertEqual(handle_key(m, "v").op, "noop")  # z 已成折叠键，另取未知键
        self.assertEqual(m["sel"], 1)

    def test_digit_keys_toggle_bucket_view(self):  # Req: gt-6a26e5/F383
        m = model(self.ROWS, sel=1)
        a = handle_key(m, "2")
        self.assertEqual((a.op, m["bucket"]), ("apply", "attention"))
        handle_key(m, "2")                 # 同键再按恢复全量
        self.assertIsNone(m["bucket"])
        handle_key(m, "5")
        self.assertEqual(m["bucket"], "cancelled")
        handle_key(m, "0")                 # 0＝项目分组模式开关（不清桶，可叠加）
        self.assertIs(m["proj"], True)
        self.assertEqual(m["bucket"], "cancelled")
        handle_key(m, "0")
        self.assertIs(m["proj"], False)    # 再按 0 退出分组模式
        self.assertEqual(handle_key(model(self.ROWS, sel=1, view="detail"), "2").op,
                         "noop")           # 全屏页不切换
        m = model(self.ROWS, sel=1, input="")
        handle_key(m, "2")                 # 输入态下数字是过滤字符
        self.assertEqual(m["buf"], "2")
        self.assertIsNone(m["bucket"])
        self.assertIn("1-5 bucket | 0 proj",
                      (ROOT / "board_tui.py").read_text(encoding="utf-8"))  # hint 0 键

    def test_hint_fold_wording_is_zZ_fold(self):  # Req: gt-87f3c2
        self.assertIn("z/Z fold",
                      (ROOT / "board_tui.py").read_text(encoding="utf-8"))


class TestClampView(unittest.TestCase):
    """视口滚动：clamp_view 就地改 top，四情形（draw_board 画前调用）。"""

    ROWS = [Row("bucket", title="在飞 9", domain="bucket")] + [
        Row("task", f"t{i}", 0, "running", "目标", "ses-9", "1m", "", "fly")
        for i in range(9)]

    def test_sel_below_window_scrolls_down(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=7, top=0)
        clamp_view(m, 5)
        self.assertEqual(m["top"], 3)          # sel>=top+visible → top=sel-visible+1

    def test_sel_above_window_scrolls_up(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=2, top=4)
        clamp_view(m, 5)
        self.assertEqual(m["top"], 2)          # sel<top → top=sel
        m = model(self.ROWS, sel=0, top=0)
        clamp_view(m, 5)
        self.assertEqual(m["top"], 0)          # top 不小于 0

    def test_sel_inside_window_no_move(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=4, top=2)
        clamp_view(m, 5)
        self.assertEqual(m["top"], 2)          # 屏内不动（含底边界 sel=top+visible-1）

    def test_gG_extremes_land_window(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=0, top=3)
        handle_key(m, "G")                     # 极值跳底：sel=9 → 视口贴底
        clamp_view(m, 5)
        self.assertEqual((m["sel"], m["top"]), (9, 5))
        handle_key(m, "g")                     # 极值跳顶落首任务行：sel=1 → top=sel
        clamp_view(m, 5)
        self.assertEqual((m["sel"], m["top"]), (1, 1))

    def test_j_at_last_row_stays(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=9, top=5)
        self.assertEqual(handle_key(m, "j").op, "move")
        self.assertEqual(m["sel"], 9)          # 末行 j 不再下移
        clamp_view(m, 5)
        self.assertEqual((m["sel"], m["top"]), (9, 5))  # top 不越 len-visible 界

    def test_k_at_first_row_stays(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=0, top=0)
        self.assertEqual(handle_key(m, "k").op, "move")
        self.assertEqual(m["sel"], 0)          # 首行 k 不再上移
        clamp_view(m, 5)
        self.assertEqual(m["top"], 0)          # top 不越 0 界

    def test_rows_shrink_reclaims_top(self):  # Req: gt-4cb57c
        m = model(self.ROWS[:6], sel=5, top=5)  # 滚底后过滤/轮询致行流收缩
        clamp_view(m, 5)
        self.assertEqual((m["sel"], m["top"]), (5, 1))  # top 回收至 len-visible

    def test_bucket_visible_after_g(self):  # Req: gt-cb1075
        """桶行固顶：G 跳底再 g 回顶，桶行恒在可见窗（top 不低于桶行数）。"""
        nb = 5
        rows = [Row("bucket", title=f"桶 {i} 0", domain="bucket")
                for i in range(nb)] + [
                Row("task", f"t{i}", 0, "running", "目标", "ses-9", "1m", "", "fly")
                for i in range(20)]
        m = model(rows, sel=nb, top=0)
        clamp_view(m, 8, nb)
        self.assertEqual(m["top"], nb)         # 启动即见桶行＋首个任务行
        handle_key(m, "G")                     # 跳底：sel=24
        clamp_view(m, 8, nb)
        self.assertEqual(m["top"], 17)         # 贴底但 >= 桶行数
        self.assertGreaterEqual(m["top"], nb)  # 桶行在滚动窗外＝固顶恒画恒可见
        handle_key(m, "g")                     # 回顶落首任务行：sel=5
        clamp_view(m, 8, nb)
        self.assertEqual((m["sel"], m["top"]), (nb, nb))  # 桶行仍在窗内


class TestFoldTree(unittest.TestCase):
    """链树折叠＋DFS 聚簇：链 [A,B,A1,B1,A2]（A1 子 A、A2 子 A1、B1 子 B）。"""

    def _chain(self):  # Req: F10/F383
        s = snap(A=trow(tid="A"), B=trow(tid="B"), A1=trow(tid="A1"),
                 B1=trow(tid="B1"), A2=trow(tid="A2"))
        s["parents"] = {"A1": "A", "A2": "A1", "B1": "B"}
        return s

    def test_dfs_cluster_order(self):  # Req: F10
        rows = build_rows(self._chain(), [], now=NOW, expanded={"A", "A1", "B"})
        self.assertEqual([r.tid for r in task_rows(rows)],
                         ["A", "A1", "A2", "B", "B1"])  # 子代紧随父代，同层保链序

    def test_default_folded_roots_only(self):  # Req: F10
        rows = build_rows(self._chain(), [], now=NOW)  # expanded 缺省＝空集
        self.assertEqual([r.tid for r in task_rows(rows)], ["A", "B"])

    def test_expand_stepwise(self):  # Req: F10
        s = self._chain()
        rows = build_rows(s, [], now=NOW, expanded={"A"})
        self.assertEqual([r.tid for r in task_rows(rows)], ["A", "A1", "B"])
        rows = build_rows(s, [], now=NOW, expanded={"A", "A1"})
        self.assertEqual([r.tid for r in task_rows(rows)],
                         ["A", "A1", "A2", "B"])  # B 未展开，B1 仍隐

    def test_cycle_bounded_via_parent_map(self):  # Req: F10/F383
        """环兜底不动：parents 环有界（显式栈＋seen），不触递归上限。"""
        s = snap(x=trow(tid="x"), y=trow(tid="y"))
        s["parents"] = {"x": "y", "y": "x"}
        rows = build_rows(s, [], now=NOW, expanded={"x", "y"})
        self.assertEqual([r.tid for r in task_rows(rows)], ["x", "y"])

    def test_z_toggles_expanded_in_place(self):  # Req: F10
        rows = [Row("bucket", title="在飞 1", domain="bucket"),
                Row("task", "t1", 0, "running", "目标", "ses-9", "1m", "", "fly")]
        m = model(rows, sel=1, expanded=set())
        exp = m["expanded"]
        a = handle_key(m, "z")
        self.assertEqual((a.op, a.task), ("fold", "t1"))
        self.assertEqual(m["expanded"], {"t1"})
        self.assertIs(m["expanded"], exp)          # 就地 toggle，不换集
        a = handle_key(m, "z")
        self.assertEqual((a.op, a.task), ("fold", "t1"))
        self.assertEqual(m["expanded"], set())
        self.assertEqual(handle_key(model(rows, sel=0, expanded=set()), "z").op,
                         "noop")                   # 桶头行不折叠
        self.assertEqual(
            handle_key(model(rows, sel=1, view="detail", expanded=set()),
                       "z").op, "noop")            # 全屏页不折叠

    def test_filter_penetrates_fold(self):  # Req: F10
        rows = build_rows(self._chain(), [], filt="A2", now=NOW)  # 折叠＋命中深层
        self.assertEqual([r.tid for r in task_rows(rows)], ["A2"])

    def test_deep_chain_no_recursion_limit(self):  # Req: F10/F383
        n = 1500
        s = snap(**{f"t{i}": trow(tid=f"t{i}") for i in range(n)})
        s["parents"] = {f"t{i}": f"t{i - 1}" for i in range(1, n)}
        rows = build_rows(s, [], now=NOW, expanded=set())
        self.assertEqual([r.tid for r in task_rows(rows)], ["t0"])  # 折叠只显根
        rows = build_rows(s, [], now=NOW, expanded=set(s["tasks"]))
        self.assertEqual(len(task_rows(rows)), n)   # 全展开走完 DFS 不触递归上限


class TestGroupMode(unittest.TestCase):
    """0 键项目分组视图＋z 组展开＋Z 全折全展（Req: gt-46ceb0）。"""

    def _snap(self):
        s = snap(a1=dict(trow(tid="a1"), project_dir="/u/alpha",
                         created_at_ms=1),
                 a2=dict(trow(tid="a2"), project_dir="/u/alpha",
                         created_at_ms=3),
                 b1=dict(trow(tid="b1"), project_dir="/u/beta",
                         created_at_ms=2),
                 n1=dict(trow(tid="n1"), created_at_ms=9))
        s["parents"] = {"a2": "a1"}          # a2 子 a1：组内保持 forest 近序
        return s

    def test_group_headers_only_sorted_by_latest_created(self):  # Req: gt-46ceb0
        rows = build_rows(self._snap(), [], now=NOW, group=True)  # 缺省全折叠
        heads = [r for r in rows if r.kind == "group"]
        self.assertEqual([r.tid for r in heads], ["?", "alpha", "beta"])
        self.assertEqual([r.title for r in heads], ["? 1", "alpha 2", "beta 1"])
        self.assertEqual([r.domain for r in heads], ["bucket"] * 3)  # 样式同桶行
        self.assertEqual(task_rows(rows), [])            # 组员行隐藏
        self.assertEqual(len([r for r in rows if r.kind == "bucket"]), 5)  # 桶行恒在

    def test_group_header_z_expands_members(self):  # Req: gt-46ceb0
        rows = build_rows(self._snap(), [], now=NOW, group=True,
                          gexpanded={"alpha"})
        self.assertEqual([r.tid for r in task_rows(rows)],
                         ["a1", "a2"])                     # 展开显全组员（DFS 序）
        rows = build_rows(self._snap(), [], now=NOW, group=True)
        self.assertEqual(task_rows(rows), [])              # 缺省再折叠
        heads = [Row("bucket", title="在飞 4", domain="bucket"),
                 Row("group", "alpha", title="alpha 2", domain="bucket")]
        m = model(heads, sel=1, gexpanded=set())
        a = handle_key(m, "z")
        self.assertEqual((a.op, a.task), ("fold", "alpha"))
        self.assertEqual(m["gexpanded"], {"alpha"})
        handle_key(m, "z")
        self.assertEqual(m["gexpanded"], set())            # 再按折叠

    def test_Z_folds_or_expands_all_levels(self):  # Req: gt-46ceb0
        rows = [Row("group", "alpha", title="alpha 1", domain="bucket"),
                Row("task", "t1", 0, "running", "目标", "ses-9", "1m", "", "fly")]
        m = model(rows, sel=1, expanded=set(), gexpanded=set(),
                  tids={"t1", "t2"}, groups={"alpha", "beta"})
        self.assertEqual(handle_key(m, "Z").op, "fold")    # 全折→全展（两层面）
        self.assertEqual(m["gexpanded"], {"alpha", "beta"})
        self.assertEqual(m["expanded"], {"t1", "t2"})
        self.assertEqual(handle_key(m, "Z").op, "fold")    # 有展开→全折
        self.assertEqual((m["gexpanded"], m["expanded"]), (set(), set()))
        m = model(rows, sel=1, expanded={"t1"})            # 仅子树展开也算展开态
        handle_key(m, "Z")
        self.assertEqual((m["gexpanded"], m["expanded"]), (set(), set()))
        self.assertEqual(handle_key(model(rows, sel=1, view="detail"), "Z").op,
                         "noop")                           # 全屏页不折叠

    def test_zero_exit_and_group_bucket_filter_overlap(self):  # Req: gt-46ceb0/F383
        m = model([], sel=0)
        self.assertEqual(handle_key(m, "0").op, "apply")
        self.assertIs(m["proj"], True)
        self.assertEqual(handle_key(m, "0").op, "apply")   # 再按 0 退出分组模式
        self.assertIs(m["proj"], False)
        s = snap(m1=dict(trow(tid="m1", state="merged"), project_dir="/u/alpha",
                         created_at_ms=1),
                 r1=dict(trow(tid="r1"), project_dir="/u/alpha",
                         created_at_ms=2),
                 m2=dict(trow(tid="m2", state="merged"), project_dir="/u/beta",
                         created_at_ms=3))
        s["buckets"] = buckets(merged=["m1", "m2"], active=["r1"])
        rows = build_rows(s, [], now=NOW, group=True, bucket="merged")
        self.assertEqual([r.tid for r in task_rows(rows)],
                         ["m2", "m1"])                     # AND 叠加穿透组折叠
        self.assertEqual([r.tid for r in rows if r.kind == "group"],
                         ["beta", "alpha"])                # 组头恒在（最新 created 降序）
        rows = build_rows(s, [], filt="r1", now=NOW, group=True)
        self.assertEqual([r.tid for r in task_rows(rows)], ["r1"])  # 文本穿透组折叠
        self.assertEqual(len([r for r in rows if r.kind == "group"]), 2)


class TestSessionLayer(unittest.TestCase):
    """F115 派发会话分组层（v4：块键＝principal→session 绑定映射取根任务
    owner 的绑定 sid）：titles 命中用标题；缺失退 sid 尾 8 位；
    session_titles 只读 opencode.db、任何失败降级 {}（板面优先于标题）。
    """

    def test_two_sessions_grouped_with_headers(self):  # Req: F115/F383
        s = snap(A=trow(tid="A"), A1=trow(tid="A1"), A2=trow(tid="A2"),
                 B=trow(tid="B", owner="pr-other", assignee="pr-w2"))
        s["parents"] = {"A1": "A", "A2": "A1"}
        s["sessions"] = {"pr-root": "ses-main", "pr-other": "ses-other"}
        rows = build_rows(s, [], now=NOW, expanded={"A", "A1"},
                          titles={"ses-main": "主会话", "ses-other": "外部池"})
        heads = [r for r in rows if r.kind == "session"]
        self.assertEqual([(h.tid, h.domain) for h in heads],
                         [("ses-main", "bucket"), ("ses-other", "bucket")])
        self.assertTrue(heads[0].title.startswith("主会话")
                        and heads[0].title.endswith(" 1"))  # 名开头、可见根数结尾
        self.assertEqual({r.tid: r.depth for r in task_rows(rows)},
                         {"A": 1, "A1": 1, "A2": 2, "B": 1})
        # 根 depth+1 挂头下；嵌套保持任务树原深不重挂会话头（A1/A2 不动）

    def test_single_session_not_activated(self):  # Req: F115/F383
        s = snap(A=trow(tid="A"), A1=trow(tid="A1"))
        s["parents"] = {"A1": "A"}
        s["sessions"] = {"pr-root": "ses-main"}
        rows = build_rows(s, [], now=NOW, expanded={"A"},
                          titles={"ses-main": "主会话"})
        self.assertEqual([r.kind for r in rows if r.kind == "session"], [])
        self.assertEqual([(r.tid, r.depth) for r in task_rows(rows)],
                         [("A", 0), ("A1", 1)])  # 现状形态：无头、根 depth 0

    def test_bucket_view_no_visible_roots_no_header(self):  # Req: F115/F383
        s = snap(A=trow(tid="A"), A1=trow(tid="A1", state="merged"),
                 B=trow(tid="B", state="merged", owner="pr-other",
                        assignee="pr-w2"))
        s["parents"] = {"A1": "A"}
        s["sessions"] = {"pr-root": "ses-main", "pr-other": "ses-other"}
        s["buckets"] = buckets(merged=["A1", "B"])
        rows = build_rows(s, [], now=NOW, bucket="merged")
        self.assertEqual([r.tid for r in rows if r.kind == "session"],
                         ["ses-other"])  # 无可见根任务的会话整组不出头
        self.assertEqual([r.tid for r in task_rows(rows)],
                         ["A1", "B"])  # 子行照三闸显隐（桶穿透折叠）

    def test_header_counts_visible_roots_not_total(self):  # Req: F115/F383
        s = snap(A1=trow(tid="A1"), A2=trow(tid="A2", state="merged"),
                 B=trow(tid="B", owner="pr-other", assignee="pr-w2"))
        s["sessions"] = {"pr-root": "ses-main", "pr-other": "ses-other"}
        s["buckets"] = buckets(merged=["A2"], active=["A1", "B"])
        full = build_rows(s, [], now=NOW, titles={"ses-main": "主会话"})
        self.assertTrue(next(r for r in full if r.kind == "session"
                             and r.tid == "ses-main").title.endswith(" 2"))
        fly = build_rows(s, [], now=NOW, bucket="merged",
                         titles={"ses-main": "主会话"})
        self.assertTrue(next(r for r in fly if r.kind == "session"
                             and r.tid == "ses-main").title.endswith(" 1"))

    def test_missing_title_falls_back_to_sid_tail(self):  # Req: F115
        s = snap(S1=trow(tid="S1", owner="p1"),
                 S2=trow(tid="S2", owner="p2", assignee="pr-w2"))
        s["sessions"] = {"p1": "ses_xx_abcdefgh", "p2": "ses_yy_ijklmnop"}
        heads = [r.title for r in build_rows(s, [], now=NOW)
                 if r.kind == "session"]
        self.assertTrue(heads[0].startswith("abcdefgh"))  # titles 缺失退 sid 尾 8 位
        self.assertTrue(heads[1].startswith("ijklmnop"))

    def test_unbound_owner_shows_question_mark(self):  # Req: F383
        """owner 无绑定（sessions 映射缺）→ sid "?" 块；需一个绑定块激活
        会话层（单块不激活）。"""
        s = snap(S1=trow(tid="S1"), S2=trow(tid="S2", owner="pr-x",
                                            assignee="pr-w2"),
                 S3=trow(tid="S3", owner="pr-y", assignee="pr-w3"))
        s["sessions"] = {"pr-y": "ses_yy_ijklmnop"}
        heads = [r.tid for r in build_rows(s, [], now=NOW)
                 if r.kind == "session"]
        self.assertEqual(heads, [None, "ses_yy_ijklmnop"])  # 无绑定降级（tail 目标 None；题显 "?"）

    def test_z_on_session_header_folds_members(self):  # Req: F131/F383
        s = snap(A=trow(tid="A"), A1=trow(tid="A1"),
                 B=trow(tid="B", owner="pr-other", assignee="pr-w2"))
        s["parents"] = {"A1": "A"}
        s["sessions"] = {"pr-root": "ses-main", "pr-other": "ses-other"}
        rows = build_rows(s, [], now=NOW, expanded={"A"},
                          titles={"ses-main": "主会话", "ses-other": "外部池"})
        m = model(rows, sel=[r.tid for r in rows].index("ses-main"))
        a = handle_key(m, "z")
        self.assertEqual((a.op, a.task), ("fold", "ses-main"))
        self.assertEqual(m["scollapsed"], {"ses-main"})
        rows2 = build_rows(s, [], now=NOW, expanded={"A"},
                           scollapsed=m["scollapsed"],
                           titles={"ses-main": "主会话", "ses-other": "外部池"})
        self.assertEqual([r.tid for r in task_rows(rows2)], ["B"])  # 折叠藏组员
        self.assertEqual([r.tid for r in rows2 if r.kind == "session"],
                         ["ses-main", "ses-other"])                 # 头恒在
        handle_key(m, "z")
        self.assertEqual(m["scollapsed"], set())                    # 再按展开
        self.assertEqual(handle_key(model(rows, sel=0), "z").op,
                         "noop")            # 桶头行不折叠（会话面同口径）

    def test_session_fold_penetrated_by_filter_and_bucket(self):  # Req: F131/F383
        s = snap(A=trow(tid="A"), A1=trow(tid="A1", state="merged"),
                 B=trow(tid="B", owner="pr-other", assignee="pr-w2"))
        s["parents"] = {"A1": "A"}
        s["sessions"] = {"pr-root": "ses-main", "pr-other": "ses-other"}
        s["buckets"] = buckets(merged=["A1"], active=["A", "B"])
        rows = build_rows(s, [], filt="a1", now=NOW,
                          scollapsed={"ses-main", "ses-other"})
        self.assertEqual([r.tid for r in task_rows(rows)], ["A1"])  # 文本穿透
        rows = build_rows(s, [], now=NOW, bucket="merged",
                          scollapsed={"ses-main", "ses-other"})
        self.assertEqual([r.tid for r in task_rows(rows)], ["A1"])  # 桶穿透

    def test_Z_folds_and_expands_sessions(self):  # Req: F131
        rows = [Row("session", "ses-main", title="主会话 1", domain="bucket"),
                Row("task", "t1", 1, "running", "目标", "ses-9", "1m", "", "fly")]
        m = model(rows, sel=0, expanded={"t1"}, sids={"ses-main", "ses-other"})
        handle_key(m, "Z")                       # 有展开→全折（会话面同折）
        self.assertEqual(m["scollapsed"], {"ses-main", "ses-other"})
        m = model(rows, sel=0, gexpanded=set(), sids={"ses-main", "ses-other"},
                  scollapsed={"ses-main", "ses-other"})
        handle_key(m, "Z")                       # 全折→全展（会话面同展）
        self.assertEqual(m["scollapsed"], set())

    def test_synth_name_shown_whole(self):  # Req: F115
        self.assertEqual(board_tui._sname("issue-agent", {}), "issue-agent")
        self.assertEqual(board_tui._sname("ses_abcdefgh", {}), "abcdefgh")
        self.assertEqual(board_tui._sname("ses-abcdefgh", {}), "abcdefgh")
        self.assertEqual(board_tui._sname("issue-agent",
                                          {"issue-agent": "标题"}), "标题")

    def _db_home(self, with_db):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        if with_db:
            db = home / "opencode" / "opencode.db"
            db.parent.mkdir(parents=True)
            con = sqlite3.connect(str(db))
            con.execute("CREATE TABLE session_v2 (id TEXT PRIMARY KEY,"
                        " title TEXT)")
            con.executemany("INSERT INTO session_v2 VALUES (?, ?)",
                            [("ses_a", "甲会话"), ("ses_b", ""), ("ses_c", None)])
            con.commit()
            con.close()
        return home

    def test_session_titles_reads_db_and_filters_empty(self):  # Req: F115
        home = self._db_home(True)
        with unittest.mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(home)}):
            self.assertEqual(
                session_titles({"ses_a", "ses_b", "ses_c", "nope"}),
                {"ses_a": "甲会话"})  # 查得一、空/None 滤除、缺键不在

    def test_session_titles_missing_db_and_empty_sids(self):  # Req: F115
        home = self._db_home(False)
        with unittest.mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(home)}):
            self.assertEqual(session_titles({"ses_a"}), {})  # 库不存在返 {} 不抛
            self.assertEqual(session_titles(set()), {})


def _tail_db(rows_msg, rows_part):
    """F170 夹具：tempdir XDG_DATA_HOME＋真库同构 session_message/session_part。"""
    home = Path(tempfile.mkdtemp())
    db = home / "opencode" / "opencode.db"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE session_message (id TEXT PRIMARY KEY,"
                " session_id TEXT NOT NULL, type TEXT NOT NULL, seq INTEGER"
                " NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER"
                " NOT NULL, data TEXT NOT NULL)")
    con.execute("CREATE TABLE session_part (message_id TEXT NOT NULL,"
                " session_id TEXT NOT NULL, ordinal INTEGER NOT NULL, type TEXT"
                " NOT NULL, call_id TEXT, time_created INTEGER NOT NULL,"
                " time_updated INTEGER NOT NULL, data TEXT NOT NULL,"
                " PRIMARY KEY (message_id, ordinal))")
    con.executemany("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                    [(i, "s1", t, s, tc, tc, d) for i, t, s, tc, d in rows_msg])
    con.executemany("INSERT INTO session_part VALUES (?,?,?,?,?,?,?,?)",
                    [(m, "s1", o, t, None, tc, tc, d)
                     for m, o, t, tc, d in rows_part])
    con.commit()
    con.close()
    return home


class _TailDbCase(unittest.TestCase):
    """F170 tail_session 直测基类（tempdir 建库→环境注入→直调，零测试）。"""

    def _tail(self, msgs, parts, limit=40):
        home = _tail_db(msgs, parts)
        self.addCleanup(shutil.rmtree, home, True)
        with unittest.mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(home)}):
            return board_tui.tail_session("s1", limit)


class TestTailSessionParts(_TailDbCase):
    """F170 session_part 主读：text/⚡tool/💭reasoning 渲染＋内联兜底归并。
    sqlite 读适配器零改动（F383：仅 sid 来源改会话绑定）。"""

    def test_part_session_renders_all_kinds(self):  # Req: F170
        """纯 part 会话（envelope 空 content）：text/⚡tool/💭reasoning 全显，
        空 reasoning 不出行。"""
        lines = self._tail(
            [("m1", "assistant", 1, 1000, json.dumps({"content": []}))],
            [("m1", 0, "reasoning", 1001, json.dumps({"text": "思考中",
                                                      "native": False})),
             ("m1", 1, "text", 1002, json.dumps({"text": "开工了"})),
             ("m1", 2, "tool", 1003, json.dumps(
                 {"name": "shell", "state": {"status": "pending",
                                             "input": {"command": ["ls", "-la"]}},
                  "executed": False, "id": "c1"})),
             ("m1", 3, "reasoning", 1004, json.dumps({"text": ""}))])
        self.assertTrue(lines)                          # 空降级不触发
        self.assertTrue(any(ln.endswith("开工了") for ln in lines))  # text 整段
        self.assertTrue(any("⚡shell" in ln and "ls" in ln     # command 摘要
                            for ln in lines))
        self.assertEqual([ln for ln in lines if "💭" in ln],
                         [ln for ln in lines if "思考中" in ln])  # 唯一 reasoning
        self.assertEqual(len(lines), 3)                 # 空 reasoning 不出行

    def test_inline_and_parts_merge_by_time(self):  # Req: F170
        """混合会话：内联消息与 part 消息按 time_created 交错，尾段序正确。"""
        lines = self._tail(
            [("mi1", "assistant", 1, 2000,
              json.dumps({"content": [{"type": "text", "text": "内联甲"}]})),
             ("mp1", "assistant", 2, 3000, json.dumps({"content": []})),
             ("mi2", "assistant", 3, 4000,
              json.dumps({"content": [{"type": "text", "text": "内联丙"}]}))],
            [("mp1", 0, "text", 3001, json.dumps({"text": "part 乙"}))])
        self.assertTrue(any("[assistant] 内联甲" in ln for ln in lines))  # [type] 形态
        self.assertTrue(any(ln.endswith("part 乙") and "[" not in ln
                            for ln in lines))                    # part 图标形态
        i = [next(i for i, ln in enumerate(lines) if k in ln)
             for k in ("内联甲", "part 乙", "内联丙")]
        self.assertEqual(i, sorted(i))                 # time_created 升序归并

    def test_limit_keeps_tail_segment(self):  # Req: F170
        """limit 截尾：回尾段 limit 行，更早行被截。"""
        msgs = [(f"m{i}", "assistant", i, 1000 + i,
                 json.dumps({"content": []})) for i in range(5)]
        parts = [(f"m{i}", 0, "text", 2000 + i, json.dumps({"text": f"第{i}行"}))
                 for i in range(5)]
        lines = self._tail(msgs, parts, limit=3)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[-1].endswith("第4行"))    # 尾段＝最新 limit 行
        self.assertFalse(any("第0行" in ln for ln in lines))


class TestTailSessionFreshText(_TailDbCase):
    """F170 窗口病根治：无文本行不吃预算＋行首时间前缀两形态。"""

    def test_buried_latest_text_still_visible_and_last(self):  # Req: F170
        """45 条无文本行（空 content envelope）埋葬后，最新文本仍可见且殿后。"""
        msgs = [(f"m{i}", "assistant", i, 1000 + i,
                 json.dumps({"content": []})) for i in range(45)]
        parts = [("mz", 0, "text", 99999, json.dumps({"text": "最新文本"}))]
        lines = self._tail(
            msgs + [("mz", "assistant", 45, 99998, json.dumps({"content": []}))],
            parts)
        self.assertEqual(len(lines), 1)                # 无文本行不吃文本预算
        self.assertTrue(lines[-1].endswith("最新文本"))  # 最新文本殿后

    def test_time_prefix_same_day_and_older(self):  # Req: F170
        """行首时间前缀两形态：当日 HH:MM:SS、隔日及以上 MM-DD HH:MM。"""
        now_ms = int(time.time() * 1000)
        msgs = [("m1", "assistant", 1, now_ms - 3 * 86400_000,
                 json.dumps({"content": []})),
                ("m2", "assistant", 2, now_ms, json.dumps({"content": []}))]
        parts = [("m1", 0, "text", now_ms - 3 * 86400_000,
                  json.dumps({"text": "三天前"})),
                 ("m2", 0, "text", now_ms, json.dumps({"text": "刚才"}))]
        lines = self._tail(msgs, parts)
        self.assertRegex(lines[0], r"^\d{2}-\d{2} \d{2}:\d{2} ")   # 隔日带日期
        self.assertTrue(lines[0].endswith("三天前"))
        self.assertRegex(lines[1], r"^\d{2}:\d{2}:\d{2} ")          # 当日带秒
        self.assertTrue(lines[1].endswith("刚才"))


class TestDoctorPage(unittest.TestCase):
    def test_v4_sections_render(self):  # Req: F287/F383
        """v4 doctor 四节：classification／task age（rel_time(age_seconds)）/
        逾期 timer（due_at_ms 渲染）／system；v3 四节已 dropped（F383）。"""
        v = {"classification": {"t1": "stale_candidate", "t2": None},
             "age_rank": [["t1", 900], ["t2", 300]],
             "timers_overdue": [{"id": "tm-abc", "task_id": "t1",
                                 "due_at_ms": int((NOW - 200) * 1000)}],
             "system": {"review_mode": "verify_only", "health": "ok"}}
        lines = doctor_page(v, now=NOW)
        self.assertEqual(
            lines[lines.index("---- classification ----") + 1:
                  lines.index("---- task age ----")],
            ["t1  stale_candidate", "t2  -"])
        self.assertEqual(
            lines[lines.index("---- task age ----") + 1:
                  lines.index("---- overdue timers ----")],
            ["t1  15m", "t2  5m"])             # 最老在前（rel_time(age)）
        self.assertIn("tm-abc t1  overdue 200s", lines)
        self.assertIn("review_mode=verify_only", lines)
        joined = "\n".join(lines)
        for head in ("---- last activity", "---- stale candidates",
                     "---- envs ----", "---- verify hygiene ----"):
            self.assertNotIn(head, joined)     # v3 四节无 v4 数据源

    def test_empty_projection_sections_render_placeholder(self):  # Req: F383
        lines = doctor_page({}, now=NOW)
        self.assertEqual(
            lines[lines.index("---- overdue timers ----") + 1], "（无）")
        self.assertEqual(lines[lines.index("---- system ----") + 1], "（无）")


class TestLoadBoard(unittest.TestCase):
    def test_three_calls_shape_and_mapping(self):  # Req: F48/F383/F402
        """单页时恰三次取数：board 一次（next_page_token 空不续翻）＋
        session.list 一次（principal→session 映射）＋message.list 一次
        （system/escalate limit=50 latest=True 最新尾窗）。"""
        c = FakeClient(std_results(
            bindings=[{"principal_id": "pr-root", "session_id": "ses-root",
                       "version": 1}]))
        s, ev = load_board(c)
        self.assertEqual(c.calls, [
            ("task", "list", {"view": "board", "limit": 50}),
            ("session", "list", {}),
            ("message", "list", {"channel": "system", "kind": "escalate",
                                 "limit": 50, "latest": True})])
        self.assertEqual(s["chain"], ["t1"])
        self.assertEqual(s["tasks"]["t1"]["state"], "running")
        self.assertEqual(s["sessions"], {"pr-root": "ses-root"})
        self.assertEqual([e["kind"] for e in ev], ["escalate"])
        self.assertEqual(s["buckets"], buckets())

    def test_board_pagination_until_null_summary_first_page(self):  # Req: F402
        """next_page_token 非空按同形 page_token 续翻至 null；summary
        （buckets/forest）恒取首页；续页 items 顺次并入 chain/tasks。"""
        forest = [{"id": t, "children": []} for t in ("p1", "p2", "p3")]

        def board(params):
            first = params.get("page_token") is None
            return {"result": {
                "items": [trow(tid="p1"), trow(tid="p2")] if first
                else [trow(tid="p3")],
                "next_page_token": "k1" if first else None,
                "summary": {"buckets": buckets(active=["p1", "p2", "p3"])
                            if first else buckets(active=["wrong"]),
                            "counts": {}, "forest": forest}}}

        c = FakeClient({("task", "list"): board,
                        ("session", "list"): {"result": {"bindings": []}},
                        ("message", "list"): {"result": {"items": [],
                                                         "next_page_token":
                                                             None}}})
        s, _ = load_board(c)
        self.assertEqual(s["chain"], ["p1", "p2", "p3"])
        self.assertEqual(s["tasks"]["p3"]["id"], "p3")
        self.assertEqual(s["buckets"],
                         buckets(active=["p1", "p2", "p3"]))  # 首页 summary
        self.assertEqual(s["parents"], {"p1": None, "p2": None, "p3": None})
        walks = [p for r, a, p in c.calls if (r, a) == ("task", "list")]
        self.assertEqual(walks, [{"view": "board", "limit": 50},
                                 {"view": "board", "limit": 50,
                                  "page_token": "k1"}])

    def test_board_pagination_cap_twenty_pages(self):  # Req: F402
        """token 恒非空也在 20 页上限（1000 任务）截断：恰 20 次 task.list。"""
        def board(params):
            n = 0 if params.get("page_token") is None \
                else int(params["page_token"])
            return {"result": {"items": [trow(tid=f"c{n}")],
                               "next_page_token": str(n + 1),
                               "summary": {"buckets": buckets(),
                                           "counts": {}, "forest": []}}}

        c = FakeClient({("task", "list"): board,
                        ("session", "list"): {"result": {"bindings": []}},
                        ("message", "list"): {"result": {"items": [],
                                                         "next_page_token":
                                                             None}}})
        s, _ = load_board(c)
        walks = [p for r, a, p in c.calls if (r, a) == ("task", "list")]
        self.assertEqual(len(walks), 20)  # 首页＋19 续页
        self.assertEqual(s["chain"], [f"c{n}" for n in range(20)])

    def test_forest_flattened_to_parent_map(self):  # Req: F383
        """嵌套 summary.forest 拍平为 {task_id: parent_id}。"""
        forest = [{"id": "A", "children": [{"id": "A1", "children": []}]},
                  {"id": "B", "children": []}]
        c = FakeClient(std_results(items=[trow(tid="A"), trow(tid="B"),
                                          trow(tid="A1")], forest=forest))
        s, _ = load_board(c)
        self.assertEqual(s["parents"], {"A": None, "A1": "A", "B": None})
        self.assertEqual(s["chain"], ["A", "B", "A1"])

    def test_offpage_parent_pruned_to_root(self):  # Req: F383（评审环 R1）
        """forest 全量×items 单页跨页：页外父→根（镜像服务端投影规则），
        页外任务不进映射；build_rows 不 KeyError。"""
        forest = [{"id": "p-off", "children": [{"id": "c-on",
                                                "children": []}]}]
        c = FakeClient(std_results(items=[trow(tid="c-on")], forest=forest))
        s, _ = load_board(c)
        self.assertEqual(s["parents"], {"c-on": None})  # 页外父剪成根
        rows = build_rows(s, [], now=NOW, expanded={"c-on"})
        self.assertEqual([r.tid for r in task_rows(rows)], ["c-on"])

    def test_deep_forest_no_recursion_limit(self):  # Req: F383（评审环 R1）
        """1500 层嵌套 forest 显式栈拍平不触递归上限（同 build_rows 口径）；
        链上页外父剪成根（可见集裁剪）。"""
        node = {"id": "leaf", "children": []}
        for i in range(1500):
            node = {"id": f"n{i}", "children": [node]}
        c = FakeClient(std_results(items=[trow(tid="leaf")], forest=[node]))
        s, _ = load_board(c)
        self.assertEqual(s["parents"], {"leaf": None})


class TestTryCancel(unittest.TestCase):
    def test_get_then_cancel_force_receipt(self):  # Req: F10/F11/F383
        get = {"result": task_wire(version=3)}
        done = {"result": task_wire(version=4, state="cancelled")}
        c = FakeClient({("task", "get"): get, ("task", "cancel"): done})
        self.assertEqual(try_cancel(c, "t1"), "cancel t1: cancelled=True")
        self.assertEqual([x[:2] for x in c.calls],
                         [("task", "get"), ("task", "cancel")])
        self.assertEqual(c.calls[1][2],
                         {"task_id": "t1", "expected_version": 3,
                          "force": True})  # force＝y 确认行直透；先 get 取 version

    def test_queued_receipt_text(self):  # Req: F287/F383（F267 门内排队＝受理）
        get = {"result": task_wire(version=3, state="done")}
        q = {"result": task_wire(version=4, state="done",
                                 cancel_state="queued")}
        c = FakeClient({("task", "get"): get, ("task", "cancel"): q})
        self.assertEqual(try_cancel(c, "t1"),
                         "cancel t1: queued（门走完由服务结算）")

    def test_worker_busy_envelope_maps_busy_text(self):  # Req: F383
        get = {"result": task_wire(version=3)}
        busy = Envelope("state_conflict", "worker 忙，拒绝取消（可 force）",
                        {"reason": "worker_busy"})
        c = FakeClient({("task", "get"): get, ("task", "cancel"): busy})
        self.assertEqual(try_cancel(c, "t1"), "cancel t1: 拒 worker_busy")

    def test_version_race_reports_without_retry(self):  # Req: F383
        get = {"result": task_wire(version=3)}
        race = Envelope("state_conflict", "cancel_state 已 queued",
                        {"version": 3})
        c = FakeClient({("task", "get"): get, ("task", "cancel"): race})
        self.assertEqual(try_cancel(c, "t1"),
                         "cancel t1: 拒 state_conflict（cancel_state 已 queued）")
        self.assertEqual(len(c.calls), 2)  # 版本竞态只报不重试

    def test_connection_failure_is_not_offline(self):  # Req: F10/F11
        c = FakeClient({("task", "get"): OSError("boom")})
        self.assertIn("cancel failed", try_cancel(c, "t1"))


class TestTryNudge(unittest.TestCase):
    def test_p_builtin_nudge_receipt(self):  # Req: F73/F383
        c = FakeClient({("task", "nudge"):
                        {"result": {"nudged": True, "to": "pr-w1"}}})
        self.assertEqual(try_nudge(c, "t1"), "prompt t1: sent")
        self.assertEqual(c.calls, [("task", "nudge", {"task_id": "t1"})])
        c = FakeClient({("task", "nudge"):
                        {"result": {"nudged": False, "reason": "no_assignee"}}})
        self.assertEqual(try_nudge(c, "t1"), "prompt t1: no_assignee")

    def test_p_custom_text_via_message_create(self):  # Req: F73/F383
        """P 自定义文本＝message.create（channel=task、kind=note、task_id、
        body 四参数）；wire schema 无 wake 键——wake 由服务端 channel=task
        派生（F383 记录），不传即得。"""
        c = FakeClient({("message", "create"):
                        {"result": {"id": "msg-x", "sequence": 1}}})
        self.assertEqual(try_nudge(c, "t1", "先 check"), "prompt t1: sent")
        self.assertEqual(c.calls, [("message", "create",
                                    {"channel": "task", "kind": "note",
                                     "task_id": "t1", "body": "先 check"})])
        c = FakeClient({("message", "create"):
                        Envelope("invalid_argument", "缺 params 键: body")})
        self.assertIn("prompt failed", try_nudge(c, "t1", "x"))

    def test_connection_failure_is_not_offline(self):  # Req: F73
        c = FakeClient({("task", "nudge"): OSError("boom")})
        self.assertIn("prompt failed", try_nudge(c, "t1"))


class TestTryEscalate(unittest.TestCase):
    def test_escalate_receipt_texts(self):  # Req: F77/F383
        """task.escalate 回执键 escalated（alarmed 更名随迁）。"""
        c = FakeClient({("task", "escalate"):
                        {"result": {"escalated": True, "to": "pr-root"}}})
        self.assertEqual(try_escalate(c, "t1"), "escalate t1: sent")
        self.assertEqual(c.calls, [("task", "escalate", {"task_id": "t1"})])
        c = FakeClient({("task", "escalate"):
                        {"result": {"escalated": False,
                                    "reason": "terminal_merged"}}})
        self.assertEqual(try_escalate(c, "t1"), "escalate t1: terminal_merged")
        c = FakeClient({("task", "escalate"):
                        Envelope("unauthorized", "仅 root/owner dispatcher")})
        self.assertEqual(try_escalate(c, "t1"),
                         "escalate failed: unauthorized（仅 root/owner dispatcher）")
        c = FakeClient({("task", "escalate"): OSError("boom")})
        self.assertIn("escalate failed", try_escalate(c, "t1"))


class TestDetailPage(unittest.TestCase):
    def test_v4_keys_history_and_done_verdict(self):  # Req: gt-6def73/F383
        """明细页＝v4 TaskResource 键集＋task.history 版本尾＋completion_result
        结论投影（done_body 退役）。"""
        d = {"task": task_wire(project_dir="/home/u/myrepo",
                               completion_result={"kind": "commit",
                                                  "sha": "abc"}),
             "history": [{"version": 1, "state": "running", "updated_at_ms": 1},
                         {"version": 2, "state": "done", "updated_at_ms": 5}]}
        lines = detail_page(d)
        self.assertIn("project_dir: /home/u/myrepo", lines)
        self.assertIn("version: 3", lines)
        self.assertIn("owner_principal_id: pr-root", lines)
        self.assertIn("waiting_on: None", lines)
        self.assertIn("---- history tail ----", lines)
        self.assertTrue(any("v2 done" in ln for ln in lines))
        self.assertEqual(lines[-2], "---- done verdict ----")
        self.assertIn("commit", lines[-1])

    def test_no_verdict_no_section(self):  # Req: F383
        lines = detail_page({"task": task_wire(), "history": []})
        self.assertNotIn("---- done verdict ----", lines)


class _FakeStdscr:
    """run() 无 curses 夹具：录制 addnstr 行，getch 按脚本吐键。"""

    def __init__(self, keys):
        self.lines, self._keys = [], list(keys)

    def getmaxyx(self):
        return 24, 100

    def erase(self):
        self.lines.clear()

    def addnstr(self, y, x, s, w, attr=0):
        self.lines.append((y, s))

    def refresh(self):
        pass

    def timeout(self, ms):
        pass

    def getch(self):
        return self._keys.pop(0) if self._keys else ord("q")


class _FlipStdscr(_FakeStdscr):
    """第 2 次取键后翻转 stub 可用性：首帧 poll 成功、次轮 poll 落败的时序。"""

    def __init__(self, keys, flip):
        super().__init__(keys)
        self._flip, self._n = flip, 0

    def getch(self):
        k = super().getch()
        self._n += 1
        if self._n == 2:
            self._flip()
        return k


class _TinyStdscr(_FakeStdscr):
    """F177 夹具：getmaxyx 按 geom；addnstr 执行 ncurses 行号契约
    （行号不在 [0, rows) 即 addnwstr ERR——Python addnstr 经 waddnwstr 同因）。"""

    def __init__(self, geom):
        super().__init__([])
        self._geom = geom

    def getmaxyx(self):
        return self._geom

    def addnstr(self, y, x, s, w, attr=0):
        if not 0 <= y < self._geom[0]:
            raise RuntimeError(f"addnwstr ERR: row {y} not in [0, {self._geom[0]})")
        super().addnstr(y, x, s, w, attr)


class _OneColStdscr(_FakeStdscr):
    """F188 夹具：1 列窗——n=w-1=0 即 waddnwstr 不限长全串，任何 addnstr 均 ERR。"""

    def __init__(self):
        super().__init__([])

    def getmaxyx(self):
        return 24, 1

    def addnstr(self, y, x, s, w, attr=0):
        raise RuntimeError("addnwstr ERR: write in 1-col window")


class _CursesStubCase(unittest.TestCase):
    """无头环境跑 run()/draw_*：桩掉 curses 面（键全 <256，keyname 不可达）。"""

    def setUp(self):
        self._saved = board_tui.curses
        board_tui.curses = types.SimpleNamespace(
            curs_set=lambda n: None, has_colors=lambda: False,
            color_pair=lambda i: 0, keyname=lambda k: b"KEY_NULL",
            A_REVERSE=0, A_DIM=0, A_BOLD=0)

    def tearDown(self):
        board_tui.curses = self._saved


class FlakyClient(FakeClient):
    """可翻转可用性：alive=False 后 task.list 一律抛（err 语义回归用）。"""
    alive = True

    def call(self, resource, action, params=None, **kw):
        if resource == "task" and action == "list" and not self.alive:
            raise OSError("boom")
        return super().call(resource, action, params, **kw)


class TestRunErrSemantics(_CursesStubCase):
    """err 语义＝轮询离线：缓存帧重建（apply/fold）不得洗掉离线横幅。"""

    def test_apply_on_stale_frame_keeps_offline_banner(self):  # Req: F10/F383
        c = FlakyClient(std_results())
        c.alive = True
        keys = [-1,                     # 到点轮询：拉到首帧（成功）
                -1,                     # 服务翻转后轮询：置 err
                ord("/"), ord("x"), 13,  # 过滤输入态回车 apply：缓存帧重建
                ord("q")]
        scr = _FlipStdscr(keys, flip=lambda: setattr(c, "alive", False))
        run(scr, c)
        heads = [s for _, s in scr.lines if s.startswith(" agora board")]
        self.assertTrue(heads)
        self.assertIn("offline", heads[-1])  # apply 后横幅仍在：err 只由 poll 清

    def test_error_banner_control_chars_sanitized(self):  # Req: F383（评审环 R1）
        """服务端错误信封字符串（可含控制字符）入头行先消毒——单行 addnstr
        不吃 \\n/\\t/NUL（取首段＋tab 展开＋剔 NUL）。"""
        scr = _NoCtlStdscr()
        draw_board(scr, {"rows": [], "sel": 0, "top": 0, "filter": ""},
                   "st", "boom\nsecond\tx\x00y")
        shown = [s for _, s in scr.lines]
        self.assertTrue(shown)
        self.assertTrue(all(not any(c in s for c in "\n\r\t\x00")
                            for s in shown))
        self.assertTrue(any(s.startswith(" agora board  st  offline: boom")
                            for s in shown))  # 头行取首段

    def test_row_text_control_chars_sanitized(self):  # Req: F383（评审环 R2）
        """服务端 title/note/repo 自由串（可含控制字符）入行渲染先消毒。"""
        rows = [Row("bucket", title="1 在飞 1", domain="bucket"),
                Row("task", "t1", 0, "running", "标题\n第二行\tx\x00y",
                    "ses-9", "1m", "", "fly", "r\neo")]
        scr = _NoCtlStdscr()
        draw_board(scr, {"rows": rows, "sel": 1, "top": 0, "filter": ""})
        shown = [s for _, s in scr.lines]
        self.assertTrue(shown)
        self.assertTrue(all(not any(c in s for c in "\n\r\t\x00")
                            for s in shown))


class TestTinyGeometry(_CursesStubCase):
    """F177 矮窗契约：h≤2 底部提示行不再越界写（addnwstr ERR 不再逃逸）。"""

    def _m(self):  # 最小板面模型（照 selftest() 现形：一桶行＋一任务行）
        return {"rows": [Row("bucket", title="1 fly 1", domain="bucket"),
                         Row("task", "t1", 0, "running", "目标")],
                "sel": 0, "top": 0, "view": "board", "confirm": None,
                "input": None, "buf": "", "filter": "", "expanded": set()}

    def test_two_rows_no_out_of_bounds_write(self):  # Req: F177
        scr = _TinyStdscr((2, 80))
        draw_board(scr, self._m(), "tiny", None)
        self.assertTrue(all(y >= 0 for y, _ in scr.lines))

    def test_three_rows_hint_still_drawn(self):  # Req: F177
        scr = _TinyStdscr((3, 80))
        draw_board(scr, self._m(), "tiny", None)
        self.assertTrue(any(s.startswith(" j/k move") for _, s in scr.lines))


class TestOneColGeometry(_CursesStubCase):
    """F188 单列窗契约：w<2 不写即返——addnwstr ERR 不再逃逸。"""

    def _m(self):  # 最小板面模型（照 selftest() 现形：一桶行＋一任务行）
        return {"rows": [Row("bucket", title="1 fly 1", domain="bucket"),
                         Row("task", "t1", 0, "running", "目标")],
                "sel": 0, "top": 0, "view": "board", "confirm": None,
                "input": None, "buf": "", "filter": "", "expanded": set()}

    def test_board_one_col_writes_nothing(self):  # Req: F188
        scr = _OneColStdscr()
        draw_board(scr, self._m(), "one-col", None)
        self.assertEqual(scr.lines, [])

    def test_page_one_col_writes_nothing(self):  # Req: F188
        scr = _OneColStdscr()
        draw_page(scr, "detail", ["行1", "行2"])
        self.assertEqual(scr.lines, [])

    def test_two_col_board_still_draws(self):  # Req: F188
        scr = _TinyStdscr((24, 2))
        draw_board(scr, self._m(), "two-col", None)
        self.assertTrue(scr.lines)


class _NoCtlStdscr(_FakeStdscr):
    """F178 契约桩：addnstr 收到含 \n/\r/\t 的正文即抛（一次 addnstr＝一行视觉行）。"""

    def __init__(self):
        super().__init__([])

    def getmaxyx(self):
        return 24, 80

    def addnstr(self, y, x, s, w, attr=0):
        if any(c in s for c in "\n\r\t"):
            raise RuntimeError(f"control char in addnstr line: {s[:40]!r}")
        super().addnstr(y, x, s, w, attr)


class TestFlatPageLines(unittest.TestCase):
    """F178 页行拍平纯函数：拆视觉行＋丢空白段＋tab 展开（Req: F178）。"""

    def test_flat_splits_breaks_drops_blanks_expands_tabs(self):  # Req: F178
        self.assertEqual(_flat(["a\nb", "c\r\nd", "e\rf"]),
                         ["a", "b", "c", "d", "e", "f"])  # \n/\r\n/\r 全拆
        self.assertEqual(_flat(["x\n\n \ny"]), ["x", "y"])  # 空白段丢弃
        self.assertEqual(_flat(["a\tb", "\t中"]), ["a   b", "    中"])  # tab 4 展
        self.assertEqual(_flat(["a\x00b", "\x00"]), ["ab"])  # NUL 剔除（curses 崩）
        self.assertEqual(_flat([123, 4.5]), ["123", "4.5"])  # 非 str 容错


class TestDrawPageFlat(unittest.TestCase):
    """F178 契约：draw_page 渲染前拍平——一次 addnstr＝一行视觉行。"""

    def test_killer_tail_line_flattened(self):  # Req: F178
        scr = _NoCtlStdscr()
        draw_page(scr, "tail", ["x" * 20 + "\n" + "中" * 40], follow=True)
        shown = [s for _, s in scr.lines]
        self.assertIn("x" * 20, shown)      # 拆两视觉行，不整段入桩
        self.assertIn("中" * 40, shown)

    def test_window_slices_count_visual_lines(self):  # Req: F178
        page = [f"ln{i}" for i in range(25)] + ["末段\n新行"]  # 27 视觉行
        scr = _NoCtlStdscr()
        draw_page(scr, "tail", page, follow=True)
        shown = [s for _, s in scr.lines]
        self.assertIn("新行", shown)        # follow＝取末 n 条视觉行
        self.assertNotIn("ln0", shown)
        draw_page(scr, "detail", page, follow=False)
        shown = [s for _, s in scr.lines]
        self.assertIn("ln0", shown)         # 非 follow＝取前 n 条视觉行
        self.assertNotIn("新行", shown)


class TestFullViewLazyDetail(_CursesStubCase):
    """F48/F127：board 全帧单次取齐；明细进页取新（假 client 计数取证）。"""

    def test_detail_refetched_on_reentry(self):  # Req: F127/F383
        """进明细→回→再进同任务：task.get＋task.history 每进页各取一次。"""
        hist = {"result": {"versions": [{"version": 1, "state": "running",
                                         "updated_at_ms": 0}],
                           "next_page_token": None}}
        c = FakeClient(std_results({
            ("task", "get"): {"result": task_wire()},
            ("task", "history"): hist}))
        keys = [ord("\r"), ord("h"), ord("\r"), ord("q")]
        run(_FakeStdscr(keys), c)
        gets = [x for x in c.calls if x[:2] == ("task", "get")]
        hists = [x for x in c.calls if x[:2] == ("task", "history")]
        self.assertEqual(len(gets), 2)     # 再进页必取新帧
        self.assertEqual(len(hists), 2)
        self.assertEqual(gets[0][2], {"task_id": "t1"})

    def test_detail_pages_render_history_and_verdict(self):  # Req: F127/F383
        c = FakeClient(std_results({
            ("task", "get"): {"result": task_wire(
                state="done", completion_result={"kind": "commit",
                                                 "sha": "abc"})},
            ("task", "history"): {"result": {"versions": [
                {"version": 1, "state": "running", "updated_at_ms": 0}],
                "next_page_token": None}}}))
        scr = _FakeStdscr([ord("\r"), ord("q")])
        run(scr, c)
        shown = [s for _, s in scr.lines]
        self.assertTrue(any("---- history tail ----" in s for s in shown))
        self.assertTrue(any("---- done verdict ----" in s for s in shown))

    def test_r_on_detail_page_refetches_state(self):  # Req: F127/F383
        n = {"k": 0}

        def get_res(params):
            n["k"] += 1
            return {"result": task_wire("running" if n["k"] == 1 else "done")}
        c = FakeClient(std_results({
            ("task", "get"): get_res,
            ("task", "history"): {"result": {"versions": [],
                                             "next_page_token": None}}}))
        scr = _FakeStdscr([ord("\r"), ord("r"), ord("q")])  # 进明细→r 刷→退
        run(scr, c)
        self.assertTrue(any("state: done" in s for _, s in scr.lines))
        self.assertEqual(len([x for x in c.calls
                              if x[:2] == ("task", "get")]), 2)

    def test_detail_failure_degrades_to_hint(self):  # Req: F48/F383
        c = FakeClient(std_results({
            ("task", "get"): Envelope("not_found", "task 不存在: t1")}))
        scr = _FakeStdscr([ord("\r"), ord("q")])
        run(scr, c)
        self.assertTrue(any("detail unavailable" in s for _, s in scr.lines))

    def test_history_follows_to_last_page(self):  # Req: F127/F383（评审环 R1）
        """history 升序分页：追 next_page_token 到末页，版本尾＝最新版
        （首页＝最旧，不追页则「版本尾」名不副实）。"""
        calls = {"n": 0}

        def hist_res(params):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"result": {"versions": [
                    {"version": i, "state": "todo", "updated_at_ms": i}
                    for i in range(1, 12)], "next_page_token": 1}}
            return {"result": {"versions": [{"version": 12, "state": "done",
                                             "updated_at_ms": 12}],
                               "next_page_token": None}}
        c = FakeClient(std_results({
            ("task", "get"): {"result": task_wire(state="done")},
            ("task", "history"): hist_res}))

        class _TallScr(_FakeStdscr):
            def getmaxyx(self):
                return 40, 100  # 高屏：版本尾行不被 24 行窗裁掉
        scr = _TallScr([ord("\r"), ord("q")])
        run(scr, c)
        hists = [x for x in c.calls if x[:2] == ("task", "history")]
        self.assertEqual(len(hists), 2)                # 追到末页才停
        self.assertNotIn("cursor", hists[0][2])        # 首页 cursor 缺省（wire 严检拒 null）
        self.assertEqual(hists[1][2].get("cursor"), 1)  # 末页 cursor＝首页 token
        shown = [s for _, s in scr.lines]
        self.assertTrue(any("v12 done" in s for s in shown))  # 尾＝最新版
        self.assertFalse(any(s.startswith(("v1 ", "v2 "))
                             for s in shown))          # 最旧两版被 [-10:] 截去

    def test_history_repeated_token_loop_guard(self):  # Req: F383（评审环 R2）
        """病态恒同 token：环守卫断追（同 all_pages 口径），不挂死主循环。"""
        calls = {"n": 0}

        def hist_res(params):
            calls["n"] += 1
            return {"result": {"versions": [{"version": 1, "state": "todo",
                                             "updated_at_ms": 1}],
                               "next_page_token": 1}}
        c = FakeClient(std_results({
            ("task", "get"): {"result": task_wire()},
            ("task", "history"): hist_res}))
        run(_FakeStdscr([ord("\r"), ord("q")]), c)
        self.assertEqual(calls["n"], 2)  # 首页＋一次重复即断，不死环


class TestDoctorAction(_CursesStubCase):
    """d 键走 client.doctor() 渲染四节（v3 doctor 路径退役）。"""

    def test_d_fetches_client_doctor_and_renders(self):  # Req: F287/F383
        c = FakeClient(std_results({("doctor",): {
            "classification": {"t1": "fresh"},
            "age_rank": [["t1", 900]],
            "timers_overdue": [{"id": "tm-abc", "task_id": "t1",
                                "due_at_ms": 0}],
            "system": {"review_mode": "verify_only", "health": "ok"}}}))
        scr = _FakeStdscr([ord("d"), ord("q")])
        run(scr, c)
        self.assertIn(("doctor",), c.calls)   # 取数缝断言
        shown = [s for _, s in scr.lines]
        self.assertTrue(any("tm-abc" in s for s in shown))    # 逾期 timer 可见
        self.assertTrue(any("review_mode=verify_only" in s
                            for s in shown))                  # system 节可见
        self.assertTrue(any("t1  15m" in s for s in shown))   # age_rank 可见

    def test_doctor_failure_degrades_to_hint(self):  # Req: F383
        class _Boom(FakeClient):
            def doctor(self):
                self.calls.append(("doctor",))
                raise OSError("boom")
        c = _Boom(std_results())
        scr = _FakeStdscr([ord("d"), ord("q")])
        run(scr, c)
        self.assertTrue(any("doctor unavailable" in s for _, s in scr.lines))


class TestTailFollow(_CursesStubCase):
    """F131 l tail 持续跟随：进页后轮询到点/r 同帧率取新＋尾端渲染。
    sid 来源＝principal→session 绑定（F383），sqlite 适配器零改动。"""

    def _bound(self, **kw):
        return FakeClient(std_results(
            bindings=[{"principal_id": "pr-w1", "session_id": "ses-w1",
                       "version": 1}], **kw))

    def _tail_stub(self, frames):
        calls = []

        def _fake(sid, limit=40):
            calls.append(sid)
            return frames[min(len(calls) - 1, len(frames) - 1)]
        return calls, _fake

    def test_tail_refollows_on_poll(self):  # Req: F131/F383
        calls, fake = self._tail_stub(
            [["[a] 旧进展"], ["[a] 旧进展", "[b] 新进展"]])
        with unittest.mock.patch("board_tui.tail_session", fake):
            scr = _FakeStdscr([ord("l"), -1, ord("q")])  # 进 tail→到点轮询→退
            run(scr, self._bound())
        self.assertEqual(calls, ["ses-w1", "ses-w1"])    # 轮询同帧率取新
        self.assertTrue(any("新进展" in s for _, s in scr.lines))

    def test_tail_r_refetches(self):  # Req: F131/F383
        calls, fake = self._tail_stub(
            [["[a] 旧进展"], ["[a] 旧进展", "[b] 新进展"]])
        with unittest.mock.patch("board_tui.tail_session", fake):
            scr = _FakeStdscr([ord("l"), ord("r"), ord("q")])  # 进 tail→r 刷→退
            run(scr, self._bound())
        self.assertEqual(calls, ["ses-w1", "ses-w1"])    # r 亦取新帧
        self.assertTrue(any("新进展" in s for _, s in scr.lines))

    def test_tail_page_shows_tail_end(self):  # Req: F131/F383
        _, fake = self._tail_stub([[f"ln{i}" for i in range(40)]])
        with unittest.mock.patch("board_tui.tail_session", fake):
            scr = _FakeStdscr([ord("l"), ord("q")])
            run(scr, self._bound())
        shown = [s for _, s in scr.lines]
        self.assertIn("ln39", shown)          # 尾端恒可见（最新进展）
        self.assertNotIn("ln17", shown)       # 24 行屏 22 行窗：显 ln18..ln39

    def test_unbound_task_shows_degraded_hint(self):  # Req: F383
        """principal 无绑定 → tail 页降级提示行（不进 sqlite 读）。"""
        c = FakeClient(std_results())  # bindings 空
        with unittest.mock.patch("board_tui.tail_session") as ts:
            scr = _FakeStdscr([ord("l"), ord("q")])
            run(scr, c)
        ts.assert_not_called()
        self.assertTrue(any("无会话绑定" in s for _, s in scr.lines))


class TestPollSelfHeal(_CursesStubCase):
    """Req: F168/F383 轮询失败重新 discover 重建 client 自愈——base_url
    漂移才切换；home 缺省不自愈。"""

    def test_base_url_drift_heals_client_and_clears_banner(self):  # Req: F168/F383
        old = FlakyClient(std_results(items=[trow(tid="t1", title="漂移前")]),
                          base_url="http://127.0.0.1:1")
        old.alive = True
        new = FakeClient(std_results(items=[trow(tid="t1", title="漂移后")]),
                         base_url="http://127.0.0.1:2")

        def flip():
            old.alive = False
        scr = _FlipStdscr([-1, -1, ord("q")], flip=flip)
        with unittest.mock.patch("board_tui._boot_client",
                                 return_value=new) as bt:
            run(scr, old, "/tmp/any-home")
        heads = [s for _, s in scr.lines if s.startswith(" agora board")]
        self.assertTrue(heads)
        self.assertNotIn("offline", heads[-1])  # 换 client 重试成功即清横幅
        self.assertTrue(any("漂移后" in s for _, s in scr.lines))  # 帧来自新端点
        self.assertRegex(heads[-1], r"frame \d{2}:\d{2}:\d{2}")   # 末次成功帧时刻
        bt.assert_called_once_with("/tmp/any-home")

    def test_no_drift_keeps_offline_banner_and_frame_time(self):  # Req: F168/F383
        h = FlakyClient(std_results(), base_url="http://127.0.0.1:1")
        same = FakeClient(std_results(), base_url="http://127.0.0.1:1")
        scr = _FlipStdscr([-1, -1, ord("q")],
                          flip=lambda: setattr(h, "alive", False))
        with unittest.mock.patch("board_tui._boot_client", return_value=same):
            run(scr, h, "/tmp/any-home")
        heads = [s for _, s in scr.lines if s.startswith(" agora board")]
        self.assertIn("offline", heads[-1])  # base_url 未漂移＝保旧帧＋离线横幅
        self.assertRegex(heads[-1], r"frame \d{2}:\d{2}:\d{2}")  # 陈旧可感知

    def test_home_none_disables_selfheal(self):  # Req: F168/F383
        h = FlakyClient(std_results())
        scr = _FlipStdscr([-1, -1, ord("q")],
                          flip=lambda: setattr(h, "alive", False))
        with unittest.mock.patch("board_tui._boot_client") as bt:
            run(scr, h)                        # home 缺省＝不自愈
        bt.assert_not_called()
        heads = [s for _, s in scr.lines if s.startswith(" agora board")]
        self.assertIn("offline", heads[-1])


class TestRunEscalateKey(_CursesStubCase):
    """F77 `!` 全链（v4 更名）：help 行钉死顺序＋escalate 回执进状态栏。"""

    def test_bang_wires_help_status_and_payload(self):  # Req: F77/F383
        c = FakeClient(std_results({
            ("task", "escalate"):
                {"result": {"escalated": True, "to": "pr-root"}}}))
        scr = _FakeStdscr([ord("!"), ord("q")])  # 首帧 sel 已落任务行 t1
        run(scr, c)
        self.assertTrue(any("p/P prompt | ! escalate | x cancel" in s
                            for _, s in scr.lines))  # help 行钉死顺序
        self.assertTrue(any("escalate t1: sent" in s for _, s in scr.lines))
        self.assertIn(("task", "escalate", {"task_id": "t1"}), c.calls)

    def test_bang_failure_receipt_shown(self):  # Req: F77/F383
        c = FakeClient(std_results({
            ("task", "escalate"):
                {"result": {"escalated": False, "reason": "terminal_merged"}}}))
        scr = _FakeStdscr([ord("!"), ord("q")])
        run(scr, c)
        self.assertTrue(any("escalate t1: terminal_merged" in s
                            for _, s in scr.lines))


class TestRunCancelAndNudge(_CursesStubCase):
    """x→y cancel 与 p/P nudge 全链：回执进状态栏＋payload 取证。"""

    def test_cancel_wires_status_and_payload(self):  # Req: F11/F383
        c = FakeClient(std_results({
            ("task", "get"): {"result": task_wire(version=3)},
            ("task", "cancel"): {"result": task_wire(version=4,
                                                     state="cancelled")}}))
        scr = _FakeStdscr([ord("x"), ord("y"), ord("q")])
        run(scr, c)
        self.assertTrue(any("cancel t1: cancelled=True" in s
                            for _, s in scr.lines))
        self.assertIn(("task", "cancel",
                       {"task_id": "t1", "expected_version": 3,
                        "force": True}), c.calls)

    def test_p_and_P_nudge_wires_status_and_payload(self):  # Req: F73/F383
        c = FakeClient(std_results({
            ("task", "nudge"): {"result": {"nudged": True, "to": "pr-w1"}},
            ("message", "create"): {"result": {"id": "msg-x",
                                               "sequence": 1}}}))
        scr = _FakeStdscr([ord("p"), ord("q")])
        run(scr, c)
        self.assertTrue(any("prompt t1: sent" in s for _, s in scr.lines))
        self.assertIn(("task", "nudge", {"task_id": "t1"}), c.calls)
        scr = _FakeStdscr([ord("P"), ord("x"), 13, ord("q")])
        run(scr, c)
        self.assertIn(("message", "create",
                       {"channel": "task", "kind": "note", "task_id": "t1",
                        "body": "x"}), c.calls)


class TestNoV3Endpoints(unittest.TestCase):
    def test_v3_path_strings_absent(self):  # Req: F383
        """源码与测试不再出现 v3 端点字样（字符串拼构避免自匹配）。"""
        bad = ("/" + "board", "/" + "task_cancel", "/" + "task_nudge",
               "/" + "task_alarm")
        for path in (ROOT / "board_tui.py",
                     ROOT / "tests" / "test_board_tui.py"):
            src = path.read_text(encoding="utf-8")
            for s in bad:
                self.assertNotIn(s, src, f"{path.name} 残留 v3 端点字样: {s}")


class _StubV4(http.server.BaseHTTPRequestHandler):
    """v4 信封桩：task.list/session.list/message.list 三面（selftest 真
    subprocess 全链用，全程离线不触真 daemon）。"""

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        self.rfile.read(n)
        if self.path.endswith("task/list"):
            item = {"id": "t1", "state": "running", "title": "目标",
                    "owner_principal_id": "pr-root",
                    "assignee_principal_id": "pr-w1", "created_at_ms": 0,
                    "updated_at_ms": 0, "project_dir": None, "model": None,
                    "delivery": None, "waiting_on": None}
            out = {"items": [item], "next_page_token": None,
                   "summary": {"buckets": {"active": ["t1"], "attention": [],
                                           "done": [], "merged": [],
                                           "cancelled": []},
                               "counts": {"running": 1},
                               "forest": [{"id": "t1", "children": []}]}}
        elif self.path.endswith("session/list"):
            out = {"bindings": []}
        elif self.path.endswith("message/list"):
            out = {"items": [esc_msg()], "next_page_token": None}
        else:
            out = {}
        data = json.dumps({"ok": True, "result": out, "meta": {}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _v4_home(port):
    """F380 工件沙箱：七键 service.json＋五键 root.json＋token 文件。"""
    home = Path(tempfile.mkdtemp())
    (home / ".agora").mkdir(parents=True)
    (home / ".agora" / "service.json").write_text(json.dumps(
        {"backend": "v4", "api_version": "4.0",
         "url": f"http://127.0.0.1:{port}", "port": port, "pid": 0,
         "version": "test", "started_at_ms": 0}), encoding="utf-8")
    (home / ".agora" / "root.json").write_text(json.dumps(
        {"version": 1, "principal_id": "pr-root", "session_id": None,
         "role": "root", "token_file": "credentials/root.token"}),
        encoding="utf-8")
    (home / "credentials").mkdir()
    (home / "credentials" / "root.token").write_text("tok-smoke",
                                                     encoding="utf-8")
    return home


class TestSmoke(unittest.TestCase):
    def test_selftest_one_frame_against_stub_agorad(self):  # Req: F10/F5/F383
        srv = http.server.HTTPServer(("127.0.0.1", 0), _StubV4)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        mfd, sfd = pty.openpty()  # curses 需真 tty：pty 哑端
        home = None
        try:
            home = _v4_home(srv.server_address[1])
            env = dict(os.environ, AGORA_HOME=str(home), TERM="xterm",
                       AGORA_BOARD_INTERVAL="1")
            p = subprocess.Popen(
                [sys.executable, str(ROOT / "board_tui.py"), "--selftest"],
                stdin=sfd, stdout=sfd, stderr=subprocess.PIPE, env=env,
                cwd=str(ROOT))
            _, errs = p.communicate(timeout=30)
            out = b""
            while select.select([mfd], [], [], 1.0)[0]:
                try:
                    chunk = os.read(mfd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            self.assertEqual(p.returncode, 0, errs.decode())
            self.assertIn(b"selftest ok", out)
            self.assertIn(b"rows=7", out)  # 5 桶行＋任务行＋升级事件行
        finally:
            srv.shutdown()
            srv.server_close()
            os.close(mfd)
            os.close(sfd)
            shutil.rmtree(home, ignore_errors=True)


class TestOneColPty(unittest.TestCase):
    """F188 pty E2E：1 列窗跑 --selftest 全链不崩（修复前 rc==2）。"""

    def test_selftest_one_col_window_against_stub_agorad(self):  # Req: F188/F383
        srv = http.server.HTTPServer(("127.0.0.1", 0), _StubV4)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        mfd, sfd = pty.openpty()  # curses 需真 tty：pty 哑端
        home = None
        try:
            home = _v4_home(srv.server_address[1])
            fcntl.ioctl(mfd, termios.TIOCSWINSZ,
                        struct.pack("HHHH", 24, 1, 0, 0))  # 1 列窗＝溢出源
            env = dict(os.environ, AGORA_HOME=str(home), TERM="xterm",
                       AGORA_BOARD_INTERVAL="1")
            p = subprocess.Popen(
                [sys.executable, str(ROOT / "board_tui.py"), "--selftest"],
                stdin=sfd, stdout=sfd, stderr=subprocess.PIPE, env=env,
                cwd=str(ROOT))
            _, errs = p.communicate(timeout=30)
            out = b""
            while select.select([mfd], [], [], 1.0)[0]:
                try:
                    chunk = os.read(mfd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            self.assertEqual(p.returncode, 0, errs.decode())
            self.assertIn(b"selftest ok", out)
        finally:
            srv.shutdown()
            srv.server_close()
            os.close(mfd)
            os.close(sfd)
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
