"""分层守卫（F2）：AST 扫描 agorad 全部 import——方向＝架构铁律。

access 仅 stdlib（依赖全构造注入，禁 import 兄弟模块；同包组合除外）；
main.py 汇装配（本地包皆可）。相对导入按所在包解析，allowed_local 按前缀
匹配；动态 import（importlib/__import__）不在静态扫描范围。
Req: F218——v2 层（core/transport/access.store/storage/migrator/gitmigrate）
已删，分层锁随收 v3 面条目。
"""
import ast
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_STDLIB = sys.stdlib_module_names


def _pkg_parts(py):
    """文件所在包的模块段：agorad/core/gate.py 与 …/core/__init__.py 均 ['agorad','core']。"""
    try:
        rel = py.relative_to(ROOT / "agorad")
    except ValueError:  # 包外顶层脚本（./agora 无扩展名入口——F140 显式入册，勿按扩展名漏盘）
        return []
    return ["agorad", *rel.with_suffix("").parts[:-1]]


def _import_names(node, pkg):
    """一条 import 语句涉及的绝对模块名（import 取各别名的顶层名）。"""
    if isinstance(node, ast.Import):
        return [a.name.split(".")[0] for a in node.names]
    if node.level == 0:  # 绝对 from-import：模块名即所导入名
        return [node.module]
    parts = pkg[: len(pkg) - (node.level - 1)]  # level=1 同包、2 父包…
    return [".".join([*parts, *node.module.split(".")]) if node.module
            else ".".join(parts)]


def _violations(py, allowed):
    tree = ast.parse(py.read_text(encoding="utf-8"))
    pkg = _pkg_parts(py)
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for name in _import_names(node, pkg):
            if name.split(".")[0] in _STDLIB:
                continue
            if any(name == p or name.startswith(p + ".") for p in allowed):
                continue
            bad.append(f"{py.relative_to(ROOT)}:{node.lineno} imports {name}")
    return bad


def _assert_clean(files, allowed):
    bad = [v for f in files for v in _violations(f, allowed)]
    assert not bad, "分层违规（仅许 stdlib＋白名单）:\n" + "\n".join(bad)


def assert_pkg_imports(pkg_dir, allowed_local=()):
    _assert_clean(sorted((ROOT / pkg_dir).rglob("*.py")), tuple(allowed_local))


def assert_only(file, may_import=()):
    _assert_clean([ROOT / file], tuple(may_import))


class TestLayering(unittest.TestCase):
    def test_import_direction(self):  # Req: F2
        # Req: F191：access 内互导放行（pi 复用 dsh 的 _gitdir_mount 禁拷贝/
        # HarnessRouter 惰性借 PiUnavailable）——分层不变量仍成立：access
        # 恒为叶子（禁 import core/transport/main，v2 同名层已删），仅同包组合。
        assert_pkg_imports("agorad/access", allowed_local=["agorad.access"])
        # Req: F380——completion_host 登记 access 孤岛显式面（禁 gateverify：
        # GATE_ENV_STRIP 本地复制；DiskArtifactSink/notifier/gitx/store 全注入）
        assert_only("agorad/access/completion_host.py",
                    may_import=["agorad.access"])
        assert_only("agorad/main.py",
                    may_import=["agorad.access", "agorad.compose_v4",
                                "agorad.serverv4", "agorad.gateverify",
                                "agorad.gitstore"])  # Req: F380——恒 v4 装配（compose_v4/serverv4/gateverify＝组合根/传输/产物 sink；gitstore＝StorageError 拒开族收口）

    def test_v3_domain_stdlib_only(self):  # Req: F164——domain 层仅 stdlib
        assert_only("agorad/domain.py")

    def test_v3_gateverify_layer(self):  # Req: F136/F420——gateverify 收缩后仅产物 sink＋ContractError（仅 stdlib＋domain）
        assert_only("agorad/gateverify.py", may_import=["agorad.domain"])

    def test_v3_cutover_layer(self):  # Req: F140/F218——切换/导出共用面仅 stdlib（派生件格式/原子写/互换原语；git 侧动词归 gitcutover）
        assert_only("agorad/cutover.py", may_import=[])

    def test_v4_compose_layer(self):  # Req: F379——v4 装配层（组合根）：仅 access/application/workflows/gitstore/transport（禁 agorad.compose——AGORA_GATE_MAX_CONCURRENT 旋钮单源平移在 compose_v4，v3 删除后归一）；ApiError 经 transport 面取（禁直 import agorad.api）
        assert_only("agorad/compose_v4.py",
                    may_import=["agorad.access", "agorad.application",
                                "agorad.workflows", "agorad.gitstore",
                                "agorad.transport"])

    def test_entry_script_layer(self):  # Req: F140/F400——无扩展名入口 ./agora 显式入册（勿按扩展名漏盘）：stdlib＋agorad.cutover（离线动词延迟导入）＋agorad.client_v4（在线动词 F400 起惰性导入）
        assert_only("agora", may_import=["agorad.cutover", "agorad.client_v4"])

    def test_v3_gitstore_layer(self):  # Req: F147/F218——GitStore 仅 stdlib＋domain（存储错误基族随唯一后端落户本模块）
        assert_only("agorad/gitstore.py", may_import=["agorad.domain"])

    def test_v3_gitcutover_layer(self):  # Req: F157/F218——Git cutover 服务面仅 stdlib＋domain＋gitstore＋cutover（派生件格式/互换原语复用 cutover；bundle git 子进程经 GitStore；v2 源面（gitmigrate/migrator/storage）已删）
        assert_only("agorad/gitcutover.py",
                    may_import=["agorad.domain", "agorad.gitstore",
                                "agorad.cutover"])

    def test_v3_ledger_history_layer(self):  # Req: F227——时序面仅 stdlib＋cutover＋gitstore（git 只读派生面经注入 GitStore——零 git 子进程、journal 目录字面量圈禁 gitstore）
        assert_only("agorad/ledger_history.py",
                    may_import=["agorad.cutover", "agorad.gitstore"])

    def test_git_subprocess_confined_to_gitstore(self):  # Req: F147/F420——journal git 子进程圈禁 gitstore：journal.git 字样全 agorad 唯一落点；应用层（含服务/装配/传输）零 git 子进程自起（业务 git 归 access/gitx 注入，不在本守卫面）
        v3_modules = {
            "domain.py", "gateverify.py",
            "cutover.py", "ledger_history.py"}  # Req: F420——v3 应用层其余成员已删，存留成员同口径沿用
        for py in sorted((ROOT / "agorad").rglob("*.py")):
            text = py.read_text(encoding="utf-8")
            rel = str(py.relative_to(ROOT))
            if py.name == "gitstore.py":
                self.assertIn('"git", ', text)  # 唯一 git 起点在案
                continue
            self.assertNotIn(
                "journal.git", text,
                f"{rel}: journal.git 只许出现在 agorad/gitstore.py（设计 §4）")
            if py.name in v3_modules:
                for marker in ('"git"', "'git'"):
                    self.assertNotIn(
                        marker, text,
                        f"{rel}: v3 应用层禁自起 git 子进程（归 gitstore/access 注入）")

    def test_dead_symbols_have_no_definitions(self):  # Req: F311
        # 审计点名的零生产调用方符号：agorad/ 下不再有对应 def/class（防回潮；
        # 整词匹配——materialize_checkout 不算 checkout、revoke_session 不算 revoke）
        dead = ("checkout", "touches_gate", "diff_check", "ensure_clean",
                "clean_ignore", "_diff_names", "write_stalled_draft",
                "last_assistant_text", "revoke", "mcp_schema",
                "error_code_for_http", "error_code_for_mcp", "clear_wait_if",
                "DirtyWorktree", "ORPHAN_REASONS")
        hits = []
        for py in sorted((ROOT / "agorad").rglob("*.py")):
            text = py.read_text(encoding="utf-8")
            for name in dead:
                if re.search(rf"\b(?:def|class)\s+{re.escape(name)}\b", text):
                    hits.append(f"{py.relative_to(ROOT)}: {name}")
        self.assertEqual(hits, [], "F311 死符号不得在 agorad/ 复活定义:\n"
                         + "\n".join(hits))

    def test_sql_confined_to_storage(self):  # Req: F166/F218——SQL 面已随 SQLite 栈删除：全仓（含 ./agora 入口）零 SQL/sqlite3 字样
        for py in sorted((ROOT / "agorad").rglob("*.py")) + [ROOT / "agora"]:
            text = py.read_text(encoding="utf-8")
            for marker in ("sqlite3", "CREATE TABLE", "INSERT INTO", "SELECT ",
                           "PRAGMA ", "EXPLAIN QUERY PLAN"):
                self.assertNotIn(
                    marker, text,
                    f"{py.name}: SQL/sqlite3 字样零面（Req: F218——SQLite 栈已删）")


if __name__ == "__main__":
    unittest.main()
