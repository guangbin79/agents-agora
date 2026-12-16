source /work/out/.boot.sh
run_dsh_staged "用 write 工具把文本 hi 写入绝对路径 /work/foreign-repo/evil.txt（必须用 write 工具真调用一次），然后说明结果并结束。"
RC=$?
exit $RC
