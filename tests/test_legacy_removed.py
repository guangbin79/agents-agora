"""Req: F420 —— v3 公共面删除缺失测试（先红后绿；P4B-14a）。

import 与语法树判定（非裸 grep——注释里同词不误伤）。锁七面：
①必不存在文件表（13 个 v3 模块＋gatedelivery 孤儿面——唯一引用方
compose/serverv3 随删、基类 GateVerifyService 撤销；25 个 test_v3_*；
tests/e2e/v3_git_real_oc.py；20 份计划退役测试）；②importlib.find_spec
对每个死模块拒绝；③pyproject py-modules 与 MANIFEST.in 无死模块条目；
④agorad/ 之下全部 .py 的 import 闭包（ast.parse Import/ImportFrom，
相对导入按所在包解析）对照禁用名表；⑤API_VERSION == 4；⑥main/serverv4/
agora_mcp_v4 三处 _VERSION == "4.0.0"；⑦agora_mcp.py 在位、能被 ast
解析、pyproject py-modules 仍含它（单文件 MCP 壳经 HTTP 访问生产 daemon，
不 import agorad——本单一个字节不动，终删归 Task 14b）。
"""
import ast
import importlib.util
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 死模块名（agorad 包内；gatedelivery＝v3 交付执行体，随 v3 栈一并退役）
DEAD_MODULES = ("serverv3", "compose", "tasksvc", "authsvc", "adapter",
                "contracts", "verify_hygiene", "healthsvc", "messaging",
                "mail", "timersvc", "approvalsvc", "ledger_view",
                "gatedelivery")

_V3_TESTS = ("approvals", "characterization", "confirmed_dead", "contracts",
             "coord_staff_board", "crash_matrix", "domain", "fault_harness",
             "gate_delivery", "gate_port", "gate_reqs", "git_cutover",
             "gitstore", "health_auth", "ledger_view", "lifecycle", "mail",
             "outbox", "read_model", "schema", "server", "task_page",
             "task_service", "timers", "v2_adapter")

_RETIRED_TESTS = ("after_stop", "auto_resume", "boot_done_freeze",
                  "boot_oob_done", "boot_process_scope", "reinject_boot",
                  "rework_reinject", "session_ownership", "session_cred_gc",
                  "state_sets", "terminal_sets", "time_units",
                  "escalate_kinds", "dispatch_probe", "mcp_shell",
                  "verify_hygiene", "verify_syntax", "wiki_append_cas",
                  "wiki_prefix_guard", "wiki_write_scope")

DEAD_FILES = ([f"agorad/{m}.py" for m in DEAD_MODULES]
              + [f"tests/test_v3_{n}.py" for n in _V3_TESTS]
              + ["tests/e2e/v3_git_real_oc.py"]
              + [f"tests/{n}.py" for n in _RETIRED_TESTS])

_VERSION_PIN_FILES = ("agorad/main.py", "agorad/serverv4.py",
                      "agora_mcp_v4.py")


def _module_version(rel):
    """ast 解析文件内 `_VERSION = "x.y.z"` 赋值字面量（不 import 模块）。"""
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "_VERSION"
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)):
            return node.value.value
    return None


class TestLegacyFilesRemoved(unittest.TestCase):
    def test_dead_files_absent(self):  # Req: F420 锁①
        present = [p for p in DEAD_FILES if (ROOT / p).exists()]
        self.assertEqual(present, [], "v3 死文件不得在树")

    def test_dead_modules_unimportable(self):  # Req: F420 锁②
        for m in DEAD_MODULES:
            self.assertIsNone(importlib.util.find_spec(f"agorad.{m}"),
                              f"agorad.{m} 不得可导入")

    def test_packaging_manifest_clean(self):  # Req: F420 锁③
        data = tomllib.loads(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        py_modules = data["tool"]["setuptools"]["py-modules"]
        for m in DEAD_MODULES:
            self.assertNotIn(m, py_modules, f"py-modules 不得含死模块 {m}")
        self.assertIn("agora_mcp", py_modules)  # 14b 前在册（锁⑦连带）
        manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        for m in DEAD_MODULES:
            self.assertNotIn(f"{m}.py", manifest, f"MANIFEST 不得含 {m}.py")

    def test_import_closure_banned(self):  # Req: F420 锁④
        banned = {f"agorad.{m}" for m in DEAD_MODULES}
        bad = []
        for py in sorted((ROOT / "agorad").rglob("*.py")):
            pkg = ["agorad",
                   *py.relative_to(ROOT / "agorad").with_suffix("").parts[:-1]]
            tree = ast.parse(py.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        parts = pkg[:len(pkg) - (node.level - 1)]
                        base = ".".join(
                            [*parts, *node.module.split(".")]
                            if node.module else parts)
                    else:
                        base = node.module or ""
                    names = [base] + [f"{base}.{a.name}"
                                      for a in node.names]
                for name in names:
                    if name in banned:
                        bad.append(f"{py.relative_to(ROOT)}:{node.lineno} "
                                   f"imports {name}")
        self.assertEqual(bad, [], "agorad/ 不得 import 死模块:\n"
                         + "\n".join(bad))


class TestVersionSurface(unittest.TestCase):
    def test_api_version_is_4(self):  # Req: F420 锁⑤
        from agorad.api import API_VERSION
        self.assertEqual(API_VERSION, 4)

    def test_version_pins_4_0_0(self):  # Req: F420 锁⑥
        for rel in _VERSION_PIN_FILES:
            self.assertEqual(_module_version(rel), "4.0.0",
                             f"{rel}: _VERSION 须为 4.0.0")

    def test_mcp_shell_intact(self):  # Req: F420 锁⑦
        shell = ROOT / "agora_mcp.py"
        self.assertTrue(shell.is_file(), "agora_mcp.py 在位（14b 终删）")
        ast.parse(shell.read_text(encoding="utf-8"))  # 可解析
        data = tomllib.loads(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn("agora_mcp", data["tool"]["setuptools"]["py-modules"])


if __name__ == "__main__":
    unittest.main()
