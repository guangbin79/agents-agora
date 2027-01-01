"""Req: ag-6b37bf25-d21893 — fan-in 下发通路 wire/编排面（服务端守卫已在
967b80a 落地，本单打通 wire 与编排下发）。

断言清单：
W1 contracts schema 接受 after 数组（取证路径＝validate_task_create 直测）
   ＋MCP 广告面 union（type 双值＋items 元素类型）＋非串元素拒。
W2 contracts 兼容 str 单值（既有路径不破，wire 保 str）。
W3 orch apply 多父：页上 label 两个依赖前驱 → dry-run 请求体
   execution.after 为两元素 sorted 数组（--json 形态断言）。
W4 单前驱 apply 行为不变（wire 保 str 断言）；串行/独立不下发口径不变。

加载与 stub 形态照邻例（test_agora_orch 同法；桩/跑器直接复用其模块级
夹具——tests.test_v3_task_service 跨测导入先例）。
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from agorad import contracts, serverv3
from tests.test_agora_orch import WikiStub, goals4, mkhome, page, run_cli

ROOT = Path(__file__).resolve().parent.parent

_loader = importlib.machinery.SourceFileLoader("agora_cli_fanin", str(ROOT / "agora"))
_spec = importlib.util.spec_from_loader("agora_cli_fanin", _loader)
agora = importlib.util.module_from_spec(_spec)
_loader.exec_module(agora)


def _body(out, client_key):
    return next(b for b in out
                if b["execution"]["client_key"] == client_key)


class TestContractsAfter(unittest.TestCase):
    def test_contracts_after_array(self):  # W1（验收锚）
        out = contracts.validate_task_create(
            {"goal": "g", "execution": {"after": ["ag-b", "ag-a"]}})
        self.assertEqual(out["execution"]["after"], ["ag-b", "ag-a"])
        with self.assertRaises(contracts.ContractError):  # 元素校验终审
            contracts.validate_task_create(
                {"goal": "g", "execution": {"after": ["ag-a", 3]}})
        schema = (serverv3._nested_task_create_schema()
                  ["properties"]["execution"]["properties"]["after"])
        self.assertEqual(schema["type"], ["string", "array"])
        self.assertEqual(schema["items"], {"type": "string"})
        self.assertIn("多前驱 join", schema["description"])

    def test_contracts_after_str_compat(self):  # W2
        out = contracts.validate_task_create(
            {"goal": "g", "execution": {"after": "ag-a"}})
        self.assertIsInstance(out["execution"]["after"], str)
        self.assertEqual(out["execution"]["after"], "ag-a")


class TestApplyFanIn(unittest.TestCase):
    def setUp(self):  # cwd＝带 R1 的临时仓夹具（resolve_repo，TestApplyCli 同法）
        self._cwd0 = os.getcwd()
        self.work = Path(tempfile.mkdtemp())
        (self.work / "R1").mkdir()
        os.chdir(self.work)
        self.addCleanup(os.chdir, self._cwd0)
        self.addCleanup(shutil.rmtree, self.work, True)

    def _sheet(self, rels):  # a/b 已回填 tid，c 为待建行
        rows = ("| a | R1 | - | m | v.sh | ag-100001 |",
                "| b | R1 | - | m | v.sh | ag-100002 |",
                "| c | R1 | - | m | v.sh | - |")
        self.stub = WikiStub(pages={"orch/p.md": page(rows, rels, goals4()[:3])})
        self.home = mkhome(self.stub.port)
        self.addCleanup(self.stub.close)

    def test_apply_multi_parent_after(self):  # W3（验收锚）
        self._sheet(("| a | c | 依赖 | ?", "| b | c | 依赖 | ?",
                     "| a | b | 独立 | 改动面不相交"))
        r = run_cli(["apply", "p", "--json"], self.home)
        self.assertEqual(r.returncode, 0)
        self.assertIn("sorted 数组", r.stderr)  # 旧提示「派发前核对可派」退役
        after = _body(json.loads(r.stdout), "orch:p:c")["execution"]["after"]
        self.assertEqual(after, ["ag-100001", "ag-100002"])

    def test_apply_multi_parent_dryrun_unbuilt_preds(self):  # W5（ocr R1 F2 回归：
        # dry-run 前驱未回填 tid → 不下发，不 sorted(None) 崩）
        self._sheet(("| a | c | 依赖 | ?", "| b | c | 依赖 | ?",
                     "| a | b | 独立 | -"))
        rows = ("| a | R1 | - | m | v.sh | - |",
                "| b | R1 | - | m | v.sh | - |",
                "| c | R1 | - | m | v.sh | - |")
        self.stub.pages["orch/p.md"] = page(rows, ("| a | c | 依赖 | ?",
                                                   "| b | c | 依赖 | ?",
                                                   "| a | b | 独立 | -"),
                                            goals4()[:3])
        r = run_cli(["apply", "p", "--json"], self.home)
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("after", _body(json.loads(r.stdout), "orch:p:c")["execution"])

    def test_apply_multi_parent_readback_join(self):  # W6（ocr R1 F1 回归：
        # --apply 多父回读走 full 面全列表核对——明细面 after[0] 单值形态必假红）
        self._sheet(("| a | c | 依赖 | ?", "| b | c | 依赖 | ?",
                     "| a | b | 独立 | 改动面不相交"))
        r = run_cli(["apply", "p", "--apply"], self.home, sid="s")
        self.assertEqual((r.returncode, "回读不符" in r.stderr), (0, False))
        afters = [q["body"]["execution"]["after"]
                  for q in self.stub.reqs
                  if q["path"] == "task_create"
                  and q["body"]["execution"].get("client_key") == "orch:p:c"]
        self.assertEqual(afters, [["ag-100001", "ag-100002"]])

    def test_apply_single_parent_wire_str(self):  # W4
        self._sheet(("| a | c | 依赖 | ?", "| a | b | 独立 | -",
                     "| b | c | 独立 | -"))
        out = json.loads(run_cli(["apply", "p", "--json"], self.home).stdout)
        after = _body(out, "orch:p:c")["execution"]["after"]
        self.assertIsInstance(after, str)
        self.assertEqual(after, "ag-100001")
        self._sheet(("| a | b | 独立 | -", "| a | c | 独立 | -",
                     "| b | c | 独立 | -"))  # 独立：不下发口径不变
        out = json.loads(run_cli(["apply", "p", "--json"], self.home).stdout)
        self.assertNotIn("after", _body(out, "orch:p:c")["execution"])


if __name__ == "__main__":
    unittest.main()
