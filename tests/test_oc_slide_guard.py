"""F446 滑面守卫：显式配置的 opencode 服务鉴权失败时禁止静默滑宿主 serve。

Req: F446 — Oc._refresh 补 Oc.generation() 同款 URL 守卫：401 自愈时发现面
URL ≠ 本实例绑定点（显式 AGORA_OC_URL 部署）即不换面，抛 OcUnavailable
(status=401) 且消息点名 AGORA_OC_URL/AGORA_OC_PASSWORD；同 serve 密码轮换
（发现面 URL＝绑定点）的自愈保持存活。现场（ag-d60438 取证）：沙箱 daemon
漏传 AGORA_OC_PASSWORD → 沙箱 401 → _refresh 重读宿主 XDG_STATE_HOME
service.json → 连 URL 带凭据换面滑宿主共享 serve。
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from agorad.access.oc import Oc, OcUnavailable
from tests.stub_opencode import StubOpencode


class TestOcSlideGuard(unittest.TestCase):
    """错凭据 401 → 零宿主路由（不换面不重试不建会话）＋401 上抛点名牌。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state"
        (self.state / "opencode").mkdir(parents=True)
        self._saved_state = os.environ.get("XDG_STATE_HOME")
        os.environ["XDG_STATE_HOME"] = str(self.state)  # 发现面指向临时 service.json
        # 宿主 serve：service.json 发现面（自愈源）指向它——旧实现 401 即滑到这里
        self.host = StubOpencode()
        self.host.password = "hostpw"
        self.host.start()
        self._write_service(self.host.base_url, "hostpw")
        # 沙箱 serve：本实例显式绑定点；凭据错（daemon 漏传 AGORA_OC_PASSWORD 同族面）
        self.sandbox = StubOpencode()
        self.sandbox.password = "sandboxpw"
        self.sandbox.start()
        self.oc = Oc(self.sandbox.base_url, "wrongpw")

    def tearDown(self):
        for s in (self.sandbox, self.host):
            if s.httpd is not None:
                s.stop()
        if self._saved_state is None:
            os.environ.pop("XDG_STATE_HOME", None)
        else:
            os.environ["XDG_STATE_HOME"] = self._saved_state
        self.tmp.cleanup()

    def _write_service(self, url, password):
        (self.state / "opencode" / "service.json").write_text(
            json.dumps({"url": url, "password": password}))

    def test_wrong_creds_401_no_host_slide(self):  # Req: F446
        with self.assertRaises(OcUnavailable) as cm:
            self.oc.create("/e", "BOOT")  # 沙箱 401；旧实现此处滑宿主建会话
        self.assertEqual(cm.exception.status, 401)
        msg = str(cm.exception)
        self.assertTrue("AGORA_OC_URL" in msg or "AGORA_OC_PASSWORD" in msg, msg)
        self.assertEqual(self.host.sessions, {})  # 零宿主路由：不换面不重试
        self.assertEqual(self.sandbox.sessions, {})

    def test_wrong_creds_probe_401_no_host_slide(self):  # Req: F446
        with self.assertRaises(OcUnavailable) as cm:
            self.oc.probe()
        self.assertEqual(cm.exception.status, 401)
        self.assertEqual(self.host.sessions, {})

    def test_same_url_rotation_heal_survives_guard(self):  # Req: F446
        # 发现面 URL＝绑定点（同 serve 密码轮换）：守卫不得误杀既有自愈
        self.sandbox.password = "newpw"
        self._write_service(self.sandbox.base_url, "newpw")
        self.oc._swap(self.sandbox.base_url, "oldpw")  # 模拟轮换前旧面
        self.assertTrue(self.oc.probe())  # 401 → 同 URL 发现面换面 → 放行


if __name__ == "__main__":
    unittest.main()
