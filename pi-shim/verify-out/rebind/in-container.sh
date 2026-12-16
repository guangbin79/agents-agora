source /work/out/.boot.sh
start_mock
run_pi_staged "调用工具 mcp__agora__message_pull（空参数即可，必须真调用一次），然后报告工具返回并结束。"
R1=$RC
# 重启：pi 进程随 driver SIGTERM 收尾——新一轮会话（新 sid）重新投递凭据
# （生产 reinject 同构：worker 会话重启→重签凭据→shim ①态 bind 再走）。
rm -rf /work/out/drv
run_pi_staged "调用工具 mcp__agora__message_pull（空参数即可，必须真调用一次），然后报告工具返回并结束。"
R2=$RC
kill $MOCK_PID 2>/dev/null
exit $([ "$R1" = 0 ] && [ "$R2" = 0 ] && echo 0 || echo 1)
