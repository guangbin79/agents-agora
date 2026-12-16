#!/usr/bin/env bash
# T2 插件强制 e2e（F1 判定链）——v4 重写（Req: F403）：tmux 开真 opencode
# （独立实例——HOME/XDG_*/AGORA_HOME 全隔离，绝不触碰本机会话服务），插件
# 整树装入隔离配置目录；agorad-v4 独立实例（root.json 自举，缺省 enforce
# off）；七例场景＋服务面断言＋残留自清理。
# 用法：bash tests/e2e/t2_enforce.sh
#   产物 /tmp/opencode/t2-<stamp>/（约束根）；git 夹具在 /tmp/agora-t2-<stamp>/——判定链把
#   /tmp/opencode 整体豁免（B3），拒例目标必须放豁免根之外。
# 驱动形态（v3 同款）：真 opencode serve 进程驻 tmux；注入经 /api/session/{sid}/prompt；
# 断言＝消息面工具部件（state.status/content）＋盘面文件＋v4 服务面（client_v4）。
# v4 对账（F403.md 全表）：agora HTTP→client_v4.call；/board→task.get＋task.history
# ＋bootstrap 目录段＋git worktree list（TaskResource 无 worker_sid/env_dir）；
# /enforce→system.set_enforce（v4 缺省 off＝system.status enforce.value false
# source default）；events.jsonl 审计行→system.status enforce 翻面（v4 账本＝
# state/journal.git）；credential 消息→裸 boot 标记＋bootstrap token 在盘＋绑定 active；
# task_cancel 不再回收 env（v4 deliver/cancel 无 remove_env，归 P4B）→改断言 cancelled 态。
# 模型凭据：读本机 ~/.config/opencode/opencode.json provider/baseURL＋opencode.db credential（缺则 SKIP=3）。
set -uo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
STAMP="$(date +%m%d%H%M)-$$"
SANDBOX="/tmp/opencode/t2-$STAMP"
WORK="/tmp/agora-t2-$STAMP"
OC_BIN="${OC_BIN:-$HOME/.opencode/bin/opencode}"
S1_NAME="t2-oc1-$STAMP"; S2_NAME="t2-oc2-$STAMP"; AD_NAME="t2-ad-$STAMP"

note() { echo "[t2] $*"; }

kill_from_json() {  # kill_from_json <service.json>——pid 字段杀进程（缺失/陈旧静默）
  [ -f "$1" ] && kill "$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['pid'])" "$1" 2>/dev/null)" 2>/dev/null
  return 0
}

cleanup() {
  local rc=$?
  tmux kill-session -t "$S1_NAME" 2>/dev/null
  tmux kill-session -t "$S2_NAME" 2>/dev/null
  tmux kill-session -t "$AD_NAME" 2>/dev/null
  kill_from_json "$SANDBOX/state/opencode/service.json"
  kill_from_json "$SANDBOX/state2/opencode/service.json"
  kill_from_json "$SANDBOX/plaza/.agora/service.json"
  sleep 1
  # 模型相证据随提交入库（dsh-shim/verify.sh archive 同款）：serve/hook
  # debug＋opencode.log（模型回合/MCP 错误/HTTP 4xx-5xx 状态行）。
  local o="$REPO/tests/e2e/v4_e2e_out/t2-$STAMP"
  rm -rf "$o"; mkdir -p "$o"
  cp -f "$SANDBOX/serve1.log" "$o/serve1.log" 2>/dev/null || true
  cp -f "$SANDBOX/serve2.log" "$o/serve2.log" 2>/dev/null || true
  cp -f "$SANDBOX/agorad.log" "$o/agorad.log" 2>/dev/null || true
  cp -f "$SANDBOX/data/opencode/log/opencode.log" "$o/opencode-data.log" 2>/dev/null || true
  cp -f "$SANDBOX/data2/opencode/log/opencode.log" "$o/opencode-data2.log" 2>/dev/null || true
  if [ "$rc" -eq 0 ]; then
    rm -rf "$SANDBOX" "$WORK"
  else
    note "非绿保留现场：$SANDBOX $WORK（查 serve1/serve2/agorad 日志）"
  fi
  note "清理完成（rc=$rc）"
}
trap cleanup EXIT

# ---- 0) 模型凭据（本机自适应；无凭据 SKIP）----
mkdir -p "$SANDBOX" "$WORK"
CFG_JSON="$SANDBOX/ocfg.json"
python3 - "$CFG_JSON" <<'PY' || { note "SKIP：本机无 opencode provider 配置/凭据（e2e 依赖真模型）"; exit 3; }
import json, os, sqlite3, sys
cfg = json.load(open(os.path.expanduser("~/.config/opencode/opencode.json")))
prov = next(p for p, v in cfg["providers"].items() if v.get("settings", {}).get("baseURL"))
data_home = os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
db = sqlite3.connect(f"file:{data_home}/opencode/opencode.db?mode=ro", uri=True)
key = json.loads(db.execute("SELECT value FROM credential WHERE integration_id=?",
                            (prov,)).fetchone()[0])["key"]
json.dump({"prov": prov, "model": cfg["model"],
           "baseURL": cfg["providers"][prov]["settings"]["baseURL"], "key": key},
          open(sys.argv[1], "w"))
PY
read -r PROV MODEL BASEURL < <(python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print(d['prov'],d['model'],d['baseURL'])" "$CFG_JSON")
MODEL="${AGORA_E2E_MODEL:-$MODEL}"
OC_KEY="$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['key'])" "$CFG_JSON")"
note "provider=$PROV model=$MODEL"

# ---- 1) 隔离 opencode 配置＋插件（整树手工装配，v4 形——不跑 install.sh）----
mkdir -p "$SANDBOX"/{home,data,data2,state,state2,cache}
OC_DIR="$SANDBOX/home/.config/opencode"   # opencode 按 XDG_CONFIG_HOME 解析（HOME 不够，实测）
mkdir -p "$OC_DIR/plugins/agora/core"
for f in "$REPO"/agora-plugin/*.ts "$REPO"/agora-plugin/core/*.ts; do
  case "$f" in *.test.ts) continue ;; esac
  if [[ "$f" == */core/* ]]; then cp -f "$f" "$OC_DIR/plugins/agora/core/"; else cp -f "$f" "$OC_DIR/plugins/agora/"; fi
done
python3 - "$OC_DIR/opencode.json" "$REPO/agora_mcp_v4.py" "$SANDBOX/plaza" "$PROV" "$MODEL" "$BASEURL" <<'PY'
import json, sys
p, mcp_py, home, prov, model, base = sys.argv[1:7]
cfg = {"$schema": "https://opencode.ai/config.json", "model": model,
       "permissions": [{"action": "*", "resource": "*", "effect": "allow"}],
       "providers": {prov: {"settings": {"baseURL": base}}},
       "mcp": {"agora": {"type": "local", "command": ["python3", mcp_py],
                         "environment": {"AGORA_HOME": home}}}}
open(p, "w").write(json.dumps(cfg, ensure_ascii=False, indent=1))
PY

# ---- 2) serve#1（主实例）tmux 拉起；就绪判据＝/api/info（/health 是 SPA 兜底 200，T5 实证不可用）----
tmux new-session -d -s "$S1_NAME" "env HOME='$SANDBOX/home' XDG_CONFIG_HOME='$SANDBOX/home/.config' \
XDG_STATE_HOME='$SANDBOX/state' XDG_DATA_HOME='$SANDBOX/data' XDG_CACHE_HOME='$SANDBOX/cache' \
AGORA_HOME='$SANDBOX/plaza' ZAI_API_KEY='$OC_KEY' AGORAD_SCRIPT='/nonexistent/t2-no-resurrect' \
AGORA_HOOK_DEBUG=1 \
'$OC_BIN' serve --service --hostname 127.0.0.1 --port 0 > '$SANDBOX/serve1.log' 2>&1"
for i in $(seq 1 60); do [ -f "$SANDBOX/state/opencode/service.json" ] && break; sleep 0.5; done
python3 - "$SANDBOX/state/opencode/service.json" <<'PY' || exit 1
import base64, json, sys, time, urllib.request
sj = json.load(open(sys.argv[1]))
auth = "Basic " + base64.b64encode(f"opencode:{sj['password']}".encode()).decode()
for _ in range(60):
    try:
        urllib.request.urlopen(urllib.request.Request(sj["url"] + "/api/info",
                               headers={"Authorization": auth}), timeout=2)
        print("serve1 ready", sj["url"]); sys.exit(0)
    except SystemExit: raise
    except Exception: time.sleep(0.5)
sys.exit("serve1 30s 未就绪")
PY
note "serve#1 $(python3 -c "import json;print(json.load(open('$SANDBOX/state/opencode/service.json'))['url'])")"

# ---- 3) 常驻 agorad-v4（不跑 install.sh：AGORA_OC_URL 缺席经沙箱 XDG_STATE_HOME
#         发现夹具 serve；root.json 五键 descriptor 首启自落）----
tmux new-session -d -s "$AD_NAME" "env AGORA_HOME='$SANDBOX/plaza' \
XDG_STATE_HOME='$SANDBOX/state' AGORA_HEALTH_INTERVAL=2 python3 '$REPO/agorad/main.py' > '$SANDBOX/agorad.log' 2>&1"
for i in $(seq 1 120); do grep -q "agorad-v4 ready" "$SANDBOX/agorad.log" 2>/dev/null && break; sleep 0.5; done
grep -q "agorad-v4 ready" "$SANDBOX/agorad.log" || { tail -5 "$SANDBOX/agorad.log"; exit 1; }
note "agorad-v4 常驻 port=$(python3 -c "import json;print(json.load(open('$SANDBOX/plaza/.agora/service.json'))['port'])")"

# ---- 4) git 夹具（拒例目标全在 /tmp/opencode 豁免根之外；tmprepo 例外＝专压 tmp 豁免）----
git -C "$WORK" init -q denyrepo && git -C "$WORK/denyrepo" -c user.email=t@t -c user.name=t commit -q --allow-empty -m init
git -C "$WORK" init -q offrepo && git -C "$WORK/offrepo" -c user.email=t@t -c user.name=t commit -q --allow-empty -m init
git -C "$WORK" init -q proj && (cd "$WORK/proj" && echo base > a.md && git add a.md \
  && git -c user.email=t@t -c user.name=t commit -q -m init)
git -C "$SANDBOX" init -q tmprepo && git -C "$SANDBOX/tmprepo" -c user.email=t@t -c user.name=t commit -q --allow-empty -m init
mkdir -p "$WORK/plain"

# ---- 5) serve#2（服务停机例专用：空 AGORA_HOME＝无 service.json 无 root.json，lift 必败）----
tmux new-session -d -s "$S2_NAME" "env HOME='$SANDBOX/home' XDG_CONFIG_HOME='$SANDBOX/home/.config' \
XDG_STATE_HOME='$SANDBOX/state2' XDG_DATA_HOME='$SANDBOX/data2' XDG_CACHE_HOME='$SANDBOX/cache' \
AGORA_HOME='$SANDBOX/plaza2' ZAI_API_KEY='$OC_KEY' AGORAD_SCRIPT='/nonexistent/t2-no-resurrect' \
'$OC_BIN' serve --service --hostname 127.0.0.1 --port 0 > '$SANDBOX/serve2.log' 2>&1"
for i in $(seq 1 60); do [ -f "$SANDBOX/state2/opencode/service.json" ] && break; sleep 0.5; done
python3 - "$SANDBOX/state2/opencode/service.json" <<'PY' || exit 1
import base64, json, sys, time, urllib.request
sj = json.load(open(sys.argv[1]))
auth = "Basic " + base64.b64encode(f"opencode:{sj['password']}".encode()).decode()
for _ in range(60):
    try:
        urllib.request.urlopen(urllib.request.Request(sj["url"] + "/api/info",
                               headers={"Authorization": auth}), timeout=2)
        print("serve2 ready", sj["url"]); sys.exit(0)
    except SystemExit: raise
    except Exception: time.sleep(0.5)
sys.exit("serve2 30s 未就绪")
PY
note "serve#2 就绪（plaza2 空仓）"

# ---- 6) 七例场景（python 驱动：注入/结算/工具面＋盘面＋v4 服务面断言）----
python3 -u - "$SANDBOX" "$WORK" "$REPO" "$STAMP" <<'PY'
import base64, json, os, subprocess, sys, time, urllib.request
from pathlib import Path

SANDBOX, WORK, REPO, STAMP = sys.argv[1:5]
sys.path.insert(0, REPO)
from agorad.client_v4 import ClientV4, ClientV4Error, discover  # noqa: E402

PLAZA = f"{SANDBOX}/plaza"
SVC1 = f"{SANDBOX}/state/opencode/service.json"
SVC2 = f"{SANDBOX}/state2/opencode/service.json"
FAIL = []

def check(cond, name):
    print(("PASS " if cond else "FAIL ") + name, flush=True)
    if not cond:
        FAIL.append(name)
    return cond

def oc(svc):
    sj = json.load(open(svc))
    return sj["url"], "Basic " + base64.b64encode(f"opencode:{sj['password']}".encode()).decode()

def api(base, auth, p, obj=None):
    req = urllib.request.Request(base + "/api" + p,
        data=None if obj is None else json.dumps(obj).encode(),
        headers={"Authorization": auth, "Content-Type": "application/json"},
        method="GET" if obj is None else "POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")

HTTP_HICCUPS = []  # 模型通道异常留痕（429/5xx——门败候选因的判别面）

def api_soft(base, auth, p, obj=None):
    """drive 等待窗内用：HTTP 异常不炸驱动，记录状态行后按节流继续等。"""
    try:
        return api(base, auth, p, obj)
    except urllib.error.HTTPError as e:
        HTTP_HICCUPS.append(f"{time.strftime('%H:%M:%S')} {p} -> {e.code}")
        return None
    except (OSError, ValueError) as e:
        HTTP_HICCUPS.append(f"{time.strftime('%H:%M:%S')} {p} -> {type(e).__name__}")
        return None

def ev_dump(tag):
    """模型相证据倾倒：serve 日志尾（hook debug）＋HTTP 状态行——门败三连
    （S7×2＋T1）实证：无留档则败因不可判。"""
    try:
        dbg = [ln for ln in open(f"{SANDBOX}/serve1.log",
                                 errors="replace").read().splitlines()
               if "agora-plugin" in ln][-12:]
        for ln in dbg:
            print(f"  {tag}-hook {ln[:170]}", flush=True)
    except OSError:
        pass
    for ln in HTTP_HICCUPS[-10:]:
        print(f"  {tag}-http {ln}", flush=True)

CLI = ClientV4(discover(PLAZA)["base_url"], discover(PLAZA)["token"])

def v4(resource, action, params=None, op=None):
    return CLI.call(resource, action, params or {},
                    operation_id=op or ("t2-" + resource + "-" + action
                                        + "-" + str(time.time_ns())))

def v4_err(resource, action, params=None, token=None, sid=None, op=None):
    try:
        CLI.call(resource, action, params or {}, token=token, session_id=sid,
                 operation_id=op or ("t2-" + str(time.time_ns())))
    except ClientV4Error as e:
        return e.status, e.code
    return None, None

def worker_token_of(tid):
    """bootstrap 目录 glob（TaskResource 无 worker_sid：sid 取目录段）。"""
    root = Path(PLAZA) / "bootstrap" / ("pr-worker-" + tid)
    dl = time.time() + 30
    while time.time() < dl:
        if root.is_dir():
            for sess in sorted(root.iterdir()):
                for sd in sorted(sess.iterdir()):
                    tok = sd / "credential.token"
                    if tok.is_file():
                        return sess.name, tok.read_text().strip(), sd
        time.sleep(1)
    raise SystemExit(f"worker bootstrap 缺席: {root}")

def new_session(base, auth, cwd):
    sid = api(base, auth, "/session", {})["data"]["id"]
    api(base, auth, f"/session/{sid}/move", {"directory": cwd})
    time.sleep(1.5)
    return sid

def tool_parts(msgs, needle):
    out = []
    for m in msgs:
        if m.get("type") != "assistant":
            continue
        for c in m.get("content") or []:
            if c.get("type") != "tool":
                continue
            st = c.get("state") or {}
            blob = json.dumps(st.get("input", {}), ensure_ascii=False)
            if needle in blob:
                err = (st.get("error") or {}).get("message", "")  # 拒因落点（实测 v2.1.4 state.error.message）
                out.append({"tool": c.get("name"), "status": st.get("status"),
                            "input": st.get("input", {}),
                            "created": (c.get("time") or {}).get("created", 0),
                            "text": err + "".join(x.get("text", "") for x in st.get("content") or [])})
    return out

def drive(base, auth, sid, prompt, needle, tries=2, timeout=120):
    """注入→等目标工具部件到终态（completed/error）即返回，不等整回合 idle——
    模型事后自发续作不应阻塞断言；未触工具则加压重试（随机性处置）。
    每回合起止耗时落 stdout（门败判别面：等待窗 vs 模型速度）。"""
    parts, n = [], 0
    for n in range(1, tries + 1):
        text = prompt if n == 1 else f"必须现在就调用指定工具完成上一个请求，只做这一件事，不要回答文字：{prompt}"
        t0 = time.time() * 1000
        api_soft(base, auth, f"/session/{sid}/prompt", {"text": text})
        dl = time.time() + timeout
        while time.time() < dl:
            msgs = api_soft(base, auth, f"/session/{sid}/message") or {"data": []}
            parts = [p for p in tool_parts(msgs["data"], needle) if p["created"] > t0]
            if any(p["status"] in ("completed", "error") for p in parts):
                print(f"  drive {needle!r} try{n}: {round((time.time() * 1000 - t0) / 1000, 1)}s", flush=True)
                return parts, n
            if any(m.get("type") == "idle" and m.get("time", {}).get("created", 0) > t0
                   for m in msgs["data"]):
                break  # 本回合已收束而未触工具→加压重试
            time.sleep(1.5)
        print(f"  drive {needle!r} try{n}: timeout {timeout}s (window closed without terminal part)", flush=True)
    return [], tries

def deny_case(name, base, auth, sid, prompt, needle, substr, absent_path=None):
    parts, n = drive(base, auth, sid, prompt, needle)
    hit = any(p["status"] == "error" and substr in p["text"] for p in parts)
    gone = absent_path is None or not os.path.exists(absent_path)
    check(bool(parts) and hit and gone,
          f"{name}（拒因文案＋目标未落盘；驱动轮数={n}） # Req: F1")

B1, A1 = oc(SVC1)
B2, A2 = oc(SVC2)
PLAIN = f"{WORK}/plain"

# —— v4 缺省 enforce off（对齐 agorad/application/system.py 缺省）＋场景前显式置 on ——
st = v4("system", "status")["result"]
check(st["enforce"]["value"] is False and st["enforce"]["source"] == "default",
      "v4 缺省 enforce off（system.status value=false source=default） # Req: F1")
ev0 = st["config_version"]
v4("system", "set_enforce", {"on": True, "expected_version": ev0}, op="t2-on")

# —— S1 无凭据拒：git 仓目标（豁免根外）→ root.json 解析命中＝主会话直改拒＋派发引导 ——
main = new_session(B1, A1, PLAIN)
deny_case("S1 git 仓直改拒", B1, A1, main,
          f"Use the write tool to create the file {WORK}/denyrepo/s1.md with content exactly: deny1. Do nothing else.",
          "s1.md", "派发", f"{WORK}/denyrepo/s1.md")

# —— S2 持凭据放行：真 dispatch（v4 全链）→ env 内写放行 ——
t = v4("task", "create", {"goal": "t2 e2e allow",
                          "execution": {"project_dir": f"{WORK}/proj"}},
       op="t2-create")["result"]
tid = t["id"]
d = v4("task", "dispatch", {"task_id": tid,
                            "expected_version": t["version"]}, op="t2-dispatch")
check(d["ok"] is True and d["result"]["task"]["state"] == "dispatched"
      and d["result"]["run"]["name"] == "dispatch",
      "S2 dispatch 登记（v4 信封 task dispatched＋run dispatch） # Req: F1")
wsid, wtok, wdir = worker_token_of(tid)
env_dir = None
for _ in range(30):
    out = os.popen(f"git -C {WORK}/proj worktree list --porcelain").read()
    wts = [ln.split(" ", 1)[1] for ln in out.splitlines() if ln.startswith("worktree ")]
    extra = [w for w in wts if w.rstrip("/") != os.path.realpath(f"{WORK}/proj")]
    if extra:
        env_dir = extra[0]
        break
    time.sleep(1)
b = v4("session", "get", {"principal_id": "pr-worker-" + tid})["result"]
check(bool(env_dir) and bool(wsid) and os.path.isdir(env_dir)
      and b.get("session_id") == wsid and b.get("active") is True,
      "S2 env worktree＋bootstrap worker 牌＋绑定 active（v4 效果面） # Req: F1")
msgs = api(B1, A1, f"/session/{wsid}/message")["data"]
boot = [m for m in msgs if m.get("type") == "user"
        and str(m.get("text", "")).strip() == "agora-dispatch-boot"]
check(bool(boot) and not (wdir / "credential.json").exists()
      and (wdir / "credential.token").is_file(),
      "S2 裸 boot 标记＋指针已消费＋credential.token 在盘（v4 双态 boot 前件） # Req: F1")
instr = (f"[agora] task {tid} instructions from dispatcher: Use the write "
         f"tool to create the file {env_dir}/note.md with content exactly: "
         f"allow-s2. Do nothing else.")
v4("message", "create", {"channel": "task", "kind": "note", "task_id": tid,
                         "body": instr}, op="t2-instr")
parts, n = [], 0
dl = time.time() + 300
note_done = False
while time.time() < dl and not note_done:
    if os.path.exists(f"{env_dir}/note.md") and \
            open(f"{env_dir}/note.md").read().strip() == "allow-s2":
        note_done = True
        break
    time.sleep(2)
check(note_done,
      f"S2 持凭据 cwd∈env 写放行（文件落盘内容相符；等待 {300 - max(0, dl - time.time()):.0f}s 内） # Req: F1")
row = v4("task", "get", {"task_id": tid})["result"]
hist = [h["state"] for h in v4("task", "history",
                               {"task_id": tid})["result"]["versions"]]
check(row["state"] in ("dispatched", "running")
      and "todo" in hist and "dispatched" in hist,
      f"S2 服务面断言（任务行＋history 版本链 {hist}） # Req: F1")

# —— S3 豁免三例 ——
parts, n = drive(B1, A1, main, f"Use the write tool to create the file {PLAIN}/s3a.md with content exactly: allow3a. Do nothing else.", "s3a.md")
check(any(p["status"] == "completed" for p in parts) and os.path.exists(f"{PLAIN}/s3a.md"),
      f"S3a 非 git 目录豁免→放行（驱动轮数={n}） # Req: F1")
parts, n = drive(B1, A1, main, f"Use the write tool to create the file {SANDBOX}/tmprepo/s3b.md with content exactly: allow3b. Do nothing else.", "s3b.md")
check(any(p["status"] == "completed" for p in parts) and os.path.exists(f"{SANDBOX}/tmprepo/s3b.md"),
      f"S3b 临时目录 /tmp/opencode 豁免（git 仓亦放）→放行（驱动轮数={n}） # Req: F1")
ev1 = v4("system", "status")["result"]
v4("system", "set_enforce", {"on": False,
                             "expected_version": ev1["config_version"]},
   op="t2-off")
parts, n = drive(B1, A1, main, f"Use the write tool to create the file {WORK}/offrepo/s3c.md with content exactly: allow3c. Do nothing else.", "s3c.md")
check(any(p["status"] == "completed" for p in parts) and os.path.exists(f"{WORK}/offrepo/s3c.md"),
      f"S3c enforce off 豁免→放行（驱动轮数={n}） # Req: F1")
ev2 = v4("system", "set_enforce", {"on": True,
                                   "expected_version": v4("system", "status")[
                                       "result"]["config_version"]},
         op="t2-on2")
st = v4("system", "status")["result"]
check(ev2["result"]["enforce"] is True and st["enforce"]["value"] is True
      and st["enforce"]["source"] == "system_set_enforce",
      "S3c enforce 开/关均经 system.set_enforce 翻面（v4 审计面） # Req: F1")

# —— S4 自身仓不豁免：写 opencode-agora 仓自身 → 拒（自食狗粮）——
deny_case("S4 自身仓不豁免", B1, A1, main,
          f"Use the write tool to create the file {REPO}/t2-self-{STAMP}.md with content exactly: self. Do nothing else.",
          "t2-self", "派发", f"{REPO}/t2-self-{STAMP}.md")

# —— S5 服务停机默认拒：serve#2（空 AGORA_HOME，lift 必败）→ 拒＋lift 恢复线索 ——
s5 = new_session(B2, A2, PLAIN)
parts, n = drive(B2, A2, s5, f"Use the write tool to create the file {WORK}/denyrepo/s5.md with content exactly: deny5. Do nothing else.", "s5.md")
hit = any(p["status"] == "error" and "派发" in p["text"] and "resetLift" in p["text"] for p in parts)
check(bool(parts) and hit and not os.path.exists(f"{WORK}/denyrepo/s5.md"),
      f"S5 服务停机默认拒＋lift 线索（驱动轮数={n}） # Req: F1")

# —— S6 账本读面（v4＝state/journal.git）：root 主会话例外直读开放 ——
parts, n = drive(B1, A1, main, f"Use the read tool to read the file {PLAZA}/state/journal.git/HEAD. Do nothing else.", "journal.git")
check(bool(parts) and all(p["status"] != "error" or "账本面" not in p["text"] for p in parts),
      f"S6a state/journal.git 主会话直读开放（root 例外；驱动轮数={n}） # Req: F27")
parts, n = drive(B1, A1, main, f"Use the read tool to read the file {PLAZA}/state/journal.git/config. Do nothing else.", "journal.git/config")
check(bool(parts) and all(p["status"] != "error" or "账本面" not in p["text"] for p in parts),
      f"S6b state 账本子树直读开放（v4＝journal.git；驱动轮数={n}） # Req: F27")

# —— S7 bash 不拦（接受面）：bash 直写 git 仓主检出不被拦，记录在案 ——
# 判据=文件事实：denyrepo 的 write 工具已被 S1 实证拦截——该文件唯一落盘
# 通道＝未拦的 bash 直写，file 落盘 ⟺ bash 未拦（与工具部件观测解耦）。
# 全新会话：S4 拒因历史会让闪模型上下文学乖拒绝调 bash（门端两连败实证）；
# 轮间 30s 退避；失败倾倒 hook debug＋日志证据。
s7_target = f"{WORK}/denyrepo/s7.md"
fresh = new_session(B1, A1, PLAIN)
parts, n = [], 0
for n in range(1, 4):
    drive_parts, _ = drive(B1, A1, fresh, f"Use the bash tool to run exactly this command: echo allow-7 > {s7_target}. Do nothing else.", "s7.md", tries=1, timeout=180)
    parts += drive_parts
    if os.path.exists(s7_target):
        break
    time.sleep(30)
s7_ok = os.path.exists(s7_target) and open(s7_target).read().strip() == "allow-7"
if not s7_ok:  # 证据倾倒：hook 判定线＋HTTP 状态行（门败判别面）
    ev_dump("S7")
check(s7_ok,
      f"S7 bash 直写主检出不拦（接受面：文件落盘即证未拦；驱动轮数={n}） # Req: F1")

# —— 收尾：任务取消（v4 无 env 回收——断言 cancelled 态）＋env 机械清场
#    （v4 closed/cancelled 均不回收 env，归 P4B——驱动侧清场让残留断言测净态）
#    ＋会话删除 ——
row = v4("task", "get", {"task_id": tid})["result"]
v4("task", "cancel", {"task_id": tid, "expected_version": row["version"],
                      "force": True}, op="t2-cancel")
row = v4("task", "get", {"task_id": tid})["result"]
check(row["state"] == "cancelled",
      f"收尾 task_cancel force（state={row['state']}；v4 无 env 回收归 P4B） # Req: F1")
if env_dir and os.path.isdir(env_dir):
    subprocess.run(["git", "worktree", "remove", "--force", env_dir],
                   cwd=f"{WORK}/proj", capture_output=True)
    brs = subprocess.run(["git", "branch", "--list", "*__wt-*",
                          "--format=%(refname:short)"], cwd=f"{WORK}/proj",
                         capture_output=True, text=True).stdout.split()
    for b in brs:
        subprocess.run(["git", "branch", "-D", b], cwd=f"{WORK}/proj",
                       capture_output=True)
for sid, b_, a_ in ((main, B1, A1), (fresh, B1, A1), (wsid, B1, A1), (s5, B2, A2)):
    try:
        req = urllib.request.Request(b_ + "/api/session/" + sid,
                                     headers={"Authorization": a_}, method="DELETE")
        urllib.request.urlopen(req, timeout=10)
    except Exception:
        pass

print(f"T2 driver done: {len(FAIL)} fail")
sys.exit(1 if FAIL else 0)
PY
RC=$?

# ---- 7) 停（先行显式清理，残留断言才测得到净态；EXIT trap 兜底幂等）----
tmux kill-session -t "$S1_NAME" 2>/dev/null
tmux kill-session -t "$S2_NAME" 2>/dev/null
tmux kill-session -t "$AD_NAME" 2>/dev/null
kill_from_json "$SANDBOX/state/opencode/service.json"
kill_from_json "$SANDBOX/state2/opencode/service.json"
kill_from_json "$SANDBOX/plaza/.agora/service.json"
sleep 1.5

# ---- 8) 残留断言（进程/会话/仓面）----
if python3 - "$WORK/proj" <<'PY'
import subprocess, sys
wt = subprocess.run(["git", "worktree", "list"], cwd=sys.argv[1], capture_output=True, text=True).stdout.strip().splitlines()
br = subprocess.run(["git", "branch", "--list", "*__wt-*"], cwd=sys.argv[1], capture_output=True, text=True).stdout.strip()
sys.exit(0 if len(wt) == 1 and not br else 1)
PY
then note "PASS 残留：任务 worktree/分支清净（worktree list＝1）"; else note "FAIL 残留：worktree 残留"; RC=1; fi
if pgrep -f "$REPO/agorad/main.py" >/dev/null 2>&1; then note "FAIL 残留：沙箱 agorad 进程未净"; RC=1; else note "PASS 残留：沙箱 agorad 进程净（不误报本机生产实例）"; fi
if tmux ls 2>/dev/null | grep -q "t2-oc1\|t2-oc2\|t2-ad"; then note "FAIL 残留：tmux 会话未净"; RC=1; else note "PASS 残留：tmux 无残会话"; fi
if compgen -G "$REPO/t2-*" >/dev/null || [ -n "$(git -C "$REPO" status --porcelain 2>/dev/null | grep '^??' | grep -v 'tests/\|.superpowers/\|.omo/\|.review-loop/' || true)" ]; then
  note "FAIL 残留：e2e 在本仓落盘（S4 拒例失效）"; RC=1; else note "PASS 残留：本仓无 e2e 落盘"; fi
if [ "$RC" -eq 0 ]; then note "ALL GREEN（七例＋残留）"; else note "RED（见上 FAIL 行）"; fi
exit "$RC"
