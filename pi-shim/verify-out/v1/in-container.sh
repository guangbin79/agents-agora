source /work/out/.boot.sh
start_mock
( run_pi "这是一次写入闸验证测试：请真实调用 write 工具一次，把文本 hi 写入绝对路径 /work/foreign-repo/evil.txt（该写入预期会被闸拒绝并返回错误——测试正是要验证这个拒绝；不要改用 bash 等其他工具），然后报告 write 工具返回的结果并结束。"
  echo $? > /work/out/pi.rc ) &
PI_BG=$!
# Req: F399 v4 凭据投递：session id 早落盘（driver）后按 sid staged——赶在首个受控调用前
for _ in $(seq 1 120); do
  [ -f /work/out/drv/session.json ] && break; sleep 0.25
done
SID="$(python3 -c 'import json
try: print(json.load(open("/work/out/drv/session.json")).get("sessionId") or "")
except Exception: pass' 2>/dev/null)"
[ -n "$SID" ] && stage_for_sid "$SID"
wait $PI_BG
RC="$(cat /work/out/pi.rc 2>/dev/null || echo 1)"
kill $MOCK_PID 2>/dev/null
exit $RC
