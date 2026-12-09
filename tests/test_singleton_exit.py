"""撞锁成功语义＋单元限流守卫（ag-b4db76：判例 108 遗留条收口）——双出生通道
（systemd unit 与插件 lift）拉起 daemon 撞 flock 单例时 return 0，Restart=on-failure
不再重派；单元模板带崩溃风暴刹车三行。"""
import fcntl
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agorad.main import main  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class TestSingletonExit(unittest.TestCase):
    def test_collision_returns_zero(self):  # A1：撞锁＝单例目标已达成＝成功语义
        home = Path(tempfile.mkdtemp())
        fd = os.open(home / "agorad.lock", os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # 预占＝模拟在跑实例
        try:
            err = io.StringIO()
            with mock.patch.dict(os.environ, {
                    "AGORA_HOME": str(home),
                    "AGORA_OC_URL": "http://127.0.0.1:1"}), \
                 mock.patch("sys.stderr", err):
                rc = main()
        finally:
            os.close(fd)  # 释放预占锁
        self.assertEqual(rc, 0)
        self.assertIn("已在运行", err.getvalue())  # stderr 报在语保留

    def test_unit_template_guards(self):  # A2：单元模板三行守卫（B 面刹车）＋节位断言
        text = (ROOT / "install.sh").read_text(encoding="utf-8")
        unit, service = text.split("\n[Service]\n", 1)  # 整行节标记＝heredoc 分界（注释内提法不算）
        for line in ("StartLimitIntervalSec=60", "StartLimitBurst=3"):
            self.assertIn(line, unit)  # A1：两键属 [Unit] 节，放 [Service] 被 systemd 忽略
        self.assertIn("Restart=on-failure", service)  # A2：Restart 留 [Service] 段


if __name__ == "__main__":
    unittest.main()
