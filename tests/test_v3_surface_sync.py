"""四面同源锁（F307 regress 承接单 ag-dba48c）：CATALOG↔tools/list↔HTTP
分发表↔CLI 动词名——②路由声明化（c4ea301）⑧MCP 别名退役（905bd7d）变更
面的防漂移钉。各面消费真实输出比对（不复述常量）：动作集/描述/enum 逐项
一致，tools/list 口径恰 22 件。CLI 为零依赖薄代理无 enum/描述手抄面（二
审 W5 实核），只锁「动词名↔路由名对应」不锁描述。
"""
import argparse
import importlib.machinery
import importlib.util
import unittest
from pathlib import Path

from agorad.adapter import LEGACY_ROUTES
from agorad.contracts import CATALOG, LEGACY_TO_V3
from agorad.serverv3 import _TOOL_HANDLERS, v3_mcp_tools

ROOT = Path(__file__).resolve().parent.parent
_loader = importlib.machinery.SourceFileLoader("agora_cli_sync",
                                               str(ROOT / "agora"))
agora = importlib.util.module_from_spec(
    importlib.util.spec_from_loader("agora_cli_sync", _loader))
_loader.exec_module(agora)  # extensionless CLI 直载（test_agora_wait 先例）

# legacy POST 面无 v3 正名的特批四件（本集为测试侧复述，锁是单侧 assertIn
# ——生产侧元组漂移由 nudge/alarm/cred 功能测试兜底，非双侧全等先例）
_LEGACY_EXTRA = {"task_nudge", "task_alarm", "root_rotate", "cred_revoke"}

# CLI 动词→路由名对应（锁本体：动词名消费 _parser() 真实输出对账，路由名
# 逐一对服务面在案性判定；描述/enum 不锁——W5）
_CLI_ROUTES = {
    "dispatch": ("task_dispatch", "board"),  # 派发一跳＋wait 轮询
    "watch": ("board",),
    "status": ("board", "doctor"),
    "cancel": ("task_cancel",),
    "reverify": ("reverify",),
    "enforce": ("enforce",),
    "rotate-root": ("root_rotate",),
    "revoke": ("cred_revoke",),
    "apply": ("v3/task_create", "v3/board"),
    "briefing": ("v3/board", "v3/doctor"),
}
_ORCH_ROUTES = {  # orch 族在线子命令（lint 纯离线）
    "new": ("v3/wiki_read", "v3/wiki_write"),
    "relate": ("v3/wiki_read", "v3/wiki_write"),
    "bind": ("v3/board", "v3/wiki_read", "v3/wiki_write"),
    "note": ("v3/wiki_read", "v3/wiki_write"),
    "plan": ("v3/wiki_read", "v3/board", "v3/doctor"),
    "review": ("v3/wiki_read", "v3/wiki_write", "v3/board", "v3/doctor"),
}
_TOP_OFFLINE = {"export", "backup", "switch", "rollback", "ledger"}


def _subs(parser):
    """argparse 子命令 choices（动词名真实输出消费）。"""
    sp = next(a for a in parser._actions
              if isinstance(a, argparse._SubParsersAction))
    return sp.choices


def _enums_of(schema):
    """schema 侧 enum 值域集（递归 nested properties——task_create 面）。"""
    out = set()
    for p in schema["properties"].values():
        if "enum" in p:
            out.add(tuple(p["enum"]))
        if "properties" in p:
            out |= _enums_of(p)
    return out


class TestSurfaceSync(unittest.TestCase):
    """面一 CATALOG ↔ 面二 tools/list ↔ 面三 HTTP 分发表（/v3＋legacy）。"""

    def test_action_sets_sync(self):
        tools = v3_mcp_tools()
        names = [t["name"] for t in tools]
        self.assertEqual(names, sorted(CATALOG))  # 面二＝面一（⑧ 旧名零广告）
        self.assertEqual(len(names), 22)  # 口径恰 22＝21 服务端＋sleep
        self.assertEqual(set(_TOOL_HANDLERS),  # 面三 /v3 表＝面一−{sleep}
                         set(CATALOG) - {"sleep"})
        legacy_canon = {LEGACY_TO_V3.get(r, r) for r in LEGACY_ROUTES}
        self.assertLessEqual(  # 面三 legacy 裸路径正名投影 ⊆ 面一
            legacy_canon, set(CATALOG) - {"sleep"})

    def test_desc_sync(self):
        self.assertEqual(  # 面二描述逐项＝面一 ToolSpec.desc
            {t["name"]: t["description"] for t in v3_mcp_tools()},
            {n: s.desc for n, s in CATALOG.items()})

    def test_enum_required_sync(self):
        for t in v3_mcp_tools():
            spec = CATALOG[t["name"]]
            schema = t["inputSchema"]
            self.assertEqual(sorted(schema["required"]),
                             sorted(spec.required), t["name"])
            if t["name"] == "task_create":  # nested DTO：enum 值域同源
                self.assertEqual(_enums_of(schema),
                                 set(spec.enums.values()), t["name"])
                continue
            props = schema["properties"]
            self.assertEqual(set(props), set(spec.request), t["name"])
            for f, enum in spec.enums.items():
                self.assertEqual(props[f]["enum"], list(enum),
                                 (t["name"], f))
            self.assertEqual(  # 面二手抄多出的 enum 即红
                {f for f in props if "enum" in props[f]},
                set(spec.enums), t["name"])


class TestCliVerbRouteSync(unittest.TestCase):
    """面四 CLI（W5：零依赖薄代理）——动词名↔路由名对应。"""

    def test_cli_verbs_map_live_routes(self):
        top = _subs(agora._parser())
        self.assertEqual(set(top),
                         set(_CLI_ROUTES) | _TOP_OFFLINE | {"orch"})
        self.assertEqual(set(_subs(top["orch"])),
                         set(_ORCH_ROUTES) | {"lint"})
        for routes in (*_CLI_ROUTES.values(), *_ORCH_ROUTES.values()):
            for r in routes:
                if r.startswith("v3/"):
                    self.assertIn(r[3:],  # /v3 面＝CATALOG 正名
                                  set(CATALOG) - {"sleep"}, r)
                else:
                    self.assertIn(r,  # legacy 裸路径面
                                  set(LEGACY_ROUTES) | _LEGACY_EXTRA, r)


if __name__ == "__main__":
    unittest.main()
