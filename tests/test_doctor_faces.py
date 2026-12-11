"""Req: F287 doctor 两读投影生产接线——verify_hygiene_findings 恒空修复。

断言清单（任务页 ag-d850f2）：a 真实夹具（verify 含绝对路径 cd）两面
（legacy /doctor 与 /v3/doctor）均报 ABSOLUTE_CD 且 tid 对得上；b 无卫生
问题任务该键仍 []（不误报）。夹具复用 test_v3_server._Base（test_v3_
coord_staff_board 同款 import）。
"""
from tests.test_v3_server import _Base


class TestDoctorVerifyHygiene(_Base):
    def test_absolute_cd_reported_on_both_faces(self):  # Req: F287 断言a
        tid = self.mk(verify="cd /tmp/x && true")
        for path in ("doctor", "v3/doctor"):
            with self.subTest(face=path):
                s, b = self.call(path, {}, self.root)
                self.assertEqual(s, 200, b)
                fs = b["verify_hygiene_findings"]
                self.assertTrue(fs, f"{path}: findings 恒空")
                self.assertEqual(fs[0]["tid"], tid)
                self.assertEqual(fs[0]["code"], "ABSOLUTE_CD")

    def test_clean_tasks_report_empty(self):  # Req: F287 断言b
        self.mk(verify="true")
        for path in ("doctor", "v3/doctor"):
            with self.subTest(face=path):
                s, b = self.call(path, {}, self.root)
                self.assertEqual(s, 200, b)
                self.assertEqual(b["verify_hygiene_findings"], [])

    def test_v3_face_has_overdue_timers_legacy_not(self):  # Req: F287 边界
        """timers_overdue 只挂 /v3 面（legacy 形状钉死不加键）。"""
        self.mk()
        _, lb = self.call("doctor", {}, self.root)
        self.assertNotIn("timers_overdue", lb)
        _, vb = self.call("v3/doctor", {}, self.root)
        self.assertIn("timers_overdue", vb)
