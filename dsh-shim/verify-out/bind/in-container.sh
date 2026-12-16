source /work/out/.boot.sh
run_dsh_staged "调用工具 mcp__agora__message_pull（空参数即可，必须真调用一次），然后报告工具返回并结束。"
RC=$?
exit $RC
