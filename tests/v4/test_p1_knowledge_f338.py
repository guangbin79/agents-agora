"""P1 task/mailbox 知识沉淀机械断言（Req: F338，ag-5529c6）。

逐项检查 F326–F337 实现事实在知识页存在，且页面明确区分
「已实现 P1」与「未接生产/未实现（plan/workflow/P2+）」、不把 v3
历史未收口项标成已修；P0 边界行同步修正；代码落点以文件/符号存在性
互锁，防知识页写进仓内无真源的事实。先写本测试（红）再更新知识页
（绿）；验收命令见 docs/reqs/entries/F338.md。
"""
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / "docs/agents/knowledge/modules/interface-surfaces.md"
INDEX = REPO / "docs/agents/knowledge/knowledge-index.md"
LOG = REPO / "docs/agents/knowledge/log.md"
REQ = REPO / "docs/reqs/entries/F338.md"

SECTION_TITLE = "## API v4 P1 task/mailbox"
P0_TITLE = "## API v4 P0 身份地基"

# task 实现事实（F326–F332）→ P1 节内逐行锚点：行首 F 号短语＋行内要点子串
TASK_FACTS = {
    "F326 纯 task 域模型": ["agorad/model", "transition_task"],
    "F327 task 全版本快照存储": ["objects/v4-tasks", "全版本驻留",
                                 "task_v4_versions"],
    "F328 TaskService 创建/读取/更新/内部派发": ["OperationService", "CAS",
                                                 "create_operation_id"],
    "F329 update 与创建面同校验": ["_norm_execution_values", "单源"],
    "F330 显式 start/cancel": ["assignee worker", "cancel_state=queued"],
    "F331 统一 TaskProjection 与 history/diff": ["task_projection.py",
                                                 "redact", "零 operation"],
    "F332 task HTTP 8 动作": ["TaskHttpV4", "dispatch 不入", "v4-task.md"],
}

# mailbox 实现事实（F333–F337）→ P1 节内逐行锚点＋要点子串
MAIL_FACTS = {
    "F333 全局 sequence": ["objects/v4-messages", "全局递增", "cursor"],
    "F334 四通道 ACL": ["链边", "同 group", "system channel", "伪造"],
    "F335 纯 pull／单调 ack": ["只读投影", "execute", "reentered=True"],
    "F336 独立墓碑保留族": ["objects/v4-message-tombstones", "30天", "200",
                            "task/direct/system 永不过期"],
    "F337 P1B 跨层契约与 mailbox 文档": ["v4-mailbox.md", "23 动作"],
}

# HTTP/MCP 叠加与文档分流 → P1 节内专行
STACK_KEYS = ["IdentityHttpV4", "TaskHttpV4", "MessageHttpV4",
              "catalog 单源生成"]

# 根因证据四条（Bug 经验）→ P1 节内必含 F 号与根因要点
ROOT_CAUSE_KEYS = {
    "F329": ["创建/更新共用单源"],
    "F328": ["create_operation_id", "UoW"],
    "F335": ["execute", "reentered=True"],
    "F336": ["独立族", "store", "application"],
}

# 知识页声称的代码落点 → 仓库里必须真实存在（防「仓内无真源」事实）
CODE_ANCHORS = [
    "agorad/model/__init__.py", "agorad/model/task.py",
    "agorad/application/task.py", "agorad/application/task_projection.py",
    "agorad/application/mailbox.py", "agorad/application/operation.py",
    "agorad/gitstore.py", "agorad/transport/http_v4.py",
    "agora_mcp_v4.py", "agorad/api/catalog.py",
    "docs/api/v4-identity.md", "docs/api/v4-task.md",
    "docs/api/v4-mailbox.md",
]


def _line_containing(text, needle):
    return next((ln for ln in text.splitlines() if needle in ln), None)


class TestP1KnowledgeF338(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.page = PAGE.read_text(encoding="utf-8")
        cls.index = INDEX.read_text(encoding="utf-8")
        cls.log = LOG.read_text(encoding="utf-8")
        start = cls.page.index(SECTION_TITLE)
        end = cls.page.find("\n## ", start + 1)
        cls.sec = cls.page[start:end if end != -1 else len(cls.page)]
        p0 = cls.page.index(P0_TITLE)
        cls.p0_sec = cls.page[p0:start]

    # —— task 实现事实逐项在 P1 节 ——
    def test_task_fact_lines(self):
        for anchor, keys in TASK_FACTS.items():
            line = _line_containing(self.sec, anchor)
            self.assertIsNotNone(line, f"P1 节缺事实行: {anchor}")
            for k in keys:
                self.assertIn(k, line, f"事实行 {anchor} 缺要点: {k}")

    # —— mailbox 实现事实逐项在 P1 节 ——
    def test_mail_fact_lines(self):
        for anchor, keys in MAIL_FACTS.items():
            line = _line_containing(self.sec, anchor)
            self.assertIsNotNone(line, f"P1 节缺事实行: {anchor}")
            for k in keys:
                self.assertIn(k, line, f"事实行 {anchor} 缺要点: {k}")

    def test_http_stack_line(self):
        line = _line_containing(self.sec, "单链继承")
        self.assertIsNotNone(line, "P1 节缺 HTTP/MCP 叠加与文档分流行")
        for k in STACK_KEYS:
            self.assertIn(k, line, f"叠加分流行缺要点: {k}")

    # —— 根因证据四条 ——
    def test_root_cause_keys(self):
        for anchor, keys in ROOT_CAUSE_KEYS.items():
            self.assertIn(anchor, self.sec, f"P1 节缺根因证据: {anchor}")
            for k in keys:
                self.assertIn(k, self.sec, f"根因 {anchor} 缺要点: {k}")

    # —— 已实现 P1 与未接生产/未实现的边界区分 ——
    def test_boundary_implemented_vs_not_in_production(self):
        title = _line_containing(self.sec, SECTION_TITLE)
        self.assertIn("已实现", title)
        self.assertIn("未接生产", title)
        self.assertIn("P0/P1 均未接生产", self.sec)

    def test_followup_capabilities_not_claimed(self):
        line = _line_containing(self.sec, "plan/workflow")
        self.assertIsNotNone(line, "P1 节缺后续能力边界行")
        self.assertIn("已实现", line)
        self.assertIn("plan/workflow/P2+", line)
        self.assertIn("未实现", line)

    def test_v3_unclosed_items_not_marked_fixed(self):
        # 本弧不收口 v3 历史未收口项：P1 节有明示；存量未修标号保持原样
        self.assertIn("不由本弧收口", self.sec)
        line = _line_containing(self.page, "名册修改没有工具或 CLI 面")
        self.assertIsNotNone(line)
        self.assertNotIn("已修", line)

    # —— P0 边界行同步修正（task 已由 P1 实现） ——
    def test_p0_boundary_line_updated(self):
        line = _line_containing(self.p0_sec, "task/plan/workflow")
        self.assertIsNotNone(line, "P0 节缺后续能力边界行")
        self.assertIn("P0 时点均未实现", line)
        self.assertIn("task 已由 P1 实现", line)
        self.assertIn("仍未接生产", line)
        self.assertIn("plan/workflow 至今未实现", line)

    # —— 知识页声称的代码落点真实存在（仓内可证） ——
    def test_code_anchors_exist(self):
        for rel in CODE_ANCHORS:
            self.assertTrue((REPO / rel).is_file(), f"知识页落点不存在: {rel}")
        gitstore = (REPO / "agorad/gitstore.py").read_text(encoding="utf-8")
        for needle in ("objects/v4-tasks/", "objects/v4-messages/",
                       "objects/v4-message-tombstones/", '"v4_message"',
                       "def task_v4_versions", "def task_v4_at_version",
                       "def put_message_tombstone_v4"):
            self.assertIn(needle, gitstore, f"gitstore 缺锚点: {needle}")
        http = (REPO / "agorad/transport/http_v4.py").read_text(
            encoding="utf-8")
        self.assertIn("class TaskHttpV4(IdentityHttpV4):", http)
        self.assertIn("class MessageHttpV4(TaskHttpV4):", http)
        mbox = (REPO / "agorad/application/mailbox.py").read_text(
            encoding="utf-8")
        for needle in ("_RETENTION_KEEP = 200", "_RETENTION_MS",
                       "_RETENTION_CHANNELS", "def maintain_retention",
                       "def pull", "def ack"):
            self.assertIn(needle, mbox, f"mailbox.py 缺锚点: {needle}")
        # catalog 合流恰 23 动作（identity 10＋task 8＋message 5）
        import agorad.transport.http_v4 as http_v4
        total = (len(http_v4._SPECS) + len(http_v4._TASK_SPECS)
                 + len(http_v4._MESSAGE_SPECS))
        self.assertEqual(total, 23)

    # —— 索引与日志登记 ——
    def test_index_decision_lines_and_module_row(self):
        p1 = _line_containing(self.index, "API v4 P1 task/mailbox")
        self.assertIsNotNone(p1, "knowledge-index 缺 P1 决策行")
        self.assertIn("F326–F337", p1)
        self.assertIn("未接生产", p1)
        p0 = _line_containing(self.index, "API v4 P0 身份地基")
        self.assertIsNotNone(p0, "knowledge-index 缺 P0 决策行")
        self.assertIn("F313–F324", p0)
        self.assertIn("未接生产", p0)
        self.assertIn("task 已由 P1 实现", p0)
        self.assertIn("plan/workflow 至今未实现", p0)
        module = _line_containing(self.index, "| interface-surfaces |")
        self.assertIsNotNone(module)
        self.assertIn("F325", module, "interface-surfaces 模块行丢失 F325")
        self.assertIn("F338", module, "interface-surfaces 模块行未更新 F338")

    def test_log_ingest_record(self):
        line = _line_containing(self.log, "F338")
        self.assertIsNotNone(line, "log.md 缺 F338 ingest 记录")
        self.assertIn("ingest", line)

    # —— F338.md 需求条目五节齐备 ——
    def test_req_entry_sections(self):
        self.assertTrue(REQ.is_file())
        req = REQ.read_text(encoding="utf-8")
        for section in ("来源", "方案", "边界", "断言", "验收"):
            self.assertIn(section, req, f"F338.md 缺节: {section}")


if __name__ == "__main__":
    unittest.main()
