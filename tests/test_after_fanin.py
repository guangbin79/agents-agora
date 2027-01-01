"""Req: ag-6b37b0eb-a84a0d — 服务端 after fan-in（多前驱 join）：create 全图
环检＋chain_depth max 公式＋派发守卫全集放行＋链停全图 BFS（contracts.py
wire 单值面不在本单——测试面直调域层取证）。

断言清单：F1 join 前驱齐→派发放行；F2 未齐→拒派点名前驱；F3 create 环拒
点名环路径；F4 depth＝1＋max(前驱链深)（cap5：3/4 放行、5 拒恒在
dispatch 面）；F5 链停全图后继（分叉在内）；F6 同 actor 单链逐字节回归＋
跨 actor worker 链按新公式升高（已知变化点名）；F7 多前驱 tuple 全元素在案。
"""
from agorad.contracts import ContractError
from tests.test_v3_task_service import DISPATCHER, WORKER, _Base


class TestAfterFanIn(_Base):  # stub 形态照 test_v3_task_service 邻例

    def _to_merged(self, tid):
        for to in ("dispatched", "running", "done", "merged"):
            self.svc.transition(tid, to)

    def test_fanin_join_dispatch(self):  # F1（验收锚）
        a, b = self.mk(goal="A"), self.mk(goal="B")
        for x in (a, b):
            self._to_merged(x)
        c = self.mk(goal="C", execution={"after": [a, b]},
                    verify={"cmd": "true"})
        self.svc.dispatch(c, DISPATCHER, "dispatcher")
        self.assertEqual(self.storage.get_task(c).state, "dispatched")

    def test_join_incomplete_pred_rejected(self):  # F2
        a, b = self.mk(goal="A"), self.mk(goal="B")
        self._to_merged(a)
        self.svc.transition(b, "dispatched")  # running 前未放行
        c = self.mk(goal="C", execution={"after": [a, b]},
                    verify={"cmd": "true"})
        with self.assertRaises(ContractError) as cm:
            self.svc.dispatch(c, DISPATCHER, "dispatcher")
        self.assertEqual(cm.exception.code, "conflict")
        self.assertIn(f"前任务 {b}", cm.exception.message)  # 拒因点名未放行前驱

    def test_create_cycle_rejected(self):  # F3（互指成环；新单不在环内——
        # 环只能来自全板现存边，create 全图建图 fail-closed）
        self.seed("ag-x1", after=("ag-x2",))
        self.seed("ag-x2", after=("ag-x1",))
        with self.assertRaises(ContractError) as cm:
            self.mk(goal="C")
        self.assertEqual(cm.exception.code, "conflict")
        self.assertIn("链成环", cm.exception.message)
        self.assertIn("ag-x1", cm.exception.message)
        self.assertIn("ag-x2", cm.exception.message)  # 环路径点名

    def test_depth_cap_five(self):  # F4（cap5：join 树可生长）
        self.seed("ag-d1", chain_depth=2)
        self.seed("ag-d2", chain_depth=1)
        d = self.mk(goal="D", execution={"after": ["ag-d1", "ag-d2"]},
                    verify={"cmd": "true"})
        self.assertEqual(self.storage.get_task(d).chain_depth, 3)  # (a) 1＋max(2,1)
        for x in ("ag-d1", "ag-d2"):  # (b) 前驱结清过 fan-in 门
            self._to_merged(x)
        self.svc.dispatch(d, DISPATCHER, "dispatcher")  # depth3 放行（cap5）
        e = self.mk(goal="E", execution={"after": [d]},  # (c) create 无 depth 拒
                    verify={"cmd": "true"})
        self.assertEqual(self.storage.get_task(e).chain_depth, 4)  # 在飞 D 承债
        for to in ("running", "done", "merged"):  # (d) 结清 D 过 fan-in 门
            self.svc.transition(d, to)
        self.svc.dispatch(e, DISPATCHER, "dispatcher")  # depth4 放行
        f = self.mk(goal="F", execution={"after": [e]},  # (e) depth5 create 过
                    verify={"cmd": "true"})
        self.assertEqual(self.storage.get_task(f).chain_depth, 5)
        with self.assertRaises(ContractError) as cm:  # 拒恒在 dispatch 面
            self.svc.dispatch(f, DISPATCHER, "dispatcher")
        self.assertEqual(cm.exception.code, "conflict")
        self.assertIn("chain_depth>=5", cm.exception.message)

    def test_chainstop_full_graph(self):  # F5（验收锚）
        self.seed("ag-fa", state="done")
        self.seed("ag-fb", after=("ag-fa",))
        self.seed("ag-fc", after=("ag-fb",))
        self.seed("ag-fd", after=("ag-fa",))  # 分叉：全图后继非仅单链
        stopped = self.svc.stop_after_failed("ag-fa")
        self.assertEqual(set(stopped), {"ag-fb", "ag-fc", "ag-fd"})
        for x in ("ag-fb", "ag-fc", "ag-fd"):
            t = self.storage.get_task(x)
            self.assertEqual((t.state, t.cancel_reason),
                             ("cancelled", "dependency_failed:ag-fa"))
            self.assertIn("dependency_stopped", self.events(x))

    def test_linear_chain_regression_and_cross_actor_rise(self):  # F6
        x1 = self.mk(goal="X1", verify={"cmd": "true"})
        self.svc.dispatch(x1, DISPATCHER, "dispatcher")  # 首派＝worker ses-w1 现役父
        a = self.mk(goal="A", verify={"cmd": "true"})  # 同 actor 线性单链：create/派发/链停照旧
        self.assertEqual(self.storage.get_task(a).chain_depth, 1)
        self.svc.dispatch(a, DISPATCHER, "dispatcher")
        b = self.mk(goal="B", execution={"after": (a,)},
                    verify={"cmd": "true"})
        self.assertEqual(self.storage.get_task(b).chain_depth, 2)
        for to in ("running", "done", "merged"):  # a 已 dispatched，续推到 merged
            self.svc.transition(a, to)
        self.svc.dispatch(b, DISPATCHER, "dispatcher")  # 两链内 create/派发照旧
        # （链停照旧回归归 tests/test_after_stop.py 全绿口径）
        # 跨 actor 已知变化：worker ses-w1 现役父 x1(depth1)——旧公式
        # 1＋max(x1)=2；新公式按未结前驱 a2(2) 升到 3（join 语义必要代价）
        z = self.mk(goal="Z")
        a2 = self.mk(goal="A2", execution={"after": [z]})  # depth 2
        w = self.svc.create(WORKER, "worker",
                            self.spec(goal="W", execution={"after": [a2]}))
        self.assertEqual(self.storage.get_task(w).chain_depth, 3)

    def test_multi_pred_tuple_stored(self):  # F7（域层读取证）
        a, b = self.mk(goal="A"), self.mk(goal="B")
        c = self.mk(goal="C", execution={"after": [a, b]})
        self.assertEqual(self.storage.get_task(c).after, (a, b))
        d = self.mk(goal="D", execution={"after": a})  # str→单元素归一（wire 兼容）
        self.assertEqual(self.storage.get_task(d).after, (a,))

    def test_frozen_pred_no_depth_debt(self):  # 冻结前驱不继承链深
        # （skip-confirm 后继可派回归口径——tests/test_after_stop.test_c 全栈面）
        self.seed("ag-z1", chain_depth=2, state="cancelled",
                  cancel_reason="dispatcher_confirmed:dependency_failed:x")
        c = self.mk(goal="C", execution={"after": ["ag-z1"]})
        self.assertEqual(self.storage.get_task(c).chain_depth, 1)
