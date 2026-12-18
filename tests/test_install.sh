#!/usr/bin/env bash
# install.sh 自验收（T4）：临时 HOME/AGORA_HOME 夹具，断言全过退出 0。
# 不真改 ~/.config/opencode——一切经 HOME 重定向。每断言带 Req: F1 锚。
set -u
cd "$(dirname "$0")/.."
REPO="$PWD"
PASS=0; FAIL=0

ok()   { echo "ok  - $1"; PASS=$((PASS+1)); }
bad()  { echo "FAIL- $1"; FAIL=$((FAIL+1)); }
chk()  { local d="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$d"; else bad "$d"; fi; }

run_install() { env -u AGORA_PORT -u AGORA_OC_URL -u AGORA_OC_PASSWORD HOME="$1" AGORA_HOME="$2" PATH="$SHIM:$PATH" bash "$REPO/install.sh"; }
# Req: F380 root 接管面校验助手（v4 token 面＝root.json descriptor＋credential.token）
descriptor_ok() {  # root.json 0600＋恰五键＋token_file 引用在位 0600 普通文件
  python3 - "$1" <<'PY'
import json, os, stat, sys
home = sys.argv[1]
p = os.path.join(home, ".agora", "root.json")
assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
d = json.load(open(p))
assert set(d) == {"version", "principal_id", "session_id", "role", "token_file"}, d
assert (d["version"], d["role"], d["session_id"]) == (1, "root", None), d
assert isinstance(d["token_file"], str) and d["token_file"].endswith("credential.token")
c = os.stat(os.path.join(home, d["token_file"]))
assert stat.S_ISREG(c.st_mode) and stat.S_IMODE(c.st_mode) == 0o600
PY
}
cred_path() {  # root.json.token_file → credential.token 绝对路径
  python3 - "$1" <<'PY'
import json, os, sys
d = json.load(open(os.path.join(sys.argv[1], ".agora", "root.json")))
print(os.path.join(sys.argv[1], d["token_file"]))
PY
}
token_pair_unchanged() {  # 二装幂等：root.json＋credential.token 逐字节不变
  local home="$1" rjson="$2" cred="$3" cur
  cur="$(cred_path "$home")" || return 1
  cmp -s "$rjson" "$home/.agora/root.json" && cmp -s "$cred" "$cur"
}
# 服务态继承毒（gt-ag-fed303 verify 实证）：agorad 服务进程 env 携 AGORA_PORT（固定口被
# 自身占用）/AGORA_OC_URL/AGORA_OC_PASSWORD，verify 子进程全继承——daemon 绑死端口
# 无 ready 无 token、直跑探针永不走 rc=2 分支。夹具一律消毒，夹具语义只认显式注入。
FIX=""

teardown() {
  local d p
  for d in "${A1:-}" "${A2:-}" "${A2B:-}" "${A4:-}" "${A5:-}" "${A6:-}"; do  # 按夹具 service.json pid 补杀，避免孤儿 agorad（gt-71b6af；A2B 新模型 install 不杀自拉实例，ag-3ee03d）
    [ -n "$d" ] || continue
    p="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("pid",""))' "$d/.agora/service.json" 2>/dev/null)" || continue
    [ -n "$p" ] && kill "$p" 2>/dev/null
  done
  [ -n "$FIX" ] && rm -rf "$FIX"
  [ -n "${SHIM:-}" ] && rm -rf "$SHIM"
  return 0
}
trap teardown EXIT

newfix() {
  FIX="$(mktemp -d /tmp/opencode/t4.XXXXXX)"
  mkdir -p "$FIX/home"
}

# fake systemctl shim（ag-3ee03d）：记录调用＋模拟 path 触发（serve-up＝service.json 在位→setsid 拉起替身，牌行经 sed 过滤），零触真机
SHIM="$(mktemp -d /tmp/opencode/t4shim.XXXXXX)"
cat > "$SHIM/systemctl" <<'SHIMEOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$AGORA_HOME/.sysctl-calls.log"
case " $* " in
  *" is-active "*)  # Req: F413 在线单元守卫开关：种 $AGORA_HOME/.sysctl-active＝在线
    [ -e "$AGORA_HOME/.sysctl-active" ] && exit 0
    exit 3 ;;
  *" enable --now agorad.path "*)
    d="$HOME/.config/systemd/user/default.target.wants"; mkdir -p "$d" && ln -sf ../agorad.path "$d/agorad.path"
    if [ ! -e "$AGORA_HOME/.agora/service.json" ] && [ -e "$HOME/.local/state/opencode/service.json" ] && [ -f "$AGORA_HOME/.agora/agorad/main.py" ]; then  # 已有实例不重复拉起；stdout 牌行经取牌即抹过滤
      ( umask 077; export AGORA_HOME="$AGORA_HOME" AGORA_OC_URL="http://127.0.0.1:4096" PYTHONDONTWRITEBYTECODE=1
        setsid nohup python3 "$AGORA_HOME/.agora/agorad/main.py" 2>&1 | sed -u '/^AGORA_ROOT_TOKEN: /d' >>"$AGORA_HOME/.agora/install-agorad.log" ) &
      for _ in $(seq 50); do [ -s "$AGORA_HOME/.agora/service.json" ] && break; sleep 0.1; done
    fi ;;
esac
exit 0
SHIMEOF
chmod +x "$SHIM/systemctl"

# fake crontab shim（ag-a0812b 断言 b：fake 环境零 crontab 触碰）：记录调用＋store 语义，零触真机
cat > "$SHIM/crontab" <<'SHIMEOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$AGORA_HOME/.crontab-calls.log"
store="$AGORA_HOME/.crontab-store"
case "$1" in
  -l) if [ -f "$store" ]; then cat "$store"; exit 0; else exit 1; fi ;;
  -r) rm -f "$store"; exit 0 ;;
  "") cat > "$store"; exit 0 ;;
  *)  if [ -f "$1" ]; then cp "$1" "$store"; exit 0; else exit 1; fi ;;
esac
SHIMEOF
chmod +x "$SHIM/crontab"

# ---------- 场景 1：首装全件在位 ----------
newfix
H1="$FIX/home"; A1="$FIX/plaza"; OCJ="$H1/.config/opencode/opencode.json"
mkdir -p "$H1/.local/state/opencode"; printf '{"url":"http://127.0.0.1:4096"}\n' > "$H1/.local/state/opencode/service.json"  # serve-up seed：shim 模拟 path 触发（ag-3ee03d）
mkdir -p "$A1"; printf '30 8 * * * /usr/bin/python3 /home/me/dotfiles/cron-dispatch daily\n' > "$A1/.crontab-store"  # 断言 b 种子：宿主已有 crontab，install 前后逐字节不变

if out=$(run_install "$H1" "$A1" 2>&1); then ok "首装退出 0 (Req: F1)"; else bad "首装退出 0 (Req: F1)（$out）"; fi

MYSESS="$(ps -o sess= -p $$ | tr -d ' ')"  # 夹具 agorad 由 shim path 触发替身拉起（ag-3ee03d）；断言存活＋脱会话（gt-71b6af）
read -r adpid adport < <(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get("pid",""),d.get("port",""))' "$A1/.agora/service.json" 2>/dev/null || true)
chk "夹具 agorad 存活（端口可连）＋脱会话（gt-71b6af/ag-3ee03d）" bash -c 'timeout 1 bash -c "exec 3<>/dev/tcp/127.0.0.1/$1" 2>/dev/null && [ -n "$2" ] && [ "$2" != "$3" ]' _ "$adport" "$(ps -o sess= -p "$adpid" 2>/dev/null | tr -d ' ')" "$MYSESS"
chk "install 拉起行 setsid nohup 在位（源级锁，gt-71b6af/gt-e38e41）" grep -qF 'exec setsid nohup python3 "$REPO/agorad/main.py"' "$REPO/install.sh"
chk "依赖检查不含 setsid（macOS 兼容，Req: F27）" bash -c '! grep -qE "for c in [^;]*setsid" "$1"' _ "$REPO/install.sh"
chk "依赖列表不含 bun（Req: F413）" bash -c '! grep -qE "for c in python3 git opencode bun" "$1"' _ "$REPO/install.sh"
chk "拒装/探针实现单源在位（Req: F413）" bash -c 'grep -qF is_v4_service_json "$1" && grep -qF probe_shell_v4 "$1"' _ "$REPO/install.sh"
chk "无 setsid 时 nohup 兜底分支在位（源级锁，Req: F27）" grep -qF 'exec nohup python3 "$REPO/agorad/main.py"' "$REPO/install.sh"
chk "凭据经子壳 export 进 environ（正向锁——删行即断凭据投递，task-bb4ad2）" grep -qF 'export AGORA_OC_PASSWORD="$OC_PASSWORD"' "$REPO/install.sh"
chk "AD_ENV 数组形不回归（整体禁标识符：两行拆分形也落本锁，task-bb4ad2）" bash -c '! grep -q "AD_ENV" "$1"' _ "$REPO/install.sh"
chk "凭据不进 argv（无未注释行同时携 OC_PASSWORD 赋值与启动器记号）" bash -c '! grep -qE "^[^#]*AGORA_OC_PASSWORD=.*(env|setsid|nohup|python3)" "$1"' _ "$REPO/install.sh"
chk "启动失败转储抹牌行（流式 sed，task-bb4ad2）" grep -qF "sed '/^AGORA_ROOT_TOKEN: /d' \"\$LOG\" >&2" "$REPO/install.sh"
chk "cleanup 连 .1 一起抹（前轮信号中断残留，task-bb4ad2）" grep -qF 'for f in "$LOG" "$LOG.1"' "$REPO/install.sh"
chk ".bak 残牌无条件扫尾在位（AD_LOG 键，与 step6 同源防漂移，task-bb4ad2）" grep -qF 'rm -f "$AD_LOG.bak" "$AD_LOG.1.bak"' "$REPO/install.sh"
chk "P2-13 载荷指纹落盘且==源仓 HEAD" bash -c '[ "$(sed -n 1p "$1/.agora/agorad/PAYLOAD_VERSION")" = "$2" ] && [ "$(sed -n 2p "$1/.agora/agorad/PAYLOAD_VERSION")" = "$(git -C "$2" rev-parse HEAD)" ]' _ "$A1" "$REPO"
chk "repo: worker-share 运行时闭包在位且零测试件/夹具/构建面 (Req: F417，评审 R2——repo 模式是 cp -r 回归的真实暴露面)" bash -c '
dbg="${TMPDIR:-/tmp}/f417-repo-chk-debug.$$.log"; : > "$dbg"
for f in dsh-shim/cordis.worker.yml dsh-shim/agora-shim.ts pi-shim/agora-pi-shim.ts pi-shim/pi-shim-core.ts \
         agora-plugin/index.ts agora-plugin/scope.ts agora_mcp_v4.py \
         agora-plugin/core/lift.ts agora-plugin/core/cred.ts agora-plugin/core/audit.ts \
         agora-plugin/core/hook.ts agora-plugin/core/danger.ts agora-plugin/core/envPath.ts \
         agora-plugin/core/inject.ts; do
  [ -f "$1/.agora/worker-share/$f" ] || { echo "missing: $f" >> "$dbg"; exit 1; }
done
hits=$(find "$1/.agora/worker-share" \( -name "*.test.ts" -o -name "verify-out" -o -name "Dockerfile" -o -name "mock-agorad.py" -o -name "run-worker.sh" -o -name "run-pi-worker.sh" \) )
[ -z "$hits" ] || { echo "hits: $hits" >> "$dbg"; exit 1; }' _ "$A1"

chk "零调度面源级锁：install.sh 无 crontab/AGORA_CHECKUP 触点（ag-a0812b）" bash -c '! grep -qE "crontab|AGORA_CHECKUP" "$1"' _ "$REPO/install.sh"
chk "体检脚本随装且与仓内一致、可执行（ag-a0812b）" bash -c 'cmp -s "$1/scripts/agora-checkup.py" "$2/bin/agora-checkup.py" && [ -x "$2/bin/agora-checkup.py" ]' _ "$REPO" "$A1"
chk "缺陷账本种子在位：账目表＋自动捕获节（ag-a0812b）" bash -c 'grep -q "^## 账目" "$1" && grep -q "^## 自动捕获（体检脚本追加" "$1" && grep -q "^|------|" "$1"' _ "$A1/ops/defects.md"
chk "model-rule.json 种子在位且与代码缺省全等（单源禁漂移，Req: F432/ocr o3）" env PYTHONPATH="$REPO" python3 -c '
import json, sys
from agorad.access.model_rule import DEFAULT_RULE
assert json.load(open(sys.argv[1] + "/.agora/model-rule.json")) == DEFAULT_RULE' "$A1"
chk "model-rule.json 0644 (Req: F432)" [ "$(stat -c %a "$A1/.agora/model-rule.json")" = 644 ]
chk "零 crontab 触碰：本轮未调 crontab（shim 调用记录空，ag-a0812b 断言 b）" bash -c '[ ! -e "$1/.crontab-calls.log" ]' _ "$A1"
mkdir -p "$FIX/snap1"  # 断言 a 快照：二装后 bin/种子/crontab store 逐字节比对
cp "$A1/bin/agora-checkup.py" "$A1/ops/defects.md" "$FIX/snap1/"
cp "$A1/.crontab-store" "$FIX/snap1/crontab-store"

# Req: F176 旧平铺插件件迁移收敛 seed（复用轮前投毒——重跑 install 后应被抹）
mkdir -p "$H1/.config/opencode/plugins/agora"
for f in cred envPath hook inject lift; do
  : > "$H1/.config/opencode/plugins/agora/$f.ts"
done

# ---- 复用实例轮（agorad_alive→LOG 空）：cleanup 残牌扫尾实路径（task-bb4ad2）----
# AD1 仍活着：此轮走复用分支不拉起，seed 的残 .bak 只能由 AGORA_HOME 键扫尾收敛
printf 'AGORA_ROOT_TOKEN: seeded-reuse-bak\n' > "$A1/.agora/install-agorad.log.bak"
printf 'AGORA_ROOT_TOKEN: seeded-reuse-1\n留档行 keep me\n' > "$A1/.agora/install-agorad.log.1"
# Req: F432 已有不覆盖投毒：操作者规则文件改值后二装须原样保留
python3 -c '
import json,sys
p = sys.argv[1] + "/.agora/model-rule.json"
d = json.load(open(p))
d["selection"]["opencode"]["default"] = "custom/prov"
json.dump(d, open(p, "w"), ensure_ascii=False, indent=2)' "$A1"
run_install "$H1" "$A1" >/dev/null 2>&1 || bad "复用轮退出 0 (Req: F1)"
chk "复用轮 .bak 残牌扫尾净（AGORA_HOME 键实路径，task-bb4ad2）" bash -c '[ ! -e "$1/.agora/install-agorad.log.bak" ]' _ "$A1"
chk "复用轮 .1 牌行抹净且留档行保留（AD_LOG.1 sed 实路径——删行即红，task-bb4ad2）" bash -c '
f="$1/.agora/install-agorad.log.1"
[ -f "$f" ] && ! grep -q "^AGORA_ROOT_TOKEN: " "$f" && grep -q "留档行 keep me" "$f"' _ "$A1"
chk "复用轮 .1.bak 消失（sed 换 inode 残壳扫净，task-bb4ad2）" bash -c '[ ! -e "$1/.agora/install-agorad.log.1.bak" ]' _ "$A1"
chk "复用轮存活实例不受累（AD1 仍可连）" bash -c 'exec 3<>/dev/tcp/127.0.0.1/$1' _ "$adport"
chk "二装幂等：bin 脚本/账本种子逐字节不变（ag-a0812b 断言 a）" bash -c 'cmp -s "$1/agora-checkup.py" "$2/bin/agora-checkup.py" && cmp -s "$1/defects.md" "$2/ops/defects.md"' _ "$FIX/snap1" "$A1"
chk "二装不覆盖操作者模型规则：投毒值原样保留 (Req: F432)" grep -qF '"default": "custom/prov"' "$A1/.agora/model-rule.json"
chk "二装零 crontab 触碰且 store 逐字节不变（ag-a0812b 断言 b）" bash -c '[ ! -e "$2/.crontab-calls.log" ] && cmp -s "$1/crontab-store" "$2/.crontab-store"' _ "$FIX/snap1" "$A1"

chk "骨架 state/messages (Req: F1)" [ -d "$A1/state/messages" ]
chk "骨架 wiki (Req: F1)"           [ -d "$A1/wiki" ]
chk "骨架 .agora (Req: F1)"         [ -d "$A1/.agora" ]

chk "agorad.service 在位含 Restart=on-failure/StartLimit 60s3 刹车/RestartSec=5/network-online/ExecStart(python3+牌行过滤落0600日志) 关键字段 (ag-3ee03d/ag-b4db76)" bash -c 'f="$1/.config/systemd/user/agorad.service"; grep -qx "Restart=on-failure" "$f" && grep -qx "StartLimitIntervalSec=60" "$f" && grep -qx "StartLimitBurst=3" "$f" && grep -qx "RestartSec=5" "$f" && grep -q "network-online.target" "$f" && grep -q "ExecStart=/bin/sh -c .*python3 .*\.agora/agorad/main.py" "$f" && grep -q "AGORA_ROOT_TOKEN: /d" "$f" && grep -q "install-agorad.log" "$f"' _ "$H1"
chk "agorad.path 在位含 PathExists+PathModified/Unit/WantedBy 关键字段 (ag-3ee03d)" bash -c 'f="$1/.config/systemd/user/agorad.path"; grep -qx "PathExists=%h/.local/state/opencode/service.json" "$f" && grep -qx "PathModified=%h/.local/state/opencode/service.json" "$f" && grep -qx "Unit=agorad.service" "$f" && grep -qx "WantedBy=default.target" "$f"' _ "$H1"
chk "systemctl 调用序（reload<disable<enable）＋agorad disabled/path enabled 形态（shim 模拟）(ag-3ee03d)" bash -c 'l="$1"; r="$(grep -nxe "--user daemon-reload" "$l" | head -1 | cut -d: -f1)"; d="$(grep -nxe "--user disable agorad" "$l" | head -1 | cut -d: -f1)"; e="$(grep -nxe "--user enable --now agorad.path" "$l" | head -1 | cut -d: -f1)"; [ -n "$r" ] && [ "$r" -lt "$d" ] && [ "$d" -lt "$e" ] && [ ! -L "$2/.config/systemd/user/default.target.wants/agorad.service" ] && [ -L "$2/.config/systemd/user/default.target.wants/agorad.path" ]' _ "$A1/.sysctl-calls.log" "$H1"

chk "MCP 注册 agora＋指向本仓 v4 壳＋environment.AGORA_HOME 胶水 (Req: F384)" python3 -c '
import json, sys
cfg = json.load(open(sys.argv[1]))
a = cfg["mcp"]["agora"]
assert a["type"] == "local", a
assert a["command"][1] == sys.argv[2], a
assert a["environment"]["AGORA_HOME"] == sys.argv[3], a' "$OCJ" "$REPO/agora_mcp_v4.py" "$A1"

chk "v4 壳发现矩阵：AGORA_HOME 正路/缺件 fail-closed/v3 形 fail-closed/AGORAD_URL 优先/指针回退 (Req: F384)" python3 - "$A1" "$H1" "$REPO/agora_mcp_v4.py" <<'PY'
import json, os, re, subprocess, sys, tempfile

MCP = sys.argv[3]

def spawn(extra, home_arg=None):
    env = {k: v for k, v in os.environ.items() if k != "AGORAD_URL"}
    env.update(extra)
    if "HOME" in extra:
        env.pop("AGORA_HOME", None)  # 指针回退场景：env 层 AGORA_HOME 不得盖过 HOME 桥
    feed = "\n".join(json.dumps(f) for f in (
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})) + "\n"
    p = subprocess.run([sys.executable, MCP], input=feed,
                       capture_output=True, text=True, env=env, timeout=30)
    out = [json.loads(l) for l in p.stdout.splitlines() if l.strip()]
    assert len(out) == 2, f"frames={p.stdout[:200]} stderr={p.stderr[:200]}"
    return out

# 正路：AGORA_HOME→service.json（恰七键 v4）→活 daemon 目录面
out = spawn({"AGORA_HOME": sys.argv[1]})
assert out[0]["result"]["serverInfo"]["name"] == "agora-mcp-v4"
tools = out[1]["result"]["tools"]
names = {t["name"] for t in tools}
assert tools and "system_status" in names, sorted(names)[:5]
shape = re.compile(r"[a-z][a-z0-9]*(_[a-z][a-z0-9]*)+")  # resource_action 形（action 可 snake，零计数钉死）
assert all(shape.fullmatch(n) for n in names), \
    sorted(n for n in names if not shape.fullmatch(n))[:5]

# 缺件 fail-closed：空 home→报错帧点名文件（非空工具集/非挂起）
empty = tempfile.mkdtemp(dir=os.path.dirname(sys.argv[1]))
out = spawn({"AGORA_HOME": empty})
e = out[1]["error"]
assert e["code"] == -32603 and "service.json" in e["message"], e

# v3 形 fail-closed：非七键 service.json→报错点名文件
os.makedirs(empty + "/.agora", exist_ok=True)
json.dump({"port": 1, "pid": 1}, open(empty + "/.agora/service.json", "w"))
out = spawn({"AGORA_HOME": empty})
e = out[1]["error"]
assert e["code"] == -32603 and "非 v4" in e["message"], e

# AGORAD_URL 优先：合法 service.json 在位仍被越过（坏 URL→tools/list -32000）
out = spawn({"AGORA_HOME": sys.argv[1], "AGORAD_URL": "http://127.0.0.1:1"})
assert "result" in out[0] and out[1]["error"]["code"] == -32000, out[1]

# 指针回退：无 AGORA_HOME，HOME 的 ~/.agora-home 首行指 $A1（install 写入）→成功
out = spawn({"HOME": sys.argv[2]})
assert out[1]["result"]["tools"], out[1]
PY

chk "插件复制 index.ts (Req: F1)" cmp -s "$REPO/agora-plugin/index.ts" "$H1/.config/opencode/plugins/agora/index.ts"
chk "插件复制 core/lift.ts (Req: F176)"  cmp -s "$REPO/agora-plugin/core/lift.ts"  "$H1/.config/opencode/plugins/agora/core/lift.ts"
chk "插件复制 core/hook/cred/inject/envPath/audit (Req: F176)" bash -c '
for f in hook cred inject envPath audit; do
  cmp -s "$1/agora-plugin/core/$f.ts" "$2/plugins/agora/core/$f.ts" || exit 1
done' _ "$REPO" "$H1/.config/opencode"
chk "旧平铺件随重装收敛（Req: F176）" bash -c '
for f in cred envPath hook inject lift; do
  [ ! -e "$1/plugins/agora/$f.ts" ] || exit 1
done' _ "$H1/.config/opencode"
chk "测试件不随装（无 *.test.ts）(Req: F1)" bash -c '
[[ -z "$(find "$1/plugins/agora" -name "*.test.ts")" ]]' _ "$H1/.config/opencode"

chk "skills 复制 dispatch＋ops (Req: F12)" bash -c '
for s in agora-dispatch agora-ops; do
  cmp -s "$1/skills/$s/SKILL.md" "$2/skills/$s/SKILL.md" || exit 1
done' _ "$REPO" "$H1/.config/opencode"
chk "inactive-repos 骨架在位且空 (Req: F12)" bash -c '
f="$1/.agora/inactive-repos"; [ -f "$f" ] && [ ! -s "$f" ]' _ "$A1"
chk "agorad.env 旋钮模板在位含软顶缺省 (ag-fc67bc)" grep -qxF "AGORA_VERIFY_TIMEOUT=3600" "$A1/.agora/agorad.env"
chk "agorad.env 模板携注释示例行 (ag-fc67bc)" grep -q "^# AGORA_VERIFY_CEILING=" "$A1/.agora/agorad.env"
chk "agorad.env 模板携邮件分级示例行 (F237)" grep -qxF "# AGORA_MAIL_TERMINAL=abnormal" "$A1/.agora/agorad.env"
chk "agorad.env 0600（通用 env 层防凭据泄漏，评审环 R1）" [ "$(stat -c %a "$A1/.agora/agorad.env")" = 600 ]
chk "inactive-repos owner 可写 (Req: F12)" [ -w "$A1/.agora/inactive-repos" ]
chk "inactive-repos 0644 (Req: F12)" [ "$(stat -c %a "$A1/.agora/inactive-repos")" = 644 ]
chk "收尾输出携名册提示（路径 env 展开非字面量，Req: F12）" bash -c '
[[ "$1" == *"$2/.agora/inactive-repos"* ]]' _ "$out" "$A1"

chk "root.json 在位非空 (Req: F380)" [ -s "$A1/.agora/root.json" ]
chk "root.json 0600＋恰五键 descriptor＋credential.token 在位 0600 (Req: F380)" descriptor_ok "$A1"
chk "AGORA_OC_URL 占位 env (Req: F1)" grep -q "AGORA_OC_URL" "$A1/.agora/env"
chk "install 稳定日志在位含 ready 行（不随 install 清理，gt-e38e41）" grep -q "^agorad-v4 ready" "$A1/.agora/install-agorad.log"
chk "install 稳定日志 0600（gt-e38e41）" [ "$(stat -c %a "$A1/.agora/install-agorad.log")" = 600 ]
chk "日志不留 root 牌行（取牌即抹，gt-e38e41）" bash -c '! grep -q "^AGORA_ROOT_TOKEN: " "$1/.agora/install-agorad.log"' _ "$A1"
chk "agorad 载荷随装（lift 独立安装解析位，Req: F4）" [ -f "$A1/.agora/agorad/main.py" ]
chk "载荷含子包（漏包＝ModuleNotFoundError，Req: F4；v4 面三件 Req: F384，勿钉 client_v4.py——F381 在飞；Req: F420 v3 两件出列）" bash -c '
for f in access/oc.py access/gitx.py gitstore.py \
         compose_v4.py serverv4.py access/completion_host.py; do
  [ -f "$1/.agora/agorad/$f" ] || exit 1
done
[[ -z "$(find "$1/.agora/agorad" -name "__pycache__")" ]]' _ "$A1"
chk "载荷可执行到 env 检查处（Req: F4）" bash -c '
d="$(mktemp -d)"; mkdir -p "$d/state"  # 空 XDG_STATE_HOME：隔离真机 service.json（T5 发现源）
out="$(env -u AGORA_OC_URL -u AGORA_PORT -u AGORA_OC_PASSWORD AGORA_HOME="$1/nonexist-home" XDG_STATE_HOME="$d/state" timeout 10 python3 "$1/.agora/agorad/main.py" 2>&1)"; rc=$?
rm -rf "$d"
[ "$rc" = 2 ] && echo "$out" | grep -q "AGORA_OC_URL"' _ "$A1"

chk "agora CLI 在位可执行且 help 可用 (Req: F14)" bash -c '
[ -x "$1/.local/bin/agora" ] && "$1/.local/bin/agora" --help >/dev/null && "$1/.local/bin/agora" watch --help | grep -q "退出码"' _ "$H1"

chk "冒烟不开 enforce OFF 窗（无 enforce_off 审计——复用实例安全，Req: F1）" bash -c '
[[ ! -e "$1/events.jsonl" ]] || ! grep -q "\"event\": \"enforce_off\"" "$1/events.jsonl"' _ "$A1"
# 持牌 system.status 冒烟可达由首装退出 0 蕴含（冒烟不过即非零，Req: F380）

TOK1="$(cred_path "$A1")" || TOK1=""
[ -n "$TOK1" ] && [ -s "$TOK1" ] || bad "root.json token_file 引用可读 (Req: F380)"

# ---------- 场景 2：二装幂等（他 server 不覆盖＋不重复注册）----------
newfix
H2="$FIX/home"; A2="$FIX/plaza"; OCJ2="$H2/.config/opencode/opencode.json"
mkdir -p "$H2/.config/opencode"
mkdir -p "$H2/.local/state/opencode"; printf '{"url":"http://127.0.0.1:4096"}\n' > "$H2/.local/state/opencode/service.json"  # serve-up seed（ag-3ee03d）
cat > "$OCJ2" <<'EOF'
{"theme": "dark", "mcp": {"other": {"type": "local", "command": ["echo", "hi"]}}}
EOF

run_install "$H2" "$A2" >/dev/null 2>&1 || bad "二装场景首跑退出 0 (Req: F1)"
printf '| 2026-12-08 | 用户手工账目行（二装不可覆盖） | e | i | 手工 |\n' >> "$A2/ops/defects.md"  # ag-a0812b：模拟用户账目行
cp "$OCJ2" "$FIX/oc-run1.json"
cp "$A2/.agora/root.json" "$FIX/root-json-run1"
cp "$(cred_path "$A2")" "$FIX/credential-run1"
echo "$FIX/some/repo" >> "$A2/.agora/inactive-repos"   # 模拟用户自录名册（二装不可覆盖）
printf 'AGORA_VERIFY_TIMEOUT=9999\n' > "$A2/.agora/agorad.env"  # 模拟用户旋钮（二装不可覆盖）
chmod 644 "$A2/.agora/agorad.env"  # 模拟前版/手创 0644 存量（二装收权实路径，评审环 R2）
cp -r "$H2/.config/opencode/skills" "$FIX/skills-run1"
printf 'AGORA_ROOT_TOKEN: seeded-stale\n' > "$A2/.agora/install-agorad.log.1"  # 模拟前轮 .1 留档残牌（cleanup AGORA_HOME 键扫尾实路径，task-bb4ad2/ag-3ee03d）
printf 'AGORA_ROOT_TOKEN: seeded-bak\n' > "$A2/.agora/install-agorad.log.bak"  # 模拟前轮 cleanup 被杀 mid-sed（.bak 扫尾实路径）
printf '# user-tweak 手改行\n' >> "$H2/.config/systemd/user/agorad.service"  # 模拟用户手改单元（二装不覆盖，ag-3ee03d）
: > "$A2/.sysctl-active"  # Req: F413 守卫开位：shim is-active 有标记即真（在线单元守卫实路径）

run_install "$H2" "$A2" >/dev/null 2>&1 || bad "二装退出 0 (Req: F1)"
rm -f "$A2/.sysctl-active"  # Req: F413 守卫关位（后轮不触发）
chk "在线单元守卫：is-active→先停 path 后停 service（Req: F413）" bash -c 'l="$1"; a="$(grep -nFe "is-active --quiet agorad.service" "$l" | head -1 | cut -d: -f1)"; p="$(grep -nFe "stop agorad.path" "$l" | head -1 | cut -d: -f1)"; s="$(grep -nFe "stop agorad.service" "$l" | head -1 | cut -d: -f1)"; [ -n "$a" ] && [ -n "$p" ] && [ -n "$s" ] && [ "$a" -lt "$p" ] && [ "$p" -lt "$s" ]' _ "$A2/.sysctl-calls.log"

chk "二装 .1 留档连残牌一并抹（取牌即抹实路径，task-bb4ad2）" bash -c '
for f in "$1/.agora/install-agorad.log" "$1/.agora/install-agorad.log.1"; do
  [ -f "$f" ] && grep -q "^AGORA_ROOT_TOKEN: " "$f" && exit 1
done; exit 0' _ "$A2"
chk "二装 .bak 残牌扫尾净（断言不存在，task-bb4ad2）" bash -c '
for f in "$1/.agora/install-agorad.log.bak" "$1/.agora/install-agorad.log.1.bak"; do
  [ -e "$f" ] && exit 1
done; exit 0' _ "$A2"

chk "二装 opencode.json 逐字节不变 (Req: F1)" cmp -s "$FIX/oc-run1.json" "$OCJ2"
chk "他 server other 保留 (Req: F1)" python3 -c '
import json, sys
cfg = json.load(open(sys.argv[1]))
assert cfg["theme"] == "dark"
assert cfg["mcp"]["other"]["command"] == ["echo", "hi"]' "$OCJ2"
chk "agora 不重复注册 (Req: F1)" python3 -c '
import json, sys
cfg = json.load(open(sys.argv[1]))
names = [k for k in cfg["mcp"] if k == "agora"]
assert len(names) == 1, names' "$OCJ2"
chk "二装 root.json/credential.token 逐字节不变（牌持久复用）(Req: F380)" \
  token_pair_unchanged "$A2" "$FIX/root-json-run1" "$FIX/credential-run1"
chk "二装 skills 逐字节不变 (Req: F12)" diff -r "$FIX/skills-run1" "$H2/.config/opencode/skills" >/dev/null
chk "二装名册用户自录行不被覆盖 (Req: F12)" grep -qxF "$FIX/some/repo" "$A2/.agora/inactive-repos"
chk "二装 agorad.env 用户旋钮不被覆盖 (ag-fc67bc)" grep -qxF "AGORA_VERIFY_TIMEOUT=9999" "$A2/.agora/agorad.env"
chk "二装账本用户账目行不被覆盖（种子只落缺，ag-a0812b）" grep -qF "用户手工账目行" "$A2/ops/defects.md"
chk "二装存量 agorad.env 收权 0600（升级路径，评审环 R2）" [ "$(stat -c %a "$A2/.agora/agorad.env")" = 600 ]
chk "二装幂等：disable/enable 各≥2 次＋path enabled 保持＋service 手改不覆盖 (ag-3ee03d)" bash -c '[ "$(grep -cxe "--user disable agorad" "$1")" -ge 2 ] && [ "$(grep -cxe "--user enable --now agorad.path" "$1")" -ge 2 ] && [ -L "$2/.config/systemd/user/default.target.wants/agorad.path" ] && grep -q "user-tweak" "$2/.config/systemd/user/agorad.service"' _ "$A2/.sysctl-calls.log" "$H2"

# ---------- 场景 2b：root 牌不可得＝fail-loud（Req: F218 壳不再补牌）----------
newfix
H2B="$FIX/home"; A2B="$FIX/plaza"; mkdir -p "$H2B"
mkdir -p "$H2B/.local/state/opencode"; printf '{"url":"http://127.0.0.1:4096"}\n' > "$H2B/.local/state/opencode/service.json"  # serve-up seed：daemon 活牌可接管（ag-3ee03d）
run_install "$H2B" "$A2B" >/dev/null 2>&1 || bad "场景 2b 基线首装退出 0 (Req: F1)"
rm -f "$(cred_path "$A2B")"  # credential.token 已录 root 牌：v4 活牌文件不可得（root.json 引用悬空——接管闸/冒烟 fail-loud，Req: F380）
if run_install "$H2B" "$A2B" >/dev/null 2>&1; then
  bad "无 root 牌可接管时 install 应 fail-loud 非零（壳禁纯文本补牌——Req: F218）"
fi

# ---------- 场景 3：缺依赖退出码＋提示＋早退 ----------
newfix
H3="$FIX/home"; A3="$FIX/plaza"; mkdir -p "$H3" "$FIX/shim"
ln -sf "$(command -v python3)" "$FIX/shim/python3"
ln -sf "$(command -v git)"     "$FIX/shim/git"

out3=$(HOME="$H3" AGORA_HOME="$A3" PATH="$FIX/shim:/usr/bin:/bin" \
       bash "$REPO/install.sh" 2>&1)
rc3=$?
chk "缺依赖退出非零 (Req: F1)" [ "$rc3" -ne 0 ]
chk "缺依赖提示含缺件名且不再提 bun (Req: F1/F413)" bash -c '[[ "$1" == *"缺依赖"* && "$1" == *"opencode"* && "$1" != *"bun"* ]]' _ "$out3"
chk "缺依赖早退（骨架未建）(Req: F1)" bash -c '[[ ! -e "$1/.agora" ]]' _ "$A3"

# ---------- 场景 4：带 OC password 安装（展开值不作赋值前缀回归）----------
newfix
H4="$FIX/home"; A4="$FIX/plaza"; mkdir -p "$H4"
mkdir -p "$H4/.local/state/opencode"; printf '{"url":"http://127.0.0.1:4096"}\n' > "$H4/.local/state/opencode/service.json"  # serve-up seed（ag-3ee03d）
run_install_pw() { env -u AGORA_PORT -u AGORA_OC_URL HOME="$H4" AGORA_HOME="$A4" AGORA_OC_PASSWORD="pw has space" PATH="$SHIM:$PATH" bash "$REPO/install.sh"; }
run_install_pw >/dev/null 2>&1 || bad "带 password 安装退出 0 (Req: F1)"
chk "带 password 安装 root.json 在位 (Req: F380)" [ -s "$A4/.agora/root.json" ]

# ---------- 场景 5：pkg 模式（F31 PyPI 分发：AGORA_PKG_ROOT 数据面＋PATH agorad 入口）----------
newfix
H5="$FIX/home"; A5="$FIX/plaza"; PKGROOT="$FIX/pkgroot"; BIN5="$FIX/bin"
mkdir -p "$H5" "$PKGROOT/agora-plugin" "$PKGROOT/skills/agora-dispatch" "$PKGROOT/skills/agora-ops" "$BIN5" "$H5/.local/bin" "$BIN5/fakevenv"
printf '#!/usr/bin/env bash\nexec python3 "%s/agora_mcp_v4.py" "$@"\n' "$REPO" > "$BIN5/agora-mcp"; chmod +x "$BIN5/agora-mcp"  # Req: F413 探针 pkg 形（console script 同形）
ln -sf "$BIN5/fakevenv/agora-board" "$H5/.local/bin/agora-board"  # 模拟 pipx 同路径活链接（round-2 B 册回归锚）
mkdir -p "$H5/.local/state/opencode"; printf '{"url":"http://127.0.0.1:4096"}\n' > "$H5/.local/state/opencode/service.json"  # serve-up seed（ag-3ee03d）
for f in index scope; do  # 顶层接线层＋scope（wheel 数据面同清单）
  cp "$REPO/agora-plugin/$f.ts" "$PKGROOT/agora-plugin/"
done
mkdir -p "$PKGROOT/agora-plugin/core"  # Req: F176 判定核心子目录（含 audit）
for f in audit cred danger envPath hook inject lift; do  # Req: F417 R2——补 danger.ts（pyproject 7 件同清单，shim 容器启动即 import）
  cp "$REPO/agora-plugin/core/$f.ts" "$PKGROOT/agora-plugin/core/"
done
cp "$REPO/skills/agora-dispatch/SKILL.md" "$PKGROOT/skills/agora-dispatch/"
cp "$REPO/skills/agora-ops/SKILL.md" "$PKGROOT/skills/agora-ops/"
cp "$REPO/install.sh" "$PKGROOT/install.sh"
cp "$REPO/agora" "$PKGROOT/agora"
mkdir -p "$PKGROOT/scripts"; cp "$REPO/scripts/agora-checkup.py" "$PKGROOT/scripts/"  # ag-a0812b：pkg 数据面 scripts/ 同清单
mkdir -p "$PKGROOT/dsh-shim" "$PKGROOT/pi-shim"  # Req: F417 worker-share 拷贝源（wheel 数据面运行时清单）
cp "$REPO/dsh-shim/agora-shim.ts" "$REPO/dsh-shim/cordis.worker.yml" "$PKGROOT/dsh-shim/"
cp "$REPO/pi-shim/agora-pi-shim.ts" "$REPO/pi-shim/pi-shim-core.ts" "$PKGROOT/pi-shim/"
cp "$REPO/agora_mcp_v4.py" "$PKGROOT/"

out5=$(env -u AGORA_PORT -u AGORA_OC_URL -u AGORA_OC_PASSWORD HOME="$H5" AGORA_HOME="$A5" AGORA_PKG_ROOT="$PKGROOT" AGORA_AGORAD_SRC="$REPO/agorad" \
       PATH="$SHIM:$BIN5:$PATH" bash "$PKGROOT/install.sh" 2>&1)
rc5=$?
chk "pkg 模式 install 退出 0 (Req: F31)" [ "$rc5" -eq 0 ]
chk "pkg: model-rule.json 种子在位且与代码缺省全等 (Req: F432/ocr o7)" env PYTHONPATH="$REPO" python3 -c '
import json, sys
from agorad.access.model_rule import DEFAULT_RULE
assert json.load(open(sys.argv[1] + "/.agora/model-rule.json")) == DEFAULT_RULE' "$A5"
chk "pkg: worker-share 运行时导入闭包在位 (Req: F417，评审 R2)" bash -c '
for f in dsh-shim/cordis.worker.yml dsh-shim/agora-shim.ts pi-shim/agora-pi-shim.ts pi-shim/pi-shim-core.ts \
         agora-plugin/index.ts agora-plugin/scope.ts agora_mcp_v4.py \
         agora-plugin/core/lift.ts agora-plugin/core/cred.ts agora-plugin/core/audit.ts \
         agora-plugin/core/hook.ts agora-plugin/core/danger.ts agora-plugin/core/envPath.ts \
         agora-plugin/core/inject.ts; do
  [ -f "$1/.agora/worker-share/$f" ] || exit 1
done
[[ -z "$(find "$1/.agora/worker-share" -name "*.test.ts" -o -name "verify-out" -o -name "Dockerfile" -o -name "mock-agorad.py")" ]]' _ "$A5"
chk "pkg: 9 个非测试 ts 落插件目录且无测试件 (Req: F176，R2 补 danger)" bash -c '
[ "$(find "$1/plugins/agora" -name "*.ts" | wc -l)" -eq 9 ] && [[ -z "$(find "$1/plugins/agora" -name "*.test.ts")" ]]' _ "$H5/.config/opencode"
chk "pkg: skills 两剧本在位 (Req: F31)" bash -c '
for s in agora-dispatch agora-ops; do
  cmp -s "$1/skills/$s/SKILL.md" "$2/skills/$s/SKILL.md" || exit 1
done' _ "$PKGROOT" "$H5/.config/opencode"
chk "pkg: opencode.json command==[\"agora-mcp\"] (Req: F31)" python3 -c '
import json, sys
cfg = json.load(open(sys.argv[1]))
assert cfg["mcp"]["agora"]["command"] == ["agora-mcp"], cfg["mcp"]["agora"]' "$H5/.config/opencode/opencode.json"
chk "pkg: agorad 载荷在位（lift 契约位）(Req: F31)" [ -f "$A5/.agora/agorad/main.py" ]
chk "pkg: root.json 在位 (Req: F31/F380)" [ -s "$A5/.agora/root.json" ]
chk "pkg: 体检脚本落 bin（ag-a0812b）" bash -c 'cmp -s "$1/scripts/agora-checkup.py" "$2/bin/agora-checkup.py"' _ "$REPO" "$A5"
chk "pkg: pipx 形态活链接不被误删（round-2 B 册回归锚）" bash -c '
[ -L "$1/.local/bin/agora-board" ] && [ "$(readlink "$1/.local/bin/agora-board")" = "$2/fakevenv/agora-board" ]' _ "$H5" "$BIN5"
ln -sf "$A5/.agora/board_tui.py" "$H5/.local/bin/agora-board"  # repo 残留形态：指向载荷位
env -u AGORA_PORT -u AGORA_OC_URL -u AGORA_OC_PASSWORD HOME="$H5" AGORA_HOME="$A5" AGORA_PKG_ROOT="$PKGROOT" AGORA_AGORAD_SRC="$REPO/agorad" \
  PATH="$SHIM:$BIN5:$PATH" bash "$PKGROOT/install.sh" >/dev/null 2>&1 || bad "pkg 二装退出 0 (Req: F31)"
chk "pkg: repo 残留形态链接被收敛（round-2 B 册回归锚）" bash -c '[ ! -L "$1" ]' _ "$H5/.local/bin/agora-board"

# ---------- F432 反路径（ocr 轮2）：坏注入→fail 报因＋终名零落盘＋tmp 残留收敛（锁 tmp+mv 原子语义）----
A5B="$FIX/plaza-badimport"; H5B="$FIX/home-badimport"; EMPTY5="$FIX/empty-agorad-src"
mkdir -p "$A5B" "$H5B" "$EMPTY5"
out5b=$(cd "$FIX" && env -u AGORA_PORT -u AGORA_OC_URL -u AGORA_OC_PASSWORD HOME="$H5B" AGORA_HOME="$A5B" \
        AGORA_PKG_ROOT="$PKGROOT" AGORA_AGORAD_SRC="$EMPTY5" \
        PATH="$SHIM:$BIN5:$PATH" bash "$PKGROOT/install.sh" 2>&1)  # cwd 移出仓：python3 -c 的 sys.path 含 cwd，cwd=REPO 会从仓导入 agorad 绕过坏注入守卫
rc5b=$?
chk "pkg 坏注入 install 非零退出 (Req: F432)" [ "$rc5b" -ne 0 ]
chk "pkg 坏注入报因含 model-rule（actionable 不裸 traceback）" bash -c '[[ "$1" == *"model-rule.json 种子生成失败"* ]]' _ "$out5b"
chk "pkg 坏注入终名零落盘＋tmp 残留收敛（原子语义不半写）" bash -c '
shopt -s nullglob; f=("$1"/.agora/model-rule.json*)
[ ${#f[@]} -eq 0 ]' _ "$A5B"

# ---------- 哨兵（Req: F413）：真机单元状态快照——本脚本外层用裸 systemctl（夹具只在 run_install 内前缀 shim，外层 PATH 未动）；
# 存 shell 变量（teardown 会删夹具目录）；systemctl 不可用或单元文件缺席如实记录，汇总前断言前后全等 ----
sent_unit_state() {
  local d="$HOME/.config/systemd/user" out="" u
  for u in agorad.path agorad.service; do
    if [ -e "$d/$u" ]; then out+="$u=$(sha256sum <"$d/$u" | cut -d" " -f1);"; else out+="$u=absent;"; fi
  done
  if command -v systemctl >/dev/null 2>&1; then
    out+="active:$(systemctl --user is-active agorad.path 2>&1);active:$(systemctl --user is-active agorad.service 2>&1);"
    out+="enabled:$(systemctl --user is-enabled agorad.path 2>&1);enabled:$(systemctl --user is-enabled agorad.service 2>&1);"
  else
    out+="systemctl=absent;"
  fi
  printf '%s\n' "$out"
}
SENT_BEFORE="$(sent_unit_state)"

# ---------- 场景 6：旧版残留拒装（Req: F413 不在原地升级；EXIT trap 中和＝被拒目录零写入）----------
newfix
H6="$FIX/home"; A6="$FIX/plaza"; OCJ6="$H6/.config/opencode/opencode.json"
mkdir -p "$A6/.agora/agorad"  # v3 载荷目录
printf '{"pid": 12345, "port": 41999, "started": 1.0, "version": "0.9.9", "oc_version": "v9", "api_version": 3, "storage_version": 3, "backend": "git"}\n' > "$A6/.agora/service.json"  # v3 形八键（serverv3 同形）
: > "$A6/.agora/root.token"
printf 'AGORA_ROOT_TOKEN: seeded-residue\n留档行\n' > "$A6/.agora/install-agorad.log.1"  # 残牌留档（锁 EXIT trap 扫尾实路径）
hashdir() { (cd "$1" && find . -type f -print0 | sort -z | xargs -0r sha256sum); }
hashdir "$A6" > "$FIX/residue-before.txt"
out6=$(run_install "$H6" "$A6" 2>&1); rc6=$?
chk "残留拒装退出非零 (Req: F413)" [ "$rc6" -ne 0 ]
chk "拒装文案两条出路（改名挪开＋指到全新目录）(Req: F413)" bash -c '[[ "$1" == *"改名挪开"* && "$1" == *"指到全新目录"* ]]' _ "$out6"
chk "被拒目录零写入（清单＋内容哈希前后全等）(Req: F413)" bash -c '[ "$(cd "$2" && find . -type f -print0 | sort -z | xargs -0r sha256sum)" = "$(cat "$1")" ]' _ "$FIX/residue-before.txt" "$A6"
chk "拒装不触 opencode.json（注册已移冒烟后，被拒不触注册）(Req: F413)" bash -c '[ ! -e "$1" ]' _ "$OCJ6"

# ---------- 场景 6b：维护窗——改名挪开后原地新装（Req: F413）----------
mv "$A6" "$A6.v3-kept"
hashdir "$A6.v3-kept" > "$FIX/kept-before.txt"
mkdir -p "$H6/.local/state/opencode"; printf '{"url":"http://127.0.0.1:4096"}\n' > "$H6/.local/state/opencode/service.json"  # serve-up seed（ag-3ee03d）
run_install "$H6" "$A6" >/dev/null 2>&1 || bad "维护窗原地重装退出 0 (Req: F413)"
chk "改名目录逐字节不变 (Req: F413)" bash -c '[ "$(cd "$2" && find . -type f -print0 | sort -z | xargs -0r sha256sum)" = "$(cat "$1")" ]' _ "$FIX/kept-before.txt" "$A6.v3-kept"
chk "原地新装得 v4 home（root.json 在位＋七键 v4 service.json）(Req: F413)" bash -c '[ -s "$1/.agora/root.json" ] && [ "$(python3 -c "import json,sys;print(len(json.load(open(sys.argv[1]))))" "$1/.agora/service.json")" = 7 ]' _ "$A6"

# ---------- 场景 7：systemctl 完全缺席（Req: F413）——PATH 无可达真 systemctl，装成且零单元文件、一次性实例已停 ----------
newfix
H7="$FIX/home"; A7="$FIX/plaza"; NS="$FIX/nosysctl"
mkdir -p "$NS" "$H7/.local/state/opencode"; printf '{"url":"http://127.0.0.1:4096"}\n' > "$H7/.local/state/opencode/service.json"
for b in bash env python3 git opencode sed grep mkdir cat chmod mv cp rm ln find sleep dirname basename nohup setsid readlink head cut tr sort ps; do
  p="$(command -v "$b" 2>/dev/null)" && ln -sf "$p" "$NS/$b"
done
[ ! -e "$NS/systemctl" ] || bad "场景 7 PATH 构造错：混入 systemctl"
if timeout 120 env -u AGORA_PORT -u AGORA_OC_URL -u AGORA_OC_PASSWORD HOME="$H7" AGORA_HOME="$A7" PATH="$NS" \
   bash "$REPO/install.sh" >"$FIX/ns-out" 2>&1; then ok "systemctl 缺席安装退出 0 (Req: F413)"; else bad "systemctl 缺席安装退出 0 (Req: F413)（$(tail -3 "$FIX/ns-out")）"; fi
chk "systemctl 缺席：零单元文件落盘 (Req: F413)" bash -c '[[ -z "$(find "$1/.config/systemd/user" "$1/.config/systemd" -name "agorad.*" 2>/dev/null)" ]]' _ "$H7"
ad7="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("pid",""))' "$A7/.agora/service.json" 2>/dev/null || true)"
sleep 0.5
chk "systemctl 缺席：一次性实例已停（legacy 拉起由 step8 击杀）(Req: F413)" bash -c '[ -n "$1" ] && ! kill -0 "$1" 2>/dev/null' _ "$ad7"

newfix && run_install "$FIX/home" "$FIX/plaza" >/dev/null 2>&1 && ok "serve 不起 install 退出 0 (ag-3ee03d)" || bad "serve 不起 install 退出 0 (ag-3ee03d)"
chk "serve 不起：daemon 未拉起（无 root descriptor）＋path 单元仍 enabled (ag-3ee03d)" bash -c '[ ! -e "$1/.agora/root.json" ] && [ -L "$2/.config/systemd/user/default.target.wants/agorad.path" ]' _ "$FIX/plaza" "$FIX/home"
kill "$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("pid",""))' "$A1/.agora/service.json" 2>/dev/null)" 2>/dev/null; sleep 0.5  # 死因留痕（gt-e38e41/ag-3ee03d）：install 不杀实例（systemd 代管），夹具代行击杀
chk "信号死因留痕（SIGTERM 记入稳定日志，gt-e38e41）" grep -q "agorad exit signal=SIGTERM" "$A1/.agora/install-agorad.log"
chk "哨兵：真机 agorad 单元文件/在线/enabled 态测试前后不变（Req: F413）" [ "$(sent_unit_state)" = "$SENT_BEFORE" ]

# ---------- 汇总 ----------
echo "----------------------------------------"
echo "pass=$PASS fail=$FAIL"
[ "$FAIL" -eq 0 ]
