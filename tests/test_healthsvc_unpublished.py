"""Req: ag-6b38ac6e — unpublished 升级前 ls-remote 重核（F109 口径同步）。"""
from agorad.domain import DeliveryState
from agorad.healthsvc import KIND_UNPUBLISHED
from tests import test_v3_health_auth as base
from tests.test_v3_health_auth import DISPATCHER, GAP0_MS, MIN, PubGitxStub, _Base

A40, B40, C40, D40 = "a" * 40, "b" * 40, "c" * 40, "d" * 40


class RecheckGitxStub(PubGitxStub):
    def __init__(self):
        super().__init__()
        self.remote_sha, self.remote_raises, self.probes = None, False, 0
        self.local_tips["v3-runtime"] = B40  # 本地 tip（synced 判据）

    def publication_remote_sha(self, repo_dir, branch):
        self.probes += 1
        if self.remote_raises:
            raise RuntimeError("git ls-remote: 超时（>15s）")
        return self.remote_sha

    def ahead_from(self, repo_dir, base_sha, branch):
        if base_sha == D40:  # 远端严格领先本地（ahead==0）
            return 0
        if base_sha != A40:  # 他人先推：远端对象不在本地
            raise RuntimeError("对象不在本地")
        return 1


class TestUnpublishedRecheck(_Base):
    def setUp(self):
        super().setUp()
        self.gitx = RecheckGitxStub()
        self.health._gitx = self.gitx

    def _seed(self, tid, **over):
        return self.seed(tid, state="merged", updated_ms=self.clock.ms - 61 * MIN, commit=A40,
                         delivery=DeliveryState(mode="managed", status="delivered", commit=A40), **over)

    def test_synced_sha_skips_and_resolves(self):  # 断言1（含 ahead==0）
        tid = self._seed("ag-rc1")
        self.gitx.remote_raises = True
        self.health.tick()  # fail-open 拍入账（n=1，退避账在案）
        self.assertEqual(self.escalate_kinds(tid), [KIND_UNPUBLISHED])
        for sha in (B40, D40):  # 远端==本地 与 远端严格领先(ahead==0) 均归 synced
            self.health._unpub_esc[("/repo", "v3-runtime", DISPATCHER)] = (1, self.clock.ms, 1)
            self.gitx.remote_raises, self.gitx.remote_sha = False, sha
            self.health._unpub_probe.clear()
            self.clock.advance(GAP0_MS // 2)  # 窗内同步即 resolved，越窗亦不重拍
            self.health.tick()
            self.assertEqual(self.health._unpub_esc, {})
            self.clock.advance(GAP0_MS * 16)
            self.health.tick()
            self.assertEqual(self.escalate_kinds(tid), [KIND_UNPUBLISHED])

    def test_remote_behind_measured_ahead(self):  # 断言2＋(仓,支)去重
        for i, d in enumerate((DISPATCHER, "ses-d2")):
            self._seed(f"ag-rc2-{i}", dispatcher_sid=d, root_sid=d)
        self.gitx.remote_sha = A40
        self.health.tick()
        self.assertEqual(self.gitx.probes, 1)  # 两键共享单次 ls-remote
        self.assertEqual([self.escalate_kinds(f"ag-rc2-{i}") for i in (0, 1)], [[KIND_UNPUBLISHED]] * 2)
        body = self.bodies(DISPATCHER)[-1][1]
        self.assertIn("ahead=1", body)  # rev-list 实测推导
        self.assertNotIn("ahead=2", body)

    def test_empty_ls_remote_failopen(self):  # 断言3
        self._seed("ag-rc3")
        self.gitx.remote_sha = None  # 空输出（远端无此支）
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-rc3"), [KIND_UNPUBLISHED])
        self.assertIn("ahead=2", self.bodies(DISPATCHER)[-1][1])

    def test_ls_remote_timeout_failopen(self):  # 断言4＋fail 分区防逐 tick 阻塞
        self._seed("ag-rc4")
        self.gitx.remote_raises = True
        self.health.tick()
        self.assertEqual(self.escalate_kinds("ag-rc4"), [KIND_UNPUBLISHED])
        self.assertIn("ahead=2", self.bodies(DISPATCHER)[-1][1])
        self.clock.advance(GAP0_MS // 2)
        self.health.tick()
        self.assertEqual(self.gitx.probes, 1)

    def test_pubgitx_stub_unchanged_regression(self):  # 断言5
        self.health._gitx = base.PubGitxStub()
        self.assertFalse(hasattr(self.health._gitx, "publication_remote_sha"))
        tid = self._seed("ag-rc5")
        self.health.tick()  # 原语缺席 → getattr fail-open 照旧
        self.assertEqual(self.escalate_kinds(tid), [KIND_UNPUBLISHED])
        self.assertIn("ahead=2", self.bodies(DISPATCHER)[-1][1])

    def test_unverifiable_no_backoff_reset(self):
        tid = self._seed("ag-rc7")
        self.gitx.remote_sha = A40
        self.health.tick()  # 拍第 1 条（ahead0=1）
        self.clock.advance(GAP0_MS + 1_000)
        self.health.tick()  # 拍第 2 条（n=2, ahead0=1）
        self.gitx.remote_sha = C40  # 他人先推：unverifiable 不重置退避
        self.clock.advance(GAP0_MS + 1_000)
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid), [KIND_UNPUBLISHED] * 2)
        self.clock.advance(GAP0_MS * 3 + 1_000)  # 越 gap(2)：照常升级＋注记
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid), [KIND_UNPUBLISHED] * 3)
        self.assertIn("ahead=unverifiable", self.bodies(DISPATCHER)[-1][1])
        self.gitx.remote_sha = A40  # 切回可实测：仍在 gap(3) 内不误重置
        self.clock.advance(GAP0_MS * 2)
        self.health.tick()
        self.assertEqual(self.escalate_kinds(tid), [KIND_UNPUBLISHED] * 3)
