"""Req: F317 — UoW-authoritative OperationService 测试。
canonical payload 幂等（expected_version 入 canonical——漂移即冲突、
True/1/1.0 不混同）、非法 payload/非 str key 拒、外层快速重放零副作用、
版本闸不等零副作用、current_version 调用语义（仅在 UoW 内按需一次）、
clock 确定 int、并发双线程外层读交错一次 effect 一次 replay、
update-ref 崩窗 record/业务写入同隐＋解除后重试收敛、应用层零
GitStore import（源码＋AST 断言）。
"""
import ast
import dataclasses
import json
import threading
import time
import unittest
from pathlib import Path

from agorad.api import ApiError
from agorad.application import (OperationResult, OperationService,
                                OperationStore)
from agorad.gitstore import GitStore, OperationRecord
from tests import v3_harness as harness

ROOT = Path(__file__).resolve().parent.parent.parent

FAILPOINTS = ("write-object", "write-tree", "commit-tree", "update-ref",
              "memory-publish")


def _canonical(payload, expected_version) -> str:
    """与服务同形的手工 canonical（钉死 wire 格式，防实现漂移）。"""
    return json.dumps({"payload": payload,
                       "expected_version": expected_version},
                      sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.clock_ms = 1_700_000_000_000
        self.svc = OperationService(self.store, clock=lambda: self.clock_ms)

    def _run(self, svc=None, payload=None, expected=None, cur=None,
             mutate=None, op="op-1", pid="pr-1", action="bind"):
        """execute 薄封装：缺省件由测试自带闭包补。"""
        return (svc or self.svc).execute(
            action=action, principal_id=pid, operation_id=op,
            payload={"a": 1} if payload is None else payload,
            expected_version=expected,
            current_version=cur or (lambda: None),
            mutate=mutate or (lambda: {"ok": True}))


class TestCanonicalPayload(_Base):
    def test_same_operation_expected_version_drift_is_conflict(self):  # Req: F317
        out = self._run(expected=None)
        self.assertEqual((out.replayed, out.effect_count), (False, 1))
        with self.assertRaises(ApiError) as ctx:  # 同键改 expected_version
            self._run(expected=5)
        self.assertEqual(ctx.exception.code, "idempotency_conflict")
        with self.assertRaises(ApiError) as ctx:  # 同键改 payload 同理
            self._run(payload={"a": 2})
        self.assertEqual(ctx.exception.code, "idempotency_conflict")
        out2 = self._run()  # 全同才重放
        self.assertEqual((out2.replayed, out2.effect_count), (True, 0))

    def test_true_one_one_point_zero_not_conflated(self):  # Req: F317
        self._run(payload=True)
        with self.assertRaises(ApiError) as ctx:  # True ≠ 1
            self._run(payload=1)
        self.assertEqual(ctx.exception.code, "idempotency_conflict")
        with self.assertRaises(ApiError) as ctx:  # 1 ≠ 1.0
            self._run(payload=1.0)
        self.assertEqual(ctx.exception.code, "idempotency_conflict")
        out = self._run(payload=True)  # 原值仍重放
        self.assertEqual(out.replayed, True)

    def test_invalid_payload_rejected_zero_side_effect(self):  # Req: F317
        bads = [(1, 2), {"k": {1: "x"}}, {"x": float("nan")},
                {"x": float("inf")}, {"x": object()}, {"x": b"bytes"}]
        for p in bads:
            with self.subTest(p=repr(p)):
                with self.assertRaises(ApiError) as ctx:
                    self._run(payload=p)
                self.assertEqual(ctx.exception.code, "invalid_argument")
        self.assertIsNone(self.store.get_operation("pr-1", "bind", "op-1"))

    def test_wire_format_matches_manual_canonical(self):  # Req: F317
        # 直写 store 的既有 record（外部写入面）与服务 canonical 同形可重放
        with self.store.uow():
            self.store.put_operation(OperationRecord(
                principal_id="pr-1", action="bind", operation_id="op-1",
                payload=_canonical({"a": 1}, None), result={"ok": True},
                created_at_ms=self.clock_ms))
        out = self._run()
        self.assertEqual((out.replayed, out.effect_count, out.result),
                         (True, 0, {"ok": True}))


class TestFastReplay(_Base):
    def test_outer_replay_short_circuits(self):  # Req: F317
        self._run()
        calls = []
        out = self._run(mutate=lambda: calls.append("mutate") or {},
                        cur=lambda: calls.append("cur") or None)
        self.assertEqual((out.replayed, out.effect_count), (True, 0))
        self.assertEqual(out.result, {"ok": True})
        self.assertEqual(calls, [])  # 重放零回调：mutate/current_version 不调

    def test_result_frozen_dataclass_shape(self):  # Req: F317
        out = OperationResult(result={"a": 1}, replayed=False,
                              effect_count=1)
        self.assertEqual([f.name for f in dataclasses.fields(out)],
                         ["result", "replayed", "effect_count"])
        with self.assertRaises(dataclasses.FrozenInstanceError):
            out.replayed = True

    def test_store_satisfies_protocol(self):  # Req: F317
        self.assertIsInstance(self.store, OperationStore)


class _NoUow:
    """UoW 计数壳：replay/execute 重放路径不得进 UoW（外层快速读直连）。"""

    def __init__(self, inner):
        self.inner = inner
        self.uow_calls = 0

    def uow(self):
        self.uow_calls += 1
        return self.inner.uow()

    def get_operation(self, *a):
        return self.inner.get_operation(*a)

    def put_operation(self, rec):
        return self.inner.put_operation(rec)


class TestReplayHelper(_Base):
    def test_replay_none_when_no_record(self):  # Req: F320
        gate = _NoUow(self.store)
        svc = OperationService(gate, clock=lambda: self.clock_ms)
        self.assertIsNone(svc.replay(action="bind", principal_id="pr-1",
                                     operation_id="op-1", payload={"a": 1},
                                     expected_version=None))
        self.assertEqual(gate.uow_calls, 0)  # 无记录零 UoW 零 mutate
        self.assertIsNone(self.store.get_operation("pr-1", "bind", "op-1"))

    def test_replay_after_execute_returns_first_result(self):  # Req: F320
        calls = []
        out = self._run(mutate=lambda: calls.append(1) or {"n": 1})
        self.assertEqual((out.replayed, out.effect_count), (False, 1))
        r = self.svc.replay(action="bind", principal_id="pr-1",
                            operation_id="op-1", payload={"a": 1},
                            expected_version=None)
        self.assertEqual((r.replayed, r.effect_count, r.result),
                         (True, 0, {"n": 1}))
        self.assertEqual(calls, [1])  # 不二次执行

    def test_replay_drift_conflict(self):  # Req: F320
        self._run(expected=None)
        base = dict(action="bind", principal_id="pr-1", operation_id="op-1")
        for kw in (dict(base, payload={"a": 2}, expected_version=None),
                   dict(base, payload={"a": 1}, expected_version=7)):
            with self.subTest(kw=kw):
                with self.assertRaises(ApiError) as ctx:
                    self.svc.replay(**kw)
                self.assertEqual(ctx.exception.code, "idempotency_conflict")

    def test_execute_reuses_replay_zero_uow_on_replay(self):  # Req: F320
        gate = _NoUow(self.store)
        svc = OperationService(gate, clock=lambda: self.clock_ms)
        calls = []
        mutate = lambda: calls.append(1) or {"ok": True}  # noqa: E731
        self._run(svc=svc, mutate=mutate)
        self.assertEqual(gate.uow_calls, 1)  # 新执行恰一次 UoW
        out = self._run(svc=svc, mutate=mutate)
        self.assertEqual((out.replayed, out.effect_count), (True, 0))
        self.assertEqual(calls, [1])
        self.assertEqual(gate.uow_calls, 1)  # execute 复用 replay：重放零 UoW


class TestVersionGate(_Base):
    def test_version_conflict_zero_side_effect(self):  # Req: F317
        calls = []
        with self.assertRaises(ApiError) as ctx:
            self._run(expected=3,
                      cur=lambda: calls.append("cur") or 4,
                      mutate=lambda: calls.append("mutate") or {})
        self.assertEqual(ctx.exception.code, "version_conflict")
        self.assertEqual(calls, ["cur"])  # 比较后即拒：mutate 零调用
        self.assertIsNone(self.store.get_operation("pr-1", "bind", "op-1"))

    def test_version_match_effect_once(self):  # Req: F317
        cur_calls = []
        out = self._run(expected=3, cur=lambda: cur_calls.append("c") or 3)
        self.assertEqual((out.replayed, out.effect_count), (False, 1))
        self.assertEqual(len(cur_calls), 1)  # 恰一次

    def test_expected_none_skips_current_version(self):  # Req: F317
        cur_calls = []
        out = self._run(expected=None,
                        cur=lambda: cur_calls.append("c") or 99)
        self.assertEqual((out.replayed, out.effect_count), (False, 1))
        self.assertEqual(cur_calls, [])  # 跳过比较即零调用
        self.assertIsNotNone(self.store.get_operation("pr-1", "bind", "op-1"))

    def test_current_version_called_once_inside_uow(self):  # Req: F317
        # 纯读探针：current_version 身处 UoW 外即炸（NoActiveUnitOfWork），
        # 且先于 mutate 恰一次（语义：进入 UoW 复核后才比较）。
        log = []

        def cur():
            self.store._require_uow()
            log.append("cur")
            return 1

        def mutate():
            log.append("mutate")
            return {"ok": True}

        self._run(expected=1, cur=cur, mutate=mutate)
        self.assertEqual(log, ["cur", "mutate"])


class TestClock(_Base):
    def test_injected_clock_exact_int(self):  # Req: F317
        self._run()
        rec = self.store.get_operation("pr-1", "bind", "op-1")
        self.assertEqual(rec.created_at_ms, 1_700_000_000_000)
        self.assertIs(type(rec.created_at_ms), int)

    def test_default_clock_epoch_ms_int(self):  # Req: F317
        svc = OperationService(self.store)
        self._run(svc=svc)
        rec = self.store.get_operation("pr-1", "bind", "op-1")
        self.assertIs(type(rec.created_at_ms), int)
        self.assertGreaterEqual(rec.created_at_ms,
                                (time.time() - 60) * 1000)


class TestConcurrency(_Base):
    def test_gated_outer_reads_one_effect_one_replay(self):  # Req: F317
        gate = _Gate(self.store)
        svc = OperationService(gate, clock=lambda: self.clock_ms)
        mutate_calls = []

        def mutate():
            mutate_calls.append(1)
            return {"who": "first"}

        box = {}

        def work():
            box[id(threading.current_thread())] = self._run(svc=svc,
                                                            mutate=mutate)

        threads = [threading.Thread(target=work) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertFalse(any(t.is_alive() for t in threads), "死锁")
        self.assertEqual(len(mutate_calls), 1)  # 防双写：mutate 恰一次
        outs = list(box.values())
        self.assertEqual(sorted([(o.replayed, o.effect_count)
                                 for o in outs]), [(False, 1), (True, 0)])
        self.assertEqual(outs[0].result, outs[1].result)  # 重放得首结果
        rec = self.store.get_operation("pr-1", "bind", "op-1")
        self.assertEqual((rec.version, rec.result), (1, {"who": "first"}))


class _Gate:
    """并发交错闸：put 到达即停，放行对方外层快速读（读已提交基线）
    先于首提交完成——强制两线程外层读同见空，收敛面交给 UoW 内二次查重。"""

    def __init__(self, inner):
        self.inner = inner
        self.put_reached = threading.Event()
        self.outer_done = threading.Event()

    def uow(self):
        return self.inner.uow()

    def get_operation(self, *a):
        out = self.inner.get_operation(*a)
        self.outer_done.set()
        return out

    def put_operation(self, rec):
        self.put_reached.set()
        self.outer_done.wait(timeout=10)
        return self.inner.put_operation(rec)


class TestFailpoint(_Base):
    def test_update_ref_before_invisible_then_retry(self):  # Req: F317
        injector = harness.FaultInjector()
        for fp in FAILPOINTS:  # 全量注册：fire 未注册名即 ValueError
            injector.register(fp)
        injector.arm("update-ref", "before")
        store = GitStore(self.home.state, injector=injector)
        svc = OperationService(store, clock=lambda: self.clock_ms)
        target = [store]

        def mutate():
            target[0].put_principal("pr-1", "worker")  # 业务写入同 UoW
            return {"ok": True}

        with self.assertRaises(harness.FaultInjected):
            self._run(svc=svc, mutate=mutate)
        fresh = GitStore(self.home.state)  # 弃单：record 与业务写入同隐
        self.assertIsNone(fresh.get_operation("pr-1", "bind", "op-1"))
        self.assertIsNone(fresh.get_principal("pr-1"))
        target[0] = fresh  # 解除后重试：mutate 随新实例（同 operation 收敛）
        out = self._run(svc=OperationService(fresh,
                                             clock=lambda: self.clock_ms),
                        mutate=mutate)
        self.assertEqual((out.replayed, out.effect_count), (False, 1))
        self.assertEqual(fresh.get_principal("pr-1"),
                         {"principal_id": "pr-1", "role": "worker"})
        self.assertIsNotNone(fresh.get_operation("pr-1", "bind", "op-1"))


class TestLayeringAst(unittest.TestCase):
    def test_application_never_imports_concrete_gitstore(self):  # Req: F317
        # 应用层只识 Protocol：源码零 GitStore 字样；AST 零具体存储类 import
        for rel in ("agorad/application/operation.py",
                    "agorad/application/__init__.py"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn(
                "GitStore", text,
                f"{rel}: 应用层禁具体 GitStore（Protocol 注入面）")
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if not isinstance(node, (ast.Import, ast.ImportFrom)):
                    continue
                names = ([a.name for a in node.names]
                         if isinstance(node, ast.Import)
                         else [node.module or ""])
                for name in names:
                    self.assertFalse(
                        name.split(".")[-1] == "GitStore",
                        f"{rel}:{node.lineno}: import {name} 违反应用层边界")


if __name__ == "__main__":
    unittest.main()
