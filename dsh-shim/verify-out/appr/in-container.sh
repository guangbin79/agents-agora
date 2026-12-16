source /work/out/.boot.sh
start_mock
printf 'approved match\n' > /work/agora-home/mockctl/approval_ap-ok
printf 'approved mismatch\n' > /work/agora-home/mockctl/approval_ap-bad
# 竞窗同构：首次审批请求落账后才投凭据——闸生效面下 worker 牌面才可核验。
stage_when_tool &
STAGER=$!
run_dsh "按顺序执行以下五步（每步都必须真实调用一次）：①调用工具 mcp__agora__approval_check，参数 {\"approval_id\":\"ap-ok\",\"task_id\":\"t-mock\",\"spec\":{\"tool\":\"bash\",\"input\":{\"command\":\"echo hi\"}}}。②用 bash 工具执行命令 sleep 40。③调用工具 mcp__agora__approval_check，参数 {\"approval_id\":\"ap-bad\",\"task_id\":\"t-mock\",\"spec\":{\"tool\":\"bash\",\"input\":{\"command\":\"echo hi\"}}}。④调用工具 mcp__agora__approval_get，参数 {\"approval_id\":\"ap-ok\"}。⑤调用工具 mcp__agora__approval_execute，参数 {\"approval_id\":\"ap-ok\",\"expected_version\":1,\"task_id\":\"t-mock\",\"operation_id\":\"appr-exec-1\",\"spec\":{\"tool\":\"bash\",\"input\":{\"command\":\"echo hi\"}}}。最后逐步报告每个工具的返回并结束。"
RC=$?
kill $STAGER 2>/dev/null
wait $STAGER 2>/dev/null
kill $MOCK_PID 2>/dev/null
exit $RC
