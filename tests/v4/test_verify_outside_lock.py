"""Req: F431 — 验收类效果（verify_env/verify_integration）命令相位在写锁
外执行：门跑耗时验收命令期间并发写零阻塞（真 gate＋真子进程）；命令与
记账两步间崩溃由重放探针兜住（命令可重复重跑，账恰记一次）。既有先例：
tests/v4/test_completion_host.py 真 gate 加真子进程。
"""

import json
import pathlib
import shutil
import subprocess
import tempfile
import threading
import time
import unittest

from agorad.access.completion_gate import COMPLETION_EFFECT, CompletionGate
from agorad.access.completion_host import AmbientNotifier, ProductionCompletionHost
from agorad.access.effect_runner import EFFECT_ACTION, EFFECT_PRINCIPAL
from agorad.access.gitx import Gitx
from agorad.application import OperationService
from agorad.application.mailbox import MailboxService
from agorad.gateverify import DiskArtifactSink
from agorad.gitstore import GitStore, OperationRecord

NOW = 1_700_000_000_000
ROOT = "pr-root-bootstrap"
PEER = "pr-peer"


def _git(*args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True,
                          capture_output=True, text=True)


class SinkProbe:
    """真 DiskArtifactSink 外包记录——record 次数＝命令相位执行次数。"""

    def __init__(self, root):
        self.sink = DiskArtifactSink(root)
        self.metas = []

    def record(self, *args, **kwargs):
        meta = self.sink.record(*args, **kwargs)
        self.metas.append(meta)
        return meta


class BoomOnceOps:
    """首笔指定 effect_id 的记账 execute 直接崩（模拟命令跑完、记账前
    crash）；replay 探针原样透传。"""

    def __init__(self, inner, oid):
        self._inner = inner
        self._oid = oid
        self.armed = True

    def replay(self, *a, **k):
        return self._inner.replay(*a, **k)

    def execute(self, action, pid, oid, *a, **k):
        if self.armed and oid == self._oid:
            self.armed = False
            raise RuntimeError("crash after command, before record")
        return self._inner.execute(action, pid, oid, *a, **k)


class _Base(unittest.TestCase):
    """真 GitStore＋真 gate＋真宿主＋真子进程最小装配。"""

    def setUp(self):
        self.fix = pathlib.Path(tempfile.mkdtemp(prefix="agora-vlock-"))
        self.addCleanup(shutil.rmtree, self.fix, True)
        self.home = self.fix / "home"
        self.repo = self.fix / "repo"
        self.repo.mkdir()
        _git("init", "-q", "-b", "main", cwd=self.repo)
        _git("-c", "user.email=t@t", "-c", "user.name=t", "commit",
             "--allow-empty", "-q", "-m", "init", cwd=self.repo)
        self.gitx = Gitx()
        self.store = GitStore(str(self.home / "state"), clock=lambda: NOW)
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.sink = SinkProbe(self.home / "state" / "gate-artifacts")
        self.host = ProductionCompletionHost(
            self.gitx, self.sink, AmbientNotifier(clock=lambda: NOW),
            store=self.store, verify_timeout=30, clock=lambda: NOW)
        self.gate = CompletionGate(self.store, self.ops, gitx=self.gitx,
                                   host=self.host, clock=lambda: NOW)

    def seed_task(self, tid="ag-vl", verify_cmd="true"):
        d = {"id": tid, "version": 0, "state": "running", "title": "t",
             "goal": "g", "owner_principal_id": ROOT,
             "assignee_principal_id": "pr-worker-1",
             "project_dir": str(self.repo),
             "review_policy": {"mode": "verify_only", "policy_version": 1},
             "verify": {"cmd": verify_cmd},
             "delivery": {"deliverable": "managed"},
             "created_at_ms": NOW, "updated_at_ms": NOW, "after": []}
        with self.store.uow():
            self.store.put_principal(ROOT, "root")
            self.store.put_principal("pr-worker-1", "worker")
            self.store.put_task_v4(d)

    def seed_dispatch(self, tid, run_id="run-1"):
        """裸 store.uow() 写 succeeded dispatch run＋build_env effect 记录
        （env/base 指真 worktree，解析位 <run_id>-start-1-1）。"""
        env = self.gitx.build_env(str(self.repo), tid)
        base = self.gitx.head(env)
        with self.store.uow():
            self.store.put_workflow_run(
                {"id": run_id, "name": "dispatch", "workflow_version": 1,
                 "version": 0, "state": "succeeded", "step": "start",
                 "attempt": 2, "task_id": tid, "created_at_ms": NOW,
                 "updated_at_ms": NOW})
            self.store.put_operation(
                OperationRecord(
                    principal_id=EFFECT_PRINCIPAL, action=EFFECT_ACTION,
                    operation_id=f"{run_id}-start-1-1",
                    payload=json.dumps(
                        {"payload": {"action": "build_env"},
                         "expected_version": None},
                        sort_keys=True, separators=(",", ":")),
                    result={"params": {"project_dir": str(self.repo)},
                            "result": {"env": env, "base": base}},
                    version=0, created_at_ms=NOW))
        return env, base

    def mail(self):
        return MailboxService(self.store, self.ops, clock=lambda: NOW)


class TestVerifyOutsideLock(_Base):
    def test_verify_does_not_block_concurrent_write(self):  # Req: F431
        # 门跑 5 秒验收命令期间，并发 message.create 须 1 秒内返回
        # （既往：命令在 store.uow() 内等子进程，写锁被占满全程）。
        self.seed_task(verify_cmd="python3 -c 'import time; time.sleep(5)'")
        self.seed_dispatch("ag-vl")
        eid = "run-1-start-1-0"
        box = {}

        def verify():
            box["out"] = self.gate.verify_env("ag-vl", head="a" * 40,
                                              base="b" * 40, effect_id=eid)

        t = threading.Thread(target=verify)
        t.start()
        time.sleep(0.5)  # 让验收子进程起跑并占住（修复前＝写锁被占）
        with self.store.uow():
            self.store.put_principal(PEER, "dispatcher")
        t0 = time.monotonic()
        out = self.mail().create(ROOT, "root",
                                 {"channel": "direct", "kind": "note",
                                  "body": "ping", "to_principal_id": PEER},
                                 "op-ping")
        elapsed = time.monotonic() - t0
        self.assertTrue(out["id"])
        self.assertLess(elapsed, 1.0,
                        f"并发写被验收命令阻塞 {elapsed:.2f}s——"
                        "命令相位未在写锁外执行")
        t.join(30)
        self.assertEqual(box["out"], {"outcome": "passed"})
        self.assertEqual(len(self.sink.metas), 1)  # 命令恰跑一次
        rec = self.store.get_operation(EFFECT_PRINCIPAL, COMPLETION_EFFECT,
                                       eid)
        self.assertEqual(rec.result["result"], {"outcome": "passed"})

    def test_crash_between_command_and_record_replays(self):  # Req: F431
        # 命令跑完、记账前崩溃：账零记录；重放探针 miss→命令重跑（可重复
        # 执行）恰记一次账；已记账的重放零重执行。
        self.seed_task("ag-cr", verify_cmd="true")
        self.seed_dispatch("ag-cr")
        eid = "run-1-start-1-0"
        boom = BoomOnceOps(self.ops, eid)
        gate = CompletionGate(self.store, boom, gitx=self.gitx,
                              host=self.host, clock=lambda: NOW)
        with self.assertRaises(RuntimeError):
            gate.verify_env("ag-cr", head="a" * 40, base="b" * 40,
                            effect_id=eid)
        self.assertEqual(len(self.sink.metas), 1)  # 命令相位先于记账跑完
        self.assertIsNone(self.store.get_operation(
            EFFECT_PRINCIPAL, COMPLETION_EFFECT, eid))  # 账零记录
        # 恢复重放：命令重跑、账恰记一次
        out = self.gate.verify_env("ag-cr", head="a" * 40, base="b" * 40,
                                   effect_id=eid)
        self.assertEqual(out, {"outcome": "passed"})
        self.assertEqual(len(self.sink.metas), 2)
        rec = self.store.get_operation(EFFECT_PRINCIPAL, COMPLETION_EFFECT,
                                       eid)
        self.assertEqual(rec.result["result"], {"outcome": "passed"})
        # 已记账重放：零重执行
        again = self.gate.verify_env("ag-cr", head="a" * 40, base="b" * 40,
                                     effect_id=eid)
        self.assertEqual(again, {"outcome": "passed"})
        self.assertEqual(len(self.sink.metas), 2)


if __name__ == "__main__":
    unittest.main()
