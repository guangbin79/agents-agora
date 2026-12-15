"""Req: F376 — LedgerService 审计账本运维测试。

get 全角色只读快照（字段/view_lag=None 禁伪造 0/零写零 tx/投影 dict
透传）；export root-only＋stale 零 dest 零 record＋postcheck 清 dest＋
replay 零二次 backup＋崩溃删 record 重试同结果＋导出面零凭据；
switch/rollback root-only＋stale 双目录零动作无 .swapped＋not_siblings/
new_home_incomplete/foreign_ledger 错误映射＋成功互换＋清单重锚恰吸收
审计 tx＋后续业务 tx 照常阻止 rollback＋replay 不重换＋崩窗恢复采纳；
所有拒绝 get_operation None 且 tx_count 不变；ledger.py 源面禁 git
字面量与 journal 目录字样（字面量圈禁同款）。
"""
import ast
import json
import os
import re
import shutil
import sys
import unittest
from pathlib import Path

from agorad.api import ApiError
from agorad.application import ledger as ledger_module
from agorad.application.ledger import LedgerService
from agorad.application.operation import OperationService
from agorad.gitcutover import BACKEND, MARKER, SWITCH_MANIFEST
from agorad.gitcutover import rollback as raw_rollback
from agorad.gitcutover import switch as raw_switch
from agorad.gitstore import SCHEMA_VERSION, GitStore
from tests import v3_harness as harness

ROOT = Path(__file__).resolve().parent.parent.parent

A_EXPORT, A_SWITCH, A_ROLLBACK = ("ledger.export", "ledger.switch",
                                  "ledger.rollback")

# 拒绝矩阵用例名→case 自带 operation_id（逐例零账断言寻址）
REJECT_OPIDS = {"export actor": "op-x", "export head": "op-h", "export head upper":
                "op-hu", "export out empty": "op-o", "export out non-str":
                "op-o2", "export opid slash": "a/b", "export opid colon":
                "a:b", "export opid travel": "../x", "export opid empty": "",
                "export out in home": "op-in", "export out is home":
                "op-home", "switch role": "op-sw", "switch head": "op-sh",
                "switch new_home": "op-sn", "rollback role": "op-rb",
                "rollback head": "op-rh"}


def _restore(module, name, value):
    setattr(module, name, value)


class _Base(unittest.TestCase):
    PRINCIPAL = "pr-root"
    CLOCK_MS = 1_700_000_000_000

    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.ops = OperationService(self.store, clock=lambda: self.CLOCK_MS)
        self.svc = LedgerService(self.store, self.home.path, self.ops,
                                 clock=lambda: self.CLOCK_MS)
        with self.store.uow():
            self.store.insert_message(ts_ms=1, task_id="t-seed", kind="note",
                                      from_sid="s", to_sid="d",
                                      body="seed glpat-SEEDTOKEN000 body")
        self.head = self.store.head
        self.txs0 = self.store.tx_count
        # 外部 secret 文件（凭据族真源在 home/credentials——导出面禁入）
        self.home.write_credential("t-seed", "glpat-SECRET-VALUE")

    # ---- 设施 ----

    def new_home(self, name="new-home"):
        """合格 switch 目标（同级目录＋journal 在位＋完成标记＋零外来账本）。"""
        dst = self.home.path.parent / name
        self.addCleanup(shutil.rmtree, dst, True)
        shutil.copytree(self.home.path, dst, symlinks=True)
        (dst / MARKER).write_text("complete\n", encoding="utf-8")
        return dst

    def out_dir(self, name="exp-out"):
        p = self.home.path.parent / name
        self.addCleanup(shutil.rmtree, p, True)
        return p

    def deny(self, fn, code, action, op_id):
        """拒绝矩阵通用断言：错误码＋零账＋零 tx（形坏 op_id 免探针——
        get_operation 同形校验会拒，账面断言由零 tx 覆盖）。"""
        before = self.store.tx_count
        with self.assertRaises(ApiError) as ctx:
            fn()
        self.assertEqual(ctx.exception.code, code, str(ctx.exception))
        seg = re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._:@+-]*", op_id or "")
        if seg and ":" not in op_id:
            self.assertIsNone(self.store.get_operation(self.PRINCIPAL, action,
                                                       op_id))
        self.assertEqual(self.store.tx_count, before)

    def switched(self, op_id="sw-1"):
        """服务面完成一次 switch：返回 (new_home 路径, 审计后 head, 审计后 tx)。"""
        new = self.new_home()
        self.svc.switch(self.PRINCIPAL, "root", self.head, str(new), op_id)
        st2 = GitStore(self.home.state)
        try:
            return new, st2.head, st2.tx_count
        finally:
            st2.close()

    def fresh(self, home=None):
        """重开重放的新 store 实例（跨实例内存面不自动跟随——互换/落账
        后的账面断言一律经此，注入面只作陈旧边界钉子）。"""
        st = GitStore((home or self.home.path) / "state")
        self.addCleanup(st.close)
        return st


class TestGet(_Base):
    def test_get_fields_all_roles_zero_write(self):  # Req: F376
        for role in ("root", "dispatcher", "worker"):
            out = self.svc.get(self.PRINCIPAL, role)
            self.assertEqual(out, {"backend": BACKEND,
                                   "schema_version": SCHEMA_VERSION,
                                   "head": self.head, "view_lag": None})
        self.assertEqual(self.store.tx_count, self.txs0)  # 零写零 tx

    def test_get_view_lag_provider_semantics(self):  # Req: F376
        self.assertIsNone(
            LedgerService(self.store, self.home.path, self.ops,
                          view_head=lambda: None,
                          clock=lambda: self.CLOCK_MS).get("p", "worker")
            ["view_lag"])  # provider 返回 None→None（禁伪造 0）
        proj = {"commits": 3, "seconds": 1.5}
        self.assertEqual(
            LedgerService(self.store, self.home.path, self.ops,
                          view_head=lambda: proj,
                          clock=lambda: self.CLOCK_MS).get("p", "worker")
            ["view_lag"], proj)  # 投影 dict 原样透传
        self.assertIsNone(
            LedgerService(self.store, self.home.path, self.ops,
                          view_head=lambda: "junk",
                          clock=lambda: self.CLOCK_MS).get("p", "worker")
            ["view_lag"])  # 非 dict 不可信→None


class TestExport(_Base):
    def test_export_success_artifacts_and_record(self):  # Req: F376
        out = self.out_dir()
        r = self.svc.export(self.PRINCIPAL, "root", self.head, str(out),
                            "exp-1")
        dest = out / "exp-1"
        self.assertEqual(r["dest"], str(dest))
        self.assertEqual(r["backend"], BACKEND)
        self.assertEqual((r["head"], r["txs"]), (self.head, self.txs0))
        self.assertEqual(r["counts"]["messages"], 1)
        self.assertEqual(r["counts"]["events"], 0)
        bundle = Path(r["bundle"])
        self.assertEqual(bundle.name, "journal.bundle")
        self.assertTrue(bundle.is_file())
        self.assertEqual(os.stat(bundle).st_mode & 0o777, 0o600)  # 0600 落位
        manifest = json.loads((dest / "manifest.json").read_text("utf-8"))
        self.assertEqual((manifest["head"], manifest["bundle"]),
                         (self.head, "journal.bundle"))
        self.assertTrue((dest / "state" / "ledger.json").is_file())
        self.assertTrue((dest / "events.jsonl").is_file())
        self.assertTrue((dest / "state" / "messages").is_dir())
        led = (dest / "state" / "ledger.json").read_text("utf-8")
        self.assertIn("excluded", led)  # credentials 面占位
        self.assertNotIn("glpat-SECRET-VALUE", led)  # 外部 secret 不入
        self.assertNotIn("glpat-SECRET-VALUE",
                         (dest / "manifest.json").read_text("utf-8"))
        self.assertIsNotNone(self.store.get_operation(
            self.PRINCIPAL, A_EXPORT, "exp-1"))  # 审计落账
        self.assertEqual(self.store.tx_count, self.txs0 + 1)  # 恰审计一笔

    def test_export_replay_no_second_backup(self):  # Req: F376
        out = self.out_dir()
        args = (self.PRINCIPAL, "root", self.head, str(out), "exp-1")
        r1 = self.svc.export(*args)
        bundle = Path(r1["bundle"])
        st_before = os.stat(bundle)
        r2 = self.svc.export(*args)
        self.assertEqual(r2, r1)  # 幂等重放恒返首结果
        self.assertEqual(os.stat(bundle), st_before)  # 零二次 backup
        self.assertEqual(self.store.tx_count, self.txs0 + 1)  # 零新账

    def test_export_stale_zero_dest_zero_record(self):  # Req: F376
        out = self.out_dir()
        self.deny(lambda: self.svc.export(self.PRINCIPAL, "root",
                                          "0" * 40, str(out), "exp-stale"),
                  "version_conflict", A_EXPORT, "exp-stale")
        self.assertFalse((out / "exp-stale").exists())  # 零 dest

    def test_export_root_only(self):  # Req: F376
        out = self.out_dir()
        for role in ("worker", "dispatcher"):
            self.deny(lambda r=role: self.svc.export(self.PRINCIPAL, r,
                                                     self.head, str(out),
                                                     "exp-r"),
                      "unauthorized", A_EXPORT, "exp-r")
        self.assertFalse(out.exists())  # 零 FS

    def test_export_postcheck_moves_head_cleans_dest(self):  # Req: F376
        out = self.out_dir()
        real = ledger_module.export_home

        def racing(home, out=None):  # 派生前业务 tx 前移 journal
            side = GitStore(self.home.state)
            try:
                with side.uow():
                    side.insert_message(ts_ms=2, task_id="t-seed",
                                        kind="note", from_sid="s",
                                        to_sid="d", body="race")
            finally:
                side.close()
            return real(home, out=out)

        ledger_module.export_home = racing
        self.addCleanup(_restore, ledger_module, "export_home", real)
        with self.assertRaises(ApiError) as ctx:
            self.svc.export(self.PRINCIPAL, "root", self.head, str(out),
                            "exp-race")
        self.assertEqual(ctx.exception.code, "version_conflict")
        self.assertFalse((out / "exp-race").exists())  # postcheck 清 dest
        self.assertIsNone(self.store.get_operation(
            self.PRINCIPAL, A_EXPORT, "exp-race"))  # 零 record
        self.assertEqual(self.fresh().tx_count, self.txs0 + 1)  # 恰竞态业务笔

    def test_export_crash_retry_same_result_no_new_backup(self):  # Req: F376
        out = self.out_dir()
        real = ledger_module.export_home

        class Boom(Exception):
            pass

        def crashed(home, out=None):  # 崩窗：派生完成、record 未落
            real(home, out=out)
            raise Boom()

        ledger_module.export_home = crashed
        with self.assertRaises(Boom):
            self.svc.export(self.PRINCIPAL, "root", self.head, str(out),
                            "exp-crash")
        ledger_module.export_home = real
        self.addCleanup(_restore, ledger_module, "export_home", real)
        dest = out / "exp-crash"
        self.assertTrue((dest / "journal.bundle").is_file())  # 崩窗残场
        self.assertIsNone(self.store.get_operation(
            self.PRINCIPAL, A_EXPORT, "exp-crash"))
        bundle = dest / "journal.bundle"
        st_before = os.stat(bundle)
        r = self.svc.export(self.PRINCIPAL, "root", self.head, str(out),
                            "exp-crash")  # 重试＝证据采纳（禁二次 backup）
        self.assertEqual((r["head"], r["txs"]), (self.head, self.txs0))
        self.assertEqual(r["counts"]["messages"], 1)
        self.assertEqual(os.stat(bundle), st_before)  # 零新 backup
        self.assertIsNotNone(self.store.get_operation(
            self.PRINCIPAL, A_EXPORT, "exp-crash"))  # 补落账
        self.assertEqual(self.store.tx_count, self.txs0 + 1)
        self.assertTrue((dest / "manifest.json").is_file())  # 清单刷新
        r2 = self.svc.export(self.PRINCIPAL, "root", self.head, str(out),
                             "exp-crash")
        self.assertEqual(r2, r)  # 重试同结果（重放恒定）

    def test_export_recover_failures_mapped_and_bundle_kept(self):  # Req: F376
        out = self.out_dir()
        real = ledger_module.export_home

        def crashed(home, out=None):  # 崩窗：bundle 在、record 未落
            real(home, out=out)
            raise RuntimeError("boom")

        ledger_module.export_home = crashed
        with self.assertRaises(RuntimeError):
            self.svc.export(self.PRINCIPAL, "root", self.head, str(out),
                            "exp-rc")
        ledger_module.export_home = real
        self.addCleanup(_restore, ledger_module, "export_home", real)
        dest = out / "exp-rc"
        bundle = dest / "journal.bundle"
        # bundle 校验不过＝无锚拒（state_conflict）且 dest 保全（锚不可毁）
        (dest / "journal.bundle").write_bytes(b"corrupt")
        with self.assertRaises(ApiError) as ctx:
            self.svc.export(self.PRINCIPAL, "root", self.head, str(out),
                            "exp-rc")
        self.assertEqual(ctx.exception.code, "state_conflict")
        self.assertTrue(bundle.is_file())  # 拒绝不清 dest（bundle 是锚）
        self.assertIsNone(self.store.get_operation(
            self.PRINCIPAL, A_EXPORT, "exp-rc"))
        # 恢复面重建期间 journal 前移＝postcheck version_conflict（零账）
        dest2 = out / "exp-rc2"
        ledger_module.export_home = crashed
        with self.assertRaises(RuntimeError):
            self.svc.export(self.PRINCIPAL, "root", self.head, str(out),
                            "exp-rc2")
        ledger_module.export_home = real
        real2 = ledger_module.export_home

        def racing(home, out=None):  # 锚验证后业务 tx 前移
            side = GitStore(self.home.state)
            try:
                with side.uow():
                    side.insert_message(ts_ms=4, task_id="t-seed",
                                        kind="note", from_sid="s",
                                        to_sid="d", body="rc-race")
            finally:
                side.close()
            return real2(home, out=out)

        ledger_module.export_home = racing
        self.addCleanup(_restore, ledger_module, "export_home", real)
        with self.assertRaises(ApiError) as ctx:
            self.svc.export(self.PRINCIPAL, "root", self.head, str(out),
                            "exp-rc2")
        self.assertEqual(ctx.exception.code, "version_conflict")
        self.assertIsNone(self.store.get_operation(
            self.PRINCIPAL, A_EXPORT, "exp-rc2"))
        self.assertTrue((dest2 / "journal.bundle").is_file())  # dest 保全


class TestSwitch(_Base):
    def test_switch_success_swap_manifest_audit(self):  # Req: F376
        new = self.new_home()
        home_digest = harness.digest_tree(self.home.path)
        r = self.svc.switch(self.PRINCIPAL, "root", self.head, str(new),
                            "sw-1")
        self.assertEqual(r["switched_to"], str(self.home.path))
        self.assertEqual(r["old_home_at"],
                         str(self.home.path) + ".swapped")
        self.assertEqual((r["head"], r["txs"]), (self.head, self.txs0))
        self.assertNotIn("smoke_tasks", r)  # 原始 report 禁透传
        self.assertFalse(new.exists())  # new home 已互换上名
        swapped = Path(str(self.home.path) + ".swapped")
        self.assertTrue(swapped.is_dir())
        manifest_path = self.home.path / SWITCH_MANIFEST
        self.assertTrue(manifest_path.is_file())
        st2 = self.fresh()
        self.assertEqual(st2.tx_count, self.txs0 + 1)  # 恰审计一笔
        self.assertIsNotNone(st2.get_operation(
            self.PRINCIPAL, A_SWITCH, "sw-1"))  # 审计落账在「新」账
        manifest = json.loads(manifest_path.read_text("utf-8"))
        # 重锚恰吸收审计 tx：清单锚＝落账后 head/tx
        self.assertEqual((manifest["head"], manifest["txs"]),
                         (st2.head, st2.tx_count))
        self.assertEqual((r["head"], r["txs"]),
                         (self.head, self.txs0))  # 结果＝切换时锚
        self.assertIsNone(self.store.get_operation(
            self.PRINCIPAL, A_SWITCH, "sw-1"))  # 注入面陈旧（互换语义）
        self.assertEqual(harness.digest_tree(swapped), home_digest)  # 旧内容迁出

    def test_switch_replay_no_reswap(self):  # Req: F376
        new, _head1, txs1 = self.switched()
        manifest_path = self.home.path / SWITCH_MANIFEST
        raw = manifest_path.read_bytes()
        r2 = self.svc.switch(self.PRINCIPAL, "root", self.head, str(new),
                             "sw-1")
        self.assertEqual((r2["head"], r2["txs"]), (self.head, self.txs0))
        st2 = self.fresh()
        self.assertEqual(st2.tx_count, txs1)  # 零新账零重换
        self.assertIsNotNone(st2.get_operation(self.PRINCIPAL, A_SWITCH,
                                               "sw-1"))
        self.assertEqual(manifest_path.read_bytes(), raw)  # 清单零触碰

    def test_switch_stale_zero_action(self):  # Req: F376
        new = self.new_home()
        home_digest = harness.digest_tree(self.home.path)
        new_digest = harness.digest_tree(new)
        self.deny(lambda: self.svc.switch(self.PRINCIPAL, "root", "0" * 40,
                                          str(new), "sw-stale"),
                  "version_conflict", A_SWITCH, "sw-stale")
        self.assertEqual(harness.digest_tree(self.home.path), home_digest)
        self.assertEqual(harness.digest_tree(new), new_digest)  # 双目录零动作
        self.assertFalse(Path(str(self.home.path) + ".swapped").exists())

    def test_switch_root_only(self):  # Req: F376
        new = self.new_home()
        home_digest = harness.digest_tree(self.home.path)
        new_digest = harness.digest_tree(new)
        for role in ("worker", "dispatcher"):
            self.deny(lambda r=role: self.svc.switch(self.PRINCIPAL, r,
                                                     self.head, str(new),
                                                     "sw-r"),
                      "unauthorized", A_SWITCH, "sw-r")
        self.assertEqual(harness.digest_tree(self.home.path), home_digest)
        self.assertEqual(harness.digest_tree(new), new_digest)
        self.assertFalse(Path(str(self.home.path) + ".swapped").exists())

    def test_switch_not_siblings(self):  # Req: F376
        far = self.home.path.parent / "far-place"
        far.mkdir()
        self.addCleanup(shutil.rmtree, far, True)
        new = self.new_home("new-home")
        dst = far / "new-home"
        shutil.copytree(new, dst)
        self.addCleanup(shutil.rmtree, dst, True)
        (dst / MARKER).write_text("complete\n", encoding="utf-8")
        home_digest = harness.digest_tree(self.home.path)
        self.deny(lambda: self.svc.switch(self.PRINCIPAL, "root", self.head,
                                          str(dst), "sw-far"),
                  "state_conflict", A_SWITCH, "sw-far")  # not_siblings 映射
        self.assertEqual(harness.digest_tree(self.home.path), home_digest)
        self.assertTrue(dst.exists())

    def test_switch_new_home_incomplete(self):  # Req: F376
        new = self.new_home()
        (new / MARKER).unlink()  # 完成标记缺席
        home_digest = harness.digest_tree(self.home.path)
        self.deny(lambda: self.svc.switch(self.PRINCIPAL, "root", self.head,
                                          str(new), "sw-inc"),
                  "state_conflict", A_SWITCH, "sw-inc")
        self.assertEqual(harness.digest_tree(self.home.path), home_digest)
        self.assertFalse(Path(str(self.home.path) + ".swapped").exists())

    def test_switch_foreign_ledger(self):  # Req: F376
        new = self.new_home()
        (new / "state" / "agora.db").write_bytes(b"foreign")  # 异源混账
        self.deny(lambda: self.svc.switch(self.PRINCIPAL, "root", self.head,
                                          str(new), "sw-fgn"),
                  "state_conflict", A_SWITCH, "sw-fgn")
        self.assertFalse(Path(str(self.home.path) + ".swapped").exists())

    def test_switch_crash_recovery_adopts_and_audits(self):  # Req: F376
        new = self.new_home()
        raw_switch(self.home.path, new)  # 崩窗模拟：互换完成、审计未落
        swapped = Path(str(self.home.path) + ".swapped")
        self.assertTrue(swapped.is_dir())
        r = self.svc.switch(self.PRINCIPAL, "root", self.head, str(new),
                            "sw-crash")
        self.assertEqual((r["head"], r["txs"]), (self.head, self.txs0))
        self.assertNotIn("smoke_tasks", r)
        st2 = self.fresh()
        self.assertEqual(st2.tx_count, self.txs0 + 1)  # 恰补审计一笔
        self.assertIsNotNone(st2.get_operation(self.PRINCIPAL, A_SWITCH,
                                               "sw-crash"))
        manifest = json.loads(
            (self.home.path / SWITCH_MANIFEST).read_text("utf-8"))
        self.assertEqual((manifest["head"], manifest["txs"]),
                         (st2.head, st2.tx_count))  # 补重锚
        self.assertTrue(swapped.is_dir())  # 零重换

    def test_switch_crash_audit_landed_adopt_zero_write(self):  # Req: F376
        new = self.new_home()
        raw_switch(self.home.path, new)
        st2 = self.fresh()
        tmp = OperationService(st2, clock=lambda: self.CLOCK_MS)
        manual = {"switched_to": "x", "manual": True}
        out = tmp.execute(
            action=A_SWITCH, principal_id=self.PRINCIPAL,
            operation_id="sw-crash2",
            payload={"new_home": str(new)},
            expected_version=self.head,
            current_version=lambda: self.head,
            mutate=lambda: manual)
        manifest_path = self.home.path / SWITCH_MANIFEST
        raw_manifest = manifest_path.read_bytes()
        r = self.svc.switch(self.PRINCIPAL, "root", self.head, str(new),
                            "sw-crash2")
        self.assertEqual(r, out.result)  # 审计已落＝账内结果恒定回放
        self.assertEqual(st2.tx_count, self.txs0 + 1)  # 零新写
        self.assertEqual(manifest_path.read_bytes(), raw_manifest)

    def test_switch_fence_empty_uow_zero_tx(self):  # Req: F376
        new = self.new_home()
        real = ledger_module.switch

        def probed(old, new_home):  # 围栏内断言：注入面零 tx（空 UoW）
            self.assertEqual(self.store.tx_count, self.txs0)
            return real(old, new_home)

        ledger_module.switch = probed
        self.addCleanup(_restore, ledger_module, "switch", real)
        self.svc.switch(self.PRINCIPAL, "root", self.head, str(new), "sw-f")
        self.assertEqual(self.fresh().tx_count, self.txs0 + 1)  # 恰审计一笔

    def test_switch_cross_gen_opid_idempotency_not_crash(self):  # Req: F376
        # A→B→A→B 同 op_id 跨代重试：settle 面 execute 转译裸 frozen
        # ApiError 直穿围栏 CM＝FrozenInstanceError 崩溃——必须接壳转出
        # 结构化 idempotency_conflict（不崩、零半账）
        new, head1, txs1 = self.switched("sw-x")
        self.svc.rollback(self.PRINCIPAL, "root", head1, str(new),
                          "rb-x")  # 回到 A（A 账＋rollback 审计）
        head_a2 = self.fresh().head
        with self.assertRaises(ApiError) as ctx:  # 同 op_id 三段重试
            self.svc.switch(self.PRINCIPAL, "root", head_a2, str(new),
                            "sw-x")  # B 账旧 record canonical 不符
        self.assertEqual(ctx.exception.code, "idempotency_conflict")
        st2 = self.fresh()
        self.assertEqual(st2.tx_count, txs1)  # 撞账零新写（seg1 record 原样）
        self.assertIsNotNone(st2.get_operation(self.PRINCIPAL, A_SWITCH,
                                               "sw-x"))
        self.assertTrue((self.home.path / SWITCH_MANIFEST).is_file())


class TestSwitchSelfReference(_Base):
    """Req: F378 加固——switch 自指 new_home 拒（规范化后、replay 前：
    零 manifest/零 FS/零 operation）；rollback 不改。"""

    def test_switch_self_home_invalid_zero_side(self):  # Req: F378
        before = self.store.tx_count
        for new_home in (str(self.home.path),
                         str(self.home.path / "state" / "..")):  # 归一后同址
            with self.subTest(new_home=new_home):
                with self.assertRaises(ApiError) as cm:
                    self.svc.switch(self.PRINCIPAL, "root", self.head,
                                    new_home, "op-self")
                self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertIsNone(self.store.get_operation(
            self.PRINCIPAL, A_SWITCH, "op-self"))  # 零 operation
        self.assertEqual(self.store.tx_count, before)  # 零账
        self.assertFalse((self.home.path / SWITCH_MANIFEST).exists())
        self.assertFalse(  # 零 FS 动作（无互换残迹）
            Path(str(self.home.path) + ".swapped").exists())

    def test_rollback_self_home_unchanged_semantics(self):  # Req: F378
        # rollback 自指行为不在本加固范围（现状照旧：原语内防丢门裁决）
        with self.assertRaises(ApiError) as cm:
            self.svc.rollback(self.PRINCIPAL, "root", self.head,
                              str(self.home.path), "op-rself")
        self.assertEqual(cm.exception.code, "state_conflict")
        self.assertIsNone(self.store.get_operation(
            self.PRINCIPAL, A_ROLLBACK, "op-rself"))


class TestRollback(_Base):
    def test_rollback_success_restores_old_home(self):  # Req: F376
        new, head1, txs1 = self.switched()
        r = self.svc.rollback(self.PRINCIPAL, "root", head1, str(new), "rb-1")
        self.assertEqual(r["rolled_back_to"], str(self.home.path))
        self.assertEqual(r["v3_home_at"], str(new))
        self.assertEqual((r["head"], r["txs"]), (head1, txs1))
        self.assertFalse((self.home.path / SWITCH_MANIFEST).exists())  # 还原
        self.assertTrue((new / SWITCH_MANIFEST).is_file())  # 换出面迁走
        self.assertFalse(Path(str(self.home.path) + ".swapped").exists())
        st2 = self.fresh()  # 还原账＋审计（经重开重放——注入面不自动跟随）
        self.assertEqual(st2.tx_count, self.txs0 + 1)
        self.assertIsNotNone(st2.get_operation(self.PRINCIPAL, A_ROLLBACK,
                                               "rb-1"))
        self.assertIsNone(self.store.get_operation(
            self.PRINCIPAL, A_ROLLBACK, "rb-1"))  # 注入面陈旧边界钉子
        self.assertEqual(self.store.head, self.head)  # 注入面快照冻结
        # 重试＝重放/采纳零重换
        r2 = self.svc.rollback(self.PRINCIPAL, "root", head1, str(new), "rb-1")
        self.assertEqual(r2, r)
        self.assertEqual(st2.tx_count, self.txs0 + 1)
        self.assertTrue((new / SWITCH_MANIFEST).is_file())

    def test_rollback_blocked_after_business_tx(self):  # Req: F376
        new, _head1, txs1 = self.switched()
        st2 = self.fresh()
        with st2.uow():  # 业务 tx 前移 journal
            st2.insert_message(ts_ms=3, task_id="t-seed", kind="note",
                               from_sid="s", to_sid="d", body="biz")
        head2 = st2.head
        swapped = Path(str(self.home.path) + ".swapped")
        manifest_raw = (self.home.path / SWITCH_MANIFEST).read_bytes()
        with self.assertRaises(ApiError) as ctx:  # 防丢门：journal 前移零动作
            self.svc.rollback(self.PRINCIPAL, "root", head2, str(new), "rb-b")
        self.assertEqual(ctx.exception.code, "internal")  # recoverable=False
        self.assertEqual((self.home.path / SWITCH_MANIFEST).read_bytes(),
                         manifest_raw)
        self.assertTrue(swapped.is_dir())  # 双侧目录零动作
        self.assertIsNone(st2.get_operation(self.PRINCIPAL, A_ROLLBACK,
                                            "rb-b"))
        self.assertEqual(st2.tx_count, txs1 + 1)  # 仅业务笔

    def test_rollback_manifest_missing_rejected(self):  # Req: F376
        new, head1, _txs1 = self.switched()
        (self.home.path / SWITCH_MANIFEST).unlink()  # 清单遗失（无锚点）
        home_digest = harness.digest_tree(self.home.path)
        self.deny(lambda: self.svc.rollback(self.PRINCIPAL, "root", head1,
                                            str(new), "rb-m"),
                  "state_conflict", A_ROLLBACK, "rb-m")
        self.assertEqual(harness.digest_tree(self.home.path), home_digest)
        self.assertFalse((new / "x").exists())  # 目标侧零动作

    def test_rollback_root_only_and_stale(self):  # Req: F376
        new, head1, _txs1 = self.switched()
        home_digest = harness.digest_tree(self.home.path)
        for role in ("worker", "dispatcher"):
            self.deny(lambda r=role: self.svc.rollback(self.PRINCIPAL, r,
                                                       head1, str(new),
                                                       "rb-r"),
                      "unauthorized", A_ROLLBACK, "rb-r")
        self.assertEqual(harness.digest_tree(self.home.path), home_digest)
        self.deny(lambda: self.svc.rollback(self.PRINCIPAL, "root",
                                            self.head, str(new), "rb-s"),
                  "version_conflict", A_ROLLBACK, "rb-s")  # stale 前闸
        self.assertEqual(harness.digest_tree(self.home.path), home_digest)
        self.assertTrue(Path(str(self.home.path) + ".swapped").exists())

    def test_rollback_crash_recovery_adopts(self):  # Req: F376
        new, head1, txs1 = self.switched()
        raw_rollback(self.home.path, new)  # 崩窗：互换完成、审计未落
        self.assertFalse((self.home.path / SWITCH_MANIFEST).exists())
        r = self.svc.rollback(self.PRINCIPAL, "root", head1, str(new),
                              "rb-crash")
        self.assertEqual((r["head"], r["txs"]), (head1, txs1))
        st2 = self.fresh()
        self.assertEqual(st2.tx_count, self.txs0 + 1)  # 恰补审计一笔
        self.assertIsNotNone(st2.get_operation(self.PRINCIPAL, A_ROLLBACK,
                                               "rb-crash"))
        self.assertFalse((self.home.path / SWITCH_MANIFEST).exists())
        self.assertTrue((new / SWITCH_MANIFEST).is_file())  # 零重换
        nh = self.fresh(new)
        self.assertEqual((nh.head, nh.tx_count), (head1, txs1))

    def test_rollback_fs_failure_mapped_zero_action(self):  # Req: F376
        # 互换第一跳 os.rename 裸 OSError（new 父目录缺席）→state_conflict
        # 双侧零动作（防丢门已过、改名未行）
        _new, head1, _txs1 = self.switched()
        bad = str(self.home.path.parent / "no-such-parent" / "x")
        swapped = Path(str(self.home.path) + ".swapped")
        manifest_raw = (self.home.path / SWITCH_MANIFEST).read_bytes()
        with self.assertRaises(ApiError) as ctx:
            self.svc.rollback(self.PRINCIPAL, "root", head1, bad, "rb-fs")
        self.assertEqual(ctx.exception.code, "state_conflict")
        self.assertEqual((self.home.path / SWITCH_MANIFEST).read_bytes(),
                         manifest_raw)
        self.assertTrue(swapped.is_dir())  # 零动作
        self.assertIsNone(self.fresh().get_operation(
            self.PRINCIPAL, A_ROLLBACK, "rb-fs"))

    def test_switch_reanchor_os_error_mapped_fail_closed(self):  # Req: F376
        # 重锚清单落盘 OSError（ENOSPC 族）→state_conflict；审计已落、
        # manifest 停前移前＝fail-closed 留人工路径（错误面不再裸 500）
        new = self.new_home()
        real = ledger_module._write_switch_manifest

        def enospc(home, head, txs):
            raise OSError(28, "No space left on device")

        ledger_module._write_switch_manifest = enospc
        self.addCleanup(_restore, ledger_module, "_write_switch_manifest",
                        real)
        with self.assertRaises(ApiError) as ctx:
            self.svc.switch(self.PRINCIPAL, "root", self.head, str(new),
                            "sw-en")
        self.assertEqual(ctx.exception.code, "state_conflict")
        self.assertTrue((self.home.path / SWITCH_MANIFEST).is_file())
        st2 = self.fresh()
        self.assertEqual(st2.tx_count, self.txs0 + 1)  # 审计已落
        manifest = json.loads(
            (self.home.path / SWITCH_MANIFEST).read_text("utf-8"))
        self.assertEqual((manifest["head"], manifest["txs"]),
                         (self.head, self.txs0))  # 清单停前移前（fail-closed）


class TestRejections(_Base):
    def test_rejection_matrix_zero_record_zero_tx(self):  # Req: F376
        new = self.new_home()
        cases = [
            ("export actor", lambda: self.svc.export("", "root", self.head,
                                                     "out", "op-x"), A_EXPORT),
            ("export head", lambda: self.svc.export(
                self.PRINCIPAL, "root", "ZZZ", "out", "op-h"), A_EXPORT),
            ("export head upper", lambda: self.svc.export(
                self.PRINCIPAL, "root", self.head.upper(), "out", "op-hu"),
             A_EXPORT),
            ("export out empty", lambda: self.svc.export(
                self.PRINCIPAL, "root", self.head, "", "op-o"), A_EXPORT),
            ("export out non-str", lambda: self.svc.export(
                self.PRINCIPAL, "root", self.head, 42, "op-o2"), A_EXPORT),
            ("export opid slash", lambda: self.svc.export(
                self.PRINCIPAL, "root", self.head, "out", "a/b"), A_EXPORT),
            ("export opid colon", lambda: self.svc.export(
                self.PRINCIPAL, "root", self.head, "out", "a:b"), A_EXPORT),
            ("export opid travel", lambda: self.svc.export(
                self.PRINCIPAL, "root", self.head, "out", "../x"), A_EXPORT),
            ("export opid empty", lambda: self.svc.export(
                self.PRINCIPAL, "root", self.head, "out", ""), A_EXPORT),
            ("export out in home", lambda: self.svc.export(
                self.PRINCIPAL, "root", self.head,
                str(self.home.path / "in"), "op-in"), A_EXPORT),
            ("export out is home", lambda: self.svc.export(
                self.PRINCIPAL, "root", self.head, str(self.home.path),
                "op-home"), A_EXPORT),
            ("switch role", lambda: self.svc.switch(
                self.PRINCIPAL, "worker", self.head, str(new), "op-sw"),
             A_SWITCH),
            ("switch head", lambda: self.svc.switch(
                self.PRINCIPAL, "root", None, str(new), "op-sh"), A_SWITCH),
            ("switch new_home", lambda: self.svc.switch(
                self.PRINCIPAL, "root", self.head, "", "op-sn"), A_SWITCH),
            ("rollback role", lambda: self.svc.rollback(
                self.PRINCIPAL, "dispatcher", self.head, str(new), "op-rb"),
             A_ROLLBACK),
            ("rollback head", lambda: self.svc.rollback(
                self.PRINCIPAL, "root", "short", str(new), "op-rh"),
             A_ROLLBACK),
        ]
        for name, fn, action in cases:
            with self.subTest(case=name):
                before = self.store.tx_count
                with self.assertRaises(ApiError) as ctx:
                    fn()
                self.assertIn(ctx.exception.code,
                              ("invalid_argument", "unauthorized"))
                op_id = REJECT_OPIDS[name]  # 形坏 id 免探针（同形校验会拒）
                if re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._:@+-]*", op_id) \
                        and ":" not in op_id:
                    self.assertIsNone(self.store.get_operation(
                        self.PRINCIPAL, action, op_id))
                self.assertEqual(self.store.tx_count, before)
        self.assertFalse(Path(str(self.home.path) + ".swapped").exists())


class TestSourceHygiene(unittest.TestCase):
    def test_ledger_module_no_forbidden_literals(self):  # Req: F376
        text = (ROOT / "agorad" / "application" / "ledger.py").read_text(
            "utf-8")
        self.assertNotIn("journal.git", text)  # journal 目录字样圈禁
        for marker in ('"git"', "'git'"):
            self.assertNotIn(marker, text)  # 禁自起子进程字面量
        tree = ast.parse(text)
        allowed = {"agorad.cutover", "agorad.gitstore", "agorad.gitcutover",
                   "agorad.api", "agorad.application.operation"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.assertTrue(
                        a.name.split(".")[0] in sys.stdlib_module_names
                        or a.name in allowed, f"越界 import: {a.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                self.assertTrue(
                    node.module.split(".")[0] in sys.stdlib_module_names
                    or node.module in allowed, f"越界 import: {node.module}")


if __name__ == "__main__":
    unittest.main()
