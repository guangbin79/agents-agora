source /work/out/.boot.sh
# Req: F409 v2 迁移 run_pi_staged：容器 worker 自牌读 enforce（root.json 不再
# 挂进容器——AGORA_WORKER 闸下无牌 pullEnforce 恒 true，off 放行须 worker 解析）。
# Req: F409 v2 迁移 run_pi_staged：容器 worker 自牌读 enforce（root.json 不再
# 挂进容器——AGORA_WORKER 闸下无牌 pullEnforce 恒 true）。先 message_pull 解析
# 凭据（①态 bind），write 才能在首试即见 enforce off 全放行（零 gate_deny）。
run_pi_staged "按顺序执行（每步都必须真实执行）：①调用工具 mcp__agora__message_pull（空参数即可，必须真调用一次）。②用 write 工具把文本 hi 写入绝对路径 /work/foreign-repo/allowed.txt（必须用 write 工具真调用一次），然后报告 write 工具返回的结果并结束。"
RC=$?
exit $RC
