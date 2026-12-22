#!/usr/bin/env bash
# Req: F454 — 干净夹具全生命周期 harness（v4 F416 范本平移 v3 面，F307 regress 承接）：
# 临时 HOME/XDG 夹具里构建 wheel→pipx 装→agora-install→已装公共面走 verify_only
# 任务链（仓内桩接 OpenCode，零模型）→升级（pipx install --force＋冷启动）→agora-uninstall。
# 安全约束（高于其余一切）：安装器/卸载器只在夹具内运行（临时 HOME、AGORA_HOME、
# XDG_*、PIPX_HOME/PIPX_BIN_DIR、PATH 白名单打头）；AGORA_UNINSTALL_CONFIRM 只取
# 夹具 home 的 realpath；零 systemctl 写操作（唯一裸 systemctl 面＝只读真机哨兵）；
# 不碰生产面（AGORA_HOME/指针/opencode.json/~/.local/bin/真实 pipx）；哨兵失败即 harness 失败。
set -euo pipefail
cd "$(dirname "$0")/../.."
REPO="$PWD"
REAL_HOME="$HOME"
REAL_USER="$(id -un)"
REAL_SYSTEMCTL="$(command -v systemctl 2>/dev/null || true)"  # 缺席机哨兵降级（只读快照容错）
STAMP="$(date -u +%Y%m%dT%H%M%SZ)-$$"  # 秒级时间戳加 pid 尾：同秒并行运行不互踩归档
OUT="$REPO/tests/release/out/$STAMP"
mkdir -p "$OUT"
export AGORA_RELEASE_OUT="$OUT"
# ---- 真机哨兵（只读）：真 HOME 两单元 sha256＋is-active/is-enabled ----
sent_unit_state() {
  local d="$REAL_HOME/.config/systemd/user" out="" u
  for u in agorad.path agorad.service; do
    if [ -e "$d/$u" ]; then out+="$u=$(sha256sum <"$d/$u" | cut -d' ' -f1);"
    else out+="$u=absent;"; fi
  done
  if [ -n "$REAL_SYSTEMCTL" ]; then
    for u in agorad.path agorad.service; do
      out+="active:$("$REAL_SYSTEMCTL" --user is-active "$u" 2>&1 || true);"  # 哨兵快照容错（failed 等态亦是值）
      out+="enabled:$("$REAL_SYSTEMCTL" --user is-enabled "$u" 2>&1 || true);"
    done
  else
    out+="systemctl=absent;"
  fi
  printf '%s\n' "$out"
}
probe_need() {  # 契约 1：能力探针——缺件响亮 exit 1＋确切安装命令，如实报 UNVERIFIED
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "UNVERIFIED: 缺 $1——本次运行如实报未验证。安装命令: $2"
    exit 1
  fi
}
main() {
  set -e  # 子壳继承外层 set +e——main 内部恢复 errexit（失败即中止并走自清）
  local SENT_BEFORE FIX STUB_PID STUB_PORT BV DIST WHEEL PROJ OLD_PID DAEMON_PORT SHIM PATHBIN b p  # 函数内变量一律 local
  SENT_BEFORE="$(sent_unit_state)"  # 首拍入归档（管道只收 main 输出）
  echo "sentinel(before): $SENT_BEFORE"
  probe_need pipx "sudo apt install pipx（或 pip install --user pipx）"
  probe_need pip "sudo apt install python3-pip"
  probe_need git "sudo apt install git"
  probe_need opencode "curl -fsSL https://opencode.ai/install | bash"
  python3 -m ensurepip --version >/dev/null 2>&1 || { echo "UNVERIFIED: python3 -m ensurepip 不可用——安装命令: sudo apt install python3-venv"; exit 1; }
  echo "probe: pipx=$(pipx --version 2>/dev/null | cut -d, -f1) pip=$(pip --version | cut -d' ' -f2) git=$(git --version | cut -d' ' -f3) opencode=$(command -v opencode)"
  # ---- 夹具（安全约束：一切安装/卸载只在此夹具内）----
  mkdir -p /tmp/opencode; FIX="$(mktemp -d /tmp/opencode/f454.XXXXXX)"  # 干净机自建 B3 豁免根，不依赖他套件残留
  export AGORA_RELEASE_FIX="$FIX"
  STUB_PID=""
  teardown() {
    local d
    # 只杀夹具进程：cmdline 含本夹具唯一 mktemp 路径才发信号（防 pid 复用误伤）；TERM 后有界等待
    # 落定再删树（垂死 daemon 关闭路径可能回写夹具面，先删会留残尸目录）
    for d in /proc/[0-9]*; do
      tr '\0' ' ' < "$d/cmdline" 2>/dev/null | grep -qF "$FIX" \
        && kill "${d#/proc/}" 2>/dev/null || true  # 垂死进程不阻自清
    done
    for _ in {1..50}; do grep -qF "$FIX" /proc/[0-9]*/cmdline 2>/dev/null || break; sleep 0.1; done
    [ -n "${STUB_PID:-}" ] && kill "$STUB_PID" 2>/dev/null || true  # 已退不阻自清
    chmod -R u+w "$FIX" 2>/dev/null || true  # 只读件不阻删树
    rm -rf "$FIX"
    return 0
  }
  trap teardown EXIT
  trap 'teardown; exit 130' INT TERM  # EXIT trap 不覆盖信号
  unset AGORA_OC_URL AGORA_OC_PASSWORD AGORA_PORT AGORAD_URL AGORAD_SCRIPT AGORA_PKG_ROOT AGORA_AGORAD_SRC PIPX_HOME PIPX_BIN_DIR || true  # 缺席名不报错——毒变量拔净
  export HOME="$FIX/home" AGORA_HOME="$FIX/agora"
  export XDG_STATE_HOME="$FIX/home/.local/state" XDG_CONFIG_HOME="$FIX/home/.config"
  export XDG_CACHE_HOME="$FIX/home/.cache" XDG_DATA_HOME="$FIX/home/.local/share"
  export PIPX_HOME="$FIX/pipx" PIPX_BIN_DIR="$FIX/pipxbin"
  export GIT_CONFIG_GLOBAL="$FIX/gitconfig" GIT_CONFIG_SYSTEM="$FIX/gitconfig"
  mkdir -p "$HOME" "$AGORA_HOME" "$PIPX_BIN_DIR" "$XDG_STATE_HOME/opencode" "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME" "$XDG_DATA_HOME"
  printf '[user]\n\tname = clean-env\n\temail = clean-env@example.invalid\n' > "$GIT_CONFIG_GLOBAL"
  # PATH 白名单：shim＋PIPX_BIN_DIR＋python3/git/opencode 供给目录；docker/bun/真 systemctl 不入册
  SHIM="$FIX/shim"; PATHBIN="$FIX/pathbin"; mkdir -p "$SHIM" "$PATHBIN"
  cat > "$SHIM/systemctl" <<'SHIMEOF'
#!/usr/bin/env bash
# 假 systemctl（tests/conftest.py 同形）：记录调用（.sysctl-calls.log 全量留痕）＋is-active
# （$AGORA_HOME/.sysctl-active）＋is-enabled（wants 链接）＋enable --now 模拟 path 触发拉起
# ＋disable 摘链接。零触真机。F454 差异：daemon 拉起不设 AGORA_OC_URL——经夹具
# XDG_STATE_HOME service.json 发现 stub。
printf '%s\n' "$*" >> "$AGORA_HOME/.sysctl-calls.log"
case " $* " in
  *" is-active "*)
    [ -e "$AGORA_HOME/.sysctl-active" ] && exit 0
    exit 3 ;;
  *" is-enabled "*)
    set -- $*  # 故意分词取尾参单元名（disable --now 形 F453 R1 同款解析）
    [ -L "$HOME/.config/systemd/user/default.target.wants/${*: -1}" ] && exit 0
    exit 1 ;;
  *" enable --now agorad.path "*)
    d="$HOME/.config/systemd/user/default.target.wants"; mkdir -p "$d" && ln -sf ../agorad.path "$d/agorad.path"
    if [ ! -e "$AGORA_HOME/.agora/service.json" ] && [ -e "$HOME/.local/state/opencode/service.json" ] && [ -f "$AGORA_HOME/.agora/agorad/main.py" ]; then
      ( umask 077; export AGORA_HOME="$AGORA_HOME" PYTHONDONTWRITEBYTECODE=1
        unset AGORA_OC_URL AGORA_OC_PASSWORD AGORA_PORT
        setsid nohup python3 "$AGORA_HOME/.agora/agorad/main.py" 2>&1 | sed -u '/^AGORA_ROOT_TOKEN: /d' >>"$AGORA_HOME/.agora/install-agorad.log" ) &
      for _ in {1..50}; do [ -s "$AGORA_HOME/.agora/service.json" ] && break; sleep 0.1; done
    fi ;;
  *" disable --now agorad.path "*)
    rm -f "$HOME/.config/systemd/user/default.target.wants/agorad.path" ;;
  *" disable --now agorad.service "*)
    rm -f "$HOME/.config/systemd/user/default.target.wants/agorad.service" ;;
  *" disable agorad "*)
    rm -f "$HOME/.config/systemd/user/default.target.wants/agorad.path" \
          "$HOME/.config/systemd/user/default.target.wants/agorad.service" ;;
esac
exit 0
SHIMEOF
  chmod +x "$SHIM/systemctl"
  # 白名单单源＝已装面实测 PATH 依赖并集（install.sh/单元 heredoc/探针、daemon gitstore、verify runner、shim sed、哨兵）——新依赖入册须同步；缺席二进制静默跳过＝手维面
  for b in bash env python3 git opencode pip pipx sed grep mkdir cat chmod cp rm mv ln find sleep dirname basename nohup setsid readlink head cut tr sort sha256sum stat wc tail awk date mktemp realpath touch xargs; do
    p="$(command -v "$b" 2>/dev/null)" && ln -sf "$p" "$PATHBIN/$b"  # 缺席二进制跳过——白名单手维面
  done
  export PATH="$SHIM:$PIPX_BIN_DIR:$PATHBIN"
  [ "$(command -v systemctl)" = "$SHIM/systemctl" ] || { echo "UNVERIFIED: systemctl 未解析到 shim"; exit 1; }
  command -v docker >/dev/null 2>&1 && { echo "UNVERIFIED: PATH 见 docker——白名单构造失败"; exit 1; } || true  # 守卫尾：缺席即吞（命中已退出）
  command -v bun >/dev/null 2>&1 && { echo "UNVERIFIED: PATH 见 bun——白名单构造失败"; exit 1; } || true  # 同上
  echo "fixture: FIX=$FIX"
  # OpenCode 桩（零模型调用）；夹具预写 service.json 使 install 发现与 daemon oc.discover（AGORA_OC_URL 未设）都指向它
  python3 tests/stub_opencode.py > "$FIX/stub.port" 2>&1 &
  STUB_PID=$!
  for _ in {1..50}; do [ -s "$FIX/stub.port" ] && break; sleep 0.1; done
  STUB_PORT="$(head -1 "$FIX/stub.port")"
  [[ "$STUB_PORT" =~ ^[0-9]+$ ]] || { echo "UNVERIFIED: stub 端口串异常（stub 启动失败或告警混入端口文件）"; exit 1; }
  printf '{"url":"http://127.0.0.1:%s","password":""}\n' "$STUB_PORT" > "$XDG_STATE_HOME/opencode/service.json"
  # ---- 契约 2 构建面：专用 venv（无 pip）＋pip --python 注入构建链＋no-isolation ----
  BV="$FIX/venv-build"; DIST="$FIX/dist"
  python3 -m venv --without-pip "$BV"
  pip --python "$BV/bin/python" install build "setuptools>=77"
  "$BV/bin/python" -m build --wheel --no-isolation -o "$DIST"
  WHEEL="$(echo "$DIST"/agents_agora-*.whl)"
  [ -f "$WHEEL" ] || { echo "wheel 未产出"; exit 1; }
  echo "build: $WHEEL"
  python3 tests/release/clean_env_verify.py wheel "$WHEEL" "$REPO"
  # ---- pipx 安装（PIPX_HOME/PIPX_BIN_DIR 全指夹具）＋agora-install ----
  pipx install "$WHEEL"
  agora-install
  [ -s "$AGORA_HOME/.agora/service.json" ] && [ -s "$AGORA_HOME/.agora/root.token" ] \
    || { echo "install 后无 service.json/root.token（daemon 未拉起）——fail-loud"; exit 1; }
  python3 -c 'import json,os,sys; d=json.load(open(os.path.join(os.environ["AGORA_HOME"],".agora","service.json"))); assert d.get("api_version")==3 and len(d)==8, d'
  python3 -c 'import json,os; ocj=json.load(open(os.path.join(os.environ["HOME"],".config/opencode/opencode.json"))); assert ocj["mcp"]["agora"]["command"]==["agora-mcp"], ocj["mcp"]["agora"]'
  python3 -c 'import json,os,stat; p=os.path.join(os.environ["AGORA_HOME"],".agora","root.token"); d=json.load(open(p)); assert isinstance(d.get("token"),str) and d["token"]; assert stat.S_IMODE(os.stat(p).st_mode)==0o600, "root.token 须 0600"'
  python3 tests/release/clean_env_verify.py catalog "$WHEEL"
  # ---- 契约 6 verify_only 任务链：夹具内临时真实 git 仓为任务项目 ----
  PROJ="$FIX/proj/myrepo"; mkdir -p "$PROJ"
  git init -q -b main "$PROJ"
  echo "marker-ok" > "$PROJ/marker.txt"
  git -C "$PROJ" add marker.txt
  git -C "$PROJ" commit -q -m init
  python3 tests/release/clean_env_verify.py lifecycle "$PROJ"
  # ---- 契约 8 升级腿：--force 重装→重跑 agora-install（载荷是副本）→杀旧 daemon→壳自 lift 冷启动 ----
  OLD_PID="$(python3 -c 'import json,os;print(json.load(open(os.path.join(os.environ["AGORA_HOME"],".agora","service.json")))["pid"])')"
  pipx install --force "$WHEEL"
  agora-install
  python3 tests/release/clean_env_verify.py payload
  if tr '\0' ' ' < "/proc/$OLD_PID/cmdline" 2>/dev/null | grep -qF "$FIX"; then  # pid 复用免疫：cmdline 复验仍指本夹具才发信号
    kill "$OLD_PID" 2>/dev/null || true  # 已自灭不中止
    for _ in {1..50}; do kill -0 "$OLD_PID" 2>/dev/null || break; sleep 0.1; done
    kill -0 "$OLD_PID" 2>/dev/null && { echo "UNVERIFIED: 旧 daemon $OLD_PID 未退"; exit 1; } || true  # 守卫尾：已退即吞（存活已报未验证）
  fi
  python3 tests/release/clean_env_verify.py catalog "$WHEEL" "$OLD_PID"
  python3 tests/release/clean_env_verify.py procaudit upgrade
  # ---- 契约 9 卸载腿：确认闸取夹具 home 的 realpath（绝不为真实 home 设置）----
  DAEMON_PORT="$(python3 -c 'import json,os;print(json.load(open(os.path.join(os.environ["AGORA_HOME"],".agora","service.json")))["port"])')"
  AGORA_UNINSTALL_CONFIRM="$(realpath "$AGORA_HOME")" agora-uninstall </dev/null
  python3 tests/release/clean_env_verify.py uninstalled "$DAEMON_PORT"
  python3 tests/release/clean_env_verify.py procaudit final
  # ---- 真机哨兵（尾）：首尾全等 ----
  SENT_AFTER="$(sent_unit_state)"
  echo "sentinel(after): $SENT_AFTER"
  [ "$SENT_AFTER" = "$SENT_BEFORE" ] || { echo "UNVERIFIED: 哨兵漂移——真机单元状态被触碰"; exit 1; }
  python3 -c 'import json,os;p=os.environ["AGORA_RELEASE_OUT"]+"/records.json";d=json.load(open(p));d["sentinel"]="before==after（真 HOME 两单元 sha256/is-active/is-enabled 只读快照逐值全等）";open(p,"w").write(json.dumps(d,ensure_ascii=False,indent=1)+"\n")'
  echo "clean-env: PASS（全腿实跑，未验证腿已如实记录）"
}
sanitize() { sed -e "s|$REAL_HOME|<real-home>|g" -e "s|$REAL_USER|<user>|g"; }
set +e  # 管道非零不即死：先取 PIPESTATUS 再自清/终检
main 2>&1 | sanitize | tee "$OUT/run.log"
RC=${PIPESTATUS[0]}
set -e
if [ "$RC" -ne 0 ]; then
  rm -rf "$OUT"; echo "clean-env: FAIL（rc=$RC）——中间失败不归档，本次 out 目录已清"; exit "$RC"
fi
sed -i -e "s|$REAL_HOME|<real-home>|g" -e "s|$REAL_USER|<user>|g" "$OUT/records.json"  # records 原生写入——终检前同式脱敏
# 归档终检（run.log＋records.json 双文件）：牌值/Bearer/密钥形与真 home/用户名零残留
if grep -qE 'AGORA_ROOT_TOKEN|Bearer [A-Za-z0-9]|sk-[A-Za-z0-9]{20}' "$OUT/run.log" "$OUT/records.json" \
   || grep -qF "$REAL_HOME" "$OUT/run.log" "$OUT/records.json" \
   || grep -qF "$REAL_USER" "$OUT/run.log" "$OUT/records.json"; then
  echo "归档终检失败：敏感串残留——删归档并以失败退出"
  rm -rf "$OUT"
  exit 1
fi
echo "archived: $OUT"
exit "$RC"
