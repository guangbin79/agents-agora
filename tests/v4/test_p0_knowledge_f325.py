"""P0 身份地基知识沉淀机械断言（Req: F325，ag-d86a40）。

逐项检查 F313–F324 实现事实在知识页存在，且页面明确区分
「已实现 P0」与「未接生产/后续规划」、不把 v3 历史未收口项标成已修；
代码落点以文件/符号存在性互锁，防知识页写进仓内无真源的事实。
先写本测试（红）再更新知识页（绿）；验收命令见 docs/reqs/entries/F325.md。
"""
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / "docs/agents/knowledge/modules/interface-surfaces.md"
INDEX = REPO / "docs/agents/knowledge/knowledge-index.md"
LOG = REPO / "docs/agents/knowledge/log.md"
REQ = REPO / "docs/reqs/entries/F325.md"

SECTION_TITLE = "## API v4 P0 身份地基"

# 八组事实（F313–F324）→ P0 节内逐行锚点：行首 F 号短语＋行内要点子串
FACTS = {
    "F313 canonical envelope/catalog": ["ERROR_HTTP", "11 码"],
    "F314 principal/session 纯模型": ["agorad/model/identity.py", "validate_bind"],
    "F318 独立 root principal 牌": ["session=None", "bootstrap_root", "rotate_root"],
    "F317 UoW 内 operation 权威复核": ["二次 get_operation 复核", "effect"],
    "F319 secret digest 目录": ["token_sha256[:16]", "解耦"],
    "F320 pointer 读取与消费分离": ["read_pointer", "consume_pointer"],
    "F321/F322 bind 活性＋摘要复核": ["探活", "摘要"],
    "F323/F324 identity HTTP/MCP 薄接入": ["http_v4.py", "agora_mcp_v4.py", "ERROR_MCP"],
}

# Bug 经验五条（根因与修复证据）→ P0 节内必含 F 号与根因要点
BUG_FACTS = ["F316", "F317", "F319", "F322", "F321/F323"]
BUG_KEYS = ["created_at_ms", "UoW 内二次查重", "store 版本与 secret 目录解耦",
            "锁内活性复核", "pointer 自证", "root bearer"]

# 知识页声称的代码落点 → 仓库里必须真实存在（防「仓内无真源」事实）
CODE_ANCHORS = [
    "agorad/api/errors.py", "agorad/api/envelope.py", "agorad/api/catalog.py",
    "agorad/model/identity.py", "agorad/application/operation.py",
    "agorad/application/identity.py", "agorad/access/credential_files_v4.py",
    "agorad/transport/http_v4.py", "agora_mcp_v4.py", "docs/api/v4-identity.md",
]


def _line_containing(text, needle):
    return next((ln for ln in text.splitlines() if needle in ln), None)


class TestP0KnowledgeF325(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.page = PAGE.read_text(encoding="utf-8")
        cls.index = INDEX.read_text(encoding="utf-8")
        cls.log = LOG.read_text(encoding="utf-8")
        start = cls.page.index(SECTION_TITLE)
        end = cls.page.find("\n## ", start + 1)
        cls.sec = cls.page[start:end if end != -1 else len(cls.page)]

    # —— 八组实现事实逐项在 P0 节 ——
    def test_eight_fact_lines(self):
        for anchor, keys in FACTS.items():
            line = _line_containing(self.sec, anchor)
            self.assertIsNotNone(line, f"P0 节缺事实行: {anchor}")
            for k in keys:
                self.assertIn(k, line, f"事实行 {anchor} 缺要点: {k}")

    def test_bug_fact_lines(self):
        for anchor in BUG_FACTS:
            self.assertIn(anchor, self.sec, f"P0 节缺根因/修复证据: {anchor}")
        for phrase in BUG_KEYS:
            self.assertIn(phrase, self.sec, f"P0 节缺根因要点: {phrase}")

    # —— 已实现 P0 与未接生产/后续规划的边界区分 ——
    def test_boundary_implemented_vs_not_in_production(self):
        title = _line_containing(self.sec, SECTION_TITLE)
        self.assertIn("已实现", title)
        self.assertIn("未接生产", title)
        self.assertIn("仅实现身份地基", self.sec)

    def test_followup_capabilities_not_claimed(self):
        line = _line_containing(self.sec, "task/plan/workflow")
        self.assertIsNotNone(line, "P0 节缺后续能力边界行")
        self.assertIn("未实现", line)

    def test_v3_unclosed_items_not_marked_fixed(self):
        # 本弧不收口 v3 历史未收口项：P0 节有明示；存量低优先清单保持未修标号
        self.assertIn("不由本弧收口", self.sec)
        line = _line_containing(self.page, "BOOT 双源：reinject BOOT 缺危险工具行")
        self.assertIsNotNone(line)
        self.assertNotIn("已修", line)

    # —— 知识页声称的代码落点真实存在（仓内可证） ——
    def test_code_anchors_exist(self):
        for rel in CODE_ANCHORS:
            self.assertTrue((REPO / rel).is_file(), f"知识页落点不存在: {rel}")
        errors = (REPO / "agorad/api/errors.py").read_text(encoding="utf-8")
        self.assertIn("ERROR_MCP", errors)
        ident = (REPO / "agorad/application/identity.py").read_text(encoding="utf-8")
        self.assertIn("token_sha256[:16]", ident)
        cred = (REPO / "agorad/access/credential_files_v4.py").read_text(encoding="utf-8")
        self.assertIn("def read_pointer", cred)
        self.assertIn("def consume_pointer", cred)

    # —— 索引与日志登记 ——
    def test_index_decision_line_and_module_row(self):
        line = _line_containing(self.index, "API v4 P0 身份地基")
        self.assertIsNotNone(line, "knowledge-index 缺 P0 决策行")
        self.assertIn("F313–F324", line)
        self.assertIn("未接生产", line)
        module = _line_containing(self.index, "| interface-surfaces |")
        self.assertIsNotNone(module)
        self.assertIn("F325", module, "interface-surfaces 模块行未更新 F325")

    def test_log_ingest_record(self):
        line = _line_containing(self.log, "F325")
        self.assertIsNotNone(line, "log.md 缺 F325 ingest 记录")
        self.assertIn("ingest", self.log)

    # —— F325.md 需求条目四节齐备 ——
    def test_req_entry_sections(self):
        self.assertTrue(REQ.is_file())
        req = REQ.read_text(encoding="utf-8")
        for section in ("来源", "方案", "边界", "验收"):
            self.assertIn(section, req, f"F325.md 缺节: {section}")


if __name__ == "__main__":
    unittest.main()
