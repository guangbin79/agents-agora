"""v3 MCP schema 自解释面（Req: F272）。

断言清单（派发单 ag-d42d35）：
a. tools/list 每个工具的每个参数（含 task_create 嵌套组内）带非空 description。
b. task_create schema 顶层面＋三组 properties 键集与 contracts 逐组相等；
   组内 enum、description 与 contracts 一致。
c. schema 的 minimum/maximum/pattern/spec 形与服务层常量同源
   （contracts/timersvc）——防 schema 与服务两处漂移。
d. task_create 未知扁平键报错指点分组路径；不在映射表的未知键报文不变。
e. approval_request 缺 task 在 contracts 层即报 invalid_argument。
f. may("dispatcher", "approval_request", task_exists=False) 为 False
   （与 timer_create 同口径）；message_post 行可选不受影响。
g. tools/list 条目＝CATALOG∪legacy（不增删工具）。
"""
import unittest

from agorad import contracts, serverv3, timersvc
from agorad.authsvc import AuthService
from agorad.contracts import ContractError


def _schemas():
    return {t["name"]: t["inputSchema"] for t in serverv3.v3_mcp_tools()}


def _flatten(props):
    """properties 展开一层嵌套组：execution.quick 形键。"""
    out = {}
    for name, p in props.items():
        if p.get("type") == "object" and "properties" in p:
            for sub, sp in p["properties"].items():
                out[f"{name}.{sub}"] = sp
        else:
            out[name] = p
    return out


class _StubStore:
    """AuthService.may 只读 CATALOG——reload 面 credentials_all 即可。"""

    def credentials_all(self):
        return []


class TestSchemaSelfDescribing(unittest.TestCase):  # Req: F272
    def test_a_every_param_has_description(self):  # 断言 a
        schemas = _schemas()
        self.assertEqual(
            len(schemas),
            len(contracts.CATALOG) + len(contracts.LEGACY_TO_V3))
        bare = [f"{name}.{key}"
                for name, schema in schemas.items()
                for key, p in _flatten(schema["properties"]).items()
                if not (isinstance(p.get("description"), str)
                        and p["description"].strip())]
        self.assertEqual(bare, [])

    def test_b_task_create_groups_synced(self):  # 断言 b
        props = _schemas()["task_create"]["properties"]
        self.assertEqual(set(props),
                         {"goal", "title", "group",
                          *contracts.TASK_CREATE_GROUPS})
        for name in ("goal", "title", "group"):
            self.assertEqual(props[name]["description"],
                             contracts.TASK_CREATE_TOP[name]["desc"], name)
        for group, fields in contracts.TASK_CREATE_GROUPS.items():
            gp = props[group]["properties"]
            self.assertEqual(set(gp), set(fields), group)
            for f, fs in fields.items():
                self.assertEqual(gp[f]["description"], fs["desc"],
                                 f"{group}.{f}")
                if fs.get("enum"):
                    self.assertEqual(gp[f]["enum"], list(fs["enum"]),
                                     f"{group}.{f}")

    def test_c_constraints_single_source(self):  # 断言 c
        schemas = _schemas()
        # timer after_seconds：1..30 天（timersvc.MAX_AHEAD_MS 同源钉漂移）
        a = schemas["timer_create"]["properties"]["after_seconds"]
        self.assertEqual(a["minimum"], 1)
        self.assertEqual(a["maximum"], contracts.TIMER_AFTER_MAX_S)
        self.assertEqual(contracts.TIMER_AFTER_MAX_S,
                         timersvc.MAX_AHEAD_MS // 1000)
        # approval timeout_seconds：1..APPROVAL_TIMEOUT_MAX_S（contracts 单源）
        t = schemas["approval_request"]["properties"]["timeout_seconds"]
        self.assertEqual((t["minimum"], t["maximum"]),
                         (1, contracts.APPROVAL_TIMEOUT_MAX_S))
        # verify 预算：服务层 v<=0 拒 → minimum 1；上界 sys.float_info.max//4
        # 是溢出护栏非业务约束，schema 不写真
        for path in (("task_update", None, "timeout"),
                     ("task_create", "verify", "timeout")):
            p = schemas[path[0]]["properties"]
            if path[1]:
                p = p[path[1]]["properties"]
            self.assertEqual(p[path[2]]["minimum"], 1, path)
            self.assertNotIn("maximum", p[path[2]], path)
        # sleep：0..120（agora_mcp 本地 clamp 同界）
        s = schemas["sleep"]["properties"]["seconds"]
        self.assertEqual((s["minimum"], s["maximum"]), (0, 120))
        # commit/base：40 位十六进制（tasksvc._hex40 小写归一前的大小写全集）
        for f in ("commit", "base"):
            self.assertEqual(
                schemas["task_deliver"]["properties"][f]["pattern"],
                "^[0-9a-fA-F]{40}$", f)
        # spec：{tool, input} 必填形（approvalsvc._valid_spec 同形）
        sp = schemas["approval_request"]["properties"]["spec"]
        self.assertEqual(set(sp["properties"]), {"tool", "input"})
        self.assertEqual(sp["properties"]["tool"]["type"], "string")
        self.assertEqual(sp["properties"]["input"]["type"], "object")
        self.assertEqual(sp["required"], ["tool", "input"])

    def test_d_unknown_flat_key_hinted(self):  # 断言 d
        with self.assertRaises(ContractError) as cm:
            contracts.validate_task_create({"goal": "x", "verify_cmd": "true"})
        self.assertIn("verify.cmd", str(cm.exception))
        with self.assertRaises(ContractError) as cm:
            contracts.validate_task_create({"goal": "x", "quick": True})
        self.assertIn("execution.quick", str(cm.exception))
        with self.assertRaises(ContractError) as cm:  # 映射外未知键：报文不变
            contracts.validate_task_create({"goal": "x", "bogus": 1})
        self.assertEqual(str(cm.exception),
                         "unknown fields (task_create): bogus")

    def test_e_approval_task_required_at_contracts(self):  # 断言 e
        self.assertIn("task", contracts.CATALOG["approval_request"].required)
        with self.assertRaises(ContractError) as cm:
            contracts.validate_params("approval_request",
                                      {"business_action": "x"})
        self.assertEqual(cm.exception.code, "invalid_argument")
        self.assertIn("missing required field", str(cm.exception))
        self.assertEqual(cm.exception.details["field"], "task")

    def test_f_may_dispatcher_approval_needs_row(self):  # 断言 f
        auth = AuthService(_StubStore())
        self.assertFalse(auth.may("dispatcher", "approval_request",
                                  task_exists=False))
        self.assertTrue(auth.may("dispatcher", "approval_request",
                                 task_exists=True))
        # message_post peer 形态（无任务行）不受影响
        self.assertTrue(auth.may("dispatcher", "message_post"))

    def test_g_tools_count_stable(self):  # 断言 g
        names = {t["name"] for t in serverv3.v3_mcp_tools()}
        self.assertEqual(names,
                         set(contracts.CATALOG) | set(contracts.LEGACY_TO_V3))


if __name__ == "__main__":
    unittest.main()
