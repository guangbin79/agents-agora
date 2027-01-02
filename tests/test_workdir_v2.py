"""ag-6b38684d-f8be54 — workdir v2：V1 交付越界强制（managed/external 双链）＋V2 dispatch
realpath containment＋V3 create 归一＋V4 orch workdir 列（6/7 列双代，F455+F457 先例）。"""
import shutil
import tempfile
import unittest
from pathlib import Path

from agorad import contracts
from agorad.gitstore import GitStore
from agorad.tasksvc import TaskService
from tests import v3_harness as harness
from tests.test_agora_orch import GOALS_OK, ROWS_OK, agora, page, tail
from tests.test_v3_gate_delivery import C, E, WORKER, _Base as DeliveryBase
from tests.test_v3_task_service import DISPATCHER, FakeClock, GitxStub, OcStub, make_task_spec

WD = "services/pay"
ROWS7 = ("| alpha | RepoA | src/a.cpp | m/flash | scripts/va.sh | services/pay | - |",
         "| beta | RepoA | docs/b.md | m/flash | pending | - | - |")


def sheet7():
    return ("<!-- orch:begin -->\nregress: -\n| label | repo | paths | model | verify | workdir | tid |\n"
            "|---|---|---|---|---|---|---|\n" + "\n".join(ROWS7) + "\n<!-- orch:end -->"
            f"\n\n## goals\n\n### alpha\n{tail('做 A。')}\n\n### beta\n{tail('做 B。')}\n\n## 留痕\n")


class TestDeliveryOutOfScope(DeliveryBase):  # V1
    def _run(self, tid, paths):
        self.gitx.diff_paths_value = list(paths)
        self.runner.script = [(1, ""), (0, ""), (0, "int-ok")]
        self._anchor_rows[f"/tmp/envs/{tid}/{WD}"] = {  # 锚读共面：workdir 任务锚键＝env/<workdir>
            "head": C, "base": E, "clean": True}
        return self.gate.run(tid)

    def test_delivery_out_of_scope_reject(self):  # 锚用例（勿改名）
        tid = self.seed("ag-w2a", delivery="external", workdir=WD)
        self.assertEqual(self._run(tid, [f"{WD}/app.py", "services/payroll/x.py"]), "reopened")  # external 面同拒
        self.assertTrue(any("services/payroll/x.py" in self.text(m) for m in self.messages(WORKER)))  # 拒因列越界路径
        tid2 = self.seed("ag-w2b", workdir=WD)  # managed 推进前同拒、绝不带病推进
        self.assertEqual(self._run(tid2, ["services/payroll/y.py"]), "reopened")
        self.assertEqual(self.advance_args(), [])
        for mode, want in (("managed", "merged"), ("external", "awaiting_external")):  # 全在界 → 放行（双链各绿）
            tidg = self.seed(f"ag-w2-{mode}", delivery=mode, workdir=WD)
            self.assertEqual(self._run(tidg, [f"{WD}/app.py"]), want)
        self.assertEqual(self._run(self.seed("ag-w2-dot", workdir="."), ["x/y"]), "merged")  # 根锚 "."＝仓根（v1 存量形）零误伤


class TestWorkdirContainment(unittest.TestCase):  # V2＋V3
    def setUp(self):
        self.home = harness.TempAgoraHome()
        self.addCleanup(self.home.cleanup)
        storage = GitStore(self.home.state)
        self.addCleanup(storage.close)
        self.svc = TaskService(storage, GitxStub(), OcStub(),
                               home=str(self.home.path), clock=FakeClock())

    def _mk(self):
        tid = self.svc.create(DISPATCHER, "dispatcher", make_task_spec(
            execution={"workdir": WD}, verify={"cmd": "true"}))
        env = Path(f"/tmp/envs/{tid}")
        (env / WD).parent.mkdir(parents=True)  # 桩面不实建 env：先补父目录再挂 symlink
        self.addCleanup(shutil.rmtree, f"/tmp/envs/{tid}", ignore_errors=True)
        return tid, env

    def test_workdir_realpath_containment(self):  # 锚用例（勿改名）
        tid, env = self._mk()
        out = Path(tempfile.mkdtemp())  # env 外真目录
        self.addCleanup(shutil.rmtree, out, ignore_errors=True)
        (env / WD).symlink_to(out, target_is_directory=True)
        with self.assertRaises(contracts.ContractError) as cm:
            self.svc.dispatch(tid, DISPATCHER, "dispatcher")
        self.assertEqual(cm.exception.code, "conflict")
        self.assertIn("workdir: 越界", cm.exception.message)  # 拒因含 workdir: 越界
        tid2, env2 = self._mk()
        (env2 / "src/real").mkdir(parents=True)
        (env2 / WD).symlink_to(env2 / "src/real", target_is_directory=True)
        self.svc.dispatch(tid2, DISPATCHER, "dispatcher")  # 指向 env 内 → 放行（拒派路径 _reject 即抛）

    def test_create_normalizes_workdir(self):  # V3
        f = lambda wd: contracts.validate_task_create(
            {"goal": "g", "execution": {"workdir": wd}})["execution"]["workdir"]
        self.assertIsNone(f("."))  # "." 语义等价仓根
        self.assertEqual([f(w) for w in ("a//b", "a//b//", "a///b")], ["a/b"] * 3)


class TestOrchWorkdirColumn(unittest.TestCase):  # V4
    def test_orch_workdir_column(self):  # 锚用例（勿改名）
        s = agora.parse_sheet(sheet7())
        self.assertEqual([t["workdir"] for t in s["tasks"]], [WD, ""])  # 7 列新页照读
        self.assertFalse([f for f in agora.lint_sheet(s) if f["level"] == "error"])
        bad = sheet7().replace(f"| {WD} |", " | /abs |").replace("docs/b.md", "../b")
        self.assertEqual({f["code"] for f in agora.lint_sheet(agora.parse_sheet(bad))
                          if f["level"] == "error"}, {"E16"})  # 非法格式 → error 级
        self.assertIn(f"| {WD} | ag-abc123 |", agora.set_tid(sheet7(), "alpha", "ag-abc123"))  # tid 列位按行宽动态取
        self.assertIn("ag-abc123", agora.set_tid(page(ROWS_OK, (), GOALS_OK), "alpha", "ag-abc123"))  # 旧代回填不破
        s6 = agora.parse_sheet(page(ROWS_OK, (), GOALS_OK))
        self.assertEqual([t["workdir"] for t in s6["tasks"]], ["", "", ""])  # 旧代 workdir 补空（lint 零 error 归 test_agora_orch 既有面）
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td, "RepoA")
            repo.mkdir()
            req = agora.create_params(s, "demo", "alpha", None, known_dirs=[str(repo)])
            req_b = agora.create_params(s, "demo", "beta", None, known_dirs=[str(repo)])
        self.assertEqual(req["execution"]["workdir"], WD)  # 非空 → execution.workdir 下发
        self.assertNotIn("workdir", req_b["execution"])  # 空 → 不下发
        self.assertIn(f"alpha→{WD}", agora.render_plan(agora.plan_model(s, 6)))  # plan 渲染带 workdir
        self.assertIn(f"工作锚 {WD}", agora.render_brief(agora.plan_model(s, 6), s, "demo"))  # brief 渲染带 workdir
