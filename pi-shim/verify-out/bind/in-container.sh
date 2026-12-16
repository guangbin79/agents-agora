source /work/out/.boot.sh
start_mock
run_pi_staged "按顺序执行以下两步（每步都必须直接以工具调用形式真实调用一次，不要用 codemode 编排）：①调用工具 mcp__agora__message_pull（空参数即可）。②调用工具 mcp__agora__task_complete，参数 {\"task_id\":\"t-mock\",\"expected_version\":1,\"operation_id\":\"f407-bind-complete-1\",\"result\":{\"kind\":\"out_of_band\",\"reference\":\"f407-bind-verify-only\"}}。最后逐步报告两个工具的返回并结束。"
kill $MOCK_PID 2>/dev/null
exit $RC
