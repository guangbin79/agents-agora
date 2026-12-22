"""Req: F454 — 干净夹具全生命周期 harness 的源级锁测试（v4 F416 范本平移 v3 面）。

只断言 harness 文件（tests/release/clean_env.sh＋clean_env_verify.py）里的
文本：响亮探针、夹具净化清单、GLM/bun/docker/systemctl 写触点缺席、构建
命令形状、verify_only 公共面步骤、升级与卸载腿、真机哨兵、归档脱敏。绝不
导入或执行 harness——真实执行只经 ``bash tests/release/clean_env.sh``（每次
全量 pytest 都会收集本文件，故零 IO 副作用，纯文本）。
"""
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SH = REPO / "tests" / "release" / "clean_env.sh"
PY = REPO / "tests" / "release" / "clean_env_verify.py"


def _texts(self):
    return (SH.read_text(encoding="utf-8"), PY.read_text(encoding="utf-8"))


class HarnessFilesExistTest(unittest.TestCase):
    """判别字面量（正向门）：两文件存在＋卸载确认变量在位。"""

    def test_files_exist(self):
        self.assertTrue(SH.is_file(), "缺 tests/release/clean_env.sh")
        self.assertTrue(PY.is_file(), "缺 tests/release/clean_env_verify.py")

    def test_uninstall_confirm_literal(self):  # Req: F415 闸下传
        sh, _ = _texts(self)
        self.assertIn("AGORA_UNINSTALL_CONFIRM", sh)
        self.assertIn('realpath "$AGORA_HOME"', sh)


class LoudProbeTest(unittest.TestCase):
    """契约 1：能力探针先行，缺件 exit 1＋确切安装命令，不静默跳过。"""

    def test_probe_missing_exit1(self):
        sh, _ = _texts(self)
        self.assertIn("ensurepip --version", sh)
        for tool in ("pipx", "opencode", "git"):
            self.assertIn(f"probe_need {tool}", sh)  # 探针逐件点名
        self.assertIn("exit 1", sh)
        self.assertIn("UNVERIFIED", sh)


class FixtureSanitizeTest(unittest.TestCase):
    """契约 4：夹具净化清单——HOME/XDG/PIPX/GIT 全指夹具，AGORA 毒变量拔净。"""

    def test_env_redirect(self):
        sh, _ = _texts(self)
        for frag in (
            'HOME="$FIX/home"', 'AGORA_HOME="$FIX/agora"',
            'XDG_STATE_HOME="$FIX/home/.local/state"',
            "PIPX_HOME=", "PIPX_BIN_DIR=",
            "GIT_CONFIG_GLOBAL=", "GIT_CONFIG_SYSTEM=",
        ):
            self.assertIn(frag, sh, frag)

    def test_env_unset_poison(self):
        sh, _ = _texts(self)
        for var in ("AGORA_OC_URL", "AGORA_OC_PASSWORD", "AGORA_PORT",
                    "AGORAD_URL", "AGORAD_SCRIPT", "AGORA_PKG_ROOT",
                    "AGORA_AGORAD_SRC", "PIPX_HOME", "PIPX_BIN_DIR"):
            self.assertRegex(sh, rf"unset [^\n]*\b{var}\b")

    def test_path_whitelist_no_docker_bun_systemd(self):
        sh, py = _texts(self)
        self.assertIn("command -v docker", sh)
        self.assertIn("command -v bun", sh)
        for verb in ("stop", "start", "restart", "enable", "disable",
                     "daemon-reload"):
            self.assertNotIn(f"systemctl --user {verb}", sh, verb)
            self.assertNotIn(f"systemctl --user {verb}", py, verb)


class NoForbiddenTouchTest(unittest.TestCase):
    """零 GLM/容器化/打包器触点；唯一 systemctl 面＝shim＋只读哨兵。
    守卫行（command -v 探测）本身不算触点——它证明的是禁入物缺席。"""

    def test_no_forbidden_touch(self):
        for text in _texts(self):
            self.assertNotIn("GLM", text)
            self.assertNotRegex(text, r"docker (run|exec|compose|build)")
            self.assertNotRegex(text, r"\bbun (install|run|x|exec|create)")

    def test_fake_systemctl_shim_in_place(self):
        sh, _ = _texts(self)
        self.assertIn('"$SHIM/systemctl"', sh)  # shim 目录挂 PATH 首
        self.assertIn("enable --now agorad.path", sh)  # 假触发拉起（零真总线）


class BuildShapeTest(unittest.TestCase):
    """契约 2：专用 venv 构建命令形状（--without-pip→pip --python→no-isolation）。"""

    def test_build_commands(self):
        sh, py = _texts(self)
        self.assertIn("venv --without-pip", sh)
        self.assertIn('pip --python "$BV/bin/python" install build', sh)
        self.assertIn('"setuptools>=77"', sh)
        self.assertIn("-m build --wheel --no-isolation", sh)
        self.assertIn("RECORD", py)


class VerifyOnlyPublicFaceTest(unittest.TestCase):
    """契约 5/6：桩接 OpenCode（AGORA_OC_URL 不设，发现走夹具 XDG）；
    任务链走已装公共面壳（root 牌只经 stdin _token，不上 argv）。"""

    def test_stub_and_discovery_seed(self):
        sh, py = _texts(self)
        self.assertIn("tests/stub_opencode.py", sh)
        self.assertIn("opencode/service.json", sh)
        # daemon 的 oc 发现走 service.json（AGORA_OC_URL 只以 unset/env -u 形出现）
        for text in (sh, py):
            self.assertNotRegex(text, r'AGORA_OC_URL=[^-"]')

    def test_worker_path_steps(self):
        _, py = _texts(self)
        for frag in ("task_create", "task_dispatch", "message_post",
                     '"kind": "done"', "root.token", "credentials",
                     "_token", "gate-artifacts"):
            self.assertIn(frag, py, frag)


class V3FaceLockTest(unittest.TestCase):
    """v3 形态锁：8 键判据单源（installer）＋payload v3 形（serverv3.py 在位）。"""

    def test_v3_judge_single_source(self):
        _, py = _texts(self)
        self.assertIn("is_v3_service_json", py)  # F452 判据单源复用
        self.assertIn("serverv3.py", py)  # v3 载荷形（异版拒装判据同源）

    def test_service_json_v3_keys(self):
        sh, py = _texts(self)
        self.assertIn("api_version", sh)
        self.assertIn("api_version", py)


class CatalogContractTest(unittest.TestCase):
    """契约 7：已装壳 tools/list 集合 == 已装 agorad.contracts CATALOG＋sleep。"""

    def test_catalog_vs_tools_list(self):
        _, py = _texts(self)
        self.assertIn("/tools", py)
        self.assertIn("tools/list", py)
        self.assertIn("CATALOG", py)


class UpgradeLegTest(unittest.TestCase):
    """契约 8：pipx install --force＋载荷副本刷新＋杀旧 daemon＋冷启动拉起。"""

    def test_force_reinstall_and_cold_start(self):
        sh, py = _texts(self)
        self.assertIn("install --force", sh)
        self.assertIn("site-packages", py)
        self.assertIn("serverInfo", py)
        self.assertIn("agora_mcp.py", py)  # repo 仓壳泄漏扫描判据
        self.assertIn("PAYLOAD_VERSION", py)  # pkg 模式不写指纹


class UninstallLegTest(unittest.TestCase):
    """契约 9：确认闸＋足迹移除断言＋释锁端口空＋无复活。"""

    def test_uninstall_steps(self):
        sh, py = _texts(self)
        self.assertIn("agora-uninstall", sh)
        self.assertIn("agorad.lock", py)
        self.assertIn("revival", py)  # 等待探测无复活面


class SentinelTest(unittest.TestCase):
    """真机哨兵：裸 systemctl 只读快照首尾全等＋真 HOME 零新单元文件。"""

    def test_sentinel_readonly_snapshot(self):
        sh, _ = _texts(self)
        self.assertIn("sha256sum", sh)
        self.assertIn("is-active", sh)
        self.assertIn("is-enabled", sh)
        self.assertIn("SENT_BEFORE", sh)
        self.assertIn("SENT_AFTER", sh)


class ArchiveHygieneTest(unittest.TestCase):
    """契约 12：归档脱敏（真 home/用户名替换）＋牌形字符串终检。"""

    def test_sanitize_and_post_scan(self):
        sh, _ = _texts(self)
        self.assertIn("REAL_HOME", sh)
        self.assertIn("AGORA_ROOT_TOKEN", sh)  # 终检模式在位
        self.assertIn("Bearer", sh)


class NoExecutionFromPytestTest(unittest.TestCase):
    """锁测试零执行面：本文件不起子进程跑 harness。"""

    def test_no_child_exec(self):
        src = Path(__file__).read_text(encoding="utf-8")
        # 字面拼接规避自指：断言串本身不得在源码中连续出现
        self.assertNotIn("sub" + "process", src)
        self.assertNotIn("os." + "system", src)


if __name__ == "__main__":
    unittest.main()
