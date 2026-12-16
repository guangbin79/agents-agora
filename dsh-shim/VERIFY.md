# F182/F406 容器级验证结论（Req: F182/F406）

由 dsh-shim/verify.sh 生成（容器内真实 dsh headless 会话＋GLM 动力＋真 agora_mcp_v4.py＋mock-agorad v4 面＋mockctl 控制面）。
复跑：cd dsh-shim && ./verify.sh（证据归档 dsh-shim/verify-out/<phase>/）。
生成时间：2026-12-16 14:45:53（宿主）

BIND: PASS — ①态指针形 bind 先于 worker 首次成功工具调用（bind@1797403429.873659 < tool@1797403429.9221036）；附牌心跳落账 2 次（解析核对＋附牌各一）
RACE: PASS — 竞窗后恢复：首次解析 unknown（零 root 牌工具请求＝AGORA_WORKER 闸拒容器 root 回退），投递后经①态 bind 重解析 worker（bind 1 次、成功工具调用 1 次）
APPR: PASS — approval check 1 次（投递后 worker 牌面，含 1 例不匹配，判定经 mockctl 可控）、get/execute 落账正常；零 root 牌工具请求（AGORA_WORKER 闸）
