"""F31 PyPI 分发契约：pyproject 源级锁＋四入口可导入＋installer 定位纯函数。

shortcut: wheel 构建冒烟走网络（pip 拉 setuptools）不入套件，防 flaky——
构建链证据由任务页验收节的人工 venv 冒烟承担，套件只锁源级契约。
"""
import re
import unittest
from pathlib import Path

import agora_mcp_v4
import agorad.installer
import agorad.main
import board_tui

REPO = Path(__file__).resolve().parent.parent


class PyprojectContractTest(unittest.TestCase):
    """pyproject 契约（Req: F31）；py3.10 无 tomllib——文本包含断言，随 test_install.sh 源级锁风格。"""

    def setUp(self):
        self.text = (REPO / "pyproject.toml").read_text(encoding="utf-8")

    def test_name(self):
        self.assertIn('name = "agents-agora"', self.text)  # Req: F31/F192

    def test_version_1_0(self):
        # Req: F192——1.0 里程碑；pyproject 动态 version 的唯一源
        self.assertEqual(agorad.main._VERSION, "1.0.0")

    def test_version_constants_aligned(self):  # Req: F223
        """狗粮 Day 0 小项：serverv3（service.json version）与 agora_mcp（MCP
        壳）各自 _VERSION="0.1.0" 未跟 F192 更名——对齐 1.0.0（import 会环
        ＝main 装配引 serverv3，恒字面量对齐防再漂移）。"""
        from agorad import serverv3
        self.assertEqual(serverv3._VERSION, "1.0.0")
        from agorad import serverv4  # Req: F380 M1
        self.assertEqual(serverv4._VERSION, "1.0.0")
        import agora_mcp
        self.assertEqual(agora_mcp._VERSION, "1.0.0")
        import agora_mcp_v4  # Req: F384
        self.assertEqual(agora_mcp_v4._VERSION, "1.0.0")

    def test_installer_dist_name_matches_pyproject(self):
        # Req: F192——agora-install 运行时 dist 查找与 pyproject name 同源（防再漂移）；
        # share/agents-agora 数据面键 Req: F228 随包名更名（find_share_dir 锚同步）
        src = (REPO / "agorad" / "installer.py").read_text(encoding="utf-8")
        name = re.search(r'name = "([^"]+)"', self.text).group(1)
        self.assertIn(f'metadata.distribution("{name}")', src)

    def test_requires_python(self):
        self.assertIn('requires-python = ">=3.10"', self.text)

    def test_scripts(self):
        for line in (
            'agorad = "agorad.main:main"',
            'agora-board = "board_tui:main"',
            'agora-mcp = "agora_mcp_v4:main"',  # Req: F384 入口翻 v4 壳
            'agora-install = "agorad.installer:main"',
            'py-modules = ["board_tui", "agora_mcp", "agora_mcp_v4"]',  # Req: F384 v4 壳随 wheel（agora_mcp 终删单再删）
        ):
            self.assertIn(line, self.text)  # Req: F31
        self.assertNotIn('agora-mcp = "agora_mcp:main"', self.text)  # Req: F384 负锁：v3 入口不再注册

    def test_data_files_keys(self):
        for key in (
            '"share/agents-agora"',
            '"share/agents-agora/scripts"',
            '"share/agents-agora/agora-plugin"',
            '"share/agents-agora/agora-plugin/core"',
            '"share/agents-agora/agora-plugin/tests"',
            '"share/agents-agora/skills/agora-dispatch"',
            '"share/agents-agora/skills/agora-dispatch-gate"',
            '"share/agents-agora/skills/agora-ops"',
        ):
            self.assertIn(f"{key} =", self.text)  # Req: F31；core 键 Req: F176；tests 键 Req: F207 re-done；键名更名 Req: F228；gate 键 Req: F297

    def test_skills_inventory_in_data_files(self):  # Req: F297
        """skills/ 下每个含 SKILL.md 的目录都在 pyproject 数据清单有一键
        （F297：agora-dispatch-gate 漏列＝pip 安装缺技能，盘点锁防再漂）。"""
        skills = sorted(p.parent.name for p in (REPO / "skills").glob("*/SKILL.md"))
        self.assertGreaterEqual(len(skills), 3)
        for name in skills:
            self.assertIn(f'"share/agents-agora/skills/{name}" =', self.text, name)

    def test_plugin_data_files_match_repo(self):  # Req: F176
        """数据面清单↔仓内非测试 ts 盘点同步锁（防排除规则漂移静默漏装——
        F176 平铺迁 core/ 时由 OCR round1 实证漂移可静默漏装）。"""
        listed = sorted(re.findall(r'"(agora-plugin/[^"\n]+\.ts)"', self.text))
        on_disk = sorted(
            str(p.relative_to(REPO))
            for p in REPO.glob("agora-plugin/**/*.ts")
            if not p.name.endswith(".test.ts"))
        self.assertEqual(listed, on_disk)

    def test_manifest_in_covers_pruned_data_files(self):  # Req: F207
        """MANIFEST.in prune 目录内 pyproject 已列数据件必须有回加 include
        （F31 sdist 与 pyproject 数据面同源——源码分发可离线重装；F207
        re-done round1 单面补录实证：pyproject 补列而 prune 未回加＝sdist
        缺件，文本级 F176 锁盲区）。"""
        listed = re.findall(r'"(agora-plugin/[^"\n]+\.ts)"', self.text)
        mf = (REPO / "MANIFEST.in").read_text(encoding="utf-8")
        for pruned in re.findall(r"^prune (\S+)", mf, re.MULTILINE):
            prefix = pruned.rstrip("/") + "/"
            for path in listed:
                if path.startswith(prefix):
                    self.assertIn(f"include {path}", mf, path)

    def test_dsh_shim_packaged(self):  # Req: F406
        """dsh-shim 容器载荷入打包面（pyproject 数据清单＋MANIFEST.in sdist
        同源双锁）：patch 挂载点（agorad/access/dsh.py 钉 /work/repo/dsh-shim/
        cordis.worker.yml）＋shim 源（相对导入 ../agora-plugin/core/* 同布局
        可解析）。防装包后容器 worker 必断的打包盲点。"""
        mf = (REPO / "MANIFEST.in").read_text(encoding="utf-8")
        for path in ("dsh-shim/agora-shim.ts", "dsh-shim/cordis.worker.yml"):
            self.assertIn(f'"{path}"', self.text)
            self.assertIn(f"include {path}", mf)

    def test_pi_shim_packaged(self):  # Req: F407
        """pi-shim 容器载荷入打包面（pyproject 数据清单＋MANIFEST.in sdist
        同源双锁，dsh 同款）：shim 入口（agorad/access/pi.py 钉 /work/repo/
        pi-shim/agora-pi-shim.ts）＋判定本体 pi-shim-core.ts（相对导入
        ../agora-plugin/core/* 同布局可解析）。防装包后容器 worker 必断的
        打包盲点。"""
        mf = (REPO / "MANIFEST.in").read_text(encoding="utf-8")
        for path in ("pi-shim/agora-pi-shim.ts", "pi-shim/pi-shim-core.ts"):
            self.assertIn(f'"{path}"', self.text)
            self.assertIn(f"include {path}", mf)

    def test_version_attr(self):
        self.assertIn('attr = "agorad.main._VERSION"', self.text)

    def test_mcp_module_in_share_data_files(self):  # Req: F417
        """agora_mcp_v4.py 入 share/agents-agora 数据面（容器 worker-share
        载荷件——cordis.worker.yml 钉 /work/repo/agora_mcp_v4.py，安装态
        与 pipx 布局都靠数据面供件；py-modules 仅 console script 面）。"""
        self.assertIn(
            '"share/agents-agora" = ["install.sh", "agora", '
            '"uninstall.sh", "agora_mcp_v4.py"]', self.text)


class EntryPointsTest(unittest.TestCase):
    """四 entry callable 可导入（Req: F31；agora-mcp 指向 v4 壳 Req: F384）。"""

    def test_entries_callable(self):
        for mod in (agorad.main, agora_mcp_v4, board_tui, agorad.installer):
            self.assertTrue(callable(mod.main), mod.__name__)


class FindShareDirTest(unittest.TestCase):
    """find_share_dir 命中与落空（Req: F31；段名更名 agents-agora Req: F228）。"""

    def test_hit(self):
        hit = agorad.installer.find_share_dir(["../../../share/agents-agora/install.sh"])
        self.assertEqual(str(hit), "share/agents-agora/install.sh")

    def test_miss(self):
        self.assertIsNone(
            agorad.installer.find_share_dir(["agents_agora-1.0.0.dist-info/METADATA"]))  # Req: F192
