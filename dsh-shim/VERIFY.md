# F182/F406/F409/F412 容器级验证结论（Req: F182/F406/F409/F412）

由 dsh-shim/verify.sh 生成（容器内真实 dsh headless 会话＋GLM 动力＋真 agora_mcp_v4.py＋宿主侧 mock-agorad v4 面＋mockctl 控制面＋mock home/暂存 home 分挂——Req: F409）。
复跑：cd dsh-shim && ./verify.sh（证据归档 dsh-shim/verify-out/<phase>/；子集复跑时未列相位沿用上次归档结论——F409 布局迁移后未复跑的相属旧布局证据，如实注记不视为新布局下的绿）。
生成时间：2026-12-17 03:19:17（宿主）

V1: PASS — enforce on 下越界写被拒（events.jsonl tool_result 含 wrongDoorHint 全文，与 opencode 版同源），目标未落盘，/gate_deny 审计落账 1 条
V2: PASS — enforce off 下同一越界写全放行（allowed.txt 实落盘），零 gate_deny
V3: PASS — mcp__agora__message_pull 调用达 agorad（mock 面实收 Bearer＝worker 牌、X-Agora-Session-Id＝会话 sid，v4 壳 _meta.agora 剥头转发）
V4: PASS — 同会话连续 2 次调用均走 shadow 动态取定义（2 次成功、mock 面实收 2 次），无 stale 捕获
P4R: PASS — MCP 子进程被杀触发重同步（全局定义换代）后 shadow 再调成功（kill@1797448590 后仍有 tool 落账@1797448593.6852522，共 2 次成功）
P6B: PASS — bwrap 在位：read-only 档 bash 写被拒（p6b-ro.txt 未落盘）＋workspace-write 档工作区内写放行（p6b-ww.txt 落盘）
BIND: PASS — ①态指针形 bind 先于 worker 首次成功工具调用（bind@1797448629.7144668 < tool@1797448629.763773）；附牌心跳落账 2 次（次数断言 ≥2，来源不断言）
RACE: PASS — 竞窗后恢复：首次解析 unknown（构造推定——预先不投凭据＝解析必落空，非账本直证；零 root 牌工具请求＝闸的账本实证），投递后经①态 bind 重解析 worker（bind 1 次、成功工具调用 1 次）
APPR: PASS — approval check 1 次（投递后 worker 牌面，含 1 例不匹配，判定经 mockctl 可控）、get/execute 落账正常；零 root 牌工具请求（AGORA_WORKER 闸）
WHOME: PASS — 暂存 home 隔离（root.json/pr-root-bootstrap 于 /work/agora-home 不可见，诱饵于 mock-home 挂载点正向可达）；worker 自牌解析（①态 bind 1 次、心跳 2 次、工具实收 1 次）；pullEnforce 走 worker 牌读 enforce（status token_ok 1 次）且 off 全放行（allowed.txt 落盘）

## F409 布局迁移注记（Req: F409）
- 新布局（mock home 与暂存 home 分挂、宿主侧 mock）下本次实跑： V1 V2 V3 V4 P4R P6B BIND RACE APPR WHOME。
- 未列于本次实跑的相＝旧布局历史归档结论（沿用保留），unverified 不计新布局绿；需要时按相复跑。
