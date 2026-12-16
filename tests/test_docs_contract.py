"""文档契约：README 与技能里 task_create 写法统一 v3 nested（Req: F261）。

真源＝agorad/contracts.py 的 TASK_CREATE_GROUPS / V2_TASK_CREATE_MAP /
validate_task_create；本文件只测文档，不改线上形状。
"""
import json
import re
import unittest
from pathlib import Path

from agorad.contracts import (
    TASK_CREATE_GROUPS,
    V2_TASK_CREATE_MAP,
    validate_task_create,
)
from agorad.serverv3 import v3_mcp_tools

REPO = Path(__file__).resolve().parents[1]
DOCS = [
    REPO / "README.md",
    REPO / "README.zh-CN.md",
    REPO / "skills/agora-dispatch/SKILL.md",
    REPO / "skills/agora-dispatch-gate/SKILL.md",
    REPO / "skills/agora-ops/SKILL.md",
]
READMES = [REPO / "README.md", REPO / "README.zh-CN.md"]
MARKER = "agora-task-create-example"
# delivery.commit／delivery.status 是门与 task_deliver 在任务行落的交付
# 投影字段（external handoff，§7 归别的单管），不是 task_create 的组键
# ——字面量同名但语义异源。
ROW_PROJECTION = {"delivery.commit", "delivery.status"}


def _prose(text: str) -> str:
    # 去掉围栏代码块：prose 内联调用走 (a)/(b) 扫描，围栏内 JSON 形走 (c) 真校验
    # shortcut: 未闭合围栏不剥离（边界残留进扫描），按现文档格式约定不成对即测试红
    return re.sub(r"^```.*?^```", "", text, flags=re.S | re.M)


def _spans(text: str):
    # 取配平括号的 span，防嵌套 `)` 截早成假阴（评审 B1）
    for m in re.finditer(r"task_create\(", text):
        depth, i = 1, m.end()
        while i < len(text) and depth:
            if text[i] == "(":
                depth += 1
            elif text[i] == ")":
                depth -= 1
            i += 1
        line = text.count("\n", 0, m.start()) + 1
        yield line, text[m.end(): i - 1 if depth == 0 else len(text)]


def _flat_hits(span: str):
    # 先抹双引号值，防值内 `键:` 文本假阳（评审 B2）
    span = re.sub(r'"[^"]*"', '""', span)
    hits = []
    for key in V2_TASK_CREATE_MAP:
        pat = r"(?<![\w.])" + re.escape(key) + r"\s*[=:]"
        hits += [(key, m.group(0)) for m in re.finditer(pat, span)]
    return hits


class TestDocsTaskCreateNested(unittest.TestCase):
    def test_no_flat_keys_in_task_create_calls(self):
        # (a) task_create( 括号内出现扁平键（键= 或 键:）即失败
        for path in DOCS:
            text = _prose(path.read_text(encoding="utf-8"))
            for line, span in _spans(text):
                self.assertEqual(
                    [], _flat_hits(span),
                    f"{path.relative_to(REPO)}:{line} 扁平键 {span[:60]!r}")

    def test_span_paren_balance_and_quoted_values(self):
        # 守卫守卫者：嵌套括号不截早（评审 B1）、引号值内文本不假阳（评审 B2）
        text = ('x task_create(goal="fix (quick)", verify_cmd="y") y '
                'task_create(goal="wait after: 5s")')
        spans = list(_spans(text))
        self.assertEqual(2, len(spans))
        self.assertEqual([("verify_cmd", "verify_cmd=")],
                         [h for _, s in spans for h in _flat_hits(s)])

    def test_group_key_literals_are_real_paths(self):
        # (b) 文档里每个 组.键 字面量必须是 TASK_CREATE_GROUPS 真实路径
        pat = re.compile(r"\b(execution|verify|delivery)\.([A-Za-z_]\w*)")
        for path in DOCS:
            text = path.read_text(encoding="utf-8")
            for m in pat.finditer(text):
                literal = f"{m.group(1)}.{m.group(2)}"
                if literal in ROW_PROJECTION:
                    continue
                self.assertIn(
                    (m.group(1), m.group(2)),
                    {(g, k) for g, ks in TASK_CREATE_GROUPS.items() for k in ks},
                    f"{path.relative_to(REPO)} 非法组键字面量 {literal}")

    def test_readme_nested_example_passes_validate(self):
        # (c) 两份 README 各含一个标记 nested 示例块，JSON 过 validate_task_create
        for path in READMES:
            text = path.read_text(encoding="utf-8")
            blocks = [b for b in re.findall(r"^```.*?^```", text,
                                            flags=re.S | re.M)
                      if any(l.strip() == MARKER for l in b.splitlines())]
            self.assertEqual(1, len(blocks),
                             f"{path.name} 应恰有一个 {MARKER} 示例块")
            body = "\n".join(l for l in blocks[0].splitlines()
                             if l.strip() != MARKER)
            obj = json.loads(re.sub(r"^```[a-z]*\n|\n```$", "", body.strip()))
            out = validate_task_create(obj)  # 不抛即通过
            self.assertEqual(obj["goal"], out["goal"])


class TestDeliverSkillParity(unittest.TestCase):
    # Req: F262 task_deliver 外部确认面口径防单边漂移
    DELIVER_SKILLS = [REPO / "skills/agora-dispatch/SKILL.md",
                      REPO / "skills/agora-ops/SKILL.md"]

    def test_deliver_skill_keyword_parity(self):
        # Req: F262 两技能对要点词要么都含要么都不含（防单边漂移）
        for word in ("diverged", "external_base"):
            hits = [word in p.read_text(encoding="utf-8")
                    for p in self.DELIVER_SKILLS]
            self.assertEqual(hits[0], hits[1],
                             f"{word} 单边漂移：两技能含否不一致 {hits}")

    def test_deliver_skill_no_stale_protocol(self):
        # Req: F262 F110 废除协议的字面量不得回潮
        for path in self.DELIVER_SKILLS:
            text = path.read_text(encoding="utf-8")
            for banned in ("换基重排", "远端优先"):
                self.assertNotIn(banned, text,
                                 f"{path.name} 出现废除协议字面量 {banned}")


class TestToolCountContract(unittest.TestCase):
    # Req: F289 工具计数单源对齐：SKILL 计数 == len(v3_mcp_tools())（v3 口径，
    # Task 14a 统一翻面）；README 计数 == v4 目录动作数（Req: F413——与
    # catalog_version 注册同源，文档与目录漂移即红）
    COUNT_DOCS = [REPO / "README.md", REPO / "README.zh-CN.md"] + sorted(
        (REPO / "skills").glob("*/SKILL.md"))
    COUNT_PATTERNS = (  # 五种文档写法（SKILL v3 25 件口径，Task 14a 翻）
        r"(\d+) MCP tools",
        r"(\d+) 个 MCP 工具",
        r"MCP \((\d+) tools\)",
        r"MCP（(\d+) 工具）",
        r"tools/list (\d+) 件",
    )
    README_PATTERNS = (  # Req: F413 README 四种 v4 actions 写法
        r"(\d+) MCP actions",
        r"(\d+) 个 MCP 动作",
        r"MCP \((\d+) actions\)",
        r"MCP（(\d+) 动作）",
    )

    @staticmethod
    def _v4_action_count():  # Req: F413 v4 目录动作数＝catalog_version 注册同源（构造器逐表注册）
        import agorad.transport.http_v4 as h4
        return sum(len(t) for n, t in vars(h4).items()
                   if n.endswith("_ACTION_TABLE"))

    def test_tool_counts_equal_v3_mcp_tools(self):
        expected = len(v3_mcp_tools())
        for path in self.COUNT_DOCS:
            text = path.read_text(encoding="utf-8")
            hits = 0
            patterns, want = (
                (self.README_PATTERNS, self._v4_action_count())
                if path.name.startswith("README")
                else (self.COUNT_PATTERNS, expected))
            for pat in patterns:
                for m in re.finditer(pat, text):
                    hits += 1
                    self.assertEqual(
                        want, int(m.group(1)),
                        f"{path.relative_to(REPO)} 计数漂移 {m.group(0)!r} != {want}")
            if path.name.startswith("README"):
                self.assertGreaterEqual(hits, 1, f"{path.name} 计数至少命中一处")


class TestDocsCodeFacts(unittest.TestCase):
    # Req: F289 派发拒码/权限口径/幻影面/路径引用与代码事实对齐
    DISPATCH = REPO / "skills/agora-dispatch/SKILL.md"

    def test_dispatch_reject_code_409(self):
        text = self.DISPATCH.read_text(encoding="utf-8")
        for banned in ("dispatch 403", "（403 报因）"):
            self.assertNotIn(banned, text, f"陈旧拒码 {banned!r}")
        for wanted in ("dispatch 409", "（409 报因）"):
            self.assertIn(wanted, text, f"缺拒码字面量 {wanted!r}")

    def test_readme_no_phantom_surfaces(self):
        for path in READMES:
            text = path.read_text(encoding="utf-8")
            for banned in ("AGORA_CLEAN_IGNORE", ".agora/clean-ignore", "main_sid"):
                self.assertNotIn(banned, text, f"{path.name} 幻影面 {banned!r}")

    def test_readme_worker_permission_wording(self):
        for path in READMES:
            text = path.read_text(encoding="utf-8")
            for banned in ("register verify only for their own subtasks",
                           "只能取消或登记自己子任务的 verify",
                           "workers can't cancel, modify verify",
                           "worker 不能取消、改 verify"):
                self.assertNotIn(banned, text, f"{path.name} 陈旧权限表述 {banned!r}")

    def test_readme_discloses_legacy_loopback_endpoints(self):  # Req: F297
        # Safety Model 必须披露 legacy 根路由四个无鉴权回环端点（双语，F297）
        for path in READMES:
            text = path.read_text(encoding="utf-8")
            for ep in ("cred_for_sid", "gate_deny", "approval_check",
                       "approval_execute"):
                self.assertIn(ep, text, f"{path.name} 安全模型未披露 {ep}")

    def test_doc_refs_track_code(self):
        rl = (REPO / "docs/review-loop.md").read_text(encoding="utf-8")
        self.assertNotIn("agorad/core/", rl, "引用已删 v2 路径")
        rel = (REPO / "docs/release-1.0.md").read_text(encoding="utf-8")
        self.assertNotIn("仍报 `0.1.0`", rel, "版本分叉已收口不应残留")


if __name__ == "__main__":
    unittest.main()
