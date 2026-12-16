"""F242/F400 agora CLI 编排计划助手：编排单解析与 lint（纯离线）＋纯函数
素材（parse/lint/plan_model/review_model/with_note 族）。

extensionless 脚本经 SourceFileLoader 载入直测纯函数；CLI 壳与退出码走
子进程真跑（零服务依赖，home 只含 wiki/orch——lint 恒离线）。Req: F400——
WikiStub 在线用例（new/relate/bind/note/plan/apply/review/briefing 联网
面）随 _call 取数缝删除而退役，由后续迁移任务在 v4 真栈重建；
tests/test_cli_v4.py 承接 CLI 在线动词真栈契约。
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

_loader = importlib.machinery.SourceFileLoader("agora_cli", str(ROOT / "agora"))
_spec = importlib.util.spec_from_loader("agora_cli", _loader)
agora = importlib.util.module_from_spec(_spec)
_loader.exec_module(agora)

TAIL = ("开工纪律：动工前先 post(kind=note, body=开工＋一句话计划)；终态纪律：完工必须 post(kind=done, body=<40位完整commit sha>)；"
        "受阻/超权必须 post(kind=question) 停手；done 前先跑评审环重建锚（.review-loop/.last-reviewed==HEAD＋.review-base 链根，F111）")
_HEAD = "| label | repo | paths | model | verify | tid |\n|---|---|---|---|---|---|"
_REL_HEAD = "| a | b | 关系 | 理由 |\n|---|---|---|---|"


def tail(body): return body + "\n" + TAIL


_FRESH_NOTES = object()  # Req: F283 page 缺省哨兵（当下时间戳留痕）；None＝无留痕节（原语义）
def page(task_rows=(), rel_rows=(), goal_pairs=(), notes=_FRESH_NOTES, with_block=True, regress="-"):
    """拼一张编排单：块 → （有关系行才出）关系节 → goals → （notes 非 None 才出）留痕；节间空一行。
    notes 缺省哨兵＝当下时间戳（Req: F283 修时间炸弹——硬编码日期老化超 7 天触发 W5
    污染期望清单；逐次调用新生成，单次导入内恒新鲜）。notes=None 保留原语义＝无留痕节
    （with_note 前置用例依赖），显式序列原样出。regress 缺省 "-"＝块内任务表前带
    regress: - 行（Req: F307 派发方预授权：共享夹具显式表态，免既有用例撞 E14 缺行）；
    regress=None＝不插该行（无 regress 行的旧形状，E14 缺行用例显式构造）。"""
    if notes is _FRESH_NOTES:
        notes = (f"- {time.strftime('%Y-%m-%d %H:%M')} 裁决 | 示例",)
    parts = []
    if with_block:
        head = f"regress: {regress}\n" if regress is not None else ""
        parts.append("<!-- orch:begin -->\n" + head + "\n".join((_HEAD,) + task_rows) + "\n<!-- orch:end -->")
    if rel_rows:
        parts.append("## 关系\n" + "\n".join((_REL_HEAD,) + rel_rows))
    if goal_pairs:
        parts.append("## goals\n" + "\n\n".join(f"### {lb}\n{text}" for lb, text in goal_pairs))
    if notes is not None:
        parts.append("## 留痕\n" + "\n".join(notes))
    return "\n\n".join(parts) + "\n"


def run_cli(args, home, stdin=None, sid=None):  # Req: F242
    # cwd＝当前目录（F245：TestApplyCli 类级 chdir 出 R1 仓夹具供 resolve_repo）；
    # 其余用例对子进程 cwd 不敏感（lint 离线、写/读面走 AGORA_HOME＋stub）。
    env = dict(os.environ, AGORA_HOME=str(home))
    env.pop("OPENCODE_SESSION_ID", None)  # sid=None＝无会话 id（前置用例确定性）
    if sid is not None:
        env["OPENCODE_SESSION_ID"] = sid
    return subprocess.run([sys.executable, str(ROOT / "agora"), *args],
                          capture_output=True, text=True, env=env,
                          cwd=os.getcwd(), input=stdin)


ROWS_OK = ("| alpha | RepoA | src/a.cpp; src/a.h | m/flash | scripts/va.sh | - |",
           "| beta | RepoA | docs/b.md | m/flash | pending | - |",
           "| gamma | RepoB | - | m/pro | scripts/vg.sh | ag-abc123 |")
RELS_OK = ("| alpha | beta | 独立 | 路径不相交 |",)
GOALS_OK = (("alpha", tail("做 A。")), ("beta", tail("做 B。")), ("gamma", tail("做 C。")))


@pytest.fixture(autouse=True, scope="module")  # Req: F253：模块级残留线程守卫——进入前记录线程集合，结束时断言无新增存活线程
def _no_leaked_threads():
    before = set(threading.enumerate())
    yield
    leaked = sorted(t.name for t in threading.enumerate() if t not in before and t.is_alive())
    assert not leaked, f"模块结束仍有新增存活线程（服务桩收尾漏 close？）: {leaked}"


class TestParse(unittest.TestCase):
    def test_block_rows_relations_goals_notes(self):  # Req: F242
        s = agora.parse_sheet(page(ROWS_OK, RELS_OK, GOALS_OK,
                                  notes=("- 2026-12-04 10:12 裁决 | 示例",)))
        self.assertEqual((s["has_block"], s["errors"]), (True, []))
        self.assertEqual([t["label"] for t in s["tasks"]], ["alpha", "beta", "gamma"])
        self.assertEqual(s["tasks"][0]["paths"], ["src/a.cpp", "src/a.h"]); self.assertEqual(s["tasks"][2]["paths"], [])
        self.assertEqual((s["tasks"][0]["tid"], s["tasks"][2]["tid"]), ("", "ag-abc123"))
        self.assertEqual(s["relations"], [{"a": "alpha", "b": "beta", "kind": "独立", "reason": "路径不相交"}])
        self.assertEqual(list(s["goals"]), ["alpha", "beta", "gamma"]); self.assertTrue(s["goals"]["alpha"].endswith("F111）"))
        self.assertEqual(s["notes"], ["2026-12-04 10:12 裁决 | 示例"]); self.assertEqual(s["sections"], ["关系", "goals", "留痕"])

    def test_notes_shape_explicit_stamp(self):  # Req: F283 留痕形状断言与动态缺省解耦
        s = agora.parse_sheet(page(notes=("- 2026-12-04 10:12 裁决 | 示例",)))
        self.assertEqual(s["notes"], ["2026-12-04 10:12 裁决 | 示例"])

    def test_prose_sheet_and_tids(self):  # Req: F242
        s = agora.parse_sheet("# 只有散文\n\n追记：ag-abc123 merged\n")
        self.assertEqual((s["has_block"], s["tasks"], s["relations"], s["goals"]), (False, [], [], {}))
        self.assertEqual(agora.tids_in_text("# x\nag-abc123 和 ag-def456，不是 ag-后续单"), ["ag-abc123", "ag-def456"])

    def test_fenced_example_block_is_not_a_sheet(self):  # Req: F249
        example = ("```markdown\n<!-- orch:begin -->\n" + _HEAD + "\n"
                   "| s1 | R | - | m | v | - |\n| s2 | R | - | m | v | - |\n"
                   "| s3 | R | - | m | v | - |\n<!-- orch:end -->\n示例引 ag-def456\n```\n")
        text = example + "\n" + page(ROWS_OK[:1], (), GOALS_OK[:1]) + "正文提 ag-abc123\n"
        s = agora.parse_sheet(text)
        self.assertEqual((s["has_block"], [t["label"] for t in s["tasks"]]), (True, ["alpha"]))  # 围栏内三行「未建」不入单
        self.assertEqual(agora.tids_in_text(text), ["ag-abc123"])  # 围栏内 tid 不算引用，围栏外照常
        s2 = agora.parse_sheet(example + "散文单：ag-def456 merged\n")
        self.assertEqual((s2["has_block"], s2["tasks"]), (False, []))  # 设计文档式围栏示例不认成机读单

    def test_tid_regex_rejects_placeholder(self):  # Req: F250：真实账本 242 个 view 文件名全匹配 ag-[0-9a-f]{6}，正则收紧十六进制
        self.assertEqual(agora.tids_in_text("留痕：已另建修复单 ag-xxxxxx，实际接 ag-abc123、非 hex ag-abc12z"),
                         ["ag-abc123"])

    def test_crlf_bom_spaces_escapes_unicode(self):  # Req: F242
        row = "| alpha | 仓 A | src/甲 b.cpp \\|x  | m/flash | scripts/va.sh  | - |"
        txt = "\ufeff" + page((row,), (), GOALS_OK[:1]).replace("\n", "\r\n")
        s = agora.parse_sheet(txt)
        self.assertEqual(s["errors"], []); t = s["tasks"][0]
        self.assertEqual((t["repo"], t["paths"], t["verify"], t["tid"]), ("仓 A", ["src/甲 b.cpp|x"], "scripts/va.sh", ""))


class TestLint(unittest.TestCase):
    def codes(self, text): return sorted(f["code"] for f in agora.lint_sheet(agora.parse_sheet(text))
                                         if f["level"] == "error")  # Req: F307 只看 error 档（W6 提醒不入码表断言，派发方裁定②）

    def test_clean_sheet_no_findings(self):  # Req: F242
        self.assertEqual(agora.lint_sheet(agora.parse_sheet(page(ROWS_OK, RELS_OK, GOALS_OK, regress="gamma"))), [])  # Req: F307 gamma 异仓＝合法承接单，零发现不放宽

    def test_e1_e2(self):  # Req: F242
        self.assertIn("E1", self.codes(page(with_block=False)))
        dup = ("| alpha | RepoA | - | m | v.sh | - |",) * 2
        self.assertEqual(self.codes(page(dup, (), (("alpha", tail("x")),))).count("E2"), 2)
        self.assertEqual(self.codes(page(ROWS_OK[:1], (), ())).count("E2"), 1)        # 有行无 goal
        self.assertEqual(self.codes(page((), (), (("alpha", tail("x")),))).count("E2"), 1)   # 有 goal 无行

    def test_e3_e4_e13(self):  # Req: F242
        self.assertEqual(self.codes(page(ROWS_OK[:2], ("| alpha | nope | 独立 | ? |",), GOALS_OK[:2])), ["E3"])
        cyc = ("| alpha | beta | 依赖 | ? |", "| beta | alpha | 依赖 | ? |")
        self.assertEqual(self.codes(page(ROWS_OK[:2], cyc, GOALS_OK[:2])), ["E4"])
        bad = ("| alpha | beta | 也许 | ? |", "| alpha | alpha | 独立 | ? |")
        self.assertEqual(self.codes(page(ROWS_OK[:2], bad, GOALS_OK[:2])), ["E13", "E13"])
        dup_pair = ("| alpha | beta | 依赖 | ? |", "| beta | alpha | 独立 | ? |")
        self.assertEqual(self.codes(page(ROWS_OK[:2], dup_pair, GOALS_OK[:2])), ["E13"])  # Req: F244 同对多行（评审环 R1）

    def test_e6_e7_e9(self):  # Req: F242
        row = ("| alpha | RepoA;RepoB | - | - |  | - |",)
        self.assertEqual(self.codes(page(row, (), (("alpha", tail("x")),))), ["E6", "E7", "E9"])
        pend = ("| alpha | RepoA | - | m | pending | - |",)
        self.assertNotIn("E7", self.codes(page(pend, (), (("alpha", tail("x")),))))

    def test_e8_fixed_tail(self):  # Req: F242
        self.assertIn("E8", self.codes(page(ROWS_OK[:1], (), (("alpha", "做 A。"),))))
        self.assertNotIn("E8", self.codes(page(ROWS_OK[:1], (), (("alpha", tail("做 A。").replace("40位完整", "40 位完整")),))))

    def test_e11_e12(self):  # Req: F242
        overlap = ("| alpha | RepoA | src/a.cpp; src/a.h | m/flash | v.sh | - |", "| beta | RepoA | src/a.h | m/flash | v.sh | - |")
        self.assertEqual(self.codes(page(overlap, ("| alpha | beta | 独立 | ? |",), GOALS_OK[:2])), ["E12"])
        self.assertEqual(self.codes(page(ROWS_OK[:1], (), GOALS_OK[:1]) + "## 后加的节\n"), ["E11"])

    def test_e12_cross_repo_and_fence_pairing(self):  # Req: F242：终闸 ocr 修复锚——E12 限同仓对、围栏 1:1 配对、行尾转义管道非围栏
        cross = ("| alpha | RepoA | docs/api.md | m | v.sh | - |", "| beta | RepoB | docs/api.md | m | v.sh | - |")
        self.assertEqual(self.codes(page(cross, ("| alpha | beta | 独立 | 异仓同路径不碰撞 |",), GOALS_OK[:2])), [])
        self.assertIn("E1", self.codes(page(ROWS_OK[:1], (), GOALS_OK[:1]) + "<!-- orch:end -->\n"))
        self.assertIn("E1", self.codes("<!-- orch:end -->\n" + page(ROWS_OK[:1], (), GOALS_OK[:1])))
        s = agora.parse_sheet(page(("| alpha | RepoA | - | m | v.sh | ag-abc123 \\|",), (), GOALS_OK[:1]))
        self.assertEqual((s["errors"], s["tasks"][0]["tid"]), ([], "ag-abc123|"))
        self.assertIn("E2", self.codes(page(("| - | - | - | - | - | - |",) * 2, (), ())))  # 全 "-" 占位行不再是分隔行，照常 lint


_R_ROWS = ("| alpha | R1 | src/a.cpp | m | v.sh | - |", "| beta | R1 | docs/b.md | m | v.sh | - |")
_R_REL = ("| alpha | beta | 依赖 | ? |",)
_R_GOALS = (("alpha", tail("做 A。")), ("beta", tail("做 B。")))


class TestRegress(unittest.TestCase):
    """F307 regress 行：全量回归承接单声明——解析／E14／E15／W6／plan 标注。"""

    def errors(self, text): return [f for f in agora.lint_sheet(agora.parse_sheet(text)) if f["level"] == "error"]

    def test_parse_regress_line(self):  # Req: F307 a
        self.assertEqual(agora.parse_sheet(page(_R_ROWS, _R_REL, _R_GOALS, regress="beta"))["regress"], "beta")
        self.assertEqual(agora.parse_sheet(page(_R_ROWS, _R_REL, _R_GOALS, regress="-"))["regress"], "-")
        self.assertIsNone(agora.parse_sheet(page(_R_ROWS, _R_REL, _R_GOALS, regress=None))["regress"])  # 无该行形状不变（显式构造）
        self.assertIsNone(agora.parse_sheet("# 散文单\n")["regress"])
        self.assertIn("regress: -", agora.skeleton_page("t", "ses_x", "20261211"))        # 骨架显式带出让作者改
        fence = ("<!-- orch:begin -->\n```markdown\nregress: beta\n```\n" + _HEAD + "\n"
                 + _R_ROWS[0] + "\n" + _R_ROWS[1] + "\n<!-- orch:end -->\n\n## goals\n\n## 留痕\n")
        self.assertIsNone(agora.parse_sheet(fence)["regress"])                           # 围栏内示例行不算声明（F249 同语义）
        pre = page(_R_ROWS, _R_REL, _R_GOALS, regress=None).replace(
            "<!-- orch:begin -->\n", "<!-- orch:begin -->\nregression note: x\n")
        self.assertIsNone(agora.parse_sheet(pre)["regress"])                             # regression* 前缀撞行不吞成声明

    def test_e14(self):  # Req: F307 b
        self.assertEqual([f["code"] for f in self.errors(page(_R_ROWS, _R_REL, _R_GOALS, regress="Ghost"))], ["E14"])   # 格式坏
        self.assertEqual([f["code"] for f in self.errors(page(_R_ROWS, _R_REL, _R_GOALS, regress="ghost"))], ["E14"])   # label 不存在
        pend = ("| alpha | R1 | src/a.cpp | m | v.sh | - |", "| beta | R1 | docs/b.md | m | pending | - |")
        self.assertEqual([f["code"] for f in self.errors(page(pend, _R_REL, _R_GOALS, regress="beta"))], ["E14"])       # verify pending
        self.assertEqual([f["code"] for f in self.errors(page(_R_ROWS, _R_REL, _R_GOALS, regress=None))], ["E14"])       # 在办多单缺行
        bound = ("| alpha | R1 | src/a.cpp | m | v.sh | ag-111111 |", "| beta | R1 | docs/b.md | m | v.sh | ag-222222 |")
        self.assertEqual(self.errors(page(bound, _R_REL, _R_GOALS)), [])                                                # 历史单不追溯
        self.assertEqual(self.errors(page(_R_ROWS[:1], (), _R_GOALS[:1])), [])                                          # 单任务单不要求

    def test_e15(self):  # Req: F307 c
        rows = tuple(f"| {lb} | R1 | p/{lb} | m | v.sh | - |" for lb in ("alpha", "beta", "gamma"))
        goals = tuple((lb, tail("做 x。")) for lb in ("alpha", "beta", "gamma"))
        f = [x for x in self.errors(page(rows, ("| alpha | beta | 依赖 | ? |",), goals, regress="gamma")) if x["code"] == "E15"]
        self.assertEqual(len(f), 2)  # alpha、beta 都到不了 gamma
        self.assertTrue(all(any(lb in x["msg"] for x in f) for lb in ("alpha", "beta")))
        fixed = page(rows, ("| alpha | beta | 依赖 | ? |", "| beta | gamma | 依赖 | ? |"), goals, regress="gamma")
        self.assertEqual([x for x in self.errors(fixed) if x["code"] == "E15"], [])  # 补关系行后消除

    def test_w6_warn_exit0_and_plan_note(self):  # Req: F307 d
        fs = agora.lint_sheet(agora.parse_sheet(page(_R_ROWS, _R_REL, _R_GOALS, regress="-")))
        self.assertEqual([f["code"] for f in fs if f["level"] == "error"], [])           # warn 不影响退出码
        self.assertEqual([f["code"] for f in fs if f["code"] == "W6"], ["W6"])
        d = Path(tempfile.mkdtemp()) / "wiki" / "orch"; d.mkdir(parents=True)
        (d / "p.md").write_text(page(_R_ROWS, _R_REL, _R_GOALS, regress="-"), encoding="utf-8")
        self.assertEqual(run_cli(["orch", "lint", "p", "--home", str(d.parent.parent)], d.parent.parent).returncode, 0)

    def test_plan_marks_regress(self):  # Req: F307 e（F400：plan_model.regress 字段保留为重建素材；render 面随在线 CLI 退役）
        s = agora.parse_sheet(page(_R_ROWS, _R_REL, _R_GOALS, regress="beta")); m = agora.plan_model(s, 6)
        self.assertEqual(m["regress"], "beta")
        s2 = agora.parse_sheet(page(_R_ROWS, _R_REL, _R_GOALS, regress="-"))
        self.assertEqual(agora.plan_model(s2, 6)["regress"], "-")


class TestLintCli(unittest.TestCase):
    def write(self, clean, bad=None):  # Req: F242：建只含 wiki/orch 的 home（无 service.json、无 root.token），放 p-20261204.md＝clean、bad-20261204.md＝bad（缺省＝有行无 goal 的页）
        d = Path(tempfile.mkdtemp()) / "wiki" / "orch"
        d.mkdir(parents=True)
        (d / "p-20261204.md").write_text(clean, encoding="utf-8")
        (d / "bad-20261204.md").write_text(bad or page(ROWS_OK[:1], (), ()), encoding="utf-8")
        return d.parent.parent

    def test_exit_codes_offline(self):  # Req: F242
        home = self.write(page(ROWS_OK, RELS_OK, GOALS_OK))
        self.assertEqual(run_cli(["orch", "lint", "p-20261204", "--home", str(home)], home).returncode, 0)
        self.assertEqual(run_cli(["orch", "lint", "bad-20261204", "--home", str(home)], home).returncode, 1)
        r = run_cli(["orch", "lint", "nope-20261204", "--home", str(home)], home)
        self.assertEqual((r.returncode, "agora:" in r.stderr), (2, True))

    def test_json_output(self):  # Req: F242
        home = self.write(page(ROWS_OK, RELS_OK, GOALS_OK))
        r = run_cli(["orch", "lint", "bad-20261204", "--home", str(home), "--json"], home)
        self.assertEqual((r.returncode, json.loads(r.stdout)[0]["code"]), (1, "E2"))


class TestPageEdits(unittest.TestCase):
    def test_upsert_relation(self):  # Req: F243
        txt = page(ROWS_OK[:2], (), GOALS_OK[:2])                       # 没有关系节
        out = agora.upsert_relation(txt, "beta", "独立", "alpha", "路径不相交")
        self.assertEqual(agora.parse_sheet(out)["relations"], [{"a": "alpha", "b": "beta", "kind": "独立", "reason": "路径不相交"}])
        out2 = agora.upsert_relation(out, "alpha", "依赖", "beta", "b 用 a 的接口")
        self.assertEqual(agora.parse_sheet(out2)["relations"], [{"a": "alpha", "b": "beta", "kind": "依赖", "reason": "b 用 a 的接口"}])
        out3 = agora.upsert_relation(out2, "alpha", "依赖", "beta", "路径 src/a|b")
        self.assertEqual(agora.parse_sheet(out3)["relations"][0]["reason"], "路径 src/a|b")  # R2 C-S2：字面管道转义往返
        ab = page(("| a | R | - | m | v.sh | - |", "| b | R | - | m | v.sh | - |"),
                  (), (("a", tail("x")), ("b", tail("y"))))
        out4 = agora.upsert_relation(ab, "a", "依赖", "b", "?")
        self.assertEqual(len(agora.parse_sheet(out4)["relations"]), 1)  # R3 ocr：a/b 对勿删表头行

    def test_set_tid(self):  # Req: F243
        out = agora.set_tid(page(ROWS_OK, RELS_OK, GOALS_OK), "alpha", "ag-111111")
        self.assertEqual([t["tid"] for t in agora.parse_sheet(out)["tasks"]], ["ag-111111", "", "ag-abc123"])
        hdr = page(("| label | RepoX | - | m | v.sh | - |",), (), (("label", tail("x")),))
        out = agora.set_tid(hdr, "label", "ag-999999")  # R2 B-F1：任务恰名 label 勿写进表头行
        self.assertEqual([t["tid"] for t in agora.parse_sheet(out)["tasks"]], ["ag-999999"])
        with self.assertRaises(ValueError):
            agora.set_tid(out, "nope", "ag-222222")

    def test_with_note_payload_and_e11_guard(self):  # Req: F243
        line = agora.note_line("裁决", "采纳评审#1", 1796350320)        # 2026-12-04 10:12 本地时间
        self.assertEqual(line, "- 2026-12-04 10:12 裁决 | 采纳评审#1")
        self.assertEqual(agora.with_note(page(ROWS_OK[:1], (), GOALS_OK[:1]), line), line + "\n")
        bare = page(ROWS_OK[:1], (), GOALS_OK[:1], notes=None)
        self.assertEqual(agora.with_note(bare, line), "\n## 留痕\n" + line + "\n")
        self.assertEqual(agora.with_note("# 散文单\nag-abc123", line), "\n" + line + "\n")
        with self.assertRaises(ValueError):
            agora.with_note(bare + "## 后加的节\n", line)


class TestWriteCli(unittest.TestCase):
    """F400：在线写面 fail-fast——离线参数校验先行，坏参仍报用法错（真栈
    在线契约归 tests/test_cli_v4.py）。"""

    def test_new_rejects_bad_topic_date_title(self):  # Req: F243（R2 C-S1/S3：页名面校验；R3 ocr：日历/会话 id）
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        self.assertEqual(run_cli(["orch", "new", "../x", "--date", "20261204"], home).returncode, 2)
        self.assertEqual(run_cli(["orch", "new", "ok", "--date", "2026-12-04"], home).returncode, 2)
        self.assertEqual(run_cli(["orch", "new", "ok", "--date", "20269999"], home).returncode, 2)
        self.assertEqual(run_cli(["orch", "new", "ok", "--date", "20261204", "--title", "a\n## 留痕"], home).returncode, 2)
        self.assertEqual(run_cli(["orch", "new", "ok", "--date", "20261204"], home, sid="ses\nx").returncode, 2)


def rows4(): return tuple(f"| {lb} | {r} | {p} | m | v.sh | - |" for lb, r, p in
                          (("a", "R1", "src/a.cpp"), ("b", "R1", "src/a.cpp"), ("c", "R2", "-"), ("d", "R1", "docs/d.md")))
def goals4(): return tuple((lb, tail(f"做 {lb}。")) for lb in "abcd")


class TestPlan(unittest.TestCase):
    def test_classify_pairs(self):  # Req: F244
        s = agora.parse_sheet(page(rows4(), ("| d | a | 独立 | 无关 |",), goals4()))
        got = {(p["a"], p["b"]): p["cls"] for p in agora.classify_pairs(s)}
        self.assertEqual(got, {("a", "b"): "冲突·待定向", ("a", "c"): "机械独立", ("a", "d"): "已判",
                               ("b", "c"): "机械独立", ("b", "d"): "可并行·待确认", ("c", "d"): "机械独立"})
        s2 = agora.parse_sheet(page(("| a | R1 | - | m | v.sh | - |", "| b | R1 | src/x | m | v.sh | - |"), (), goals4()[:2]))
        self.assertEqual(agora.classify_pairs(s2)[0]["cls"], "待判·缺改动面")
        self.assertEqual(agora.overlap_pairs(["src/a/", "d.md"], ["src/a/b.cpp", "d.md/x", "e.md"]), [("src/a/", "src/a/b.cpp"), ("d.md", "d.md/x")])

    def test_waves_and_sub_waves(self):  # Req: F244
        dia = ("| a | b | 依赖 | ? |", "| a | c | 依赖 | ? |", "| b | d | 依赖 | ? |", "| c | d | 依赖 | ? |")
        s = agora.parse_sheet(page(rows4(), dia, goals4()))
        self.assertEqual(agora.wave_map(s), {"a": 1, "b": 2, "c": 2, "d": 3})
        self.assertEqual((agora.descendants(s, "a"), agora.descendants(s, "d")), (["b", "c", "d"], []))
        six = tuple(f"| {lb} | R1 | - | m | v.sh | - |" for lb in "xyzpqr")
        s2 = agora.parse_sheet(page(six, ("| x | p | 依赖 | ? |", "| x | q | 依赖 | ? |", "| y | r | 依赖 | ? |"),
                                    tuple((lb, tail("t")) for lb in "xyzpqr")))
        sched = agora.sub_waves(s2, agora.wave_map(s2), 2)
        self.assertEqual([(w["wave"], w["sub"], w["labels"]) for w in sched],
                         [(1, 1, ["x", "y"]), (1, 2, ["z"]), (2, 1, ["p", "q"]), (2, 2, ["r"])])
        self.assertEqual(agora.sub_waves(s2, agora.wave_map(s2), 0), [])
        self.assertEqual(agora.plan_model(s, 6)["critical"], ["a", "b", "d"])

    def test_plan_model_and_renders(self):  # Req: F244
        done = ("| d | a | 独立 | ? |", "| a | b | 串行 | 同文件 |", "| a | d | 独立 | ? |", "| b | d | 独立 | ? |")
        s = agora.parse_sheet(page(rows4(), done, goals4())); m = agora.plan_model(s, 6)
        self.assertEqual((m["complete"], m["pending"], m["wavemap"], m["depth"], m["blocking"]["a"], m["declared"]), (True, 0, {"a": 1, "b": 2, "c": 1, "d": 1}, 2, 1, 3))

    def test_pool_active_todo_and_sid(self):  # Req: F400（v4 行面：todo/出口态不计，owner_principal_id 归属）
        rows = {"t1": {"state": "todo", "owner_principal_id": "s"},
                "t2": {"state": "running", "owner_principal_id": "s"},
                "t3": {"state": "merged", "owner_principal_id": "s"}}
        self.assertEqual(agora.pool_active(rows, "s"), 1)
        self.assertEqual(agora.pool_active(rows, "other"), 0)

    def test_classify_pairs_transitive_judged(self):  # Req: F249（可选5）：链上顺序传导即已判
        six = tuple(f"| {lb} | R1 | docs/x.md | m | v.sh | - |" for lb in "abcdef")
        dia = tuple(f"| {x} | {y} | 依赖 | ? |" for x, y in zip("abcde", "bcdef"))
        goals = tuple((lb, tail("t")) for lb in "abcdef")
        s = agora.parse_sheet(page(six, dia, goals))
        got = {(p["a"], p["b"]): p for p in agora.classify_pairs(s)}
        self.assertEqual(sorted(k for k, p in got.items() if p["detail"] == "经由链上顺序传导"),
                         [("a", "c"), ("a", "d"), ("a", "e"), ("a", "f"), ("b", "d"),
                          ("b", "e"), ("b", "f"), ("c", "e"), ("c", "f"), ("d", "f")])  # 只声明了相邻五对
        m = agora.plan_model(s, 6)
        self.assertEqual((m["pending"], m["complete"]), (0, True))  # 十对不再报「冲突·待定向」
        s2 = agora.parse_sheet(page(six + ("| g | R1 | docs/x.md | m | v.sh | - |",), dia,
                                    goals + (("g", tail("t")),)))
        self.assertEqual(agora.plan_model(s2, 6)["pending"], 6)  # 链外任务不传导，仍待处理


class TestApplyModel(unittest.TestCase):
    def test_order_intended_after_params(self):  # Req: F245
        dia = ("| a | b | 依赖 | ? |", "| a | c | 依赖 | ? |", "| b | d | 依赖 | ? |", "| c | d | 依赖 | ? |")
        s = agora.parse_sheet(page(rows4(), dia, goals4()))
        o = agora.topo_order(s, ["d", "c", "b", "a"])
        self.assertLess(o.index("a"), o.index("b")); self.assertLess(o.index("b"), o.index("d")); self.assertLess(o.index("c"), o.index("d"))
        self.assertEqual((agora.intended_after(s, "b"), agora.intended_after(s, "d"), agora.intended_after(s, "a")), ("a", None, None))
        sd = agora.parse_sheet(page(rows4(), dia + ("| a | b | 依赖 | ? |",), goals4()))
        self.assertEqual(agora.intended_after(sd, "b"), "a")  # R1 B3：同种依赖重复行去重，after 不丢
        tmp = Path(tempfile.mkdtemp()); (tmp / "R1").mkdir(); cwd = os.getcwd(); os.chdir(tmp)
        self.addCleanup(shutil.rmtree, tmp, True)
        try:
            self.assertEqual(agora.resolve_repo("R1"), str(tmp / "R1"))
            with self.assertRaises(agora.Fail): agora.resolve_repo("Nope")
            s2 = agora.parse_sheet(page(("| a | R1 | - | m/flash | scripts/v.sh | - |", "| b | R1 | - | m/pro | pending | - |"),
                                         ("| a | b | 依赖 | ? |",), goals4()[:2]))
            self.assertEqual(agora.create_params(s2, "demo", "a", None),
                             {"goal": s2["goals"]["a"], "execution": {"model": "m/flash", "project_dir": str(tmp / "R1"), "client_key": "orch:demo:a"}, "verify": {"cmd": "scripts/v.sh"}})
            self.assertEqual(agora.create_params(s2, "demo", "b", "ag-aaaaaa"),
                             {"goal": s2["goals"]["b"], "execution": {"model": "m/pro", "after": "ag-aaaaaa", "project_dir": str(tmp / "R1"), "client_key": "orch:demo:b"}, "verify": {"verify_pending": True}})
        finally:
            os.chdir(cwd)

    def test_resolve_repo_falls_back_to_ledger_project_dirs(self):  # Req: F252：cwd 两级都无此仓，账本恰一个同名 project_dir 即用并注明
        tmp = Path(tempfile.mkdtemp()); led = tmp / "led" / "R9"; led.mkdir(parents=True)
        (tmp / "led2" / "R8").mkdir(parents=True)  # 异名目录应被 basename 过滤掉
        (tmp / "work").mkdir()  # cwd＝work，work 与其父 tmp 都不含 R9：两候选全落空
        cwd = os.getcwd(); os.chdir(tmp / "work")
        self.addCleanup(shutil.rmtree, tmp, True)
        self.addCleanup(os.chdir, cwd)
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                got = agora.resolve_repo("R9", [str(tmp / "led2" / "R8"), str(led), str(led)])
            self.assertEqual(got, str(led))
            self.assertIn("仓按账本解析", err.getvalue())
            # run_apply 取数缝：known_dirs 可传零参函数（惰性一次取 full 板），重复目录去重后恰一个
            s2 = agora.parse_sheet(page(("| a | R9 | - | m | v.sh | - |",), (), goals4()[:1]))
            body = agora.create_params(s2, "demo", "a", None, known_dirs=lambda: [str(led), str(led)])
            self.assertEqual(body["execution"]["project_dir"], str(led))
        finally:
            os.chdir(cwd)

    def test_resolve_repo_ambiguous_ledger_match_fails(self):  # Req: F252：账本两个同名项目目录 → 报错列出全部候选；零命中注明账本亦无
        tmp = Path(tempfile.mkdtemp())
        d1 = tmp / "l1" / "R9"; d1.mkdir(parents=True)
        d2 = tmp / "l2" / "R9"; d2.mkdir(parents=True)
        (tmp / "work").mkdir()
        cwd = os.getcwd(); os.chdir(tmp / "work")
        self.addCleanup(shutil.rmtree, tmp, True)
        self.addCleanup(os.chdir, cwd)
        try:
            with self.assertRaises(agora.Fail) as cm:
                agora.resolve_repo("R9", [str(d1), str(d2)])
            self.assertIn(str(d1), str(cm.exception)); self.assertIn(str(d2), str(cm.exception))
            with self.assertRaises(agora.Fail) as cm2:
                agora.resolve_repo("Nope", [str(d1)])
            self.assertIn("账本中也没有同名仓", str(cm2.exception))
            stale = tmp / "gone" / "R9"                                   # Req: F252：账本恰一同名但目录已不在盘——如实报候选
            with self.assertRaises(agora.Fail) as cm3:
                agora.resolve_repo("R9", [str(stale)])
            self.assertIn(str(stale), str(cm3.exception))
            self.assertNotIn("账本中也没有同名仓", str(cm3.exception))
            with self.assertRaises(agora.Fail) as cm4:                    # Req: F252：显式空列表＝查过账本且零命中，照附注记
                agora.resolve_repo("Nope2", [])
            self.assertIn("账本中也没有同名仓", str(cm4.exception))
        finally:
            os.chdir(cwd)


W, D, G = "ses_w", "ses_d", "agorad"


def msg(kind, task, frm, to, ts, body=""):  # Req: F246（view/messages 行投影同形）
    return {"id": str(ts), "from": frm, "to": to, "kind": kind, "task": task, "ts": float(ts), "body": body}


def bound_sheet(pred_state_note=None):  # Req: F246：a、b 两任务，b 串行于 a，均已绑定 tid
    notes = (pred_state_note,) if pred_state_note else ("- 2026-12-04 10:12 裁决 | 示例",)
    rows = ("| a | R1 | - | m | v.sh | ag-100001 |", "| b | R1 | - | m | v.sh | ag-100002 |")
    return agora.parse_sheet(page(rows, ("| a | b | 串行 | ? |",), goals4()[:2], notes=notes))


class TestBriefing(unittest.TestCase):
    def test_pending_actions_rule(self):  # Req: F246
        st = {"ag-000001": "running", "ag-000002": "running", "ag-000003": "running", "ag-000004": "running"}
        msgs = [msg("question", "ag-000001", W, D, 10, "停手待裁"), msg("note", "ag-000001", W, D, 12, "仍在等"),
                msg("question", "ag-000002", W, D, 10), msg("note", "ag-000002", D, W, 12, "答复"),
                msg("approval", "ag-000003", W, D, 10, "make"), msg("verify_reject", "ag-000003", G, W, 12, "预检未过"),
                msg("question", "ag-000004", W, D, 10), msg("result", "ag-000004", G, D, 12, "merged"),
                msg("question", "ag-000001", W, "ses_other", 11, "给别人")]
        self.assertEqual([x["tid"] for x in agora.pending_actions(msgs, st, [D])], ["ag-000001", "ag-000004"])
        self.assertEqual(len(agora.pending_actions(msgs, st, None)), 3)
        self.assertEqual(agora.pending_actions(msgs, dict(st, **{"ag-000001": "merged"}), [D]),
                         [x for x in agora.pending_actions(msgs, st, [D]) if x["tid"] != "ag-000001"])

    def test_ready_uses_server_release_set(self):  # Req: F246
        def vt(state, reason=None): return {"ag-100001": {"state": state, "cancel_reason": reason}, "ag-100002": {"state": "todo"}}
        sheets = {"p": bound_sheet()}
        links = agora.sheet_links({"p.md": page(("| a | R1 | - | m | v.sh | ag-100001 |", "| b | R1 | - | m | v.sh | ag-100002 |"),
                                                ("| a | b | 串行 | ? |",), goals4()[:2])})
        self.assertEqual((links["ag-100002"]["label"], links["ag-100002"]["machine"]), ("b", True))
        ready = lambda state, reason=None: agora.is_ready(links["ag-100002"], {"ag-100001": state, "ag-100002": "todo"}, vt(state, reason), sheets)
        self.assertEqual((ready("merged"), ready("closed"), ready("cancelled"), ready("cancelled", "dependency_failed:a"), ready("blocked"), ready("running")),
                         (True, True, True, False, False, False))

    def test_order_violation_and_ack(self):  # Req: F246
        st = {"ag-100001": "running", "ag-100002": "running"}
        vtd = {"ag-100001": {}, "ag-100002": {}}
        sheets = {"p": bound_sheet()}
        rows = ("| a | R1 | - | m | v.sh | ag-100001 |", "| b | R1 | - | m | v.sh | ag-100002 |")
        links = agora.sheet_links({"p.md": page(rows, ("| a | b | 串行 | ? |",), goals4()[:2])})
        self.assertEqual([v["label"] for v in agora.order_violations(links, st, vtd, sheets)], ["b"])
        ack = agora.parse_sheet(page(rows, ("| a | b | 串行 | ? |",), goals4()[:2],
                                     notes=("- 2026-12-04 11:00 偏离 | a 未完就派了 b，接受",)))
        self.assertEqual(agora.order_violations(links, st, vtd, {"p": ack}), [])
        self.assertEqual(agora.order_violations(links, dict(st, **{"ag-100002": "todo"}), vtd, sheets), [])  # todo 不算在飞

    def test_lineage_milestone_rowclass(self):  # Req: F246/F400（v4 血统＝parent_task_id；判读＝服务端 classification 直取）
        rows = {"ag-100001": {"state": "running", "parent_task_id": None},
                "ag-100002": {"state": "running", "parent_task_id": "ag-100001"}}
        self.assertEqual(agora.lineage(rows), {"ag-100001": None, "ag-100002": "ag-100001"})
        msgs = [msg("note", "ag-100001", "ses_w1", "ses_d", 10, "关键节点: 四缺陷修完"), msg("milestone", "ag-100001", "gate", "ses_d", 20, "已入验证门"),
                msg("note", "ag-100002", "ses_w2", "ses_d", 20, "普通备注")]
        self.assertEqual((agora.latest_milestone(msgs, "ag-100001"), agora.latest_milestone(msgs, "ag-100002"), agora.latest_milestone(msgs, "ag-9")),
                         ("已入验证门", "", ""))
        self.assertEqual(agora.row_class("ag-100001", "running", "fresh"),
                         agora.status_view("ag-100001", "running", "fresh")["class"])
        self.assertEqual(agora.row_class("ag-100002", "running", None), None)

    def test_release_set_matches_server(self):  # Req: F246
        src = (ROOT / "agorad" / "tasksvc.py").read_text(encoding="utf-8")
        m = re.search(r"^_AFTER_OK\s*=\s*frozenset\(\{([^}]*)\}\)", src, re.M)
        self.assertEqual(set(re.findall(r'"([a-z_]+)"', m.group(1))), set(agora._AFTER_OK))

    def test_render_budget(self):  # Req: F246
        row = lambda i: {"tid": "ag-%06d" % i, "state": "running", "cls": "fresh", "age": "1h", "milestone": "", "fails": 0,
                         "waiting_on": None, "ready": False, "wave": None, "page": None, "label": None, "depth": 0}
        m = {"ts": 0, "sids": ["ses_d"], "days": 7, "view_lag": "0s", "pool_active": 6, "events": [],
             "actions": [{"kind": "question", "tid": "ag-%06d" % i, "age": "1m", "body": "x" * 200} for i in range(5)],
             "inflight": [row(i) for i in range(100)], "sheets": [], "terminal": {"merged": 180, "cancelled": 22, "recent": [("ag-000001", "abc1234")]}}
        out = agora.render_briefing(m)
        self.assertLessEqual(len(out.splitlines()), 60)
        self.assertLessEqual(len(out.encode("utf-8")), 6000)
        self.assertIn("--full", out)
        self.assertLessEqual(out.count("running"), 12)
        self.assertEqual(out.count("merged 180"), 1)
        self.assertGreater(len(agora.render_briefing(m, full=True).splitlines()), 60)

    @staticmethod
    def _fake_client(tasks_items=(), messages_items=(), system=None,
                     classification=None, bindings=()):
        """client_v4 同形替身（briefing()/doctor()/message.list/session.list/
        call(task.get) 缝；Req: F278 密闭同源）。task.get 明细＝summary 行本身。"""
        rows = {r["id"]: dict(r) for r in tasks_items}

        class _C:
            def briefing(self):
                return {"tasks": {"items": list(tasks_items),
                                  "next_page_token": None},
                        "plans": {"items": [], "next_page_token": None},
                        "messages": {"items": [], "next_page_token": None},
                        "system": dict(system or {})}

            def call(self, resource, action, params=None, operation_id=None,
                     **kw):
                if (resource, action) == ("message", "list"):
                    return {"result": {"items": list(messages_items),
                                       "next_page_token": None}}
                if (resource, action) == ("session", "list"):
                    return {"result": {"bindings": list(bindings)}}
                return {"result": rows.get(params.get("task_id"), {})}
        c = _C()
        c.doctor = lambda: {"classification": dict(classification or {}),
                            "age_rank": [], "timers_overdue": [],
                            "system": dict(system or {})}
        return c

    def test_model_shape_tolerance(self):  # Req: F246（R1：服务端形态偏移不崩简报）
        # tasks/messages/system 缺键全容忍；view_lag 异形 → "?"
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        c = self._fake_client(system={"view_lag": {"commits": None, "seconds": None}})
        cli, homef = agora._client, agora._home_from
        agora._client = lambda home=None: c
        agora._home_from = lambda a=None: str(home)  # Req: F278 密闭：不依赖宿主指针路径
        try:
            m = agora.briefing_model(None, 7, 1000.0)
        finally:
            agora._client, agora._home_from = cli, homef
        self.assertEqual((m["view_lag"], m["inflight"], m["sheets"]), ("?", [], []))
        # created=±inf 收口不崩；classification 服务端单源直取
        c2 = self._fake_client(
            tasks_items=[{"id": "t1", "state": "running",
                          "created_at_ms": float("inf"),
                          "owner_principal_id": "w"}],
            classification={"t1": "busy_round"},
            system={"view_lag": {"seconds": 0}})
        agora._client = lambda home=None: c2
        agora._home_from = lambda a=None: str(home)
        try:
            m2 = agora.briefing_model(None, 7, 1000.0)
        finally:
            agora._client, agora._home_from = cli, homef
        self.assertEqual((m2["inflight"][0]["state"], m2["inflight"][0]["cls"],
                          m2["inflight"][0]["age"]), ("running", "busy_round", "16m"))
        # created=±inf 过 _num 收口为 0 → 龄＝now（16m），不崩
        ghost = agora.sheet_links({"p.md": page(("| a | R1 | - | m | v.sh | ag-100001 |",), ("| a | ghost | 串行 | ? |",), goals4()[:1])})
        self.assertEqual((ghost["ag-100001"]["machine"], ghost["ag-100001"]["wave"]), (True, None))  # ghost 后继：降级不给波号

    def test_recent_merged_sorted_by_updated_then_projection(self):  # Req: F249/F400
        # v4 无 delivered_at 键：最近合并序以 updated_at_ms 代（shortcut 见
        # briefing_model）；sha＝completion_result 投影（kind 为 commit 才有）
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        tasks = [{"id": t, "state": "merged" if t != "ag-000006" else "todo",
                  "updated_at_ms": ms, "owner_principal_id": "w"}
                 for t, ms in (("ag-000001", 100), ("ag-000002", 8000),
                               ("ag-000004", 200), ("ag-000005", 9000),
                               ("ag-000006", 9999))]
        detail = {"ag-000005": {"completion_result": {"kind": "commit", "sha": "c5" * 5}},
                  "ag-000002": {"completion_result": {"kind": "commit", "sha": "c2" * 5}},
                  "ag-000004": {"completion_result": {"kind": "out_of_band"}}}
        rows = {t["id"]: dict(t, **detail.get(t["id"], {})) for t in tasks}
        c = self._fake_client(tasks_items=tasks,
                              classification={},
                              system={"view_lag": {"seconds": 0}})

        def call(resource, action, params=None, operation_id=None, **kw):
            if (resource, action) == ("message", "list"):
                return {"result": {"items": [], "next_page_token": None}}
            return {"result": rows[params["task_id"]]}
        c.call = call
        cli, homef = agora._client, agora._home_from
        agora._client = lambda home=None: c
        agora._home_from = lambda a=None: str(home)
        try:
            m = agora.briefing_model(None, 7, 1000.0)
        finally:
            agora._client, agora._home_from = cli, homef
        # updated 倒序 top3＝6(todo 不入)、5、2；sha＝明细补读投影，out_of_band 无 sha → ?
        self.assertEqual(m["terminal"]["recent"],
                         [("ag-000005", "c5c5c5c"), ("ag-000002", "c2c2c2c"),
                          ("ag-000004", "?")])

    def test_escalation_events_filtered_by_viewpoint(self):  # Req: F249/F400
        # 视角 sid 经 session.list 反查 principal_id 再比对（两 id 域不相交，ocr 轮1 #1/#2）
        tasks = [{"id": "ag-000001", "state": "running", "owner_principal_id": "pr_d"},
                 {"id": "ag-000002", "state": "running", "owner_principal_id": "pr_d"},
                 {"id": "ag-000009", "state": "running", "owner_principal_id": "pr_x"}]
        msgs = [self._msg("escalate", "ag-000009", 500_000),
                self._msg("escalate", "ag-000001", 500_000),
                self._msg("escalate", "ag-000002", 500_000)]
        c = self._fake_client(tasks_items=tasks, messages_items=msgs,
                              system={"view_lag": {"seconds": 0}},
                              bindings=[{"principal_id": "pr_d",
                                         "session_id": "ses_d"}])
        cli, homef = agora._client, agora._home_from
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        agora._client, agora._home_from = (lambda home=None: c,
                                           lambda a=None: str(home))
        try:
            mine = agora.briefing_model(["ses_d"], 7, 1000.0)
            everyone = agora.briefing_model(None, 7, 1000.0)
            ghost = agora.briefing_model(["ses_none"], 7, 1000.0)
        finally:
            agora._client, agora._home_from = cli, homef
        self.assertEqual([e["task"] for e in mine["events"]],
                         ["ag-000001", "ag-000002"])  # 视角池内才列
        self.assertEqual(len(everyone["events"]), 3)  # --all（sids None）全列
        self.assertEqual(ghost["events"], [])  # sid 反查不到＝空池（不误全列）

    @staticmethod
    def _msg(kind, tid, ms):
        return {"id": "msg-" + tid + kind, "sequence": 0, "channel": "task",
                "kind": kind, "task_id": tid, "repo": None,
                "from_principal_id": "system-agorad",
                "to_principal_id": "pr-root-bootstrap", "body": "x",
                "tag": None, "created_at_ms": ms, "wake": True}

    def test_escalation_events_skip_terminal_tasks(self):  # Req: F250：已出口态任务的升级事件不再进处置区
        states = {"ag-000001": "merged", "ag-000002": "blocked",
                  "ag-000003": "closed", "ag-000004": "cancelled",
                  "ag-000005": "running"}
        tasks = [{"id": t, "state": s, "owner_principal_id": "w"}
                 for t, s in states.items()]
        msgs = [self._msg("escalate", t, 500_000) for t in states]
        c = self._fake_client(tasks_items=tasks, messages_items=msgs,
                              system={"view_lag": {"seconds": 0}})
        cli, homef = agora._client, agora._home_from
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        agora._client, agora._home_from = (lambda home=None: c,
                                           lambda a=None: str(home))
        try:
            m = agora.briefing_model(None, 7, 1000.0)
        finally:
            agora._client, agora._home_from = cli, homef
        self.assertEqual([e["task"] for e in m["events"]],
                         ["ag-000005"])  # 出口集（含 blocked）全滤，running 保留

    def test_machine_sheet_ignores_tids_in_notes(self):  # Req: F250：机读单任务只认机读块绑定，留痕 tid 不计入任务/在飞；散文单维持现状
        machine = page(("| alpha | RepoA | src/a.cpp | m/flash | pending | ag-100001 |",),
                       goal_pairs=(("alpha", tail("做 A。")),),
                       notes=("- 已另建修复单 ag-100002",))
        tasks = [{"id": "ag-100001", "state": "todo", "owner_principal_id": "w"},
                 {"id": "ag-100002", "state": "running", "owner_principal_id": "w"},
                 {"id": "ag-100003", "state": "running", "owner_principal_id": "w"}]
        c = self._fake_client(tasks_items=tasks,
                              system={"view_lag": {"seconds": 0}})
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        (home / "wiki" / "orch").mkdir(parents=True)
        (home / "wiki" / "orch" / "p.md").write_text(machine, encoding="utf-8")
        (home / "wiki" / "orch" / "q.md").write_text("跟进 ag-100003 的进度。\n", encoding="utf-8")
        cli, homef = agora._client, agora._home_from
        agora._client = lambda home=None: c
        agora._home_from = lambda a=None: str(home)
        try:
            m = agora.briefing_model(None, 7, 1000.0)
        finally:
            agora._client, agora._home_from = cli, homef
        s = {r["page"]: r for r in m["sheets"]}
        self.assertEqual((s["p"]["tasks"], s["p"]["inflight"]), (1, 0))  # 旧码在飞 1（留痕 tid 计入）→ 红
        self.assertEqual((s["q"]["tasks"], s["q"]["inflight"]), (1, 1))  # 散文单维持现状
        live = {r["tid"]: r for r in m["inflight"]}
        self.assertIsNone(live["ag-100002"]["label"])  # 该 tid 在飞行仍标无编排单，与单计数同源后两处一致
        links = agora.sheet_links({"a.md": "散文页先提 ag-100004\n",
                                   "z.md": page(("| alpha | RepoA | src/a.cpp | m/flash | pending | ag-100004 |",),
                                                goal_pairs=(("alpha", tail("做 A。")),), notes=None)})
        self.assertEqual((links["ag-100004"]["machine"], links["ag-100004"]["page"]), (True, "z"))  # 机读绑定跨页权威（评审环 R1）

    def test_briefing_hides_empty_sheets(self):  # Req: F250：人读「活跃编排单」不显示零任务页（--json 模型照旧保留）
        empty_m = {"page": "empty_m", "kind": "机读", "tasks": 0, "bound": 0, "wave": 0, "depth": 0,
                   "ready": 0, "inflight": 0, "unbuilt": 0, "pending": 0, "notes": []}
        empty_p = {"page": "empty_p", "kind": "散文", "tasks": 0, "bound": 0, "wave": 0, "depth": 0,
                   "ready": 0, "inflight": 0, "unbuilt": 0, "pending": 0, "notes": []}
        real = {"page": "real", "kind": "散文", "tasks": 2, "bound": 0, "wave": 0, "depth": 0,
                "ready": 0, "inflight": 1, "unbuilt": 0, "pending": 0, "notes": []}
        m = {"ts": 0, "sids": [], "days": 7, "view_lag": "0s", "pool_active": 0, "events": [],
             "actions": [], "inflight": [], "sheets": [empty_m, empty_p, real],
             "terminal": {"merged": 0, "cancelled": 0, "recent": []}}
        out = agora.render_briefing(m)
        self.assertNotIn("empty_m", out)
        self.assertNotIn("empty_p", out)
        self.assertIn("real 散文 任务2", out)
        self.assertNotIn("活跃编排单", agora.render_briefing(dict(m, sheets=[empty_m, empty_p])))  # 全空连节头都不出
        self.assertEqual(len(m["sheets"]), 3)  # 模型不动：--json 照旧

    def test_render_clips_long_line_before_fold(self):  # Req: F249（可选11）：先截断字段再折叠
        row = {"tid": "ag-000001", "state": "running", "cls": None, "age": "1h", "milestone": "",
               "fails": 0, "waiting_on": "长" * 5000, "ready": False, "wave": None, "page": None,
               "label": None, "depth": 0}
        m = {"ts": 0, "sids": ["ses_d"], "days": 7, "view_lag": "0s", "pool_active": 1, "events": [],
             "actions": [], "inflight": [row], "sheets": [], "terminal": {"merged": 3, "cancelled": 0, "recent": []}}
        out = agora.render_briefing(m)
        self.assertLessEqual(len(out.encode("utf-8")), 6000)
        self.assertLessEqual(len(out.splitlines()), 60)
        self.assertIn("merged 3", out)  # 超长行截断后其所在段与后续段不再被整段折掉


class TestWhyAndReview(unittest.TestCase):
    def test_gate_evidence(self):  # Req: F247
        msgs = [msg("note", "ag-000001", "gate", W, 10, "rejected:body-x"),
                msg("result", "ag-000001", "gate", D, 11, "任务 ag-000001 交付失败（local_target_dirty）"),
                msg("result", "ag-000001", "gate", D, 12, "任务 ag-000001 merged"),
                msg("question", "ag-000001", W, D, 13, "怎么做？"),
                msg("process", "ag-000001", "gate", W, 14, "verify 失败——修复后重报"),
                msg("escalate", "ag-000001", "agorad", D, 15, "x"),
                msg("note", "ag-000009", "gate", W, 16, "rejected:y")]
        self.assertEqual([m["ts"] for m in agora.gate_evidence(msgs, "ag-000001")], [15.0, 14.0, 11.0])  # F400：note 不入（v4 kinds——process/result 系统面才进）
        noisy = msgs + [msg("process", "ag-000001", "gate", W, 20 + i, "z") for i in range(10)]
        self.assertEqual(len(agora.gate_evidence(noisy, "ag-000001")), 5)
        self.assertEqual(agora.fmt_duration(3600), "1h00m")
        self.assertEqual(agora.fmt_duration(10000), "2h46m")
        self.assertEqual(agora.fmt_duration(59), "0m")

    def test_review_duration_starts_at_dispatch(self):  # Req: F249
        rows = ("| alpha | RepoA | src/a.cpp | m/flash | scripts/va.sh | ag-100001 |",
                "| beta | RepoA | docs/b.md | m/flash | pending | ag-100002 |",
                "| gamma | RepoB | - | m/pro | scripts/vg.sh | ag-100003 |")
        s = agora.parse_sheet(page(rows, RELS_OK, GOALS_OK))
        vt = {"ag-100001": {"state": "merged", "created_ms": 0, "delivery": {"delivered_at_ms": 7200000}},
              "ag-100002": {"state": "closed", "created_ms": 0, "delivery": {"delivered_at_ms": 10800000}},
              "ag-100003": {"state": "merged", "created_ms": 0, "delivery": {"delivered_at_ms": 18000000}}}
        starts = {"ag-100001": 3600.0, "ag-100002": 0.0}  # 六单同刻创建、陆续派发：历时从派发起算
        m = agora.review_model(s, vt, 10 ** 9, starts)
        self.assertEqual([r["duration"] for r in m["rows"]], ["1h00m", "3h00m", "5h00m"])
        self.assertEqual([r["queued"] for r in m["rows"]], [False, False, True])  # gamma 无事件链退回创建
        self.assertEqual((m["summary"]["total_duration"], agora._review_total(m["summary"])),
                         (18000, "5h00m"))  # 总历时＝墙钟跨度 0→18000s，非各行求和 32400s
        self.assertIn("（含排队）", agora.render_review(m))

    def test_review_model(self):  # Req: F247
        rows = ("| alpha | RepoA | src/a.cpp | m/flash | scripts/va.sh | ag-100001 |",
                "| beta | RepoA | docs/b.md | m/flash | pending | ag-100002 |",
                "| gamma | RepoB | - | m/pro | scripts/vg.sh | ag-100003 |")
        s = agora.parse_sheet(page(rows, RELS_OK, GOALS_OK))
        vt = {"ag-100001": {"state": "merged", "created_ms": 0, "delivery": {"delivered_at_ms": 3600000}, "fail_streak": 0, "gate": {"review_fail_streak": 0}, "rebased_from": None},
              "ag-100002": {"state": "cancelled", "created_ms": 0, "delivery": None, "updated_ms": 7200000, "fail_streak": 2, "gate": {"review_fail_streak": 1}, "rebased_from": "x"},
              "ag-100003": {"state": "running", "created_ms": 0, "delivery": None, "updated_ms": 0, "fail_streak": 0, "gate": {"review_fail_streak": 0}, "rebased_from": None}}
        m = agora.review_model(s, vt, 10000)
        self.assertEqual([(r["label"], r["result"], r["duration"]) for r in m["rows"]],
                         [("alpha", "merged", "1h00m"), ("beta", "cancelled", "2h00m"), ("gamma", "进行中", "2h46m")])
        self.assertEqual((m["summary"]["counts"], m["summary"]["total_duration"], m["summary"]["elapsed"], m["summary"]["rebased"]),
                         ({"merged": 1, "closed": 0, "cancelled": 1, "blocked": 0, "在飞": 1}, None, "2h46m", 1))
        self.assertEqual(m["pairs"], [("alpha", "beta")])
        self.assertTrue(all(k in agora.render_review(m) for k in ("计划波", "被门 rebase", "判为独立")))
        # 评审环 R1（ocr）：/v3/board 明细行＝秒键形状，duration 照算；created 缺席 → "?"
        det = agora.review_model(s, dict(vt, **{"ag-100003": {"state": "running", "created": 300.0}}), 10000)
        self.assertEqual(det["rows"][2]["duration"], "2h41m")  # (10000-300)s
        unk = agora.review_model(s, {"ag-100001": vt["ag-100001"], "ag-100002": vt["ag-100002"],
                                     "ag-100003": {"state": "running"}}, 10000)
        self.assertEqual((unk["rows"][2]["result"], unk["rows"][2]["duration"]), ("进行中", "?"))
        inf = agora.review_model(s, dict(vt, **{"ag-100001": {"state": "merged", "created_ms": 0,
                                                              "delivery": {"delivered_at_ms": float("inf")}}}), 10000)
        self.assertEqual(inf["rows"][0]["duration"], "0m")  # R1：inf 过 _num 收口不炸

class TestTask6Addendum(unittest.TestCase):
    def test_block_section_headings_collected(self):  # Req: F247（补遗2：机读块内 ## 标题也进 sections）
        s = agora.parse_sheet(page(ROWS_OK[:1], (), GOALS_OK[:1]).replace(
            "<!-- orch:begin -->", "<!-- orch:begin -->\n## 块内说明"))
        self.assertEqual(s["sections"][:2], ["块内说明", "goals"])
        self.assertEqual(s["tasks"][0]["label"], "alpha")  # 块内表格解析不受影响
        self.assertEqual(s["body_secs"], ["goals", "留痕"])  # 写入面只看块外节
        # R1（B册）：只有块内标题的单，with_note 照旧连节追加（块内标题不触发 E11 误拒）
        only = "<!-- orch:begin -->\n## 块内说明\n" + _HEAD + "\n" + ROWS_OK[0] + "\n<!-- orch:end -->\n"
        s2 = agora.parse_sheet(only)
        self.assertEqual((s2["sections"], s2["body_secs"]), (["块内说明"], []))
        line = agora.note_line("复盘", "x", 1796350320)
        self.assertEqual(agora.with_note(only, line), "\n## 留痕\n" + line + "\n")

    def test_sub_wave_two_level_priority(self):  # Req: F247（补遗5：传递后继数先于直接后继数）
        dia = ("| p | x | 依赖 | ? |", "| x | y | 依赖 | ? |", "| y | z | 依赖 | ? |",   # p 传递后继 3、直接 1
               "| q | m | 依赖 | ? |", "| q | n | 依赖 | ? |")                            # q 传递后继 2、直接 2
        s = agora.parse_sheet(page(tuple(f"| {lb} | R | - | m | v.sh | - |" for lb in "pqxmnzy"),
                                   dia, tuple((lb, tail("t")) for lb in "pqxmnzy")))
        w = agora.wave_map(s)
        self.assertEqual((w["p"], w["q"]), (1, 1))
        self.assertEqual(agora.sub_waves(s, w, 6)[0]["labels"][:2], ["p", "q"])  # 只按直接后继会排 q 先


class TestSealedFromHostPointer(unittest.TestCase):
    def test_four_cases_run_without_host_pointer(self):  # Req: F278：宿主指针污染/剥除不再击穿这 4 用例（2026-12-10 ag-ff0a49 复发实证）
        # 只跑 4 个节点 id（不跑整文件）：无 AGORA_HOME、HOME=空临时目录＝无指针可回退
        node_ids = [
            "tests/test_agora_orch.py::TestBriefing::test_model_shape_tolerance",
            "tests/test_agora_orch.py::TestBriefing::test_recent_merged_sorted_by_updated_then_projection",
            "tests/test_agora_orch.py::TestBriefing::test_escalation_events_filtered_by_viewpoint",
            "tests/test_agora_orch.py::TestBriefing::test_escalation_events_skip_terminal_tasks",
        ]
        empty = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, empty, True)
        env = {k: v for k, v in os.environ.items() if k != "AGORA_HOME"}
        env["HOME"] = str(empty)
        site_root = str(Path(pytest.__file__).resolve().parent.parent)  # HOME 换空后 user-site 失效：pytest 注入面
        env["PYTHONPATH"] = os.pathsep.join(x for x in (site_root, os.environ.get("PYTHONPATH", "")) if x)
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", *node_ids],
                           capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=180)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-2000:])
