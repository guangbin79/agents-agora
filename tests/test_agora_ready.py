"""agora ready 动词契约：A1–A11 逐条一用例（A12＝test_agora_wait.py 由验收命令同场覆盖）。"""
import atexit
import http.server
import importlib.machinery
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_ld = importlib.machinery.SourceFileLoader("agora_cli", str(ROOT / "agora"))
agora = importlib.util.module_from_spec(importlib.util.spec_from_loader("agora_cli", _ld))
_ld.exec_module(agora)

MAIN, PLAIN, P1, P2 = "ag-aaa111", "ag-bbb222", "ag-ccc333", "ag-ccc444"
R1, GONE, SD, NA, NA2, MA = (f"ag-n{i}" for i in range(1, 7))
TA, TB, VDEP, DDEP, VMAN, DMAN = (f"ag-m{i}" for i in range(1, 7))
MACH, MACH2 = "ag-x11111", "ag-x22222"
MP1, MP2, MQ1, MQ2 = (f"ag-p{i}" for i in range(1, 5))
B = tuple(f"b{i}" for i in range(1, 7))  # A8 非 todo 键（任意串）
_PR = "dependency_failed:ag-xxx"

_BOARD = {  # 一服共板：各用例 tid 独立互不干扰（非 todo 键形任意）
    MAIN: {"state": "todo"}, P1: {"state": "merged"}, P2: {"state": "closed"},
    R1: {"state": "running"}, NA: {"state": "todo"}, SD: {"state": "todo"},
    NA2: {"state": "todo"}, MA: {"state": "todo"}, TA: {"state": "todo"}, TB: {"state": "todo"},
    VDEP: {"state": "cancelled"}, DDEP: {"state": "cancelled"},
    VMAN: {"state": "cancelled"}, DMAN: {"state": "cancelled"},
    MACH: {"state": "todo"}, MACH2: {"state": "todo"},
    MP1: {"state": "running"}, MP2: {"state": "running"},
    MQ1: {"state": "merged"}, MQ2: {"state": "closed"}, PLAIN: {"state": "todo"},
    **{k: {"state": s} for k, s in
       zip(B, ("running", "done", "merged", "dispatched", "blocked", "cancelled"))},
}
_DETAILS = {SD: {"state": "todo", "after": P1},     # A2 明细单值串面
            PLAIN: {"state": "todo", "after": R1},  # A7 明细面
            DDEP: {"state": "cancelled", "cancel_reason": _PR},
            DMAN: {"state": "cancelled", "cancel_reason": "manual"}}
_VIEWS = {MAIN: {"state": "todo", "after": [P1, P2]},  # A1 view 列表面
          NA: {"state": "todo", "after": [R1]}, MA: {"state": "todo", "after": [GONE]},
          TA: {"state": "todo", "after": [VDEP, DDEP]}, TB: {"state": "todo", "after": [VMAN, DMAN]},
          VDEP: {"state": "cancelled", "cancel_reason": _PR},
          VMAN: {"state": "cancelled", "cancel_reason": "manual"}}

class _Srv:  # POST /board 双面 stub：view=full 回全量、单任务回明细（缺→null）
    def __init__(self, tasks, details=None):
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                data = (json.dumps({"tasks": tasks, "buckets": {}}) if body.get("view") == "full"
                        else json.dumps({"task": (details or {}).get(body.get("task"))})).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

def mkhome(port):
    home = Path(tempfile.mkdtemp())
    (home / ".agora").mkdir(parents=True)
    (home / ".agora" / "service.json").write_text(json.dumps({"port": port}))
    (home / ".agora" / "root.token").write_text("tok\n")
    return home

def _put(home, rel, text):
    p = home / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")

def run_cli(args, home):
    env = dict(os.environ, AGORA_HOME=str(home))
    return subprocess.run([sys.executable, str(ROOT / "agora"), *args], capture_output=True,
                          text=True, env=env, cwd=str(ROOT), timeout=60, check=False)

def _sheet(rows, rels):
    """机读编排单页文本（rows=(label,tid)…，rels=(a,b,kind)…）。"""
    return ("<!-- orch:begin -->\n| label | repo | paths | model | verify | tid |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            + "".join(f"| {lb} | R | - | m | v.sh | {t} |\n" for lb, t in rows)
            + "<!-- orch:end -->\n\n## 关系\n| a | b | 关系 | 理由 |\n| --- | --- | --- | --- |\n"
            + "".join(f"| {a} | {b} | {k} | s |\n" for a, b, k in rels))

_SRV = _Srv(_BOARD, _DETAILS)
_HOME = mkhome(_SRV.srv.server_address[1])
_put(_HOME, "wiki/orch/mach.md", _sheet(  # alpha←p1 依赖＋p2 串行（p1/p2 均 running）
    (("alpha", MACH), ("p1", MP1), ("p2", MP2)),
    (("p1", "alpha", "依赖"), ("p2", "alpha", "串行"))))
_put(_HOME, "wiki/orch/mach2.md", _sheet(  # beta←q1 依赖＋q2 串行（全放行）
    (("beta", MACH2), ("q1", MQ1), ("q2", MQ2)),
    (("q1", "beta", "依赖"), ("q2", "beta", "串行"))))
_put(_HOME, "wiki/orch/prose.md", f"# 散单页\n\n追记：{PLAIN} 待派\n")
for _tid, _row in _VIEWS.items():
    _put(_HOME, f"view/tasks/{_tid}.json", json.dumps(_row))
atexit.register(shutil.rmtree, _HOME, ignore_errors=True)

class ReadyCli(unittest.TestCase):
    def ready(self):
        p = run_cli(["ready", "--json"], _HOME)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout.strip().splitlines()[-1])

    def why(self, tid):
        return next(r["why"] for r in self.ready()["blocked"] if r["tid"] == tid)

    def test_a1_after_list_all_released_ready(self):
        self.assertIn({"tid": MAIN}, self.ready()["ready"])

    def test_a2_after_str_via_detail_fallback_ready(self):
        self.assertIn({"tid": SD}, self.ready()["ready"])

    def test_a3_pred_running_blocked_named(self):
        self.assertIn(f"{R1} running 未放行", self.why(NA))

    def test_a4_cancelled_dep_failed_blocks_manual_releases(self):
        w = self.why(TA)
        self.assertIn(f"{VDEP} cancelled 未放行", w)  # view 件面
        self.assertIn(f"{DDEP} cancelled 未放行", w)  # 明细回退面
        self.assertIn({"tid": TB}, self.ready()["ready"])  # manual 放行 → ready

    def test_a5_pred_missing_blocked(self):
        self.assertIn("不存在", self.why(MA))

    def test_a6_machine_dep_serial_unreleased_blocked(self):
        w = self.why(MACH)
        self.assertIn(f"{MP1} running 未放行", w)  # 依赖前驱点名
        self.assertIn(f"{MP2} running 未放行", w)  # 串行前驱未放行同判

    def test_a6b_machine_all_released_ready_with_label_page(self):
        r = next(r for r in self.ready()["ready"] if r["tid"] == MACH2)
        self.assertEqual((r["label"], r["page"]), ("beta", "mach2"))

    def test_a7_prose_bound_after_face_with_page(self):
        b = next(r for r in self.ready()["blocked"] if r["tid"] == PLAIN)
        self.assertEqual(b["page"], "prose")  # prose 行带 page 上下文
        self.assertIn(f"{R1} running 未放行", b["why"])

    def test_a8_non_todo_not_in_buckets(self):
        m = self.ready()
        self.assertFalse({r["tid"] for r in m["ready"] + m["blocked"]} & set(B))

    def test_a9_no_after_todo_ready(self):
        self.assertIn({"tid": NA2}, self.ready()["ready"])  # 无 view 件、明细回 null

    def test_a10_board_unreachable_exit_two(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        home = mkhome(s.getsockname()[1])
        s.close()
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        p = run_cli(["ready"], home)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("看板不可达", p.stderr)

    def test_a11_human_lines_and_help(self):
        p = run_cli(["ready"], _HOME)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"blocked {NA}: {R1} running 未放行", p.stdout)  # 无页上下文
        self.assertIn(f"blocked {MACH} (alpha @ mach)", p.stdout)  # 页绑定上下文
        self.assertRegex(p.stdout, r"ready   ag-\w+")
        self.assertEqual(run_cli(["ready", "--help"], _HOME).returncode, 0)

if __name__ == "__main__":
    unittest.main()
