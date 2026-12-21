"""闭合断言：v3 路由声明化（ag-74050d，t2route ②第2步）。

恰三断言（三性钉子）：
(a) do_POST 正名分发集恰＝CATALOG 名集−{sleep}（_TOOL_HANDLERS 键集闭合，
    sleep 壳层本地工具；pre_row 特例恰 task_create；处理器恰 21 个互异——
    正交性：一动作一处理器）；
(b) LEGACY_ROUTES 恰＝CATALOG−{sleep}∪LEGACY_TO_V3（ag-ce91e2 阶段 1
    裸面收编正名全集——公式漂移即红，随 CATALOG 数据驱动扩）；
(c) tools/list 面恰＝21 服务端正名＋sleep（22 件口径；⑧ 旧名退役零广告
    ——legacy HTTP 裸路径不受影响）。
"""
import unittest

from agorad.adapter import LEGACY_ROUTES
from agorad.contracts import CATALOG, LEGACY_TO_V3
from agorad.serverv3 import _TOOL_HANDLERS, v3_mcp_tools

class TestApiClosure(unittest.TestCase):
    def test_a_dispatch_set_closed_to_catalog(self):
        routes = _TOOL_HANDLERS
        self.assertEqual(set(routes), set(CATALOG) - {"sleep"})  # (a) 恰 N
        self.assertEqual(  # pre_row 特例恰一：task_create 建任务先于公共前置
            [n for n, (pre, _) in routes.items() if pre], ["task_create"])
        handlers = [fn for _, fn in routes.values()]
        self.assertEqual(len(set(handlers)), 21)  # 正交：恰 21 个互异处理器

    def test_b_legacy_routes_union_pinned(self):
        self.assertEqual(set(LEGACY_ROUTES),
                         (set(CATALOG) - {"sleep"}) | set(LEGACY_TO_V3))

    def test_c_tools_list_surface_22(self):
        names = [t["name"] for t in v3_mcp_tools()]
        self.assertEqual(len(names), 22)  # 恰 22 件
        self.assertEqual(set(names), set(CATALOG))
        self.assertEqual(  # 服务端正名恰 21（sleep 壳层本地；⑧ 旧名零广告）
            len([n for n in names if n != "sleep"]), 21)


if __name__ == "__main__":
    unittest.main()
