"""失控类别单源互锁（Req: F269）——board_tui 是不 import agorad 的
独立命令，字面量保留；此处用测试把 _KINDS 钉死到 DeliveryPolicy.ESCALATES。"""
import unittest

import agorad.domain as domain
import agorad.healthsvc as healthsvc
import board_tui


class TestEscalateKindsInterlock(unittest.TestCase):  # Req: F269
    def test_board_tui_kinds_equals_delivery_escalates(self):
        self.assertEqual(board_tui._KINDS, domain.DeliveryPolicy.ESCALATES)

    def test_gatefiles_dead_member_removed(self):
        self.assertNotIn("gatefiles", domain.DeliveryPolicy.ESCALATES)

    def test_health_quiet_equals_domain_quiet(self):
        self.assertEqual(healthsvc.QUIET_ESCALATES,
                         domain.DeliveryPolicy.QUIET_ESCALATES)


if __name__ == "__main__":
    unittest.main()
