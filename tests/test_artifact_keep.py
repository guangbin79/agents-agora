"""Req: F291 — AGORA_GATE_ARTIFACT_KEEP 门产物保留旋钮：env 解析 fail-fast
＋DiskArtifactSink 每任务按目录名尾部 seq 保留最新 N 个（构造时存量收敛＋
每次落盘后剪枝；非合规命名/文件/他任务/符号链接一律不碰）。"""
import json
import os
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from agorad.gateverify import DiskArtifactSink
from agorad.main import artifact_keep_from_env


def _run(ts, phase, seq):
    return f"{ts}-{phase}-{seq:04d}"


class TestArtifactKeepFromEnv(unittest.TestCase):
    """F291 旋钮解析：缺省 50/覆盖/坏值 fail-fast（QUICK 同款文案）。"""

    def test_default_and_override(self):  # Req: F291
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(artifact_keep_from_env(), 50)
        with mock.patch.dict(os.environ,
                             {"AGORA_GATE_ARTIFACT_KEEP": "7"}, clear=True):
            self.assertEqual(artifact_keep_from_env(), 7)

    def test_invalid_values_fail_fast(self):  # Req: F291
        for raw in ("0", "-1", "abc", "2.5"):
            with self.subTest(raw=raw), \
                 mock.patch.dict(os.environ,
                                 {"AGORA_GATE_ARTIFACT_KEEP": raw},
                                 clear=True):
                with self.assertRaises(ValueError) as cm:
                    artifact_keep_from_env()
                self.assertIn("AGORA_GATE_ARTIFACT_KEEP", str(cm.exception))


class TestDiskArtifactSinkKeep(unittest.TestCase):
    """F291 剪枝行为：record 后按 seq 保留最大 N 个；构造时存量收敛。"""

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def _runs(self, tid="t1"):
        return sorted(int(p.name.rsplit("-", 1)[-1])
                      for p in (self.root / tid).iterdir() if p.is_dir())

    def _record(self, sink, tid="t1", n=1):
        return [sink.record(tid, "verify", "/env", "true", 0, f"out{i}",
                            1000 + i, 2000 + i * 10) for i in range(n)]

    def test_record_prunes_to_keep_largest_seqs(self):  # Req: F291
        sink = DiskArtifactSink(self.root, keep=3)
        self._record(sink, n=5)
        self.assertEqual(self._runs(), [3, 4, 5])
        d = next(p for p in (self.root / "t1").iterdir()
                 if p.name.endswith("-0005"))
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["rc"], 0)
        self.assertEqual((d / "output.log").read_text(encoding="utf-8"),
                         "out4")

    def test_init_prunes_existing(self):  # Req: F291
        tdir = self.root / "t1"
        tdir.mkdir(parents=True)
        for s in range(1, 7):
            (tdir / _run("20260101T000000", "verify", s)).mkdir()
        sink = DiskArtifactSink(self.root, keep=4)
        self.assertEqual(self._runs(), [3, 4, 5, 6])

    def test_non_run_names_other_tasks_symlinks_untouched(self):  # F291
        tdir = self.root / "t1"
        tdir.mkdir()
        for s in range(1, 4):
            (tdir / _run("20260101T000000", "verify", s)).mkdir()
        (tdir / "notes").mkdir()
        (tdir / "meta-loose.json").write_text("{}", encoding="utf-8")
        (tdir / "20260101T000000-verify-late").mkdir()  # 尾段非数字
        other = self.root / "t2" / _run("20260101T000000", "probe", 1)
        other.mkdir(parents=True)
        target = self.root / "outside"
        target.mkdir()
        (target / "payload.txt").write_text("p", encoding="utf-8")
        link = tdir / "20260101T000000-verify-9999"  # 合规名但是符号链接
        link.symlink_to(target, target_is_directory=True)
        sink = DiskArtifactSink(self.root, keep=2)
        sink.record("t1", "verify", "/env", "true", 0, "o", 1, 2)
        self.assertTrue((self.root / "t2" / _run("20260101T000000",
                                                 "probe", 1)).is_dir())
        self.assertTrue((tdir / "notes").is_dir())
        self.assertTrue((tdir / "meta-loose.json").is_file())
        self.assertTrue((tdir / "20260101T000000-verify-late").is_dir())
        self.assertTrue(link.is_symlink())
        self.assertTrue((target / "payload.txt").is_file())

    def test_default_keep_50(self):  # Req: F291
        sink = DiskArtifactSink(self.root)
        self._record(sink, n=51)
        self.assertEqual(len(self._runs()), 50)


if __name__ == "__main__":
    unittest.main()
