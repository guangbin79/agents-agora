"""agorad 生命周期只追加记录（ag-2c7555）：lifecycle.log started/dead 行；
fixture＝临时 AGORA_HOME 起 agorad 子进程（死 OC URL 不挡 ready）。"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _boot(home):
    env = {k: v for k, v in os.environ.items()
           if k not in ("AGORA_PORT", "AGORA_OC_URL", "AGORA_OC_PASSWORD")}
    env.update(AGORA_HOME=str(home), AGORA_OC_URL="http://127.0.0.1:9", AGORA_PORT="0", PYTHONDONTWRITEBYTECODE="1")
    return subprocess.Popen([sys.executable, str(ROOT / "agorad" / "main.py")],
                            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True)


def _wait_until(pred, timeout=30.0):
    for _ in range(int(timeout * 10)):
        try:
            if pred():
                return True
        except OSError:  # 缺文件/半行：续轮询
            pass
        time.sleep(0.1)
    return False


def _term(p):
    if p.poll() is None:
        os.killpg(os.getpgid(p.pid), signal.SIGTERM)
        p.wait(timeout=30)


class TestLifecycleLog(unittest.TestCase):
    def test_started_sigterm_dead_and_append_only(self):  # 起止再起三段合一
        home = Path(tempfile.mkdtemp(prefix="agora-lifecycle-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        log = home / ".agora" / "lifecycle.log"
        started = lambda: [l for l in log.read_text(encoding="utf-8").splitlines() if l.endswith("| started")]
        p1 = _boot(home)
        self.addCleanup(_term, p1)
        self.assertTrue(_wait_until(started), "缺 lifecycle.log")
        self.assertIn(f"pid={p1.pid} | port=", started()[0])
        _term(p1)
        self.assertTrue(_wait_until(lambda: log.is_file() and "dead reason=SIGTERM" in log.read_text(encoding="utf-8")), "缺 dead 行")
        p2 = _boot(home)  # 二次启动：追加不截断（恰两条 started）
        self.addCleanup(_term, p2)
        self.assertTrue(_wait_until(lambda: len(started()) == 2), "缺第二条 started")


if __name__ == "__main__": unittest.main()
