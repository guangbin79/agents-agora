"""闭合断言：v3 路由声明化（ag-74050d，t2route ②第2步）。

恰三断言（三性钉子）：
(a) do_POST 正名分发集恰＝CATALOG 名集−{sleep}（_TOOL_HANDLERS 键集闭合，
    sleep 壳层本地工具；pre_row 特例恰 task_create；处理器恰 21 个互异——
    正交性：一动作一处理器）；
(b) LEGACY_ROUTES 恰＝LEGACY_TO_V3∪既有固定补集（集合字面从现网实取——
    adapter.py 字面漂移即红）；
(c) tools/list 面恰＝21 服务端正名＋sleep＋3 旧名（25 件口径）。
"""
import unittest

from agorad.adapter import LEGACY_ROUTES
from agorad.contracts import CATALOG, LEGACY_TO_V3
from agorad.serverv3 import _TOOL_HANDLERS, v3_mcp_tools

# (b) 固定补集——现网 adapter.LEGACY_ROUTES 除 LEGACY_TO_V3 外的 13 根路由
# （v2 httpd._TOOLS 16 根路由去掉 3 个旧名后的字面，逐字实取）
_LEGACY_FIXED = {
    "board", "marks", "doctor", "enforce", "repo_board", "task_cancel",
    "task_create", "task_deliver", "task_dispatch", "task_update",
    "task_wait", "wiki_read", "wiki_write"}


class TestApiClosure(unittest.TestCase):
    def test_a_dispatch_set_closed_to_catalog(self):
        routes = _TOOL_HANDLERS
        self.assertEqual(set(routes), set(CATALOG) - {"sleep"})  # (a) 恰 N
        self.assertEqual(  # pre_row 特例恰一：task_create 建任务先于公共前置
            [n for n, (pre, _) in routes.items() if pre], ["task_create"])
        handlers = [fn for _, fn in routes.values()]
        self.assertEqual(len(set(handlers)), 21)  # 正交：恰 21 个互异处理器

    def test_b_legacy_routes_union_pinned(self):
        self.assertEqual(set(LEGACY_ROUTES), set(LEGACY_TO_V3) | _LEGACY_FIXED)

    def test_c_tools_list_surface_25(self):
        names = [t["name"] for t in v3_mcp_tools()]
        self.assertEqual(len(names), 25)  # 恰 25 件
        self.assertEqual(set(names), set(CATALOG) | set(LEGACY_TO_V3))
        self.assertEqual(  # 服务端正名恰 21（sleep＋3 旧名为壳/兼容口径）
            len([n for n in names if n not in LEGACY_TO_V3 and n != "sleep"]),
            21)


if __name__ == "__main__":
    unittest.main()
