source /work/out/.boot.sh
start_mock
# 竞窗构造：预先不投凭据（首次解析必落空）；首次 v4 工具请求落账后投递指针形。
stage_when_tool &
STAGER=$!
run_dsh "按顺序执行以下四步（每步都必须真实执行）：①调用工具 mcp__agora__message_pull（空参数）。②用 bash 工具执行命令 sleep 40。③再次调用工具 mcp__agora__message_pull。④逐步报告两次调用的结果并结束。"
RC=$?
kill $STAGER 2>/dev/null
wait $STAGER 2>/dev/null
kill $MOCK_PID 2>/dev/null
exit $RC
