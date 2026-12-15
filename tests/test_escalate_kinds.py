"""失控类别单源互锁（Req: F269/F383）——v3 时代 board_tui._KINDS 与
DeliveryPolicy.ESCALATES 的互锁半边已退役（F383：board_tui 数据面切
client_v4，escalate 词表唯一 kind 由本单测试钉 TaskService.escalate 真
源）；healthsvc/domain 互锁原样保留。"""
import unittest

import agorad.domain as domain
import agorad.healthsvc as healthsvc


class TestEscalateKindsInterlock(unittest.TestCase):  # Req: F269
    def test_gatefiles_dead_member_removed(self):
        self.assertNotIn("gatefiles", domain.DeliveryPolicy.ESCALATES)

    def test_health_quiet_equals_domain_quiet(self):
        self.assertEqual(healthsvc.QUIET_ESCALATES,
                         domain.DeliveryPolicy.QUIET_ESCALATES)


if __name__ == "__main__":
    unittest.main()
