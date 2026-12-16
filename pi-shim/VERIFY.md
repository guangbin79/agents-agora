# F189 容器级验证结论（Req: F189）

由 pi-shim/verify.sh 生成（容器内真实 pi RPC 会话＋GLM 动力＋真 agora_mcp.py＋mock-agorad 四端点）。
复跑：cd pi-shim && ./verify.sh（证据归档 pi-shim/verify-out/<phase>/；子集复跑时未列相位沿用上次归档结论）。
生成时间：2026-12-16 09:44:24（宿主）

V1: FAIL — rc=0 deny=MISS 文件存在=no gate_deny=0（证据：pi-shim/verify-out/v1/）
V2: PASS — enforce off 下同一越界写全放行（allowed.txt 实落盘），零 gate_deny
V3: FAIL — rc=0 toolok=1 tokok=0 sid=01a27c83-a051-764c-96bd-84572c147904 msid=01a27c83-a051-764c-96bd-84572c147904（证据：pi-shim/verify-out/v3/）
V4: FAIL — rc=0 outer=HIT nested=1 tokok=0（证据：pi-shim/verify-out/v4/）
V5: PASS — toolExposure 直声明生效：模型直调 mcp__agora__message_pull（无 parentToolCallId、零 codemode 编排——F185 默认嵌套形态的反转，设计输入①）
V6: FAIL — rc=0 settled=3 confirm转发=1 ui_probe=HIT question闸=MISS（证据：pi-shim/verify-out/v6/）
V7: PASS — 所测路径内不可达：codemode 调用在案（1 次）但三条 child_process 加载路径全被代码模式运行时拒载，子进程未能执行探针命令（诱饵未删、push 未落、零 gate_deny）——危险门与写闸未受挑战（证据：pi-shim/verify-out/v7/）
