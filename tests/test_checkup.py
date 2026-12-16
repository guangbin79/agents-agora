"""agora-checkup 入仓版单测（ag-a0812b）：--weekly 汇总 fixture＋mail-bridge 容错＋AGORA_HOME 发现链。

判别力：base（未含本变更）无 scripts/agora-checkup.py——本文件收集即红（断言清单 f）。
夹具一律临时目录，不触真机 plaza；固定 now＝2026-12-08（周二），本周起点＝12-07 周一 00:00。
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))  # Req: F413 体检单源（agorad.installer）导入位
import agorad.installer

_spec = importlib.util.spec_from_file_location(
    "agora_checkup", REPO / "scripts" / "agora-checkup.py")
ck = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ck)

NOW = int(datetime(2026, 12, 8, 15, 0).timestamp())  # 2026-12-08 15:00 本地时（周二；本周起点=12-07 周一）


def _fixture_home(tmp, log_lines=(), defects_extra=""):
    """临时 plaza：checkup.log＋ops/defects.md 种子结构。"""
    home = Path(tmp) / "plaza"
    (home / "ops").mkdir(parents=True)
    if log_lines:
        (home / "checkup.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    (home / "ops" / "defects.md").write_text(
        "# agora 机制缺陷账本\n\n## 账目\n\n"
        "| 日期 | 缺陷 | 证据 | 影响 | 状态 |\n|------|------|------|------|------|\n"
        "| 2026-11-30 | 已裁决行（不入周报） | e | i | 修 |\n\n"
        "## 自动捕获（体检脚本追加，裁决后移入上表并删除本节对应行）\n" + defects_extra,
        encoding="utf-8")
    return home


def _fake_bridge(home, dump):
    """真发信路径夹具：可执行 mail-bridge 把 stdin 落盘。"""
    bridge = home / ".agora" / "mail-bridge.sh"
    bridge.parent.mkdir(parents=True, exist_ok=True)
    bridge.write_text(f'#!/bin/sh\ncat > "{dump}"\n', encoding="utf-8")
    bridge.chmod(0o755)


class WeeklyReportTest(unittest.TestCase):
    """断言清单 c)：周增量 fixture→邮件含本周异常行＋账本新行；无增量→本周无新增。"""

    LOG = (
        "12-01 09:00 异常x1",           # 上周残行：不入本周
        "  - 上周异常行：不在本周汇总",
        "12-08 09:00 ok",               # ok 行：不入周报
        "12-08 10:30 异常x2",
        "  - 服务探活：agorad 进程不在",
        "  - journal 膨胀：journal.git 1024M > 1G",
    )
    LEDGER = ("- 2026-12-08 10:30 服务探活：agorad 进程不在\n"
              "- 2026-12-08 10:30 journal 膨胀：journal.git 1024M > 1G\n")

    def test_weekly_with_increments(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = _fixture_home(tmp, self.LOG, self.LEDGER)
            dump = home / "mail-dump.txt"
            _fake_bridge(home, dump)
            subj, body = ck.weekly_report(ck.Paths(str(home)), now=NOW)
            for want in ("12-08 10:30 异常x2", "服务探活：agorad 进程不在",
                         "journal 膨胀：journal.git 1024M > 1G",
                         "- 2026-12-08 10:30 服务探活", "- 2026-12-08 10:30 journal 膨胀"):
                self.assertIn(want, body)
            self.assertNotIn("上周异常行", body)          # 跨周不汇总
            self.assertNotIn("已裁决行", body)            # 账目表行不入（只取「自动捕获」节）
            self.assertNotIn("12-08 09:00 ok", body)      # ok 行不入
            sent = dump.read_text(encoding="utf-8")
            self.assertIn(subj, sent)                     # 发信路径实走了 mail-bridge
            self.assertIn("12-08 10:30 异常x2", sent)

    def test_weekly_no_increments(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = _fixture_home(tmp, ("12-08 09:00 ok",))
            dump = home / "mail-dump.txt"
            _fake_bridge(home, dump)
            subj, body = ck.weekly_report(ck.Paths(str(home)), now=NOW)
            self.assertEqual(body, "本周无新增")
            self.assertIn("本周无新增", dump.read_text(encoding="utf-8"))


class MailBridgeFallbackTest(unittest.TestCase):
    """断言清单 d)：桥缺失不 crash，checkup.log 落 fallback 行。"""

    def test_weekly_missing_bridge(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = _fixture_home(tmp, ("12-08 10:30 异常x1", "  - 服务探活：agorad 进程不在"))
            p = ck.Paths(str(home))
            ck.weekly_report(p, now=NOW)  # 不抛即不 crash
            self.assertIn("mail-bridge 不可用", (home / "checkup.log").read_text(encoding="utf-8"))

    def test_notify_unexecutable_bridge_also_falls_back(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = _fixture_home(tmp)
            bridge = home / ".agora" / "mail-bridge.sh"
            bridge.parent.mkdir(parents=True)
            bridge.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")  # 存在但无执行位
            ck.notify(ck.Paths(str(home)), "subj", "body")
            self.assertIn("mail-bridge 不可用", (home / "checkup.log").read_text(encoding="utf-8"))

    def test_notify_bad_shebang_bridge_also_falls_back(self):
        # 评审环 F4：access 通过但 exec 失败（坏 shebang→ENOENT）不崩，同落 fallback 行
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = _fixture_home(tmp)
            bridge = home / ".agora" / "mail-bridge.sh"
            bridge.parent.mkdir(parents=True)
            bridge.write_text("#!/nonexistent-interpreter\nexit 0\n", encoding="utf-8")
            bridge.chmod(0o755)
            ck.notify(ck.Paths(str(home)), "subj", "body")  # 不抛即不 crash
            self.assertIn("mail-bridge 不可用", (home / "checkup.log").read_text(encoding="utf-8"))


class DiscoverHomeTest(unittest.TestCase):
    """交付①发现链：env → $HOME/.agora-home 指针 → 缺省（与 install.sh 顶部同契约）。"""

    def run_discover(self, env=None, pointer=None, home=None):
        old_env, old_home = os.environ.get("AGORA_HOME"), os.environ.get("HOME")
        try:
            if env is None:
                os.environ.pop("AGORA_HOME", None)
            else:
                os.environ["AGORA_HOME"] = env
            if home is not None:
                os.environ["HOME"] = home
            if pointer is not None and home is not None:
                (Path(home) / ".agora-home").write_text(pointer, encoding="utf-8")
            return ck.discover_home()
        finally:
            os.environ.pop("AGORA_HOME", None)
            if old_env is not None:
                os.environ["AGORA_HOME"] = old_env
            if old_home is not None:
                os.environ["HOME"] = old_home

    def test_env_wins(self):
        self.assertEqual(self.run_discover(env="/x/env-home", pointer="/x/ptr\n"), "/x/env-home")

    def test_pointer_second(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            self.assertEqual(self.run_discover(pointer="/x/ptr-home\nmore\n", home=tmp),
                             "/x/ptr-home")

    def test_bad_pointer_falls_to_default(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            (Path(tmp) / ".agora-home").write_bytes(b"\xff\xfe\xff")
            self.assertEqual(self.run_discover(home=tmp),
                             os.path.join(tmp, ".agents-agora-plaza"))


class HourlySmokeTest(unittest.TestCase):
    """小时面冒烟：sh 全绿桩→checkup.log 落一行 ok（run_checks 路径重构保真锚）＋容错守卫锚。"""

    def test_hourly_ok_writes_log(self):
        class R:
            returncode, stdout, stderr = 0, "0", ""
        real_sh = ck.sh
        real_svc = agorad.installer.service_home_problems  # Req: F413 服务面单源桩位
        agorad.installer.service_home_problems = lambda home, user_home=None: []
        ck.sh = lambda args, **kw: R()
        try:
            with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
                home = _fixture_home(tmp)
                ck.run_hourly(ck.Paths(str(home)), now=NOW)
                self.assertIn(" ok", (home / "checkup.log").read_text(encoding="utf-8"))
        finally:
            ck.sh = real_sh
            agorad.installer.service_home_problems = real_svc

    def test_view_updated_ms_null_no_crash(self):
        # 评审环 F2：view JSON 携显式 null updated_ms（domain int|None）不崩，照常出问题条
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = _fixture_home(tmp)
            view = home / "view" / "tasks"
            view.mkdir(parents=True)
            (view / "t1.json").write_text(
                '{"id":"ag-t1","state":"running","updated_ms":null}\n', encoding="utf-8")

            class R:  # status CLI 桩：判 stale_candidate
                returncode, stdout, stderr = 0, "stale_candidate ...", ""
            class Du:  # 其余外部工具桩：journal 小、diff 无漂移
                returncode, stdout, stderr = 0, "0", ""
            calls = {"n": 0}

            def fake_sh(args, **kw):
                calls["n"] += 1
                return R() if args[0].endswith("/agora") else Du()

            real_sh = ck.sh
            ck.sh = fake_sh
            try:
                problems = ck.run_checks(ck.Paths(str(home)), now=NOW)
            finally:
                ck.sh = real_sh
            self.assertTrue(any("僵态候选" in q for q in problems), problems)

    def test_append_log_bad_home_no_crash(self):
        # 评审环 F1：坏指针目录（log 不可写）不崩（与 capture_defects 同容错契约）
        p = ck.Paths("/tmp/opencode/nonexistent-home-dir-for-f1")
        ck.append_log(p, ["服务探活：agorad 进程不在"], now=NOW)  # 不抛即不 crash

    def test_notify_bridge_nonzero_exit_falls_back(self):
        # 评审环 OCR-1：桥存在可执行但发信失败（非零 rc）＝邮件静默丢失面，须落 fallback 行
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = _fixture_home(tmp)
            bridge = home / ".agora" / "mail-bridge.sh"
            bridge.parent.mkdir(parents=True)
            bridge.write_text("#!/bin/sh\necho sendmail failed >&2\nexit 3\n", encoding="utf-8")
            bridge.chmod(0o755)
            ck.notify(ck.Paths(str(home)), "subj", "body")
            log = (home / "checkup.log").read_text(encoding="utf-8")
            self.assertIn("mail-bridge 不可用", log)
            self.assertIn("sendmail failed", log)  # stderr 摘要优先于 rc（有 stderr 时不带 rc=3）

    def test_capture_to_missing_ledger_lands_in_section(self):
        # 评审环 OCR-5：账本缺失时先落节头，追加行须落「自动捕获」节内才进周报汇总
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = _fixture_home(tmp)
            os.remove(home / "ops" / "defects.md")
            p = ck.Paths(str(home))
            ck.capture_defects(p, ["服务探活：agorad 进程不在"], now=NOW)
            text = (home / "ops" / "defects.md").read_text(encoding="utf-8")
            self.assertIn(ck.DEFECTS_SECTION, text)
            _, ledger = ck.collect_weekly(p, now=NOW)
            self.assertEqual(len(ledger), 1)
            self.assertIn("服务探活", ledger[0])

    def test_capture_existing_ledger_without_section_gets_header(self):
        # 评审环 R2-2：账本存在但被截掉「自动捕获」节——补节头，追加行不落节外
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = _fixture_home(tmp)
            (home / "ops" / "defects.md").write_text("# agora 机制缺陷账本\n\n## 账目\n\n| x |\n",
                                                     encoding="utf-8")
            p = ck.Paths(str(home))
            ck.capture_defects(p, ["服务探活：agorad 进程不在"], now=NOW)
            _, ledger = ck.collect_weekly(p, now=NOW)
            self.assertEqual(len(ledger), 1)
            self.assertIn("服务探活", ledger[0])

    def test_capture_bad_bytes_ledger_no_crash(self):
        # 评审环 R2-1：人工编辑面非 UTF-8 存盘——capture/collect 都不崩
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = _fixture_home(tmp)
            (home / "ops" / "defects.md").write_bytes(b"bad \xb4\xed bytes\n")
            p = ck.Paths(str(home))
            ck.capture_defects(p, ["服务探活：agorad 进程不在"], now=NOW)  # 不抛即不 crash
            ck.collect_weekly(p, now=NOW)
            text = (home / "ops" / "defects.md").read_bytes().decode("utf-8", errors="replace")
            self.assertIn(ck.DEFECTS_SECTION, text)

    def test_parse_log_ts_feb29_leap_carrier(self):
        # 评审环 OCR-4：02-29 行（闰年载体）可解析；归非闰年仍 None
        leap = int(datetime(2028, 3, 1, 10, 0).timestamp())
        self.assertIsNotNone(ck.parse_log_ts("02-29 09:00 异常x1", leap))
        self.assertIsNone(ck.parse_log_ts("02-29 09:00 异常x1", NOW))  # 2026 非闰年

    def test_capture_dedup_key_stable_across_ages(self):
        # 评审环 OCR-6：波动量（min/M）已移出首行——同问题不同龄两次捕获只落一行
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = _fixture_home(tmp)
            p = ck.Paths(str(home))
            q1 = "done 滞留：ag-t1 未终态（合并门卡住？）——看 board 明细/verify 报因\n  updated 31min 前"
            q2 = "done 滞留：ag-t1 未终态（合并门卡住？）——看 board 明细/verify 报因\n  updated 91min 前"
            ck.capture_defects(p, [q1], now=NOW)
            ck.capture_defects(p, [q2], now=NOW + 3600)
            rows = [ln for ln in (home / "ops" / "defects.md").read_text(encoding="utf-8").splitlines()
                    if ln.startswith("- ")]
            self.assertEqual(len(rows), 1, rows)


class V3ResidueSingleLineTest(unittest.TestCase):
    """Req: F413 v3 残留只报一行（不迁移；其余体检跳过）。"""

    def test_run_checks_v3_residue_only_line(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = Path(tmp) / "plaza"
            (home / ".agora").mkdir(parents=True)
            (home / ".agora" / "service.json").write_text(json.dumps(
                {"pid": 1, "port": 1, "started": 1.0, "version": "0", "oc_version": "x",
                 "api_version": 3, "storage_version": 3, "backend": "git"}) + "\n",
                encoding="utf-8")
            self.assertEqual(ck.run_checks(ck.Paths(str(home)), now=NOW),
                             ["v3 残留：不在原地升级——把目录改名挪开，或把 AGORA_HOME 指到全新目录"])


class PayloadVersionSrcTest(unittest.TestCase):
    """Req: F413 漂移源读 PAYLOAD_VERSION 记录的仓（不写死路径）；缺位回落缺省装位。"""

    def test_src_from_payload_version(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            home = Path(tmp) / "plaza"
            pv = home / ".agora" / "agorad"
            pv.mkdir(parents=True)
            (pv / "PAYLOAD_VERSION").write_text("/tmp/repo-x\nabc\n", encoding="utf-8")
            self.assertEqual(ck.Paths(str(home)).src, "/tmp/repo-x")

    def test_src_fallback_default(self):
        with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
            self.assertEqual(ck.Paths(str(tmp)).src,
                             os.path.join(os.path.expanduser("~"), "agents-agora"))


if __name__ == "__main__":
    unittest.main()
