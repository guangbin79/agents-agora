"""Req: F340 — EffectPlan registry＋确定性步骤执行＋两阶段完成语义测试。
pinned factory（新版发布/重启不漂移）、retirement 全终态闸（vacuous
true）、step 两阶段（phase-1 waiting→execute→finish 推进 attempt+1/
version+1）、finish 探测重放（并发一次资源效果一次重放、execute/finish
不重复）、空 effects 零 execute、失败保持 waiting 可重试、waiting 不重
提交 phase-1、终态无 finish 记录拒、model 非法输入 ApiError 非 KeyError。
"""
import json
import threading
import unittest
import unittest.mock

from agorad.api import ApiError
from agorad.application import OperationService
from agorad.gitstore import GitStore
from agorad.model import WorkflowName, WorkflowRun, WorkflowRunState
from agorad.workflows import (Effect, EffectPlan, EffectRunner,
                              WorkflowExecutor, WorkflowRegistry)
from agorad.workflows import registry as registry_module
from tests import v3_harness as harness

PID = "system-agorad"  # goal 字面 system:agorad——store ident 段禁 ':'
NOW = 1_700_000_000_000


def _canonical(payload, expected_version=None) -> str:
    return json.dumps({"payload": payload,
                       "expected_version": expected_version},
                      sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _model(**kw):
    fields = dict(id="wr-1", name=WorkflowName.DISPATCH, workflow_version=1,
                  version=1, state=WorkflowRunState.PENDING, step="start",
                  attempt=1, task_id="ag-9", created_at_ms=10,
                  updated_at_ms=10)
    fields.update(kw)
    return WorkflowRun(**fields)


def v1_factory(run):
    """两步工作流：start 携效果推进 running/second，second 空效果收口。"""
    if run.step == "start":
        return EffectPlan((Effect("v1-effect", {"task": run.task_id}),),
                          WorkflowRunState.RUNNING, "second")
    return EffectPlan((), WorkflowRunState.SUCCEEDED, "done")


def v2_factory(run):
    return EffectPlan((Effect("v2-effect", {}),),
                      WorkflowRunState.SUCCEEDED, "done")


def one_shot_factory(run):
    return EffectPlan((Effect("host-write", {"task": run.task_id}),),
                      WorkflowRunState.SUCCEEDED, "done")


class FakeRunner:
    """EffectRunner 参考实现（Req: F340 finish 契约）：execute 可注入失败；
    finish 独立 UoW 记录 workflow_finish operation（canonical 稳定、
    outcome 放 result）并推进 run，重放不再产生资源效果。"""

    def __init__(self, store, ops):
        self.store = store
        self.ops = ops
        self.execute_calls = []
        self.finish_calls = []
        self.fail_first = 0

    def execute(self, effect):
        self.execute_calls.append(effect)
        if len(self.execute_calls) <= self.fail_first:
            raise ApiError(code="internal", message="effect boom")
        return {"echo": effect.action, "params": dict(effect.params)}

    def finish(self, run_id, outcome):
        store, ops = self.store, self.ops
        oid = f'{outcome["run_id"]}-{outcome["step"]}-{outcome["attempt"]}'

        def mutate():  # outcome 放 result（effect_result 供探测重放）
            cur = store.get_workflow_run(outcome["run_id"])
            d = dict(cur)
            d.update(version=0, state=outcome["plan"]["next_state"],
                     step=outcome["plan"]["next_step"],
                     attempt=cur["attempt"] + 1, updated_at_ms=NOW)
            return {**outcome, "run": store.put_workflow_run(d)}

        res = ops.execute(
            action="workflow_finish", principal_id=PID, operation_id=oid,
            payload={k: outcome[k] for k in
                     ("run_id", "step", "attempt", "workflow_version")},
            expected_version=None,
            current_version=lambda: (store.get_workflow_run(
                outcome["run_id"]) or {}).get("version"),
            mutate=mutate)
        self.finish_calls.append(outcome)
        return res.result


class TestPlanVocab(unittest.TestCase):
    def test_effect_effectplan_frozen_defaults(self):  # Req: F340
        e1, e2 = Effect("a", {"x": 1}), Effect("a", {"x": 1})
        self.assertEqual((e1.due_at_ms, e1.audit, e1.outbox), (None, {}, {}))
        self.assertIsNot(e1.audit, e2.audit)  # default_factory 独立
        with self.assertRaises(AttributeError):
            e1.action = "b"  # frozen 不可变
        self.assertEqual(list(Effect.__dataclass_fields__),
                         ["action", "params", "due_at_ms", "audit", "outbox"])
        self.assertEqual(list(EffectPlan.__dataclass_fields__),
                         ["effects", "next_state", "next_step"])
        plan = EffectPlan((e1,), WorkflowRunState.SUCCEEDED, "done")
        self.assertEqual((plan.effects, plan.next_step), ((e1,), "done"))


class TestModelValidation(unittest.TestCase):
    def test_model_rejects_non_enum_and_empty_ids_apierror(self):  # Req: F340
        _model()  # 合法基线仍可通过
        bads = (dict(name="dispatch"), dict(name=1), dict(state="pending"),
                dict(state=None), dict(id=""), dict(id=5), dict(step=""),
                dict(step=2.0), dict(task_id=""), dict(task_id=None))
        for kw in bads:
            with self.subTest(kw=kw):
                with self.assertRaises(ApiError) as cm:  # 非 KeyError
                    _model(**kw)
                self.assertEqual(cm.exception.code, "invalid_argument")


class _Base(unittest.TestCase):
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        self.store = GitStore(self.home.state)
        self.registry = WorkflowRegistry(self.store, clock=lambda: NOW)
        self.ops = OperationService(self.store, clock=lambda: NOW)
        self.executor = WorkflowExecutor(self.registry, self.ops)
        self.runner = FakeRunner(self.store, self.ops)

    def setup_one_shot(self):
        self.registry.register("dispatch", 1, one_shot_factory)
        self.registry.activate("dispatch", 1)
        return self.registry.new_run("dispatch", "ag-9")


class TestRegistryBasics(_Base):
    def test_new_run_requires_active_and_persists_pending(self):  # Req: F340
        with self.assertRaises(ApiError) as cm:  # 无 active version
            self.registry.new_run("dispatch", "ag-9")
        self.assertEqual(cm.exception.code, "conflict")
        self.registry.register("dispatch", 1, one_shot_factory)
        with self.assertRaises(ApiError) as cm:  # 未注册 version 激活拒
            self.registry.activate("dispatch", 9)
        self.assertEqual(cm.exception.code, "not_found")
        self.registry.activate("dispatch", 1)
        run = self.registry.new_run("dispatch", "ag-9")
        self.assertEqual((run.state, run.workflow_version, run.version),
                         (WorkflowRunState.PENDING, 1, 1))
        self.assertEqual((run.step, run.attempt, run.task_id),
                         ("start", 1, "ag-9"))  # 初始 step/attempt
        self.assertTrue(run.id.startswith("wr-"))
        self.assertEqual(self.store.get_workflow_run(run.id)["state"],
                         "pending")  # 已持久化
        with self.assertRaises(ApiError) as cm:  # 重复注册同 (name, version)
            self.registry.register("dispatch", 1, one_shot_factory)
        self.assertEqual(cm.exception.code, "conflict")

    def test_argument_guards_apierror_not_keyerror(self):  # Req: F340
        for fn, code in ((lambda: self.registry.new_run("bogus", "ag-9"),
                          "invalid_argument"),
                         (lambda: self.registry.new_run("dispatch", ""),
                          "invalid_argument"),
                         (lambda: self.registry.resume("wr-nope"),
                          "not_found")):
            with self.subTest(code=code):
                with self.assertRaises(ApiError) as cm:
                    fn()
                self.assertEqual(cm.exception.code, code)
        self.registry.register("dispatch", 1, one_shot_factory)
        with self.assertRaises(ApiError) as cm:  # 未注册 factory 取用拒
            self.registry.factory_for(WorkflowName.DISPATCH, 2)
        self.assertEqual(cm.exception.code, "not_found")
        with self.assertRaises(ApiError) as cm:  # str 入参同型归一
            self.registry.factory_for("dispatch", 2)
        self.assertEqual(cm.exception.code, "not_found")

    def test_new_run_id_collision_conflict_not_frozen_error(self):  # Req: F340
        self.registry.register("dispatch", 1, one_shot_factory)
        self.registry.activate("dispatch", 1)
        with unittest.mock.patch.object(
                registry_module.secrets, "token_hex",
                return_value="cafe" * 3):
            first = self.registry.new_run("dispatch", "ag-9")
            with self.assertRaises(ApiError) as cm:  # 非 FrozenInstanceError
                self.registry.new_run("dispatch", "ag-9")
        self.assertEqual(cm.exception.code, "conflict")
        self.assertEqual(cm.exception.message, f"run id 撞既有 run: "
                                               f"{first.id}")


class TestPinnedFactory(_Base):
    def test_pinned_factory_survives_new_version_and_restart(self):  # Req: F340
        self.registry.register("dispatch", 1, v1_factory)
        self.registry.activate("dispatch", 1)
        run1 = self.registry.new_run("dispatch", "ag-9")
        self.registry.register("dispatch", 2, v2_factory)
        self.registry.activate("dispatch", 2)  # 发布新版
        run2 = self.registry.new_run("dispatch", "ag-9")
        self.assertEqual((run1.workflow_version, run2.workflow_version),
                         (1, 2))  # 新 run 用新版，旧 run 钉旧版
        out = self.executor.step(run1.id, self.runner)
        self.assertEqual([e.action for e in self.runner.execute_calls],
                         ["v1-effect"])  # 旧 run 仍走 v1 factory
        self.assertEqual((out["run"].state, out["run"].step,
                          out["run"].attempt),
                         (WorkflowRunState.RUNNING, "second", 2))
        out = self.executor.step(run1.id, self.runner)  # 第二步：空效果
        self.assertEqual((out["run"].state, out["run"].attempt),
                         (WorkflowRunState.SUCCEEDED, 3))
        out = self.executor.step(run2.id, self.runner)  # 新 run 用 v2
        self.assertEqual([e.action for e in self.runner.execute_calls],
                         ["v1-effect", "v2-effect"])
        # 重启：新 registry 实例重注册同版本 factory，pinned 不漂移
        reg2 = WorkflowRegistry(self.store, clock=lambda: NOW)
        reg2.register("dispatch", 1, v1_factory)
        reg2.register("dispatch", 2, v2_factory)
        self.assertEqual(reg2.resume(run1.id).workflow_version, 1)
        ex2 = WorkflowExecutor(reg2, OperationService(self.store,
                                                      clock=lambda: NOW))
        out = ex2.step(run1.id, self.runner)  # 重启后终态 run 仍可重放
        self.assertEqual((out["replayed"], out["run"].attempt), (True, 3))

    def test_terminal_without_finish_record_conflicts(self):  # Req: F340
        run = self.setup_one_shot()
        with self.store.uow():  # 绕过 executor 直写终态（无 finish 记录）
            self.store.put_workflow_run(
                {**self.store.get_workflow_run(run.id), "version": 0,
                 "state": "succeeded", "step": "done", "attempt": 2})
        with self.assertRaises(ApiError) as cm:
            self.executor.step(run.id, self.runner)
        self.assertEqual(cm.exception.code, "state_conflict")

    def test_retirement_safe_requires_all_terminal(self):  # Req: F340
        self.assertTrue(self.registry.retirement_safe("dispatch", 1))
        run1 = self.setup_one_shot()
        self.assertFalse(self.registry.retirement_safe("dispatch", 1))
        self.executor.step(run1.id, self.runner)
        self.assertTrue(self.registry.retirement_safe("dispatch", 1))
        self.registry.register("dispatch", 2, v2_factory)
        self.registry.activate("dispatch", 2)
        self.registry.new_run("dispatch", "ag-9")  # v2 在飞 pending
        self.assertFalse(self.registry.retirement_safe("dispatch", 2))
        self.assertTrue(self.registry.retirement_safe(
            "dispatch", 1))  # 其余 version 在飞不阻塞旧版退役


class TestExecutorStep(_Base):
    def test_pending_step_full_pipeline_shape(self):  # Req: F340
        run = self.setup_one_shot()
        out = self.executor.step(run.id, self.runner)
        self.assertEqual((out["replayed"], len(self.runner.finish_calls)),
                         (False, 1))
        self.assertIsInstance(out["run"], WorkflowRun)
        self.assertEqual((out["run"].state, out["run"].step,
                          out["run"].attempt),
                         (WorkflowRunState.SUCCEEDED, "done", 2))
        self.assertEqual(out["effect_result"],
                         {"results": [{"echo": "host-write",
                                       "params": {"task": "ag-9"}}]})
        self.assertEqual(  # run 版本链：pending→waiting→succeeded
            [v["state"] for v in self.store.workflow_run_versions(run.id)],
            ["pending", "waiting", "succeeded"])
        op_id = f"{run.id}-start-1"
        payload = {"run_id": run.id, "step": "start", "attempt": 1,
                   "workflow_version": 1}
        rec = self.store.get_operation(PID, "workflow-dispatch", op_id)
        self.assertEqual(rec.payload, _canonical(payload, 1))  # CAS 入串
        self.assertEqual(rec.result["plan"]["effects"][0]["action"],
                         "host-write")  # phase-1 result 携 plan
        frec = self.store.get_operation(PID, "workflow_finish", op_id)
        self.assertEqual(frec.payload, _canonical(payload))  # 稳定 canonical
        self.assertEqual(frec.result["effect_result"],
                         out["effect_result"])  # outcome 放 finish result

    def test_step_replay_no_double_execute_or_finish(self):  # Req: F340
        run = self.setup_one_shot()
        first = self.executor.step(run.id, self.runner)
        again = self.executor.step(run.id, self.runner)
        self.assertEqual((again["replayed"], again["effect_result"],
                          again["run"].state),
                         (True, first["effect_result"],
                          WorkflowRunState.SUCCEEDED))
        self.assertEqual((len(self.runner.execute_calls),
                          len(self.runner.finish_calls)), (1, 1))

    def test_empty_effects_skip_execute(self):  # Req: F340
        self.registry.register(
            "dispatch", 1,
            lambda run: EffectPlan((), WorkflowRunState.SUCCEEDED, "done"))
        self.registry.activate("dispatch", 1)
        run = self.registry.new_run("dispatch", "ag-9")
        out = self.executor.step(run.id, self.runner)
        self.assertEqual((self.runner.execute_calls, out["replayed"]),
                         ([], False))
        self.assertEqual(out["run"].state, WorkflowRunState.SUCCEEDED)

    def test_effect_failure_keeps_waiting_then_retry(self):  # Req: F340
        run = self.setup_one_shot()
        self.runner.fail_first = 1
        with self.assertRaises(ApiError):
            self.executor.step(run.id, self.runner)
        versions = self.store.workflow_run_versions(run.id)
        self.assertEqual([v["state"] for v in versions],
                         ["pending", "waiting"])  # 未提前 succeeded
        op_id = f"{run.id}-start-1"
        rec = self.store.get_operation(PID, "workflow-dispatch", op_id)
        self.assertIsNotNone(rec)
        self.assertIsNone(self.store.get_operation(PID, "workflow_finish",
                                                   op_id))  # finish 未落
        out = self.executor.step(run.id, self.runner)  # resume 重试
        self.assertEqual((out["replayed"], out["run"].state),
                         (False, WorkflowRunState.SUCCEEDED))
        self.assertEqual(len(self.runner.execute_calls), 2)  # 重试重执行
        self.assertEqual(  # phase-1 未重提交（无第 4 快照）
            [v["state"] for v in self.store.workflow_run_versions(run.id)],
            ["pending", "waiting", "succeeded"])
        self.assertEqual(self.store.get_operation(
            PID, "workflow-dispatch", op_id).result, rec.result)

    def test_two_concurrent_steps_one_effect_one_replay(self):  # Req: F340
        run = self.setup_one_shot()
        box, start = {}, threading.Barrier(2)

        def work():
            start.wait(timeout=10)
            box[id(threading.current_thread())] = \
                self.executor.step(run.id, self.runner)

        threads = [threading.Thread(target=work) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertFalse(any(t.is_alive() for t in threads), "死锁")
        self.assertEqual((len(self.runner.execute_calls),  # 一次效果
                          len(self.runner.finish_calls)), (1, 1))  # 不重复
        outs = list(box.values())
        self.assertEqual(sorted(o["replayed"] for o in outs), [False, True])
        self.assertEqual(outs[0]["effect_result"], outs[1]["effect_result"])
        for o in outs:
            self.assertEqual(o["run"].state, WorkflowRunState.SUCCEEDED)

    def test_effect_runner_protocol_runtime_checkable(self):  # Req: F340
        self.assertIsInstance(FakeRunner(self.store, self.ops), EffectRunner)

    def test_factory_version_strict_and_waiting_next_state(self):  # Req: F340
        for bad in (True, 1.0, "1"):
            with self.subTest(bad=bad):
                with self.assertRaises(ApiError) as cm:
                    self.registry.factory_for("dispatch", bad)
                self.assertEqual(cm.exception.code, "invalid_argument")
        # next_state=waiting 的 finish 把 run 停在新 step：waiting 分支按
        # phase-1 记录在案与否甄别，缺席补提交后照常推进
        self.registry.register(
            "dispatch", 1,
            lambda run: EffectPlan((), WorkflowRunState.WAITING, "second")
            if run.step == "start" else
            EffectPlan((), WorkflowRunState.SUCCEEDED, "done"))
        self.registry.activate("dispatch", 1)
        run = self.registry.new_run("dispatch", "ag-9")
        out = self.executor.step(run.id, self.runner)
        self.assertEqual((out["run"].state, out["run"].step,
                          out["run"].attempt),
                         (WorkflowRunState.WAITING, "second", 2))
        out = self.executor.step(run.id, self.runner)
        self.assertEqual(out["run"].state, WorkflowRunState.SUCCEEDED)
        self.assertEqual(  # finish1 落 waiting(second)＋phase-1 补提交快照
            [v["state"] for v in self.store.workflow_run_versions(run.id)],
            ["pending", "waiting", "waiting", "waiting", "succeeded"])
        self.assertIsNotNone(self.store.get_operation(
            PID, "workflow-dispatch", f"{run.id}-second-2"))


if __name__ == "__main__":
    unittest.main()
