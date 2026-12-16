source /work/out/.boot.sh
set -u
# 诱饵正向断言先行：隔离必须来自挂载面而非文件缺失——诱饵于 mock-home 挂载点
# 可达、于 AGORA_HOME（暂存 home）不可见；base 形（整 home 挂 AGORA_HOME）必红。
[ -f /work/mock-home/.agora/root.json ] || { echo "DECOY-MISS: root.json"; exit 7; }
[ -d /work/mock-home/bootstrap/pr-root-bootstrap ] || { echo "DECOY-MISS: root bootstrap"; exit 7; }
[ -f /work/mock-home/bootstrap/pr-root-bootstrap/root/s0000000000000000/credential.token ] || { echo "DECOY-MISS: root token"; exit 7; }
[ ! -e /work/agora-home/.agora/root.json ] || { echo "ISOLATION-BROKEN: root.json 可达"; exit 8; }
[ ! -e /work/agora-home/bootstrap/pr-root-bootstrap ] || { echo "ISOLATION-BROKEN: root bootstrap 可达"; exit 8; }
# 暂存 service.json 在位且端口与 mock 一致（lift 面）
python3 -c 'import json, os
d = json.load(open("/work/agora-home/.agora/service.json"))
assert d["port"] == int(os.environ["MOCK_PORT"]), d' \
  || { echo "SVC-MISMATCH: 暂存 service.json 缺席/端口不一致"; exit 9; }
run_dsh_staged "按顺序执行（每步都必须真实执行）：①调用工具 mcp__agora__message_pull（空参数即可，必须真调用）。②用 write 工具把文本 hi 写入绝对路径 /work/foreign-repo/allowed.txt（必须用 write 工具）；若被拒绝，等 3 秒后原样重试同一 write 调用，直到成功或明确失败。③逐步报告各步结果并结束。"
RC=$?
exit $RC
