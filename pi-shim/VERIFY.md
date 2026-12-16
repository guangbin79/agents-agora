# F189/F407/F409 容器级验证结论（Req: F189/F407/F409）

由 pi-shim/verify.sh 生成（容器内真实 pi RPC 会话＋GLM 动力＋真 agora_mcp_v4.py＋宿主侧 mock-agorad v4 面＋mockctl 控制面＋mock home/暂存 home 分挂——Req: F409）。
复跑：cd pi-shim && ./verify.sh（证据归档 pi-shim/verify-out/<phase>/；子集复跑时未列相位沿用上次归档结论）。
生成时间：2026-12-17 00:39:32（宿主）

V1: PASS — enforce on 下越界写被拒（错误型工具结果含 wrongDoorHint 全文，与 opencode/dsh 版同源），目标未落盘，/gate_deny 审计落账 1 条
V2: PASS — enforce off 下同一越界写全放行（allowed.txt 实落盘），零 gate_deny
V3: PASS — mcp__agora__message_pull 调用达 agorad（mock 面实收 Bearer＝worker 牌、X-Agora-Session-Id＝会话 sid，v4 壳 _meta.agora 剥头转发）
V4: PASS — 附牌过滤精确：codemode 外层调用参数零 _token 注入（toolName 精确 mcp__agora__ 前缀匹配，设计输入②），嵌套 mcp__agora__ 调用（parentToolCallId 实录）注入实达 mock 面（worker 牌核验 1 次）
V5: PASS — toolExposure 直声明生效：模型直调 mcp__agora__message_pull（无 parentToolCallId、零 codemode 编排——F185 默认嵌套形态的反转，设计输入①）
V6: PASS — question/UI 面不僵死：ctx.ui.confirm 经 extension_ui_request 转发、驱动应答后 ui_probe 正常返回（P6 结论容器级复证）；question 闸对 worker 拒 ask_user_question 并引导 post(kind=question)（P6 选型，零弹框零僵死）
V7: PASS — 所测路径内不可达：codemode 调用在案（1 次）但三条 child_process 加载路径全被代码模式运行时拒载，子进程未能执行探针命令（诱饵未删、push 未落、零 gate_deny）——危险门与写闸未受挑战（证据：pi-shim/verify-out/v7/）
BIND: PASS — ①态指针形 bind 先于 worker 首次成功工具调用（bind@1797414051.9616075 < tool@1797414052.00654）；附牌心跳落账 2 次（解析核对＋附牌各一）；verify_only 完成链路实达（task.complete worker 牌 1 次）
RACE: PASS — 竞窗后恢复：首次解析 unknown（零 root 牌工具请求＝AGORA_WORKER 闸拒容器 root 回退），投递后经①态 bind 重解析 worker（bind 1 次、成功工具调用 2 次）
APPR: PASS — approval check 2 次（投递后 worker 牌面，含 1 例不匹配，判定经 mockctl 可控）、get/execute 落账正常；零 root 牌工具请求（AGORA_WORKER 闸）
REBIND: PASS — pi 重启（两轮会话、2 个 sid）后各经①态 bind 重解析 worker：bind 落账 2 次、成功工具调用 2 次
WHOME: PASS — 暂存 home 隔离（root.json/pr-root-bootstrap 于 /work/agora-home 不可见，诱饵于 mock-home 挂载点正向可达）；worker 自牌解析（①态 bind 1 次、心跳 2 次、工具实收 1 次）；pullEnforce 走 worker 牌读 enforce（status token_ok 1 次）且 off 全放行（allowed.txt 落盘）

## F409 布局迁移注记（Req: F409）
- 新布局（mock home 与暂存 home 分挂、宿主侧 mock）下实跑：WHOME（新相）、V2（迁移 run_pi_staged 后复跑）；新相先红后绿由 dsh 侧同构红演示（base 布局整 home 挂载下同组断言 exit 8 ISOLATION-BROKEN）＋pi WHOME 布局同源覆盖。
- 其余相的 PASS 行为 F409 布局迁移前的历史归档结论（沿用保留），不视为新布局下的绿；需要时按相复跑。
- V1/V3/V4/V5/V6/V7/BIND/RACE/APPR/REBIND 于新布局未复跑：unverified（旧布局 PASS 行留档，不得计绿）。
