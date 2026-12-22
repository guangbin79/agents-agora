"""install.sh 部署面场景矩阵＋installer.py 拒装判据单源测试（Req: F452⑥）。

覆盖：拒装判据矩阵／拒装零写入哈希对账（EXIT trap 中和实证）／systemd 守卫序
（is-active → 先 path 后 service，序不可换）／systemctl 缺席降级（exit 0＋零
agorad.* 单元落盘）／探针传牌面源级锁（token 只经 stdin 不上 argv 不落 stdout，
v4 的 _meta 键形禁入）／真机哨兵前后全等。全部场景临时 HOME＋假 systemctl shim，
零触真机（哨兵断言兜底）；bun 全消源级锁同文件覆盖。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agorad.installer import SERVICE_JSON_V3_KEYS, install_refusal, is_v3_service_json

# v4 七键形（对照残留：键集与本版 8 键不符）
V4_SHAPE = {"backend": "v4", "api_version": 4, "url": "http://127.0.0.1:1",
            "port": 1, "pid": 1, "version": "4.0.0", "started_at_ms": 1}
# 本版 8 键形（serverv3._write_service_json 写面对账）
V3_SHAPE = {"pid": 1, "port": 2, "started": 3.0, "version": "9.9.9",
            "oc_version": "oc", "api_version": 3, "storage_version": 3,
            "backend": "git"}

# 假 systemctl（is-active 分支挂 .sysctl-active 开关；enable --now 模拟 path 触发
# 真拉起替身——与 tests/test_install.sh 同语义，pytest 侧自持一份）
SHIM_SYSCTL = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$AGORA_HOME/.sysctl-calls.log"
case " $* " in
  *" is-active --quiet "*)
    [ -e "$AGORA_HOME/.sysctl-active" ] && exit 0 || exit 3 ;;
  *" enable --now agorad.path "*)
    d="$HOME/.config/systemd/user/default.target.wants"; mkdir -p "$d" && ln -sf ../agorad.path "$d/agorad.path"
    if [ ! -e "$AGORA_HOME/.agora/service.json" ] && [ -e "$HOME/.local/state/opencode/service.json" ] && [ -f "$AGORA_HOME/.agora/agorad/main.py" ]; then
      ( umask 077; export AGORA_HOME="$AGORA_HOME" AGORA_OC_URL="http://127.0.0.1:4096" PYTHONDONTWRITEBYTECODE=1
        setsid nohup python3 "$AGORA_HOME/.agora/agorad/main.py" 2>&1 | sed -u '/^AGORA_ROOT_TOKEN: /d' >>"$AGORA_HOME/.agora/install-agorad.log" ) &
      for _ in $(seq 50); do [ -s "$AGORA_HOME/.agora/service.json" ] && break; sleep 0.1; done
    fi ;;
esac
exit 0
"""


def manifest(root):
    """目标目录清单哈希：relpath→sha256（零写入断言的对账面）。"""
    out = {}
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            p = Path(dirpath) / f
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def host_unit_state():
    """真机 systemd 单元指纹＋活性快照（哨兵：测试全程零触真机单元）。"""
    parts = []
    for name in ("agorad.service", "agorad.path"):
        p = Path.home() / ".config/systemd/user" / name
        parts.append(f"{name}=" + (hashlib.sha256(p.read_bytes()).hexdigest()
                                   if p.exists() else "absent"))
    svc = shutil.which("systemctl")
    if svc:
        for args in (("--user", "is-active", "agorad.path"),
                     ("--user", "is-enabled", "agorad.path")):
            r = subprocess.run([svc, *args], check=False, capture_output=True, text=True)
            parts.append(f"{' '.join(args)}={r.returncode}:{r.stdout.strip()}")
    return "\n".join(parts)


class InstallScenario(unittest.TestCase):
    """bash install.sh 子进程场景基类：临时 HOME／AGORA_HOME＋shim PATH＋真机哨兵。"""

    def setUp(self):
        self.fix = Path(tempfile.mkdtemp(prefix="f452."))
        self.home = self.fix / "home"
        self.plaza = self.fix / "plaza"
        self.home.mkdir()
        self.shim = self.fix / "shim"
        self.shim.mkdir()
        (self.shim / "systemctl").write_text(SHIM_SYSCTL)
        os.chmod(self.shim / "systemctl", 0o755)
        (self.home / ".local/state/opencode").mkdir(parents=True)  # serve-up seed
        (self.home / ".local/state/opencode/service.json").write_text(
            '{"url":"http://127.0.0.1:4096"}\n')
        self.sentinel_before = host_unit_state()

    def tearDown(self):
        sj = self.plaza / ".agora/service.json"
        if sj.exists():
            try:
                pid = json.loads(sj.read_text()).get("pid")
                if pid:
                    subprocess.run(["kill", str(pid)], check=False, capture_output=True)
            except (OSError, ValueError):
                pass
        shutil.rmtree(self.fix, ignore_errors=True)
        self.assertEqual(host_unit_state(), self.sentinel_before, "真机单元被测试触碰（哨兵）")

    def run_install(self, path_first=None, path_only=False):
        env = {k: v for k, v in os.environ.items()
               if k not in ("AGORA_PORT", "AGORA_OC_URL", "AGORA_OC_PASSWORD", "AGORAD_URL")}
        path = str(path_first or self.shim) if path_only \
            else f"{path_first or self.shim}:{os.environ['PATH']}"
        env.update({"HOME": str(self.home), "AGORA_HOME": str(self.plaza),
                    "PATH": path, "PYTHONDONTWRITEBYTECODE": "1"})
        return subprocess.run(["bash", str(ROOT / "install.sh")],
                              check=False, capture_output=True, text=True,
                              env=env, timeout=180)

    def sysctl_log(self):
        f = self.plaza / ".sysctl-calls.log"
        return f.read_text().splitlines() if f.exists() else []


class BunPurge(unittest.TestCase):
    """断言①：install.sh 与 README 两语零 bun 引用（grep -wn 同口径）。"""

    def test_zero_bun_references(self):
        for name in ("install.sh", "README.md", "README.zh-CN.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            for i, line in enumerate(text.splitlines(), 1):
                self.assertNotRegex(line, r"\bbun\b", f"{name}:{i}")


class CriterionMatrix(unittest.TestCase):
    """installer.py 拒装判据单源矩阵（Req: F452②）——键集与 serverv3 写面对账。"""

    def test_v3_shape_true_and_keyset_matches_write_face(self):
        self.assertTrue(is_v3_service_json(dict(V3_SHAPE)))
        self.assertEqual(SERVICE_JSON_V3_KEYS, set(V3_SHAPE))  # 与写面 8 键同源

    def test_v3_shape_false(self):
        self.assertFalse(is_v3_service_json(dict(V4_SHAPE)))  # v4 七键形
        self.assertFalse(is_v3_service_json({k: v for k, v in V3_SHAPE.items()
                                             if k != "oc_version"}))  # 缺键
        two_key = dict(V3_SHAPE)
        two_key["extra"] = 1
        self.assertFalse(is_v3_service_json(two_key))  # 多键
        wrong_api = dict(V3_SHAPE)
        wrong_api["api_version"] = 2
        self.assertFalse(is_v3_service_json(wrong_api))  # api_version 非 3
        self.assertFalse(is_v3_service_json(None))
        self.assertFalse(is_v3_service_json([]))
        self.assertFalse(is_v3_service_json("junk"))

    @staticmethod
    def seed(home, service=None, root_json=None, payload_v3=False, payload_foreign=False):
        dot = home / ".agora"
        dot.mkdir(parents=True, exist_ok=True)
        if service is not None:
            (dot / "service.json").write_text(json.dumps(service))
        if root_json is not None:
            (dot / "root.json").write_text(root_json)
        if payload_v3 or payload_foreign:
            d = dot / "agorad"
            d.mkdir()
            (d / "main.py").write_text("#!/bin/sh\n")
            if payload_v3:
                (d / "serverv3.py").write_text("# v3\n")

    def test_refusal_matrix(self):
        fresh = Path(tempfile.mkdtemp())
        try:
            self.assertEqual(install_refusal(fresh), [])  # 全新目录放行
            v3home = fresh / "v3"
            self.seed(v3home, service=V3_SHAPE, payload_v3=True)
            self.assertEqual(install_refusal(v3home), [])  # 本版形 home 重装放行
            empty_dot = fresh / "emptydot"
            self.seed(empty_dot)  # 空 .agora＝全新安装放行
            self.assertEqual(install_refusal(empty_dot), [])
            v4home = fresh / "v4"
            self.seed(v4home, service=V4_SHAPE, root_json='{"token":"v4"}',
                      payload_foreign=True)
            reasons = install_refusal(v4home)
            self.assertEqual(len(reasons), 3, reasons)  # 三判据全命中
            self.assertIn("service.json", reasons[0])
            self.assertIn("root.json", reasons[1])
            self.assertIn("serverv3", reasons[2])
            half = fresh / "half"
            self.seed(half, service=V4_SHAPE)
            self.assertTrue(install_refusal(half))  # 单判据即拒
            corrupt = fresh / "corrupt"
            (corrupt / ".agora").mkdir(parents=True)
            (corrupt / ".agora/service.json").write_text("{oops")
            self.assertTrue(install_refusal(corrupt))  # 坏形残留拒
            legacy3 = fresh / "legacy3"
            self.seed(legacy3, service={"pid": 1, "port": 2, "started": 3.0})
            self.assertTrue(install_refusal(legacy3))  # v2 三键残留拒
            jnull = fresh / "jnull"
            (jnull / ".agora").mkdir(parents=True)
            (jnull / ".agora/service.json").write_text("null")
            self.assertTrue(install_refusal(jnull))  # JSON null 形拒（read 旗不遮蔽，评审环 R1）
        finally:
            shutil.rmtree(fresh, ignore_errors=True)


class ZeroWriteRefusal(InstallScenario):
    """断言②：残留拒装非零退出＋目标目录清单哈希前后全等（含 trap 扫尾中和）。"""

    def test_refuse_is_loud_and_touches_nothing(self):
        d = self.plaza / ".agora/agorad"
        d.mkdir(parents=True)
        (self.plaza / ".agora/service.json").write_text(json.dumps(V4_SHAPE))
        (self.plaza / ".agora/root.json").write_text('{"token":"v4-residue"}')
        (d / "main.py").write_text("#!/bin/sh\n")  # 异版载荷（无 serverv3.py）
        # EXIT trap 若未中和：sed -i 改写 .1、rm 两 .bak——零写入必红
        (self.plaza / ".agora/install-agorad.log.1").write_text(
            "AGORA_ROOT_TOKEN: seeded\n留档行 keep\n")
        (self.plaza / ".agora/install-agorad.log.bak").write_text("b\n")
        (self.plaza / ".agora/install-agorad.log.1.bak").write_text("c\n")
        before = manifest(self.plaza)
        r = self.run_install()
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn("改名挪开", r.stderr)  # 出路①
        self.assertIn("全新目录", r.stderr)  # 出路②
        self.assertEqual(manifest(self.plaza), before)  # 清单哈希前后全等


class GuardOrder(InstallScenario):
    """断言③：单元在位且 is-active 真 → is-active 后先 stop path 再 stop service。"""

    def seed_units(self, active):
        u = self.home / ".config/systemd/user"
        u.mkdir(parents=True)
        (u / "agorad.service").write_text("[Unit]\n")
        (u / "agorad.path").write_text("[Unit]\n")
        self.plaza.mkdir()
        if active:
            (self.plaza / ".sysctl-active").write_text("1\n")

    def test_stop_path_before_service_when_active(self):
        self.seed_units(active=True)
        r = self.run_install()
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        log = self.sysctl_log()

        def idx(line):
            return next((i for i, l in enumerate(log) if l == line), -1)

        ia = next((i for i, l in enumerate(log)
                   if "is-active --quiet agorad.service" in l
                   or "is-active --quiet agorad.path" in l), -1)
        sp, ss = idx("--user stop agorad.path"), idx("--user stop agorad.service")
        rl, en = idx("--user daemon-reload"), idx("--user enable --now agorad.path")
        for name, i in (("is-active", ia), ("stop path", sp), ("stop service", ss),
                        ("daemon-reload", rl), ("enable", en)):
            self.assertGreaterEqual(i, 0, f"缺 {name} 调用：{log}")
        self.assertLess(ia, sp, log)   # is-active 先行
        self.assertLess(sp, ss, log)   # 序不可换：先 path 后 service
        self.assertLess(ss, rl, log)   # 守卫落定在 systemd 段现行行为之前
        self.assertLess(rl, en, log)
        # 单元不被守卫删除（手改守卫语义保留）
        self.assertTrue((self.home / ".config/systemd/user/agorad.service").exists())
        # 全链绿：探针后才注册
        cfg = json.loads((self.home / ".config/opencode/opencode.json").read_text())
        self.assertIn("agora", cfg.get("mcp", {}))

    def test_no_guard_stop_when_inactive(self):
        self.seed_units(active=False)
        r = self.run_install()
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertTrue(all("stop agorad" not in l for l in self.sysctl_log()),
                        self.sysctl_log())  # 负控：非活跃零 stop
        self.assertTrue((self.home / ".config/systemd/user/agorad.service").exists())


class SystemdAbsent(InstallScenario):
    """断言④：systemctl 完全缺席 → 安装 exit 0 且零 agorad.* 单元文件落盘。"""

    def test_no_systemctl_exits_zero_without_units(self):
        noshim = self.fix / "noshim"
        noshim.mkdir()
        # PATH 影子目录：全量工具链接、确无真 systemctl（缺席＝command -v 不解析）
        seen = set()
        for d in ("/usr/bin", "/bin"):
            for p in Path(d).iterdir():
                if p.name == "systemctl" or p.name in seen or not os.access(p, os.X_OK):
                    continue
                seen.add(p.name)
                try:
                    os.symlink(p, noshim / p.name)
                except OSError:
                    pass
        os.symlink(shutil.which("opencode"), noshim / "opencode")
        env_path_only = True
        r = self.run_install(path_first=noshim, path_only=env_path_only)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        u = self.home / ".config/systemd/user"
        self.assertFalse((u / "agorad.service").exists())
        self.assertFalse((u / "agorad.path").exists())
        self.assertEqual([l for l in self.sysctl_log()], [])  # 零 systemctl 调用
        # legacy 全链绿：拉起→冒烟→探针→注册
        cfg = json.loads((self.home / ".config/opencode/opencode.json").read_text())
        self.assertIn("agora", cfg.get("mcp", {}))


class ProbeSourceLock(unittest.TestCase):
    """断言⑤：探针传牌面源级锁——token 只经 stdin 不上 argv 不落 stdout。"""

    src = (ROOT / "install.sh").read_text(encoding="utf-8")

    def test_request_built_from_token_file_and_sent_via_stdin(self):
        self.assertIn('probe_req="$(python3 - "$ROOT_TOKEN" <<\'PY\'', self.src)
        self.assertIn('json.loads(raw)["token"]', self.src)  # 已装 root.token JSON 取键
        self.assertIn('"arguments": {"_token": token}', self.src)  # v3 现行牌通道
        self.assertIn("printf '%s\\n' \"$probe_req\" |", self.src)  # 请求只经 stdin 喂壳

    def test_v4_meta_shape_banned(self):
        self.assertNotIn("_meta", self.src)  # v4 _meta.agora 键形禁入（照抄必败）

    def test_token_never_on_probe_argv_nor_stdout(self):
        # 探针命令两形态均不带牌（牌在请求体内走 stdin）
        self.assertIn('probe_run+=("agora-mcp")', self.src)
        self.assertIn('probe_run+=(python3 "$REPO/agora_mcp.py")', self.src)
        seg = self.src[self.src.index("probe_req="):self.src.index("探针 ok")]
        self.assertNotIn("$ROOT_TOKEN", seg.split("<<'PY'", 1)[1].split("PY\n", 1)[1] if "<<'PY'" in seg else seg)
        self.assertNotIn("echo \"$probe_req\"", self.src)  # 请求（含牌）零 stdout

    def test_refusal_import_is_cwd_independent(self):
        # 判据源 sys.path 挂包目录的父级——repo 仓根／pkg site-packages，cwd 无关（评审环 R1）
        self.assertIn("sys.path.insert(0, os.path.dirname(sys.argv[2]))", self.src)

    def test_probe_section_precedes_registration(self):  # Req: F452③ 后置源级锁
        def idx(marker):
            return next(i for i, l in enumerate(self.src.splitlines())
                        if l.startswith(marker))
        self.assertLess(idx("# ---- 11) 安装探针"), idx("# ---- 12) MCP 注册"))
        self.assertLess(idx("# ---- 12) MCP 注册"), idx("# ---- 15) skills 复制"))


if __name__ == "__main__":
    unittest.main()
