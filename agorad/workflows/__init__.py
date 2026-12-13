"""agorad.workflows — v4 workflow 编排包（Req: F340）。

纯 EffectPlan registry＋确定性步骤执行＋两阶段完成语义；不接生产。
"""
from agorad.workflows.executor import WorkflowExecutor
from agorad.workflows.registry import (Effect, EffectPlan, EffectRunner,
                                       INITIAL_STEP, SYSTEM_PRINCIPAL,
                                       TERMINAL_STATES, WorkflowRegistry,
                                       plan_to_dict)

__all__ = ["Effect", "EffectPlan", "EffectRunner", "WorkflowRegistry",
           "WorkflowExecutor", "INITIAL_STEP", "SYSTEM_PRINCIPAL",
           "TERMINAL_STATES", "plan_to_dict"]
