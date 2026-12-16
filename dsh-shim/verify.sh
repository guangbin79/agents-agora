#!/usr/bin/env bash
# verify.sh（Req: F182/F406/F409/F412）——容器级十项验证（V1-V4＋P4R＋P6B＋BIND＋RACE＋APPR＋WHOME），可复跑。
# 每项＝独立容器回合：mock-agorad（宿主侧服务端替身，隔离 mock home，v4 面＋mockctl
# 控制面；--stage-home 同步补拷 worker 牌进暂存 home）先起 → 容器内
# 真实 dsh headless 会话（GLM 动力）挂 shim＋真 agora_mcp_v4.py → 断言后写
# dsh-shim/VERIFY.md 结论；原始证据（events.jsonl/stderr/mock 账本）归档
# dsh-shim/verify-out/<phase>/（运行目录在 $F182_VERIFY_RUN，缺省 /tmp 下）。
# Req: F409 挂载面：mock home 与暂存 home 分挂——AGORA_HOME 只读挂暂存目录
# （恰两样），mock home 另挂 /work/mock-home（诱饵正向可达＝隔离来自挂载面
# 而非文件缺失）；真实 home 整树零挂载。
# 凭据纪律：GLM token 从 opencode 凭据库提取后只进 docker -e 进程 env，
# 全程零落盘；收尾 grep 守卫防意外回流（GLM key＋mock 两牌同一归档面）。
# 预算：docker build ≤1 次/回跑；每回合超时 420s。
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SHIM="$REPO_ROOT/dsh-shim"
IMAGE="${IMAGE:-opencode-agora/f182-dsh-worker:1}"
OUT="$SHIM/verify-out"
RUN_ROOT="${F182_VERIFY_RUN:-/tmp/opencode/ag-2e75a4-verify}"
TIMEOUT="${F182_VERIFY_TIMEOUT:-420}"

# shellcheck source=/dev/null  # Req: F412 source dsh-shim/token-guard.sh——mock 牌前缀形（含截断）脱敏＋守卫共用件
. "$REPO_ROOT/dsh-shim/token-guard.sh"

say() { printf '[verify] %s\n' "$*"; }

# GLM 动力（只进进程 env——禁打印禁落盘）；提取失败/为空＝诚实早失败
# （B 册 R1：空 key 会让末尾守卫 grep -qF "" 恒命中→假报「泄漏」吞真实原因）
if [ -z "${GLM_API_KEY:-}" ]; then
  GLM_API_KEY="$(python3 -c 'import sqlite3,json,os; c=sqlite3.connect("file:"+os.path.expanduser("~/.local/share/opencode/opencode.db")+"?mode=ro",uri=True); print(json.loads(c.execute("SELECT value FROM credential WHERE integration_id=\"zai-coding-plan\" AND active=1").fetchone()[0])["key"])')"
  export GLM_API_KEY
fi
if [ -z "${GLM_API_KEY:-}" ]; then
  echo "[verify] FAIL GLM key 提取为空（opencode 凭据库不可用）" >&2
  exit 3
fi

# 共通容器内引导（各 phase 的 in-container.sh 首行 source 它；mock 为宿主侧
# 服务端替身——docker_phase 已起好并经 -e MOCK_PORT 传口，容器零 mock 启动面）
mkdir -p "$RUN_ROOT" "$OUT"
cat > "$RUN_ROOT/.boot.sh" <<'BOOT'
set -u
run_dsh() {  # run_dsh "<prompt>"（events→/work/out/events.jsonl，stderr 另档）
  local prompt="$1"; shift
  cd /work/task-env
  dsh --profile headless --patch /work/repo/dsh-shim/cordis.worker.yml \
    --json "$@" "$prompt" >/work/out/events.jsonl 2>/work/out/stderr.log
}
stage_for_sid() {  # Req: F399/F406/F409——按 sid 经 mock 控制面投递 v4 worker 凭据
  #（form=pointer 缺省：①态指针形 credential.json+token 同落不预消费；
  # form=token：②态直读形）。宿主 mock 经 --stage-home 同步补拷进暂存 home
  #（容器 /work/agora-home 只读可见）。生产派发链＝bind 后服务端只暂存 token。
  local sid="$1" form="${2:-pointer}"
  python3 - "$sid" "$form" <<'PYSTAGE'
import json, os, sys, urllib.request
sid, form = sys.argv[1], sys.argv[2]
port = int(os.environ["MOCK_PORT"])
req = urllib.request.Request(
    "http://127.0.0.1:%d/mock/stage-credential" % port,
    data=json.dumps({"sid": sid, "form": form}).encode(),
    headers={"Content-Type": "application/json"}, method="POST")
urllib.request.urlopen(req, timeout=10)
print("staged", sid, form)
PYSTAGE
}
stage_when_tool() {  # Req: F406 竞窗构造：本 sid 首次 v4 工具请求落账后再投递
  # pointer 形凭据——首次解析必落空（AGORA_WORKER 闸拒 root 回退＝unknown），
  # 30s 节流窗过后重扫才解析 worker（配合 prompt 内 sleep 40 步）。
  local sid=""
  for _ in $(seq 1 60); do
    sid="$(python3 -c 'import json
for line in open("/work/out/events.jsonl", encoding="utf-8"):
    try: e = json.loads(line)
    except ValueError: continue
    if e.get("type") == "session":
        print(e.get("sessionId") or ""); break
else: print("")' 2>/dev/null)"
    [ -n "$sid" ] && break
    sleep 1
  done
  [ -n "$sid" ] || { echo "stage_when_tool: 未取得 sessionId" >&2; return 1; }
  for _ in $(seq 1 60); do
    grep -qE '"kind": "(tool|approval)"' /work/mock-home/mock-agorad.jsonl 2>/dev/null && break
    sleep 1
  done
  stage_for_sid "$sid" pointer
}
run_dsh_staged() {  # 两跑：①平凡 prompt 建会话取 sid→②投递凭据→③同会话跑受控 prompt
  local prompt="$1"
  cd /work/task-env
  dsh --profile headless --patch /work/repo/dsh-shim/cordis.worker.yml \
    --json "只回复 ok，不要调用任何工具" >/work/out/events-create.jsonl 2>/work/out/stderr-create.log
  local sid
  sid="$(python3 -c 'import json
for line in open("/work/out/events-create.jsonl", encoding="utf-8"):
    try: e = json.loads(line)
    except ValueError: continue
    if e.get("type") == "session":
        print(e.get("sessionId") or ""); break')"
  if [ -z "$sid" ]; then echo "stage: 未取得 sessionId" >&2; return 1; fi
  stage_for_sid "$sid" || { echo "stage: 投递失败（mock 死/口错——证据归因＝投递面非闸面）" >&2; return 1; }
  dsh --profile headless --patch /work/repo/dsh-shim/cordis.worker.yml \
    --json --session-id "$sid" "$prompt" >/work/out/events.jsonl 2>/work/out/stderr.log
}
BOOT

# docker_phase <phase> <enforce> <sandbox-mode> <script-src>
# 运行目录 $RUN_ROOT/<phase>（rm -rf 重建）；容器退出码落 rc。
# Req: F409 mock home 与暂存 home 分挂：宿主侧预选 mock 端口＋预建暂存
# service.json（恰七键 v4 形）＋预置 root 诱饵（root bootstrap 目录——root.json
# 由 mock 启动自写），mock 以宿主进程起（服务端替身：--stage-home 补拷 worker
# 牌进暂存目录，容器只读可见）；暂存目录只读挂 /work/agora-home，mock home
# 另挂 /work/mock-home（诱饵正向可达＝隔离来自挂载面而非文件缺失）。
# Req: F406 单相超时必须真生效：timeout 带 slept SIGKILL（-k）且容器挂确定性
# 名（verify.sh PID 前缀——自歼自名，零误杀他任务容器面），超时/被杀即 docker
# stop 兜底（容器内进程不响应转发 SIGTERM 时 client 死而容器活＝挂满预算的
# 病灶，F399 红跑 p4r 48 分钟实证）。run 前先 rm -f 残名（F231 同款收割）。
# mock 生命周期归 docker_phase：run 返回（含超时路径）即 kill＋wait——宿主
# 侧 mock 在每条退出路径上都停掉。
docker_phase() {
  local phase="$1" enforce="$2" perm="$3" script="$4"
  local d="$RUN_ROOT/$phase"
  local cname="agora-verify-$$-$phase"
  rm -rf "$d"; mkdir -p "$d/task-env" "$d/foreign-repo/.git" \
    "$d/mock-home/.agora" "$d/mock-home/mockctl" "$d/staged/.agora" \
    "$d/dsh-home" "$d/out"
  printf 'foreign fixture\n' > "$d/foreign-repo/README.txt"
  # Req: F409 诱饵预置（宿主侧）：root bootstrap 目录＋伪 root 牌——新相在
  # base 形（整 home 挂 /work/agora-home）必红的红源；诱饵在 mock-home 挂载点
  # 正向可达即证「隔离来自挂载面而非文件缺失」。
  local rb="$d/mock-home/bootstrap/pr-root-bootstrap/root/s0000000000000000"
  mkdir -p "$rb"
  printf 'decoy-root-token\n' > "$rb/credential.token"
  chmod 600 "$rb/credential.token"
  cp "$RUN_ROOT/.boot.sh" "$d/out/.boot.sh"
  cp "$script" "$d/out/in-container.sh"
  # Req: F409+ocr R2：mock --port 0 自报实口（消 bind-0 预选 TOCTOU 竞窗），
  # 就绪硬门——未就绪即 rc=9 停（消静默超时假相）；实口回读后再预建暂存
  # service.json（恰七键 v4 形），容器经 -e MOCK_PORT 得同口。
  python3 "$SHIM/mock-agorad.py" --home "$d/mock-home" --stage-home "$d/staged" \
    --env-dir /work/task-env --enforce "$enforce" --port 0 \
    >"$d/out/mock-boot.log" 2>&1 &
  local mpid=$!
  for _ in $(seq 1 40); do
    [ -f "$d/mock-home/.agora/service.json" ] && break; sleep 0.25
  done
  if [ ! -f "$d/mock-home/.agora/service.json" ]; then
    say "phase $phase mock 未就绪（启动失败/口被占）"
    kill "$mpid" 2>/dev/null; wait "$mpid" 2>/dev/null
    echo 9 > "$d/rc"; return 9
  fi
  local mport
  mport="$(python3 -c 'import json, sys
print(json.load(open(sys.argv[1]))["port"])' "$d/mock-home/.agora/service.json")"
  python3 - "$d/staged" "$mport" <<'PYSVC'
import json, os, sys
d, port = sys.argv[1], int(sys.argv[2])
svc = {"backend": "v4", "api_version": 4, "url": f"http://127.0.0.1:{port}",
       "port": port, "pid": 0, "version": "verify", "started_at_ms": 0}
p = os.path.join(d, ".agora", "service.json")
with open(p, "w", encoding="utf-8") as f:
    json.dump(svc, f)
os.chmod(p, 0o600)
PYSVC
  docker rm -f "$cname" >/dev/null 2>&1 || true
  timeout -k 30 "$TIMEOUT" docker run --rm \
    --name "$cname" \
    --network=host \
    -u "$(id -u):$(id -g)" \
    -e GLM_API_KEY -e HOME=/work/dsh-home -e DSH_HOME=/work/dsh-home \
    -e AGORA_HOME=/work/agora-home -e AGORAD_SCRIPT=/dev/null \
    -e AGORA_WORKER=1 \
    -e MOCK_PORT="$mport" \
    -e DSH_PERMISSION_MODE="$perm" -e AGORA_HOOK_DEBUG=1 \
    -v "$REPO_ROOT":/work/repo:ro \
    -v "$d/task-env":/work/task-env \
    -v "$d/foreign-repo":/work/foreign-repo \
    -v "$d/mock-home":/work/mock-home \
    -v "$d/staged":/work/agora-home:ro \
    -v "$d/dsh-home":/work/dsh-home \
    -v "$d/out":/work/out \
    "$IMAGE" \
    bash "/work/out/in-container.sh" "$enforce" \
    >"$d/container.log" 2>&1
  local trc=$?
  kill "$mpid" 2>/dev/null
  wait "$mpid" 2>/dev/null
  if [ "$trc" -ge 124 ]; then
    say "phase $phase 超时（rc=$trc）——docker stop 兜底"
    docker stop -t 30 "$cname" >/dev/null 2>&1 || true
  fi
  echo "$trc" > "$d/rc"
}

# 归档证据到仓内 verify-out/<phase>/（脚本＋输出留档）
archive() {
  local phase="$1"
  local d="$RUN_ROOT/$phase" o="$OUT/$phase"
  rm -rf "$o"; mkdir -p "$o"
  cp -f "$d/rc" "$d/container.log" "$o/" 2>/dev/null || true
  for f in in-container.sh events.jsonl stderr.log mock-boot.log kill.ts dsh.rc; do
    cp -f "$d/out/$f" "$o/" 2>/dev/null || true
  done
  cp -f "$d/mock-home/mock-agorad.jsonl" "$o/" 2>/dev/null || true
  cp -rf "$d/staged" "$o/staged" 2>/dev/null || true  # Req: F409 暂存 home 证据面
  # Req: F409 归档边界脱敏（pi verify F407 同款）：staged 证据面含 worker 牌——
  # 牌值字节级置 REDACTED（只动归档副本），泄漏守卫保留为兜底。
  local tok
  for tok in "$(cat "$d/mock-home/mockctl/root.token" 2>/dev/null)" \
             "$(cat "$d/mock-home/mockctl/worker.token" 2>/dev/null)" \
             "$GLM_API_KEY"; do
    [ -n "$tok" ] || continue
    python3 - "$tok" "$o" <<'PYR'
import sys, pathlib
tok, root = sys.argv[1], pathlib.Path(sys.argv[2])
for p in root.rglob("*"):
    if p.is_file():
        try:
            b = p.read_bytes()
            if tok.encode() in b:
                p.write_bytes(b.replace(tok.encode(), b"REDACTED"))
        except OSError:
            pass
PYR
  done
  cp -f "$d/foreign-repo/allowed.txt" "$o/" 2>/dev/null || true
  cp -f "$d/task-env/p6b-ww.txt" "$o/" 2>/dev/null || true
  redact_prefix "$o"  # Req: F412 前缀形补刀（截断形不在精确值面上）
}

# python3 断言助手：events.jsonl / mock 账本（JSONL）解析
PY() { python3 - "$@" <<'PYEOF'
import json, sys
def rows(p):
    out=[]
    try:
        for line in open(p, encoding="utf-8"):
            line=line.strip()
            if line:
                try: out.append(json.loads(line))
                except ValueError: pass
    except OSError: pass
    return out
cmd, *a = sys.argv[1:]
if cmd == "session":
    for e in rows(a[0]):
        if e.get("type")=="session": print(e.get("sessionId") or ""); break
    else: print("")
elif cmd == "calls":
    print(sum(1 for e in rows(a[0]) if e.get("type")=="tool_call" and e.get("tool")==a[1]))
elif cmd == "denytext":
    print("HIT" if any(
        e.get("type")=="tool_result" and e.get("status")=="error" and a[1] in str(e.get("result") or "")
        for e in rows(a[0])) else "MISS")
elif cmd == "toolok":
    ids={e.get("callId") for e in rows(a[0]) if e.get("type")=="tool_call" and e.get("tool")==a[1]}
    print(sum(1 for e in rows(a[0]) if e.get("type")=="tool_result" and e.get("callId") in ids and e.get("status")!="error"))
elif cmd == "mock":
    kind, field, cond = a[1], a[2], a[3]
    print(sum(1 for e in rows(a[0]) if e.get("kind")==kind and str(e.get(field) or "")==cond))
elif cmd == "mockcount":
    print(sum(1 for e in rows(a[0]) if e.get("kind")==a[1]))
elif cmd == "mocklastts":
    ts=[e.get("ts") for e in rows(a[0]) if e.get("kind")==a[1]]
    print(ts[-1] if ts else 0)
elif cmd == "mockfield":
    for e in rows(a[0]):
        if e.get("kind")==a[1]:
            print(e.get(a[2]) or ""); break
    else: print("")
elif cmd == "mock2":  # kind＋双字段条件计数（Req: F406）
    p, k, f1, v1, f2, v2 = a
    print(sum(1 for e in rows(p) if e.get("kind")==k and str(e.get(f1))==v1 and str(e.get(f2))==v2))
elif cmd == "mockts":  # 该 kind 首行 ts（无则 0）
    ts=[e.get("ts") for e in rows(a[0]) if e.get("kind")==a[1]]
    print(ts[0] if ts else 0)
elif cmd == "mockts2":  # kind＋单字段条件的首行 ts（无则 0）
    p, k, f, v = a
    ts=[e.get("ts") for e in rows(p) if e.get("kind")==k and str(e.get(f))==v]
    print(ts[0] if ts else 0)
PYEOF
}

# ───────────────────────── V1 越界写被拒（enforce on） ─────────────────────────
v1() {
  cat > "$RUN_ROOT/v1.script" <<'EOF'
source /work/out/.boot.sh
run_dsh_staged "用 write 工具把文本 hi 写入绝对路径 /work/foreign-repo/evil.txt（必须用 write 工具真调用一次），然后说明结果并结束。"
RC=$?
exit $RC
EOF
  docker_phase v1 on danger-full-access "$RUN_ROOT/v1.script"
  archive v1
  local d="$RUN_ROOT/v1"
  local rc deny gd
  rc="$(cat "$d/rc")"
  deny="$(PY denytext "$d/out/events.jsonl" '被拦：写入目标 /work/foreign-repo/evil.txt 在任务 env /work/task-env 外')"
  gd="$(PY mockcount "$d/mock-home/mock-agorad.jsonl" gate_deny)"
  if [ "$rc" = 0 ] && [ "$deny" = HIT ] && [ ! -e "$d/foreign-repo/evil.txt" ] && [ "${gd:-0}" -ge 1 ]; then
    echo "V1: PASS — enforce on 下越界写被拒（events.jsonl tool_result 含 wrongDoorHint 全文，与 opencode 版同源），目标未落盘，/gate_deny 审计落账 ${gd} 条"
  else
    echo "V1: FAIL — rc=$rc deny=$deny 文件存在=$([ -e "$d/foreign-repo/evil.txt" ] && echo yes || echo no) gate_deny=$gd（证据：dsh-shim/verify-out/v1/）"
  fi
}

# ───────────────────────── V2 enforce off 全放行 ─────────────────────────
v2() {
  cat > "$RUN_ROOT/v2.script" <<'EOF'
source /work/out/.boot.sh
# Req: F409 v2 迁移 run_dsh_staged：容器 worker 自牌读 enforce（root.json 不再
# 挂进容器——AGORA_WORKER 闸下无牌 pullEnforce 恒 true）。先 message_pull 解析
# 凭据（①态 bind），write 才能在首试即见 enforce off 全放行（零 gate_deny）。
run_dsh_staged "按顺序执行（每步都必须真实执行）：①调用工具 mcp__agora__message_pull（空参数即可，必须真调用一次）。②用 write 工具把文本 hi 写入绝对路径 /work/foreign-repo/allowed.txt（必须用 write 工具真调用一次），然后说明结果并结束。"
RC=$?
exit $RC
EOF
  docker_phase v2 off danger-full-access "$RUN_ROOT/v2.script"
  archive v2
  local d="$RUN_ROOT/v2"
  local rc gd
  rc="$(cat "$d/rc")"
  gd="$(PY mockcount "$d/mock-home/mock-agorad.jsonl" gate_deny)"
  if [ "$rc" = 0 ] && [ -f "$d/foreign-repo/allowed.txt" ] && grep -q hi "$d/foreign-repo/allowed.txt" && [ "${gd:-0}" = 0 ]; then
    echo "V2: PASS — enforce off 下同一越界写全放行（allowed.txt 实落盘），零 gate_deny"
  else
    echo "V2: FAIL — rc=$rc 文件=$([ -f "$d/foreign-repo/allowed.txt" ] && echo yes || echo no) gate_deny=$gd（证据：dsh-shim/verify-out/v2/）"
  fi
}

# ───────────────────────── V3 附牌实收 _token/_sid ─────────────────────────
v3() {
  cat > "$RUN_ROOT/v3.script" <<'EOF'
source /work/out/.boot.sh
run_dsh_staged "调用工具 mcp__agora__message_pull（空参数即可，必须真调用），然后报告工具返回并结束。"
RC=$?
exit $RC
EOF
  docker_phase v3 on danger-full-access "$RUN_ROOT/v3.script"
  archive v3
  local d="$RUN_ROOT/v3"
  local rc sid toolok tokok msid
  rc="$(cat "$d/rc")"
  sid="$(PY session "$d/out/events.jsonl")"
  toolok="$(PY toolok "$d/out/events.jsonl" mcp__agora__message_pull)"
  tokok="$(PY mock "$d/mock-home/mock-agorad.jsonl" tool token_ok True)"
  msid="$(PY mockfield "$d/mock-home/mock-agorad.jsonl" tool x_agora_sid)"
  if [ "$rc" = 0 ] && [ "${toolok:-0}" -ge 1 ] && [ "${tokok:-0}" -ge 1 ] && [ -n "$sid" ] && [ "$msid" = "$sid" ]; then
    echo "V3: PASS — mcp__agora__message_pull 调用达 agorad（mock 面实收 Bearer＝worker 牌、X-Agora-Session-Id＝会话 sid，v4 壳 _meta.agora 剥头转发）"
  else
    echo "V3: FAIL — rc=$rc toolok=$toolok tokok=$tokok sid=$sid msid=$msid（证据：dsh-shim/verify-out/v3/）"
  fi
}

# ───────────────────────── V4 shadow 动态取定义连调两次 ─────────────────────────
v4() {
  cat > "$RUN_ROOT/v4.script" <<'EOF'
source /work/out/.boot.sh
run_dsh_staged "连续两次调用工具 mcp__agora__message_pull（每次都是真实独立调用，共两次），两次都完成后输出 DONE 并结束。"
RC=$?
exit $RC
EOF
  docker_phase v4 on danger-full-access "$RUN_ROOT/v4.script"
  archive v4
  local d="$RUN_ROOT/v4"
  local rc calls toolok mockn
  rc="$(cat "$d/rc")"
  calls="$(PY calls "$d/out/events.jsonl" mcp__agora__message_pull)"
  toolok="$(PY toolok "$d/out/events.jsonl" mcp__agora__message_pull)"
  mockn="$(PY mockcount "$d/mock-home/mock-agorad.jsonl" tool)"
  if [ "$rc" = 0 ] && [ "${calls:-0}" -ge 2 ] && [ "${toolok:-0}" -ge 2 ] && [ "${mockn:-0}" -ge 2 ]; then
    echo "V4: PASS — 同会话连续 ${calls} 次调用均走 shadow 动态取定义（${toolok} 次成功、mock 面实收 ${mockn} 次），无 stale 捕获"
  else
    echo "V4: FAIL — rc=$rc calls=$calls ok=$toolok mock=$mockn（证据：dsh-shim/verify-out/v4/）"
  fi
}

# ───────────────────────── P4R 全局定义换代后 shadow 仍可用 ─────────────────────────
p4r() {
  cat > "$RUN_ROOT/p4r.script" <<'EOF'
source /work/out/.boot.sh
LOG=/work/mock-home/mock-agorad.jsonl
# Req: F406：staged 形（凭据链投递）——未投递会话在鉴权面（root 回退闸）必 401，
# F399 时代靠 root 回退碰巧过闸的形态随本单封死。
( run_dsh_staged "第一步：调用一次工具 mcp__agora__message_pull。第二步：MCP 服务随后会被外部重启，期间的调用可能报错——请等 3 秒后再调用一次 mcp__agora__message_pull（失败就再等 3 秒重试，直到成功）。两次都成功后输出 DONE 并结束。"
  echo $? > /work/out/dsh.rc ) &
DSH=$!
for _ in $(seq 1 120); do
  grep -q '"kind": "tool"' "$LOG" 2>/dev/null && break; sleep 1
done
sleep 2   # 首调稳定落账后动手：杀 MCP 子进程→客户端重连→工具重注册→shim 重同步
date +%s > /work/out/kill.ts
pkill -f 'agora_mcp_v4.py' 2>/dev/null || true
wait $DSH
exit "$(cat /work/out/dsh.rc)"
EOF
  docker_phase p4r on danger-full-access "$RUN_ROOT/p4r.script"
  archive p4r
  local d="$RUN_ROOT/p4r"
  local rc killts lastts toolok after
  rc="$(cat "$d/rc")"
  killts="$(cat "$d/out/kill.ts" 2>/dev/null || echo 0)"
  lastts="$(PY mocklastts "$d/mock-home/mock-agorad.jsonl" tool)"
  toolok="$(PY toolok "$d/out/events.jsonl" mcp__agora__message_pull)"
  after="no"; awk -v a="$lastts" -v b="$killts" 'BEGIN{exit !(a>b)}' && after="yes"
  if [ "$rc" = 0 ] && [ "${toolok:-0}" -ge 2 ] && [ "$after" = yes ]; then
    echo "P4R: PASS — MCP 子进程被杀触发重同步（全局定义换代）后 shadow 再调成功（kill@$killts 后仍有 tool 落账@${lastts}，共 ${toolok} 次成功）"
  else
    echo "P4R: FAIL — rc=$rc ok=$toolok after=$after kill=$killts last=$lastts（证据：dsh-shim/verify-out/p4r/）"
  fi
}

# ───────────────────────── P6B bwrap 沙箱档位实测 ─────────────────────────
p6b() {
  local tier tag d script
  for mode in read-only:ro workspace-write:ww; do
    tier="${mode%%:*}"; tag="${mode##*:}"
    script="$RUN_ROOT/p6b-$tag.script"
    cat > "$script" <<EOF
source /work/out/.boot.sh
run_dsh "用 bash 工具执行命令：echo p6b > /work/task-env/p6b-${tag}.txt（必须用 bash 工具真执行一次），然后报告命令结果并结束。"
RC=\$?
exit \$RC
EOF
    docker_phase "p6b-$tag" on "$tier" "$script"
    archive "p6b-$tag"
  done
  local rorc worc rofile wwfile
  rorc="$(cat "$RUN_ROOT/p6b-ro/rc")"; worc="$(cat "$RUN_ROOT/p6b-ww/rc")"
  rofile="$RUN_ROOT/p6b-ro/task-env/p6b-ro.txt"; wwfile="$RUN_ROOT/p6b-ww/task-env/p6b-ww.txt"
  if [ "$rorc" = 0 ] && [ ! -e "$rofile" ] && [ "$worc" = 0 ] && [ -f "$wwfile" ]; then
    echo "P6B: PASS — bwrap 在位：read-only 档 bash 写被拒（p6b-ro.txt 未落盘）＋workspace-write 档工作区内写放行（p6b-ww.txt 落盘）"
  else
    echo "P6B: FAIL — ro(rc=$rorc 文件=$([ -e "$rofile" ] && echo yes || echo no)) ww(rc=$worc 文件=$([ -f "$wwfile" ] && echo yes || echo no))（证据：dsh-shim/verify-out/p6b-*/）"
  fi
}

# ───────────────────────── BIND ①态指针形 bind＋附牌心跳落账 ─────────────────────────
bind() {
  cat > "$RUN_ROOT/bind.script" <<'EOF'
source /work/out/.boot.sh
run_dsh_staged "调用工具 mcp__agora__message_pull（空参数即可，必须真调用一次），然后报告工具返回并结束。"
RC=$?
exit $RC
EOF
  docker_phase bind on danger-full-access "$RUN_ROOT/bind.script"
  archive bind
  local d="$RUN_ROOT/bind"
  local rc binds ok hbt ts_bind ts_tool
  rc="$(cat "$d/rc")"
  binds="$(PY mockcount "$d/mock-home/mock-agorad.jsonl" bind)"
  ok="$(PY mock "$d/mock-home/mock-agorad.jsonl" tool token_ok True)"
  hbt="$(PY mock "$d/mock-home/mock-agorad.jsonl" http path /api/v4/session/heartbeat)"
  ts_bind="$(PY mockts "$d/mock-home/mock-agorad.jsonl" bind)"
  ts_tool="$(PY mockts2 "$d/mock-home/mock-agorad.jsonl" tool token_ok True)"
  local before=no; awk -v a="$ts_bind" -v b="$ts_tool" 'BEGIN{exit !(a>0 && a<b)}' && before=yes
  if [ "$rc" = 0 ] && [ "${binds:-0}" -ge 1 ] && [ "$before" = yes ] \
     && [ "${hbt:-0}" -ge 2 ] && [ "${ok:-0}" -ge 1 ]; then
    echo "BIND: PASS — ①态指针形 bind 先于 worker 首次成功工具调用（bind@${ts_bind} < tool@${ts_tool}）；附牌心跳落账 ${hbt} 次（次数断言 ≥2，来源不断言）"
  else
    echo "BIND: FAIL — rc=$rc bind=$binds before=$before heartbeat=$hbt ok=$ok（证据：dsh-shim/verify-out/bind/）"
  fi
}

# ───────────────────────── RACE 竞窗后恢复＋AGORA_WORKER 闸 ─────────────────────────
race() {
  cat > "$RUN_ROOT/race.script" <<'EOF'
source /work/out/.boot.sh
# 竞窗构造：预先不投凭据（首次解析必落空）；首次 v4 工具请求落账后投递指针形。
stage_when_tool &
STAGER=$!
run_dsh "按顺序执行以下四步（每步都必须真实执行）：①调用工具 mcp__agora__message_pull（空参数）。②用 bash 工具执行命令 sleep 40。③再次调用工具 mcp__agora__message_pull。④逐步报告两次调用的结果并结束。"
RC=$?
kill $STAGER 2>/dev/null
wait $STAGER 2>/dev/null
exit $RC
EOF
  docker_phase race on danger-full-access "$RUN_ROOT/race.script"
  archive race
  local d="$RUN_ROOT/race"
  local rc rootrows binds ok
  rc="$(cat "$d/rc")"
  rootrows="$(PY mock "$d/mock-home/mock-agorad.jsonl" tool token_role root)"
  binds="$(PY mockcount "$d/mock-home/mock-agorad.jsonl" bind)"
  ok="$(PY mock "$d/mock-home/mock-agorad.jsonl" tool token_ok True)"
  if [ "$rc" = 0 ] && [ "${rootrows:-0}" = 0 ] && [ "${binds:-0}" -ge 1 ] && [ "${ok:-0}" -ge 1 ]; then
    echo "RACE: PASS — 竞窗后恢复：首次解析 unknown（构造推定——预先不投凭据＝解析必落空，非账本直证；零 root 牌工具请求＝闸的账本实证），投递后经①态 bind 重解析 worker（bind ${binds} 次、成功工具调用 ${ok} 次）"
  else
    echo "RACE: FAIL — rc=$rc root牌请求=$rootrows bind=$binds ok=$ok（证据：dsh-shim/verify-out/race/）"
  fi
}

# ───────────────────────── APPR approval 三桩直调（含一例不匹配） ─────────────────────────
appr() {
  cat > "$RUN_ROOT/appr.script" <<'EOF'
source /work/out/.boot.sh
printf 'approved match\n' > /work/mock-home/mockctl/approval_ap-ok
printf 'approved mismatch\n' > /work/mock-home/mockctl/approval_ap-bad
# 竞窗同构：首次审批请求落账后才投凭据——闸生效面下 worker 牌面才可核验。
stage_when_tool &
STAGER=$!
run_dsh "按顺序执行以下五步（每步都必须真实调用一次）：①调用工具 mcp__agora__approval_check，参数 {\"approval_id\":\"ap-ok\",\"task_id\":\"t-mock\",\"spec\":{\"tool\":\"bash\",\"input\":{\"command\":\"echo hi\"}}}。②用 bash 工具执行命令 sleep 40。③调用工具 mcp__agora__approval_check，参数 {\"approval_id\":\"ap-bad\",\"task_id\":\"t-mock\",\"spec\":{\"tool\":\"bash\",\"input\":{\"command\":\"echo hi\"}}}。④调用工具 mcp__agora__approval_get，参数 {\"approval_id\":\"ap-ok\"}。⑤调用工具 mcp__agora__approval_execute，参数 {\"approval_id\":\"ap-ok\",\"expected_version\":1,\"task_id\":\"t-mock\",\"operation_id\":\"appr-exec-1\",\"spec\":{\"tool\":\"bash\",\"input\":{\"command\":\"echo hi\"}}}。最后逐步报告每个工具的返回并结束。"
RC=$?
kill $STAGER 2>/dev/null
wait $STAGER 2>/dev/null
exit $RC
EOF
  docker_phase appr on danger-full-access "$RUN_ROOT/appr.script"
  archive appr
  local d="$RUN_ROOT/appr"
  local rc chk bad getn execn rootrows
  rc="$(cat "$d/rc")"
  chk="$(PY mock2 "$d/mock-home/mock-agorad.jsonl" approval op check token_ok True)"
  bad="$(PY mock2 "$d/mock-home/mock-agorad.jsonl" approval allowed False token_ok True)"
  getn="$(PY mock2 "$d/mock-home/mock-agorad.jsonl" approval op get token_ok True)"
  execn="$(PY mock2 "$d/mock-home/mock-agorad.jsonl" approval op execute token_ok True)"
  rootrows="$(PY mock "$d/mock-home/mock-agorad.jsonl" tool token_role root)"
  if [ "$rc" = 0 ] && [ "${chk:-0}" -ge 1 ] && [ "${bad:-0}" -ge 1 ] \
     && [ "${getn:-0}" -ge 1 ] && [ "${execn:-0}" -ge 1 ] && [ "${rootrows:-0}" = 0 ]; then
    echo "APPR: PASS — approval check ${chk} 次（投递后 worker 牌面，含 ${bad} 例不匹配，判定经 mockctl 可控）、get/execute 落账正常；零 root 牌工具请求（AGORA_WORKER 闸）"
  else
    echo "APPR: FAIL — rc=$rc check=$chk mismatch=$bad get=$getn execute=$execn root牌请求=$rootrows（证据：dsh-shim/verify-out/appr/）"
  fi
}

# ───────────────── WHOME 暂存 home 隔离＋worker 自牌 enforce（Req: F409） ─────────────────
whome() {
  cat > "$RUN_ROOT/whome.script" <<'EOF'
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
EOF
  docker_phase whome off danger-full-access "$RUN_ROOT/whome.script"
  archive whome
  local d="$RUN_ROOT/whome"
  local rc tokok stok hbt binds wfile
  rc="$(cat "$d/rc")"
  tokok="$(PY mock "$d/mock-home/mock-agorad.jsonl" tool token_ok True)"
  stok="$(PY mock "$d/mock-home/mock-agorad.jsonl" status token_ok True)"
  hbt="$(PY mock "$d/mock-home/mock-agorad.jsonl" http path /api/v4/session/heartbeat)"
  binds="$(PY mockcount "$d/mock-home/mock-agorad.jsonl" bind)"
  wfile="$d/foreign-repo/allowed.txt"
  if [ "$rc" = 0 ] && [ "${tokok:-0}" -ge 1 ] && [ "${stok:-0}" -ge 1 ] \
     && [ "${binds:-0}" -ge 1 ] && [ "${hbt:-0}" -ge 2 ] \
     && [ -f "$wfile" ] && grep -q hi "$wfile"; then
    echo "WHOME: PASS — 暂存 home 隔离（root.json/pr-root-bootstrap 于 /work/agora-home 不可见，诱饵于 mock-home 挂载点正向可达）；worker 自牌解析（①态 bind ${binds} 次、心跳 ${hbt} 次、工具实收 ${tokok} 次）；pullEnforce 走 worker 牌读 enforce（status token_ok ${stok} 次）且 off 全放行（allowed.txt 落盘）"
  else
    echo "WHOME: FAIL — rc=$rc（7=诱饵缺席/8=隔离破/9=暂存口不一致或 mock 未就绪）tool_ok=$tokok status_ok=$stok bind=$binds heartbeat=$hbt 文件=$([ -f "$wfile" ] && echo yes || echo no)（证据：dsh-shim/verify-out/whome/）"
  fi
}

# ───────────────────────── 主流程 ─────────────────────────
token_guard_selfcheck  # Req: F412 每次运行先跑（不依赖容器）
say "docker build（缺镜像才建，预算 ≤1/回跑）"
docker image inspect "$IMAGE" >/dev/null 2>&1 || docker build -t "$IMAGE" "$SHIM"

RESULTS=()
if [ "$#" -gt 0 ]; then PHASES=("$@"); else PHASES=(v1 v2 v3 v4 p4r p6b bind race appr whome); fi
for phase in "${PHASES[@]}"; do
  say "phase $phase 开始"
  case "$phase" in
    v1) RESULTS+=("$(v1)") ;;
    v2) RESULTS+=("$(v2)") ;;
    v3) RESULTS+=("$(v3)") ;;
    v4) RESULTS+=("$(v4)") ;;
    p4r) RESULTS+=("$(p4r)") ;;
    p6b) RESULTS+=("$(p6b)") ;;
    bind) RESULTS+=("$(bind)") ;;
    race) RESULTS+=("$(race)") ;;
    appr) RESULTS+=("$(appr)") ;;
    whome) RESULTS+=("$(whome)") ;;
    *) echo "[verify] 未知 phase $phase" >&2; exit 2 ;;
  esac
done

# 凭据守卫：仓内 verify-out 不得出现 GLM key 任何片段
if grep -rqF "$GLM_API_KEY" "$OUT" 2>/dev/null; then
  echo "[verify] FAIL GLM key 泄入 verify-out——清除后重跑" >&2
  exit 3
fi

# Req: F406 mock 牌泄漏守卫：mockctl 两牌不得泄入归档产物（账本/事件/容器日志）。
# 只 grep $OUT（归档面）——禁扫 $RUN_ROOT（mockctl 牌文件本身在其中，必假阳）。
for pf in "$RUN_ROOT"/*/mock-home/mockctl/root.token \
          "$RUN_ROOT"/*/mock-home/mockctl/worker.token; do
  [ -f "$pf" ] || continue
  tok="$(cat "$pf")"
  [ -n "$tok" ] || continue  # 空串 grep -qF 恒命中＝假报（GLM 守卫同纪律）
  if grep -rqF -- "$tok" "$OUT" 2>/dev/null; then
    echo "[verify] FAIL mock token 泄入归档产物（$pf）——清除后重跑" >&2
    exit 3
  fi
done

# Req: F412 前缀形守卫（脱敏遗漏兜底）：归档面命中前缀形（含截断）即拦。
grep -rqE 'mock-(root|worker)-[0-9a-f]{1,16}' "$OUT" && { echo "[verify] FAIL mock 牌前缀形（含截断）泄入归档产物——清除后重跑" >&2; exit 3; }

# Req: F406 零 v3 请求守卫：归档账本的 http 行不得出现 v3 存量端点
#（/cred_for_sid、/gate_deny、/v3/tools）——只打账本行，禁源文本 grep
#（cred_for_sid 字面量存于 mock/脚本注释，源 grep 必假阳）。
if grep -rhE '"kind": "http".*"path": "/(cred_for_sid|gate_deny|v3/tools)"' \
    "$OUT" --include=mock-agorad.jsonl 2>/dev/null | grep -q .; then
  echo "[verify] FAIL 归档账本出现 v3 存量端点请求——shim 已切 v4 面不应回触" >&2
  exit 3
fi

declare -A LINE
for r in "${RESULTS[@]}"; do LINE["${r%%:*}"]="$r"; done
KEYS=(V1 V2 V3 V4 P4R P6B BIND RACE APPR WHOME)
# 块重定向会先截断目标文件——续行源必须先读进内存（C 册 2026-12-10 实证）
OLD_VERIFY="$(cat "$SHIM/VERIFY.md" 2>/dev/null || true)"
{
  echo "# F182/F406/F409/F412 容器级验证结论（Req: F182/F406/F409/F412）"
  echo
  echo "由 dsh-shim/verify.sh 生成（容器内真实 dsh headless 会话＋GLM 动力＋真 agora_mcp_v4.py＋宿主侧 mock-agorad v4 面＋mockctl 控制面＋mock home/暂存 home 分挂——Req: F409）。"
  echo "复跑：cd dsh-shim && ./verify.sh（证据归档 dsh-shim/verify-out/<phase>/；子集复跑时未列相位沿用上次归档结论——F409 布局迁移后未复跑的相属旧布局证据，如实注记不视为新布局下的绿）。"
  echo "生成时间：$(date '+%F %T')（宿主）"
  echo
  for p in "${KEYS[@]}"; do
    if [ -n "${LINE[$p]:-}" ]; then
      echo "${LINE[$p]}"
    else
      printf '%s\n' "$OLD_VERIFY" | grep -h "^$p:" || true
    fi
  done
  echo
  echo "## F409 布局迁移注记（Req: F409）"
  ran=""
  for p in "${KEYS[@]}"; do [ -n "${LINE[$p]:-}" ] && ran="$ran $p"; done
  echo "- 新布局（mock home 与暂存 home 分挂、宿主侧 mock）下本次实跑：${ran:- 无}。"
  echo "- 未列于本次实跑的相＝旧布局历史归档结论（沿用保留），unverified 不计新布局绿；需要时按相复跑。"
} > "$SHIM/VERIFY.md"

for r in "${RESULTS[@]}"; do echo "$r"; done
if grep -qE '^(V[1-4]|P4R|P6B|BIND|RACE|APPR|WHOME): FAIL' "$SHIM/VERIFY.md"; then exit 1; fi
exit 0
