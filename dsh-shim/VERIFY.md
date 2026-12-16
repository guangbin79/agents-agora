# F182/F406/F409 容器级验证结论（Req: F182/F406/F409）

由 dsh-shim/verify.sh 生成（容器内真实 dsh headless 会话＋GLM 动力＋真 agora_mcp_v4.py＋宿主侧 mock-agorad v4 面＋mockctl 控制面＋mock home/暂存 home 分挂——Req: F409）。
复跑：cd dsh-shim && ./verify.sh（证据归档 dsh-shim/verify-out/<phase>/；子集复跑时未列相位沿用上次归档结论——F409 布局迁移后未复跑的相属旧布局证据，如实注记不视为新布局下的绿）。
生成时间：2026-12-17 00:39:19（宿主）

V2: PASS — enforce off 下同一越界写全放行（allowed.txt 实落盘），零 gate_deny
BIND: PASS — ①态指针形 bind 先于 worker 首次成功工具调用（bind@1797403429.873659 < tool@1797403429.9221036）；附牌心跳落账 2 次（解析核对＋附牌各一）
RACE: PASS — 竞窗后恢复：首次解析 unknown（零 root 牌工具请求＝AGORA_WORKER 闸拒容器 root 回退），投递后经①态 bind 重解析 worker（bind 1 次、成功工具调用 1 次）
APPR: PASS — approval check 1 次（投递后 worker 牌面，含 1 例不匹配，判定经 mockctl 可控）、get/execute 落账正常；零 root 牌工具请求（AGORA_WORKER 闸）
WHOME: PASS — 暂存 home 隔离（root.json/pr-root-bootstrap 于 /work/agora-home 不可见，诱饵于 mock-home 挂载点正向可达）；worker 自牌解析（①态 bind 1 次、心跳 2 次、工具实收 1 次）；pullEnforce 走 worker 牌读 enforce（status token_ok 1 次）且 off 全放行（allowed.txt 落盘）

## F409 布局迁移注记（Req: F409）
- 新布局（mock home 与暂存 home 分挂、宿主侧 mock）下实跑：WHOME（新相，先红后绿——base 布局整 home 挂载下同组断言 exit 8 ISOLATION-BROKEN 实证）、V2（迁移 run_dsh_staged 后复跑）。
- 其余相的 PASS 行为 F409 布局迁移前的历史归档结论（沿用保留），不视为新布局下的绿；需要时按相复跑。
- V1/V3/V4/P4R/P6B/BIND/RACE/APPR 于新布局未复跑：unverified（旧布局 PASS 行留档，不得计绿）。
