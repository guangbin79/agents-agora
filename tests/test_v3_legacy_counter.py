"""Req: ⑧ HTTP 观察窗（ag-3b2cd4）——legacy 路由命中计数（stack 内存态，
重启清零）＋/v3/doctor 条件键投影（有计数才投影）＋lifecycle_log 结构化
行；legacy 响应形状钉死零变化（F145 同款，/v3 专挂）。夹具复用
test_v3_server._Base（test_doctor_faces 同款 import）。
"""
import threading

from agorad import serverv3
from tests.test_v3_server import GOLDEN, _Base


class TestLegacyCounter(_Base):
    def test_hit_counts_accumulate_on_v3_doctor(self):  # 断言: 计数正确性
        self.call("board", {}, self.root)  # 命中路由一
        self.call("marks", {}, self.root)  # 命中路由二
        _, vb = self.call("v3/doctor", {}, self.root)  # /v3 读面零计数
        self.assertEqual(vb["legacy_route_hits"], {"board": 1, "marks": 1})
        self.call("board", {}, self.root)
        _, vb = self.call("v3/doctor", {}, self.root)
        self.assertEqual(vb["legacy_route_hits"], {"board": 2, "marks": 1})

    def test_no_hits_no_projection(self):  # 断言: doctor 条件键（有计数才投影）
        _, vb = self.call("v3/doctor", {}, self.root)
        self.assertNotIn("legacy_route_hits", vb)

    def test_legacy_shape_pinned_and_log_line(self):  # 断言: 响应字节零变化
        self.call("board", {}, self.root)
        _, lb = self.call("doctor", {}, self.root)  # legacy 有计数仍零新键
        keys = (set(lb) - set(GOLDEN["doctor"]["base_keys"])
                - set(GOLDEN["doctor"]["models_keys"]))
        self.assertEqual(keys, {"view_lag"})  # F218 键差恒 view_lag
        s, b = self.call("board", {}, self.root)
        self.assertEqual((s, set(b)), (200, {"buckets", "chain", "forest"}))
        log = (self.home.path / ".agora" / "lifecycle.log").read_text("utf-8")
        self.assertIn("legacy_hit route=board role=root", log)

    def test_retired_old_name_counts_on_legacy_face(self):  # ag-dba48c 补锚：
        s, _ = self.call("reverify", {"task": "ag-nope"},  # ⑧ 旧名裸路径仍
                         self.root)  # 属 legacy 面——任务未知拒但计数已埋
        self.assertEqual(s, 404)
        _, vb = self.call("v3/doctor", {}, self.root)
        self.assertEqual(vb["legacy_route_hits"], {"reverify": 1})

    def test_restart_clears_counts(self):  # ag-dba48c 补锚：计数＝stack 内存态
        self.call("board", {}, self.root)  # 旧 stack 计一次
        self.server.shutdown()
        self.server.server_close()
        self.stack.close()
        self.stack = self._stack()  # 同 home 重开＝新观察窗
        self.server = serverv3.make_server_v3(self.stack)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()
        # 根牌已持久化不重签（compose.start 只在缺席时签发）——token_for
        # 取回旧牌；root_token 属性恒 None，误用即 401 空真（评审 B-1 修）
        self.root = self.stack.auth.token_for("root")
        s, vb = self.call("v3/doctor", {}, self.root)
        self.assertEqual(s, 200, vb)  # 先钉到达——防对错误体空真（同上）
        self.assertNotIn("legacy_route_hits", vb)  # 重启清零
