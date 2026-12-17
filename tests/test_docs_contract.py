"""文档契约：README 与技能里的文档事实以 v4 catalog 为真源（Req: F420）。

原真源 agorad/contracts.py（TASK_CREATE_GROUPS/V2_TASK_CREATE_MAP/
validate_task_create）与 agorad/serverv3.py（v3_mcp_tools）随 v3 栈删除；
本文件以 v4 真源重写：动作计数＝agorad.transport.http_v4 动作注册表
（catalog 与 handler 同源注册）；嵌套组键＝agorad.application.task 键集
（传输 schema 只钉组对象，组内键校验在应用服务）；task.create 顶层形状
＝catalog 的 request_schema。本文件只测文档，不改线上形状。
"""
import json
import re
import unittest
from pathlib import Path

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


def _v4_keys():
    """v4 嵌套 DTO 组键真源（agorad.application.task 私有键集投影）。"""
    from agorad.application import task as t
    return {"execution": set(t._EXECUTION_KEYS),
            "verify": set(t._VERIFY_KEYS),
            "delivery": set(t._DELIVERY_KEYS)}


def _v4_create_schema():
    """catalog 真源：task.create 顶层 request_schema（传输面注册表；
    *_ACTION_TABLE 行＝(ActionSpec, handler) 二元组）。"""
    import agorad.transport.http_v4 as h4
    for name, table in vars(h4).items():
        if not name.endswith("_ACTION_TABLE"):
            continue
        for row in table:
            spec = row[0]
            if (getattr(spec, "resource", None) == "task"
                    and getattr(spec, "action", None) == "create"):
                return spec.request_schema
    raise AssertionError("catalog 缺 task.create 动作")


def _v4_action_count():
    """v4 目录动作数＝catalog_version 注册同源（构造器逐表注册）。"""
    import agorad.transport.http_v4 as h4
    return sum(len(t) for n, t in vars(h4).items()
               if n.endswith("_ACTION_TABLE"))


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
    # 先抹双引号值，防值内 `键:` 文本假阳（评审 B2）；v2/v3 扁平键字面清单
    # ——v4 nested 之外全是旧形态，出现即文档漂移（Req: F420 真源翻面）
    span = re.sub(r'"[^"]*"', '""', span)
    flat = ("verify_cmd", "verify_pending", "verify_base_exempt",
            "review_cmd", "deliverable", "target_branch", "project_dir",
            "parent_task", "quick", "client_key")
    hits = []
    for key in flat:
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
        # (b) 文档里每个 组.键 字面量必须是 v4 应用层键集真实路径
        keys = _v4_keys()
        pat = re.compile(r"\b(execution|verify|delivery)\.([A-Za-z_]\w*)")
        for path in DOCS:
            text = path.read_text(encoding="utf-8")
            for m in pat.finditer(text):
                literal = f"{m.group(1)}.{m.group(2)}"
                if literal in ROW_PROJECTION:
                    continue
                self.assertIn(
                    m.group(2), keys[m.group(1)],
                    f"{path.relative_to(REPO)} 非法组键字面量 {literal}")

    def test_readme_nested_example_passes_v4_schema(self):
        # (c) 两份 README 各含一个标记 nested 示例块：顶层形状过 catalog
        # task.create schema（必填在案、additionalProperties 禁未知键），
        # 组内键过应用层键集——组对象键校验归应用服务（传输 schema 只钉组）
        schema = _v4_create_schema()
        props = schema.get("properties") or {}
        required = schema.get("required") or []
        keys = _v4_keys()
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
            for k in required:
                self.assertIn(k, obj, f"{path.name} 缺必填 {k}")
            unknown = set(obj) - set(props)
            self.assertEqual(set(), unknown,
                             f"{path.name} 未知顶层键 {unknown}")
            for group in ("execution", "verify", "delivery"):
                if isinstance(obj.get(group), dict):
                    bad = set(obj[group]) - keys[group]
                    self.assertEqual(set(), bad,
                                     f"{path.name} {group} 非法组键 {bad}")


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
    # Req: F289/F420 工具计数单源对齐：全部文档计数 == v4 目录动作数
    # （catalog 与 handler 同源注册；v3 25 件口径与 len(v3_mcp_tools)
    # 真源随 F420 删除）
    COUNT_DOCS = [REPO / "README.md", REPO / "README.zh-CN.md"] + sorted(
        (REPO / "skills").glob("*/SKILL.md"))
    COUNT_PATTERNS = (  # 五种文档写法
        r"(\d+) MCP tools",
        r"(\d+) 个 MCP 工具",
        r"MCP \((\d+) tools\)",
        r"MCP（(\d+) 工具）",
        r"tools/list (\d+) 件",
        r"(\d+) MCP actions",
        r"(\d+) 个 MCP 动作",
        r"MCP \((\d+) actions\)",
        r"MCP（(\d+) 动作）",
    )

    def test_doc_counts_equal_v4_action_count(self):
        want = _v4_action_count()
        seen_any = False
        for path in self.COUNT_DOCS:
            text = path.read_text(encoding="utf-8")
            for pat in self.COUNT_PATTERNS:
                for m in re.finditer(pat, text):
                    seen_any = True
                    self.assertEqual(
                        want, int(m.group(1)),
                        f"{path.relative_to(REPO)} 计数漂移 {m.group(0)!r} != {want}")
        self.assertTrue(seen_any, "计数契约至少须命中一处")


class TestDocsCodeFacts(unittest.TestCase):
    # Req: F289 派发拒码/权限口径/幻影面/路径引用与代码事实对齐
    DISPATCH = REPO / "skills/agora-dispatch/SKILL.md"

    def test_dispatch_reject_code_409(self):
        # Req: F289/F420——陈旧拒码禁回潮；正向字面（v3 dispatch 409 硬拒
        # 文案）随栈退役不再强求，v4 拒因面归 catalog 错误表
        text = self.DISPATCH.read_text(encoding="utf-8")
        for banned in ("dispatch 403", "（403 报因）"):
            self.assertNotIn(banned, text, f"陈旧拒码 {banned!r}")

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

    def test_readme_no_legacy_loopback_endpoints(self):  # Req: F420
        # F297 曾要求披露 legacy 四回环端点；F420 删除 v3 栈后端点不复存，
        # README 安全模型不得再把读者引向已死面（不再出现端点名）
        for path in READMES:
            text = path.read_text(encoding="utf-8")
            for ep in ("cred_for_sid", "gate_deny", "approval_check",
                       "approval_execute"):
                self.assertNotIn(ep, text, f"{path.name} 仍引用已删端点 {ep}")

    def test_doc_refs_track_code(self):
        rl = (REPO / "docs/review-loop.md").read_text(encoding="utf-8")
        self.assertNotIn("agorad/core/", rl, "引用已删 v2 路径")
        rel = (REPO / "docs/release-1.0.md").read_text(encoding="utf-8")
        self.assertNotIn("仍报 `0.1.0`", rel, "版本分叉已收口不应残留")


if __name__ == "__main__":
    unittest.main()
