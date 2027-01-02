"""agents_audit 单测（ag-6b387da2）：A1–A5 三检查＋JSON 键形＋rc=2；夹具仓 git 提交日期注入。

判别力：base 无 scripts/agents_audit.py——本文件收集即红（模块装载失败）。
锚用例名（验收锚勿改名）：test_a1_broken_ref_reported / test_a3_stale_days_reported。
夹具：临时 git 仓，%ct 取 committer 日期故 author/committer 双注入；untracked 件不 commit。
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

_spec = importlib.util.spec_from_file_location(
    "agents_audit", REPO / "scripts" / "agents_audit.py")
au = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(au)

T0, T1 = "2024-01-01T00:00:00", "2025-01-10T00:00:00"  # 相差 374 天（>90 stale 阈值）


def _mkrepo(steps):
    """临时仓：steps=[(日期, {rel: text}), ...] 依序提交，日期注入 author/committer 双时间。"""
    root = Path(tempfile.mkdtemp())
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE")}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    for i, (date, files) in enumerate(steps):
        for rel, text in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", f"s{i}", "--allow-empty"], cwd=root,
                       check=True, env=dict(env, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date),
                       capture_output=True)
    return root


class AgentsAuditTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 根 AGENTS.md：broken 引用＋纯词引用（T0 旧提交）＋命令 span（拆词后 ./install.sh 实存＝零误报）；
        # T1 提交 docs/lib/tools/文档 → 根 stale；node_modules 被 .gitignore 忽略＝不属规范面（git 面覆盖）
        cls.root = _mkrepo([
            (T0, {"AGENTS.md": "见 `docs/不存在.md` 与 `README.md`；升级走 `git pull && ./install.sh`；"
                               "跑 `pytest tools/a.py::test_x`（node id 带 :: 不算路径）；"
                               "细读 `docs/guide.md#setup` 与 `docs/guide.md?v=2`（锚/查询段截断）。\n",
                  "README.md": "# r\n", "install.sh": "#!/usr/bin/env bash\n", ".gitignore": "node_modules/\n"}),
            (T1, {"docs/guide.md": "g\n",
                  "lib/AGENTS.md": "见 `../README.md` 与 `docs/guide.md`。\n",
                  "tools/a.py": "x\n", "tools/b.py": "x\n", "tools/c.py": "x\n",
                  "tools/deep/sub/a.py": "x\n", "tools/deep/sub/b.py": "x\n", "tools/deep/sub/c.py": "x\n",
                  "tools/deep/sub/deeper/x.py": "x\n", "tools/deep/sub/deeper/y.py": "x\n",
                  "tools/deep/sub/deeper/z.py": "x\n",
                  "tools/node_modules/x.js": "j\n", "tools/node_modules/y.js": "j\n",
                  "tools/node_modules/z.js": "j\n",
                  "文档/AGENTS.md": "# 中文目录规范。\n"}),
        ])
        (cls.root / "extra").mkdir()
        (cls.root / "extra" / "AGENTS.md").write_text("# 未提交\n", encoding="utf-8")  # untracked
        cls.rc, cls.res = au.audit(str(cls.root))
        cls.by_path = {f["path"]: f for f in cls.res["files"]}

    def test_a1_broken_ref_reported(self):
        self.assertEqual(self.rc, 0)
        self.assertIn("docs/不存在.md", self.by_path["AGENTS.md"]["broken_refs"])

    def test_a2_clean_refs_no_false_positive(self):
        # 纯词 `README.md` 跳过；lib 的 ../README.md（所在目录基准）与 docs/guide.md（仓根基准）均命中
        self.assertEqual(self.by_path["AGENTS.md"]["broken_refs"], ["docs/不存在.md"])
        self.assertEqual(self.by_path["lib/AGENTS.md"]["broken_refs"], [])

    def test_a3_stale_days_reported(self):
        self.assertGreater(self.by_path["AGENTS.md"]["stale_days"], 90)  # T0 vs 目录 T1
        self.assertIsNone(self.by_path["lib/AGENTS.md"]["stale_days"])   # 同批提交＝无 stale

    def test_a4_missing_agents(self):
        # gitignored node_modules（3 个 .js）不计覆盖面——若回归（走 os.walk 直数）本断言即红；
        # 深度边界：sub（深度 3）在审入面、deeper（深度 4）超剪枝不报
        self.assertEqual(self.res["missing_agents"], ["tools", "tools/deep/sub"])

    def test_a5_json_keys_and_rc2(self):
        out = subprocess.run([sys.executable, str(REPO / "scripts" / "agents_audit.py"),
                              str(self.root), "--json"], check=False, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0)
        d = json.loads(out.stdout)  # 单行 JSON
        self.assertEqual(set(d), {"files", "missing_agents", "untracked"})
        for f in d["files"]:
            self.assertIn("broken_refs", f)
            self.assertIn("stale_days", f)  # 键恒在
        self.assertIsNone(next(f for f in d["files"] if f["path"] == "lib/AGENTS.md")["stale_days"])
        self.assertEqual(au.audit(str(Path(tempfile.mkdtemp())))[0], 2)  # 非 git 仓＝仓不可读

    def test_quoted_path_non_ascii_dir(self):
        # 评审环：core.quotepath 默认 C 转义加引号→中文目录名静默漏审＋路径键乱串；off 后原样出
        self.assertIn("文档/AGENTS.md", self.by_path)
        self.assertEqual(self.by_path["文档/AGENTS.md"]["broken_refs"], [])

    def test_render_and_usage(self):
        # 评审环：人读面＋用法错面补测（--json 之外的缺省 CLI 形态）
        out = subprocess.run([sys.executable, str(REPO / "scripts" / "agents_audit.py"), str(self.root)],
                             check=False, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0)
        self.assertIn("missing_agents: tools, tools/deep/sub", out.stdout)
        bad = subprocess.run([sys.executable, str(REPO / "scripts" / "agents_audit.py")],
                             check=False, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)  # 缺参＝用法错

    def test_untracked_listed_not_audited(self):
        self.assertIn("extra/AGENTS.md", self.res["untracked"])   # 报告注明
        self.assertNotIn("extra/AGENTS.md", self.by_path)         # 只审计 tracked


if __name__ == "__main__":
    unittest.main()
