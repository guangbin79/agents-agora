"""Req: F423 — 枚举字段报错说出可选值＋request_schema 带同源 enum。

13 处枚举门逐处一条 names_valid_values 测试：经公开 HTTP 入口带非法值
调用，断言报错文本句末「可选: 」段恰含该字段全部合法值（顺序敏感全
等，逐成员在文本）；带上下文的（task channel 不接受 coord）按该通道
实际集合逐成员断言。catalog enum 与报错文本同源投影一并对账（view/
review mode 两字面量副本的漂移守卫在此）。"""
import itertools
import unittest

from agorad.model import Channel, MessageKind, TaskState
from agorad.model.approval import ApprovalState
from agorad.model.review import ReviewState
from agorad.model.timer import TimerState
from tests.v4.test_p3_operations_contract import _OpsHttpBase

CHANNEL = [c.value for c in Channel]
KINDS = [k.value for k in MessageKind]
TASK_STATES = [s.value for s in TaskState]
APPROVAL_STATES = [s.value for s in ApprovalState]
TIMER_STATES = [s.value for s in TimerState]
REVIEW_STATES = [s.value for s in ReviewState]
VIEWS = ["summary", "detail", "board", "diagnostic", "marks"]  # task._VIEWS
MODES = ["verify_only", "opencode", "command", "attestation"]  # review._MODES
REL_TYPES = ["after", "serial", "independent"]  # plan._REL_KEYS 序
HEAD = "a" * 40
BASE = "b" * 40
_OP = itertools.count()  # operation_id 源（dict repr 含 ':' 恒拒）


def _opts(text):
    """报错句末「可选: a|b|c」括注 → 值列表。"""
    tail = text[text.rindex("可选: ") + len("可选: "):]
    return tail.rstrip("）)").split("|")


class TestNamesValidValues(_OpsHttpBase):
    def _invalid_message(self, resource, action, params, *,
                         code="invalid_argument"):
        _st, env = self._action(resource, action, params,
                                token=self.root_token,
                                operation_id=f"op-f423-{next(_OP)}")
        self.assertNotEqual(env.get("ok"), True, env)
        self.assertEqual(env["error"]["code"], code, env)
        return env["error"]["message"]

    def _catalog_enum(self, resource, action, prop):
        st, doc = self._call("GET", "/api/v4/catalog")
        self.assertEqual(st, 200)
        a = next(a for a in doc["actions"]
                 if (a["resource"], a["action"]) == (resource, action))
        return a["request_schema"]["properties"][prop]["enum"]

    # ---- message.create（mailbox.py :174/:184/:186）----

    def test_message_create_channel_names_valid_values(self):
        text = self._invalid_message(
            "message", "create",
            {"channel": "bogus", "kind": "note", "body": "b"})
        self.assertEqual(_opts(text), CHANNEL)
        self.assertEqual(self._catalog_enum("message", "create", "channel"),
                         CHANNEL)

    def test_message_create_kind_names_valid_values(self):
        text = self._invalid_message(
            "message", "create",
            {"channel": "task", "kind": "bogus", "body": "b"})
        self.assertEqual(_opts(text), KINDS)
        self.assertEqual(self._catalog_enum("message", "create", "kind"),
                         KINDS)

    def test_message_create_channel_kinds_names_valid_values(self):
        # task channel 拒 coord（enum 合法、通道不收）：按该通道实际集合
        text = self._invalid_message(
            "message", "create",
            {"channel": "task", "kind": "coord", "body": "b"},
            code="unauthorized")
        members = ["note", "question", "answer"]
        self.assertEqual(set(_opts(text)), set(members))
        for m in members:
            self.assertIn(m, text)

    # ---- message.list（mailbox.py :449）----

    def test_message_list_channel_names_valid_values(self):
        text = self._invalid_message("message", "list", {"channel": "bogus"})
        self.assertEqual(_opts(text), CHANNEL)
        self.assertEqual(self._catalog_enum("message", "list", "channel"),
                         CHANNEL)

    def test_message_list_kind_names_valid_values(self):
        text = self._invalid_message("message", "list", {"kind": "bogus"})
        self.assertEqual(_opts(text), KINDS)
        self.assertEqual(self._catalog_enum("message", "list", "kind"), KINDS)

    # ---- task.list（task.py view/state）----

    def test_task_list_view_names_valid_values(self):
        text = self._invalid_message("task", "list", {"view": "bogus"})
        self.assertEqual(_opts(text), VIEWS)
        self.assertEqual(self._catalog_enum("task", "list", "view"), VIEWS)

    def test_task_list_state_names_valid_values(self):
        text = self._invalid_message("task", "list", {"state": "bogus"})
        self.assertEqual(_opts(text), TASK_STATES)
        self.assertEqual(self._catalog_enum("task", "list", "state"),
                         TASK_STATES)

    # ---- approval.list / timer.list（各 state 过滤）----

    def test_approval_list_state_names_valid_values(self):
        text = self._invalid_message("approval", "list", {"state": "bogus"})
        self.assertEqual(_opts(text), APPROVAL_STATES)
        self.assertEqual(self._catalog_enum("approval", "list", "state"),
                         APPROVAL_STATES)

    def test_timer_list_state_names_valid_values(self):
        text = self._invalid_message("timer", "list", {"state": "bogus"})
        self.assertEqual(_opts(text), TIMER_STATES)
        self.assertEqual(self._catalog_enum("timer", "list", "state"),
                         TIMER_STATES)

    # ---- plan.create（relations item type，content 内嵌无 schema enum）----

    def test_plan_relations_type_names_valid_values(self):
        content = {"tasks": [
            {"label": "t1", "goal": "g1", "title": "T1", "execution": {},
             "verify": {}, "delivery": {}, "group": "grp"}],
            "goals": [], "relations": [{"type": "bogus"}],
            "regress": [], "notes": []}
        text = self._invalid_message("plan", "create", {"content": content})
        self.assertEqual(_opts(text), REL_TYPES)

    # ---- review.run / review.list（mode 与 list 过滤 mode/state）----

    def test_review_run_mode_names_valid_values(self):
        text = self._invalid_message(
            "review", "run",
            {"task_id": "ag-f423", "head_sha": HEAD, "base_sha": BASE,
             "expected_version": 1, "mode": "bogus"})
        self.assertEqual(_opts(text), MODES)
        self.assertEqual(self._catalog_enum("review", "run", "mode"), MODES)

    def test_review_list_mode_names_valid_values(self):
        text = self._invalid_message(
            "review", "list", {"task_id": "ag-f423", "mode": "bogus"})
        self.assertEqual(_opts(text), MODES)
        self.assertEqual(self._catalog_enum("review", "list", "mode"), MODES)

    def test_review_list_state_names_valid_values(self):
        text = self._invalid_message(
            "review", "list", {"task_id": "ag-f423", "state": "bogus"})
        self.assertEqual(_opts(text), REVIEW_STATES)
        self.assertEqual(self._catalog_enum("review", "list", "state"),
                         REVIEW_STATES)


if __name__ == "__main__":
    unittest.main()
