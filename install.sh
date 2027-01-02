#!/usr/bin/env bash
# agora 三部件装配＋root 牌接管（F1，T4）。幂等：连跑两遍落盘结果不变。
# 流程：依赖检查→残留拒装（F452②）→骨架（含 F12 名册）→载荷随装→systemd（在线
# 守卫 F452⑤）→root 牌接管→持牌冒烟→安装探针（F452④，牌只经 stdin）→MCP/插件/
# plugins/skills 注册（F452③ 后置）→停。
# 更新路径：git pull 后重跑本脚本——插件（~/.config/opencode/plugins/agora）与 agorad
# 载荷（$AGORA_HOME/.agora/agorad）是拷贝不是引用，拉新代码不重跑不生效。
set -euo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"
if [ -z "${AGORA_HOME:-}" ] && [ -s "$HOME/.agora-home" ]; then  # 复跑保既有装（评审环）：env > 指针 > 缺省
  AGORA_HOME="$(python3 -c 'import sys
try:
    print(open(sys.argv[1], encoding="utf-8").read().split("\n", 1)[0].strip())
except (OSError, ValueError):
    pass' "$HOME/.agora-home" 2>/dev/null || true)"  # 坏指针严格解码失败→空→缺省（读全量取首行，与 pointer_home 同契约，评审环）
fi
AGORA_HOME="${AGORA_HOME:-$HOME/.agents-agora-plaza}"          # 与 agorad env_config 同缺省（设计 §3）
# F31 pkg 分发：AGORA_PKG_ROOT 在位＝wheel 数据面（plugin/skills/install.sh/agora 拷贝源，
# 由 agora-install 注入）；SRC 统一两模式拷贝源（repo 模式即本仓）
PKG="${AGORA_PKG_ROOT:-}"
SRC="${PKG:-$REPO}"
printf '%s\n' "$AGORA_HOME" > "$HOME/.agora-home"  # gt-32c051 指针：无 env 组件统一发现（MCP 壳启动亦写）
STATE_OC="$HOME/.local/state/opencode/service.json"  # T5 实证：serve --service 写此处 {url,password}
OC_URL="${AGORA_OC_URL:-}"
OC_PASSWORD="${AGORA_OC_PASSWORD:-}"
if [ -z "$OC_URL" ] && [ -r "$STATE_OC" ]; then  # T5 服务发现回填；读不到回落占位（oc 不可达不挡服务）
  OC_URL="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("url",""))' "$STATE_OC" 2>/dev/null || true)"
  OC_PASSWORD="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("password",""))' "$STATE_OC" 2>/dev/null || true)"
fi
OC_URL="${OC_URL:-http://127.0.0.1:4096}"        # 占位：仅当 service.json 缺失
OC_DIR="$HOME/.config/opencode"
PLUGIN_DIR="$OC_DIR/plugins/agora"  # Req: F426 回摆发现目录——v2.6.3 对象形态 entry 装载无效（三次 hook 零触发实测），发现目录装载实证有效
SERVICE_JSON="$AGORA_HOME/.agora/service.json"
ROOT_TOKEN="$AGORA_HOME/.agora/root.token"
AD_LOG="$AGORA_HOME/.agora/install-agorad.log"  # 拉起稳定日志唯一权威路径（step6 与 cleanup 扫尾同源，防单侧改名漂移）
AD_PID=""; LOG=""

fail() { echo "install: $*" >&2; exit 1; }
cleanup() {
  [ -n "$AD_PID" ] && { kill "$AD_PID" 2>/dev/null || true; wait "$AD_PID" 2>/dev/null || true; }
  # 取牌即抹（GNU/BSD 通吃 -i.bak；换 inode，先抹＝丢 fd 后续留痕）。连同 .1 一起抹：
  # 前轮被信号打断（无 EXIT trap）时牌行滞留旧日志，本轮 mv 成 .1 后会长驻留档
  [ -n "$LOG" ] && { for f in "$LOG" "$LOG.1"; do
      sed -i.bak '/^AGORA_ROOT_TOKEN: /d' "$f" 2>/dev/null && rm -f "$f.bak"; done; }
  # 残牌无条件扫尾（键 AGORA_HOME——复用实例轮 LOG 空亦压着前轮被杀 cleanup 的残留）：
  # .bak 全清；.1 通常不被活实例持 fd（例外：前轮信号打断的孤儿实例在 alive 探测
  # 0.5s 窗内恰不可达时仍持 .1 fd——换 inode 会吞其尾部留痕，牌行已不可经路径触达，
  # 无暴露面，属接受面）；活 .log 本体不抹（sed -i 换 inode 会吞活实例后续留痕，
  # gt-e38e41）——活轮残牌属接受面，下一轮启动路径必抹
  [ -n "$AGORA_HOME" ] && {
    sed -i.bak '/^AGORA_ROOT_TOKEN: /d' "$AD_LOG.1" 2>/dev/null || true
    rm -f "$AD_LOG.bak" "$AD_LOG.1.bak"; }
  return 0
}
trap cleanup EXIT

# ---- 1) 依赖检查 ----
missing=""
for c in python3 git opencode; do  # setsid 软依赖（F27）：macOS 原生无，缺位走拉起处 nohup 兜底
  command -v "$c" >/dev/null 2>&1 || missing="$missing $c"
done
[ -z "$missing" ] || fail "缺依赖:$missing —— 安装后重试"

# ---- 2) 残留拒装（Req: F452②）：非本版形状残留的目录拒绝原地安装且零写入——
# 判据单源＝agorad/installer.py（install.sh 与后续卸载器共用；键集与 serverv3 写面对账）。
# 先中和 EXIT trap（cleanup 的 AGORA_HOME 键会 sed -i 扫尾日志文件，不中和则零写入必红）。
REF_SRC="${AGORA_AGORAD_SRC:-$REPO/agorad}"  # pkg 模式判据源＝agora-install 注入的 site-packages 载荷
refuse="$(python3 - "$AGORA_HOME" "$REF_SRC" <<'PY'
import os, sys
sys.path.insert(0, os.path.dirname(sys.argv[2]))  # 包目录的父级（repo 仓根／pkg site-packages）——cwd 无关
from agorad.installer import install_refusal
print("\n".join(install_refusal(sys.argv[1])))
PY
)"
if [ -n "$refuse" ]; then
  trap - EXIT  # 拒装零写入：中和 cleanup 对目标目录的扫尾（此处 AD_PID/LOG 恒空，安全）
  fail "install: $AGORA_HOME 携非本版残留，拒绝原地安装（目标目录零写入；HOME 侧 .agora-home 指针为既有写点不挪——v4 F413 同款）
  出路① 把该目录改名挪开（旧目录保留可回退）；
  出路② 把 AGORA_HOME 指到全新目录后重跑安装。
  判据命中：
$refuse"
fi

# ---- 3) 骨架 ----
mkdir -p "$AGORA_HOME/state/messages" "$AGORA_HOME/wiki" "$AGORA_HOME/.agora"
# F12 名册空骨架：已有不覆盖（用户自录条目不可破坏）；0644 owner 可追加
[ -e "$AGORA_HOME/.agora/inactive-repos" ] || (umask 022; : > "$AGORA_HOME/.agora/inactive-repos")
# agorad.env 旋钮缺省模板：已有不覆盖（用户旋钮不可破坏）——daemon 由 supervisor 代管
# 重生环境干净，旋钮写此文件免疫任意重启（main.py load_env_file：显式 env 优先，ag-fc67bc）。
# umask 077＝0600：通用 env 层用户可能持久化凭据（AGORA_OC_PASSWORD），与 .agora 凭据件同口径
[ -e "$AGORA_HOME/.agora/agorad.env" ] || (umask 077; cat > "$AGORA_HOME/.agora/agorad.env" <<'EOF'
# agorad 运行时旋钮（KEY=VALUE 一行一个，# 注释；shell 显式 export 优先于此文件）
# 安装面缺省 3600（代码/README 缺省 300：软顶仅提醒不杀，安装面放宽——差异见 README 配置表脚注）
AGORA_VERIFY_TIMEOUT=3600
# AGORA_VERIFY_CEILING=14400
# AGORA_QUICK_MAX_FILES=3
# AGORA_QUICK_MAX_LINES=30
# 终态邮件分级：仅受阻/取消发信（缺省 all 全发，值域 {all, abnormal}）
# AGORA_MAIL_TERMINAL=abnormal
EOF
)
chmod 600 "$AGORA_HOME/.agora/agorad.env"  # 存量收权：只动权限不动内容（前版 0644/手创升级路径，评审环 R2）
# 缺陷账本种子（ag-a0812b）：已有不覆盖（账目/裁决行不可破坏）；「自动捕获」节由 bin/agora-checkup.py 追加
[ -e "$AGORA_HOME/ops/defects.md" ] || (umask 022; mkdir -p "$AGORA_HOME/ops"; cat > "$AGORA_HOME/ops/defects.md" <<'EOF'
# agora 机制缺陷账本

> 闭环：发现（宿主调度体检，见 README「自带能力」）→ 记账（本页）→ 周裁（宿主 agent 每周裁决）→ 修复（派发闸）→ 销账（状态列）。
> 每条裁决（修/缓/接受不修）更新「状态」列；修完留档日期。
> 「自动捕获」节由 bin/agora-checkup.py 追加（按首行去重），人工裁决后移入上表。

## 账目

| 日期 | 缺陷 | 证据 | 影响 | 状态 |
|------|------|------|------|------|

## 自动捕获（体检脚本追加，裁决后移入上表并删除本节对应行）
EOF
)

# ---- 4) agorad 载荷随装（T5 追加项：lift 不再假定与插件同仓——独立安装场景从
#      $AGORA_HOME/.agora/agorad/main.py 解析；env AGORAD_SCRIPT 可覆写）。
#      递归拷贝含 access 子包（Req: F218——v2 core/transport 子包已删）----
mkdir -p "$AGORA_HOME/.agora" "$HOME/.local/bin"
if [ -n "$PKG" ]; then
  # F31 pkg 模式：载荷源＝agora-install 注入的 site-packages agorad 包；
  # board_tui 载荷＋chmod＋agora-board 符号链接三行跳过（console script 替代）
  # 收敛 repo→pkg 迁移残留：旧载荷删之防混版；符号链接只清指向本仓载荷位的残留——
  # pipx 活链接同在 ~/.local/bin（默认 bin 目录），无差别 rm 即自毁 console script（round-2 B 册）
  rm -f "$AGORA_HOME/.agora/board_tui.py"
  if [ -L "$HOME/.local/bin/agora-board" ] && [ "$(readlink "$HOME/.local/bin/agora-board")" = "$AGORA_HOME/.agora/board_tui.py" ]; then
    rm -f "$HOME/.local/bin/agora-board"
  fi
  AD_SRC="${AGORA_AGORAD_SRC:?pkg 模式须由 agora-install 注入 AGORA_AGORAD_SRC}"
  rm -rf "$AGORA_HOME/.agora/agorad"
  cp -r "$AD_SRC" "$AGORA_HOME/.agora/"
else
  rm -rf "$AGORA_HOME/.agora/agorad"
  cp -r "$REPO/agorad" "$AGORA_HOME/.agora/"
  cp -f "$REPO/board_tui.py" "$AGORA_HOME/.agora/"
  chmod +x "$AGORA_HOME/.agora/board_tui.py"
  ln -sf "$AGORA_HOME/.agora/board_tui.py" "$HOME/.local/bin/agora-board"
  # P2-13 版本指纹：载荷=拷贝，「源码已前进未重装」由 daemon 启动自检发现
  printf '%s\n%s\n' "$REPO" "$(git -C "$REPO" rev-parse HEAD)" \
    > "$AGORA_HOME/.agora/agorad/PAYLOAD_VERSION"
fi

# ---- 5) agora CLI（F14：wait 阻塞谓词；bin 目录 4) 已建）----
cp -f "$SRC/agora" "$HOME/.local/bin/agora"
chmod +x "$HOME/.local/bin/agora"
find "$AGORA_HOME/.agora/agorad" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true

# ---- 6) 体检脚本随装（ag-a0812b：零调度面——本脚本与任何调度器无触点，宿主
#      cron-dispatch 或手跑承接，README「自带能力」一节）----
mkdir -p "$AGORA_HOME/bin"
cp -f "$SRC/scripts/agora-checkup.py" "$AGORA_HOME/bin/"
chmod +x "$AGORA_HOME/bin/agora-checkup.py"
cp -f "$SRC/scripts/agents_audit.py" "$AGORA_HOME/bin/"   # ag-6b387da2：AGENTS.md 审计脚本随装
chmod +x "$AGORA_HOME/bin/agents_audit.py"

# ---- 7) AGORA_OC_URL 发现结果落档（lift 运行时自发现同源；此处只留档不作为消费面）----
cat > "$AGORA_HOME/.agora/env" <<EOF
# opencode 服务发现（T5 实证：\$XDG_STATE_HOME/opencode/service.json）
# AGORA_OC_URL=$OC_URL
EOF

# ---- 8) systemd 用户单元（ag-3ee03d，判例 108 开机竞态）：service 不入自启（disable），serve 落 service.json → path 触发拉起（PathExists 兼既有文件），不起则 agorad 不存在；service 已存在不覆盖（手改守卫），path 同值覆写＝幂等 ----
if command -v systemctl >/dev/null 2>&1; then
  ! printf '%s\n' "$AGORA_HOME" "$(command -v python3)" | grep -q "[\\\"'\$\`%[:space:]]" || fail "AGORA_HOME/解释器路径含引号元字符/空白——systemd 单元 sh 载荷不可安全内插（ag-3ee03d）"
  mkdir -p "$HOME/.config/systemd/user"
  # 在线守卫（Req: F452⑤）：单元在位且 is-active 真 → 先停 path 再停 service（序不可换：
  # service 先停而 path 仍活跃会被 PathExists 立即重拉）。写新单元前落定，载荷换代经
  # enable --now 重拉即生效。
  if [ -e "$HOME/.config/systemd/user/agorad.service" ] || [ -e "$HOME/.config/systemd/user/agorad.path" ]; then
    if systemctl --user is-active --quiet agorad.service 2>/dev/null || systemctl --user is-active --quiet agorad.path 2>/dev/null; then
      systemctl --user stop agorad.path 2>/dev/null || true   # 总线瞬断不挡安装：stop 败则退化为复用既有实例语义（步骤 9），重启由 enable --now 重拉承接
      systemctl --user stop agorad.service 2>/dev/null || true  # 同上；序不可换在先（path 先停防 PathExists 重拉）
    fi
  fi
  [ -e "$HOME/.config/systemd/user/agorad.service" ] || cat > "$HOME/.config/systemd/user/agorad.service" <<EOF
[Unit]
Wants=network-online.target
After=network-online.target
# B 面刹车（判例 108 遗留条）：真失败风暴限 60s 内 3 次；两键属 [Unit] 节，放 [Service] 会被 systemd 忽略
StartLimitIntervalSec=60
StartLimitBurst=3
[Service]
ExecStart=/bin/sh -c 'umask 077; exec $(command -v python3) "$AGORA_HOME/.agora/agorad/main.py" 2>&1 | sed -u "/^AGORA_ROOT_TOKEN: /d" >>"$AGORA_HOME/.agora/install-agorad.log"'
Restart=on-failure
RestartSec=5
EOF
  cat > "$HOME/.config/systemd/user/agorad.path" <<'EOF'
[Unit]
[Path]
PathExists=%h/.local/state/opencode/service.json
PathModified=%h/.local/state/opencode/service.json
Unit=agorad.service
[Install]
WantedBy=default.target
EOF
  if systemctl --user daemon-reload >/dev/null 2>&1; then
    systemctl --user disable agorad >/dev/null 2>&1 || true  # 开机自启退位（幂等；总线不可用整段静默跳过走 legacy）
    systemctl --user enable --now agorad.path >/dev/null 2>&1 || true
  fi
fi

# ---- 9) root 牌接管 ----
agorad_alive() {  # service.json port 可连＝在运行（任意应答含 401 同义）
  python3 - "$SERVICE_JSON" <<'PY'
import json, socket, sys
try:
    port = json.load(open(sys.argv[1]))["port"]
    socket.create_connection(("127.0.0.1", int(port)), timeout=0.5).close()
except Exception:
    sys.exit(1)
PY
}

if agorad_alive; then
  echo "install: agorad 已在运行——复用既有实例与 root.token"
elif systemctl --user is-enabled --quiet agorad.path >/dev/null 2>&1; then
  echo "install: agorad 未在运行——opencode serve 落 service.json 后由 agorad.path 拉起（serve 不起则 agorad 不存在；root 牌由 daemon 首启自落）"
else
  LOG="$AD_LOG"  # 稳定日志（gt-e38e41）：不随 install 清理，拉起/死因可后验
  [ -f "$LOG" ] && mv -f "$LOG" "$LOG.1"  # 上一轮留档一轮
  (umask 077; : > "$LOG")  # 0600：日志含 root 牌行，不得按 umask 0644 落盘
  # 脱会话（gt-71b6af）：setsid 在位原位 exec（$! 即 daemon pid）；macOS 无 setsid → nohup
  # 兜底（F27：$! 同为 python pid，cleanup/第 8 步击杀语义两形态一致；SIGHUP 由 main.py handler 留痕退出）。
  # 凭据经子壳 export 进 environ——不落 argv（env 变参形会随 /proc/<pid>/cmdline 对全体本地用户可读）
  (
    export AGORA_HOME="$AGORA_HOME" AGORA_OC_URL="$OC_URL"
    if [ -n "$OC_PASSWORD" ]; then export AGORA_OC_PASSWORD="$OC_PASSWORD"; fi
    if [ -n "$PKG" ]; then  # F31 pkg 模式：agorad 走 PATH console script
      if command -v setsid >/dev/null 2>&1; then exec setsid nohup agorad; fi
      exec nohup agorad
    fi
    if command -v setsid >/dev/null 2>&1; then
      exec setsid nohup python3 "$REPO/agorad/main.py"
    fi
    exec nohup python3 "$REPO/agorad/main.py"
  ) >"$LOG" 2>&1 &
  AD_PID=$!
  ready=""
  for _ in {1..100}; do  # 10s 上限：等就绪行（root 牌行在其前 flush）
    if grep -q "^agorad-v3 ready" "$LOG" 2>/dev/null; then ready=1; break; fi  # Req: F218 恒 v3（v2 双 ready 行已删）
    kill -0 "$AD_PID" 2>/dev/null || break
    sleep 0.1
  done
  # 失败转储抹牌行：token 行先于 ready 行落日志（main.py），起而不就绪的转储
  # 不得把 root 牌泼进终端/agent 转录（流式过滤，无 -i，GNU/BSD 同形）
  [ -n "$ready" ] || { sed '/^AGORA_ROOT_TOKEN: /d' "$LOG" >&2; fail "agorad 启动失败（10s 未就绪，见上方输出）"; }
  # Req: F218——恒 v3：authsvc 已在 start 落 JSON 形 root.token（0600，
  # JSON 权威），壳不再以纯文本覆写（会与 sweep 对账打架）；复装复用既有
  # root.token（牌持久化，重启不换）
  [ -s "$ROOT_TOKEN" ] || fail "root.token 未落（v3 authsvc 应于 start 落牌）——异常态，请清 $AGORA_HOME 后重装"
fi

for _ in {1..50}; do agorad_alive && break; sleep 0.1; done  # 复查存活（ag-3ee03d）：path 触发异步，有界等待 5s 后照常接管冒烟；serve 不起则照选定语义跳过
if agorad_alive; then
[ -s "$ROOT_TOKEN" ] || fail "root.token 缺失（运行中实例无牌可接管）"

# ---- 10) 冒烟：持 root 牌 /health 只读可达（不碰 enforce——复用既有实例的更新场景
#      若做 off→on 写冒烟，会在真实例上开毫秒级 enforce OFF 窗；enforce 面由插件/e2e 覆盖）----
python3 - "$SERVICE_JSON" "$ROOT_TOKEN" <<'PY'
import json, sys, urllib.request
port = json.load(open(sys.argv[1]))["port"]
token = open(sys.argv[2]).read().strip()
if token.startswith("{"):  # Req: F218 v3 authsvc JSON 形（历史 v2 纯文本容错）——两形同读
    try:
        token = json.loads(token)["token"]
    except (ValueError, KeyError, TypeError) as e:
        sys.exit(f"install: root.token JSON 坏形或缺 token 键: {e}")  # 清洁报因非 traceback（评审环 A2）
req = urllib.request.Request(
    f"http://127.0.0.1:{port}/health",
    headers={"X-Agora-Token": token})
with urllib.request.urlopen(req, timeout=10) as r:
    d = json.loads(r.read() or b"{}")
assert d.get("ok"), f"冒烟失败: {d}"
PY
elif [ -n "$AD_PID" ]; then
  fail "install: agorad ready 后复查窗内死亡——legacy 拉起失败（日志 $LOG 留痕）"  # 恢复基线响亮失败（B 册 W1）：legacy 无重启机制，静默 0 即假成功
fi

# ---- 11) 安装探针（Req: F452④）：冒烟后起 MCP 壳喂一帧带鉴权 tools/call（board 只读）——
# 牌通道＝v3 现行 arguments._token（壳剥除转 X-Agora-Token 头，agora_mcp.http_call）；
# v4 形键名（点记名 meta 信封）不适用——照抄必败。牌只经 stdin 不上 argv 不落 stdout；探针过了才注册。
if agorad_alive; then
  probe_req="$(python3 - "$ROOT_TOKEN" <<'PY'
import json, sys
raw = open(sys.argv[1], encoding="utf-8").read().strip()
token = json.loads(raw)["token"] if raw.startswith("{") else raw  # F218 JSON 形（纯文本容错同冒烟）
print(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
    "name": "board", "arguments": {"_token": token}}}, ensure_ascii=False))
PY
)"
  probe_run=(env -u AGORAD_URL -u AGORA_OC_URL -u AGORA_OC_PASSWORD -u AGORA_PORT AGORA_HOME="$AGORA_HOME")  # 净化：探针只认已装 service.json 发现
  if [ -n "$PKG" ]; then
    command -v agora-mcp >/dev/null 2>&1 || fail "install: pkg 模式探针缺 agora-mcp 入口——重装 agents-agora"
    probe_run+=("agora-mcp")
  else
    probe_run+=(python3 "$REPO/agora_mcp.py")
  fi
  probe_out="$(printf '%s\n' "$probe_req" | "${probe_run[@]}")" \
    || fail "install: 安装探针败（MCP 壳无应答——壳侧 stderr 见上方输出，daemon 侧日志 $AD_LOG）"
  printf '%s\n' "$probe_out" | python3 -c 'import json, sys
resp = json.loads(sys.stdin.read())
assert isinstance(resp.get("result"), dict) and "error" not in resp, resp.get("error", resp)' \
    || fail "install: 安装探针败（tools/call board 应答异常）"
  echo "install: 探针 ok（board 经 MCP 壳带鉴权可达）"
fi

# ---- 12) MCP 注册（Req: F452③ 后置——冒烟探针成功后才写注册，中途失败不留
#      「有注册没载荷」形态；mcp 段合并不覆盖；注册形状 T5 对账）----
# F31：pkg 模式命令走 PATH 入口 agora-mcp；repo 模式仍指本仓壳（命令 JSON bash 侧构造作 heredoc 第 4 参）
mkdir -p "$OC_DIR"
if [ -n "$PKG" ]; then
  MCP_CMD='["agora-mcp"]'
else
  MCP_CMD="$(python3 -c 'import json,sys;print(json.dumps([sys.argv[1],sys.argv[2]]))' python3 "$REPO/agora_mcp.py")"
fi
python3 - "$OC_DIR/opencode.json" "$REPO/agora_mcp.py" "$AGORA_HOME" "$MCP_CMD" <<'PY'
import json, sys
from pathlib import Path
p, mcp_py, home = (Path(a) for a in sys.argv[1:4])
cfg = {}
if p.exists():
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        sys.exit(f"install: {p} 非法 JSON——拒改，请手修后重试")
if not isinstance(cfg, dict):
    sys.exit(f"install: {p} 顶层须为 JSON 对象——拒改")
# Req: F423 评审轮：plugins 形校验前置到任何插件路径变更之前——畸形 plugins 在
# 4p 迁移/合并前即拒，entry 与旧目录不被半改（门静默失能窗防复发）
if not isinstance(cfg.get("plugins", []), list):
    sys.exit(f"install: {p} plugins 段须为数组——拒改，请手修后重试")
cfg.setdefault("mcp", {})["agora"] = {  # 重跑同值覆写＝幂等；他 server 原样保留
    "type": "local",
    "command": json.loads(sys.argv[4]),
    "environment": {"AGORA_HOME": str(home)},
}
p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY

# ---- 13) 插件复制（Req: F426 部署回发现目录 plugins/agora；整目录复制保相对导入；测试件不随装）----
mkdir -p "$PLUGIN_DIR" "$PLUGIN_DIR/core"
for f in "$SRC"/agora-plugin/*.ts; do
  case "$f" in *.test.ts) continue ;; esac
  cp -f "$f" "$PLUGIN_DIR"/
done
# Req: F176 core/ 子目录（harness 无关判定核心）随装——index 相对导入依赖目录形状
for f in "$SRC"/agora-plugin/core/*.ts; do
  case "$f" in *.test.ts) continue ;; esac
  cp -f "$f" "$PLUGIN_DIR/core/"/
done
# Req: F176/F426 平铺滞留收敛：目标 *.ts 凡源内无同名件即抹（cp 不删旧件）——
# 推导自源清单，顶层与 core/ 双层收敛（F176 平铺五件、F423 代 core 残留、未来改名/
# 删除残留）；发现目录是活装载面，碎片滞留即被装载
for f in "$PLUGIN_DIR"/*.ts; do
  [ -e "$SRC/agora-plugin/$(basename "$f")" ] || rm -f "$f"
done
for f in "$PLUGIN_DIR/core"/*.ts; do
  [ -e "$SRC/agora-plugin/core/$(basename "$f")" ] || rm -f "$f"
done

# ---- 14) plugins 数组幂等合并＋一次性布局迁移（Req: F423/F426：entry 兼 options
#      载体——v2.6.3 对象形态 entry 不装载无双载，F423 显式目录 package 迁移改写回
#      发现目录）。按 package 值匹配：已存在→零改动（用户定制不被 stomp）；字符串项
#      容忍（isinstance(p,dict) 判存在，不识别不触碰）。write_text 原地写——文件是
#      dotfiles 软链，禁 tempfile+os.replace 换链。argv 驱动，可抽她对 /tmp fixture 干跑。
python3 - "$OC_DIR/opencode.json" "$PLUGIN_DIR" <<'PY'
import json, sys
from pathlib import Path
p, plugin_dir = Path(sys.argv[1]), sys.argv[2]
cfg = {}
if p.exists():
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        sys.exit(f"install: {p} 非法 JSON——拒改，请手修后重试")
if not isinstance(cfg, dict):
    sys.exit(f"install: {p} 顶层须为 JSON 对象——拒改")
plugins = cfg.setdefault("plugins", [])
if not isinstance(plugins, list):
    sys.exit(f"install: {p} plugins 段须为数组——拒改，请手修后重试")
# Req: F426 一次性布局迁移：仅 F423 install 写入的精确旧路径改写回发现目录
# （无关 /agora-plugin 后缀 entry 不劫持；options 用户定制不动——非 stomping）
old_dir = str(p.parent / "agora-plugin")
for e in plugins:
    if isinstance(e, dict) and e.get("package") == old_dir:
        e["package"] = plugin_dir
# Req: F426 评审轮：迁移后同 package 去重保首个（F426→F423→F426 ping-pong 防双 entry
# 与 options 解析顺序漂移；首 wins 与 readConfigModelOptions 首匹配同序）
dupes = [e for e in plugins if isinstance(e, dict) and e.get("package") == plugin_dir]
for e in dupes[1:]:
    plugins.remove(e)
if not any(isinstance(e, dict) and e.get("package") == plugin_dir for e in plugins):
    plugins.append({
        "package": plugin_dir,
        "options": {"model": {
            "default": "zai-coding-plan/glm-5.3-flash",
            "complex": "zai-coding-plan/glm-5.3",
        }},
    })
p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
# Req: F426 布局迁移收敛：F423 显式目录整体抹除——先复制新目录、entry 迁移改写后再删，
# 任意时刻至少一份完整插件在位（含 F423 平铺/完整两代残留收敛）
rm -rf "$OC_DIR/agora-plugin"

# ---- 15) skills 复制（主会话编排剧本；纯 md 整目录拷，同值覆写＝幂等）----
mkdir -p "$OC_DIR/skills"
for d in "$SRC"/skills/*/; do
  cp -rf "${d%/}" "$OC_DIR/skills/"
done

# ---- 16) 停（只停本脚本拉起的实例）----
if [ -n "$AD_PID" ]; then
  kill "$AD_PID" 2>/dev/null || true
  wait "$AD_PID" 2>/dev/null || true
  AD_PID=""
  echo "install: 冒烟毕已停本脚本拉起的实例（装后服务由插件 lift 按需拉起）——拉起日志 $LOG"
fi

echo "install: 完成（$AGORA_HOME）"
[ -n "$PKG" ] && echo "install: 更新＝pipx upgrade agents-agora 后重跑 agora-install"  # pkg 用户无 git 仓，git pull 指引不适用
echo "install: 启用域名册 $AGORA_HOME/.agora/inactive-repos（空＝全启用；仓根路径一行一个，新会话生效）"
echo "install: 更新＝git pull 后重跑本脚本（插件与 agorad 载荷是拷贝不是引用，不重跑不生效）"
echo "install: lift 失败可重启会话或等 doctor；工具拒因携 resetLift 恢复指引"
