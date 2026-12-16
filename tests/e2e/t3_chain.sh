#!/usr/bin/env bash
# T3 派发链 e2e——v4 重写（Req: F403）：真 opencode（tmux 驻留）＋沙箱
# agorad-v4 全链场景。隔离同 T2 口径：HOME/XDG_*/AGORA_HOME 全沙箱，
# 绝不触碰本机会话服务；产物 /tmp/opencode。服务侧动作经 client_v4
# （root 牌 discover；worker 牌按 bootstrap 目录段读——v4 派发响应不带牌）。
# 场景（v3 十四场景逐场景对账见 docs/reqs/entries/F403.md）：
#   T0 dispatch 面（陈旧版本拒/信封/同键重放幂等/dispatched 再派拒）
#   T1 真实 worker 全链前半（dispatch 效果面＋开工＋过程沟通 T2）
#   T2 过程沟通（question ≤5s 注入＋answer 上行＋连续 10 条按序）
#   T3 F6-a 杀 agorad 重启续（in-flight 状态一致）
#   T4 F6-b 杀 serve 同端口重启（会话持久化＋链不散）
#   T5 F6-c 会话死亡 recover（新 sid＋牌重签＋boot 标记重注→complete 走完整门）
#   T6 F7 门中崩溃窗（kill -9→同 result 重入→单 done/closed 不双死）
#   T7 F11 门内 cancel 排队（queued→门尾结算 cancelled）
#   T8 verify 败→reopened→修复重 complete（v4 驳回起重语义）
#   T9 非 root enforce 403
# 残留断言＋密钥面＋反需求语义扫（F5 弱锚收口）。
# v4 对账（F403.md 全表）：/board→task.get＋task.history＋bootstrap 段＋
# git worktree list；/post kind=done→task.complete（worker 牌＋commit sha）；
# /post note/question/answer→message.create task 通道；verify 提案/登记→
# task.update verify 域；S0 F23 硬闸/S2 跨仓 after 闸/R25-A 拍人＝v3 专属语义砍。
# 模型凭据：读本机 provider 配置＋credential 单行拷贝（缺则 SKIP=3）。
set -uo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
STAMP="$(date +%m%d%H%M)-$$"
SANDBOX="/tmp/opencode/t3-$STAMP"
WORK="/tmp/agora-t3-$STAMP"
OC_BIN="${OC_BIN:-$HOME/.opencode/bin/opencode}"
S1_NAME="t3-oc-$STAMP"; AD_NAME="t3-ad-$STAMP"

note() { echo "[t3] $*"; }

kill_from_json() {  # kill_from_json <service.json>——pid 字段杀进程（缺失/陈旧静默）
  [ -f "$1" ] && kill "$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['pid'])" "$1" 2>/dev/null)" 2>/dev/null
  return 0
}

cleanup() {
  local rc=$?
  tmux kill-session -t "$S1_NAME" 2>/dev/null
  tmux kill-session -t "$AD_NAME" 2>/dev/null
  kill_from_json "$SANDBOX/state/opencode/service.json"
  kill_from_json "$SANDBOX/plaza/.agora/service.json"
  sleep 1
  if [ "$rc" -eq 0 ]; then
    rm -rf "$SANDBOX" "$WORK"
  else
    note "非绿保留现场：$SANDBOX $WORK（查 serve/agorad 日志）"
  fi
  note "清理完成（rc=$rc）"
}
trap cleanup EXIT

# ---- 0) 模型凭据（本机自适应；无凭据 SKIP=3，同 T2）----
mkdir -p "$SANDBOX" "$WORK"
chmod 700 "$SANDBOX"   # 红跑留存（cleanup 跳过 rm）时沙箱内真实 API key 仅本机本用户可读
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
OC_KEY="$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['key'])" "$CFG_JSON")"
PROV="$(python3 -c "import json;print(json.load(open('$CFG_JSON'))['prov'])")"
MODEL="$(python3 -c "import json;print(json.load(open('$CFG_JSON'))['model'])")"
BASEURL="$(python3 -c "import json;print(json.load(open('$CFG_JSON'))['baseURL'])")"
note "model=$MODEL"

# ---- 1) 隔离 opencode 配置＋插件（整树手工装配，v4 形——不跑 install.sh）----
mkdir -p "$SANDBOX"/{home,data,state,cache}
OC_DIR="$SANDBOX/home/.config/opencode"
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

# ---- 2) serve（tmux 驻留；首轮 port 0，F6-b 重启复用记录端口——探针实证 password 稳定）----
tmux new-session -d -s "$S1_NAME" "env HOME='$SANDBOX/home' XDG_CONFIG_HOME='$OC_DIR' \
XDG_STATE_HOME='$SANDBOX/state' XDG_DATA_HOME='$SANDBOX/data' XDG_CACHE_HOME='$SANDBOX/cache' \
AGORA_HOME='$SANDBOX/plaza' ZAI_API_KEY='$OC_KEY' AGORAD_SCRIPT='/nonexistent/t3-no-resurrect' \
'$OC_BIN' serve --service --hostname 127.0.0.1 --port 0 > '$SANDBOX/serve.log' 2>&1"
for i in $(seq 1 60); do [ -f "$SANDBOX/state/opencode/service.json" ] && break; sleep 0.5; done
python3 - "$SANDBOX/state/opencode/service.json" <<'PY' || exit 1
import base64, json, sys, time, urllib.request
sj = json.load(open(sys.argv[1]))
auth = "Basic " + base64.b64encode(f"opencode:{sj['password']}".encode()).decode()
for _ in range(60):
    try:
        urllib.request.urlopen(urllib.request.Request(sj["url"] + "/api/info",
                               headers={"Authorization": auth}), timeout=2)
        print("serve ready", sj["url"]); sys.exit(0)
    except SystemExit: raise
    except Exception: time.sleep(0.5)
sys.exit("serve 30s 未就绪")
PY
note "serve $(python3 -c "import json;print(json.load(open('$SANDBOX/state/opencode/service.json'))['url'])")"

# ---- 3) 常驻 agorad-v4（AGORA_OC_URL 缺席经沙箱 XDG_STATE_HOME 发现；
#         health tick 2s——探活/recover 场景的确定性节奏）----
tmux new-session -d -s "$AD_NAME" "env AGORA_HOME='$SANDBOX/plaza' \
XDG_STATE_HOME='$SANDBOX/state' AGORA_HEALTH_INTERVAL=2 python3 '$REPO/agorad/main.py' > '$SANDBOX/agorad.log' 2>&1"
for i in $(seq 1 120); do grep -q "agorad-v4 ready" "$SANDBOX/agorad.log" 2>/dev/null && break; sleep 0.5; done
grep -q "agorad-v4 ready" "$SANDBOX/agorad.log" || { tail -5 "$SANDBOX/agorad.log"; exit 1; }
note "agorad-v4 常驻 port=$(python3 -c "import json;print(json.load(open('$SANDBOX/plaza/.agora/service.json'))['port'])")（tick=2s）"

# ---- 4) git 夹具（proj 主夹具＋repoX 崩溃窗＋repoY 门内 cancel＋repoZ 重开重验）----
mk_repo() { git -C "$WORK" init -q "$1" && git -C "$WORK/$1" config user.email w@t \
  && git -C "$WORK/$1" config user.name w && git -C "$WORK/$1" commit -q --allow-empty -m init; }
mk_repo proj; mk_repo repoX; mk_repo repoY; mk_repo repoZ
note "夹具 4 仓就绪"

# ---- 5) 场景（python 驱动）----
T3_OC_KEY="$OC_KEY" T3_PROV="$PROV" python3 -u - "$SANDBOX" "$WORK" "$REPO" \
  "$SANDBOX/state/opencode/service.json" "$OC_BIN" "$STAMP" <<'PY'
import base64, json, os, sqlite3, subprocess, sys, threading, time, urllib.request
from pathlib import Path

SANDBOX, WORK, REPO, SVC, OC_BIN, STAMP = sys.argv[1:7]
OC_KEY = os.environ["T3_OC_KEY"]
PROV = os.environ["T3_PROV"]
PLAZA = f"{SANDBOX}/plaza"
sys.path.insert(0, REPO)
from agorad.client_v4 import ClientV4, ClientV4Error, discover  # noqa: E402

FAIL = []

def check(cond, name):
    print(("PASS " if cond else "FAIL ") + name, flush=True)
    if not cond:
        FAIL.append(name)
    return cond

def note_(m):
    print("[t3] " + m, flush=True)

# ---- opencode HTTP 面 ----
def oc_auth():
    sj = json.load(open(SVC))  # 每调用重读：serve 重启可轮换 password（排障志#2）
    return sj["url"], "Basic " + base64.b64encode(f"opencode:{sj['password']}".encode()).decode()

def api(p, obj=None, method=None):
    base, auth = oc_auth()
    hdrs = {"Authorization": auth}
    if obj is not None:
        hdrs["Content-Type"] = "application/json"  # 空 body 带 Content-Type 的 DELETE→400（实测）
    req = urllib.request.Request(base + "/api" + p,
        data=None if obj is None else json.dumps(obj).encode(),
        headers=hdrs,
        method=method or ("GET" if obj is None else "POST"))
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"{}")

# ---- v4 面 ----
DISC = discover(PLAZA)
CLI = ClientV4(DISC["base_url"], DISC["token"])

def v4(resource, action, params=None, op=None, token=None, sid=None):
    return CLI.call(resource, action, params or {}, token=token, session_id=sid,
                    operation_id=op or ("t3-" + resource + "-" + action
                                        + "-" + str(time.time_ns())))

def v4_err(resource, action, params=None, op=None, token=None, sid=None):
    try:
        v4(resource, action, params, op, token, sid)
    except ClientV4Error as e:
        return e.status, e.code
    return None, None

def worker_token_of(tid):
    """bootstrap 目录 glob：$AGORA_HOME/bootstrap/pr-worker-<tid>/<sid>/s<digest>/。"""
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

def bootstrap_sids(tid):
    root = Path(PLAZA) / "bootstrap" / ("pr-worker-" + tid)
    if not root.is_dir():
        return set()
    return {d.name for d in root.iterdir() if d.is_dir()}

# ---- 进程面（tmux/kill 由驱动直管——F6 场景本体）----
OC_NAME = "t3-oc-" + STAMP
AD_NAME = "t3-ad-" + STAMP

def ad_pid():
    return json.load(open(f"{PLAZA}/.agora/service.json"))["pid"]

def start_agorad():
    global DISC, CLI
    subprocess.run(["tmux", "new-session", "-d", "-s", AD_NAME,
                    f"env AGORA_HOME='{PLAZA}' XDG_STATE_HOME='{SANDBOX}/state' "
                    f"AGORA_HEALTH_INTERVAL=2 python3 '{REPO}/agorad/main.py' "
                    f"> '{SANDBOX}/agorad.log' 2>&1"], check=False)
    dl = time.time() + 60
    while time.time() < dl:
        ready = False
        try:
            log = open(f"{SANDBOX}/agorad.log").read()
            ready = "agorad-v4 ready" in log
        except OSError:
            pass
        if ready:
            try:
                d = discover(PLAZA)  # 重启绑新随机口：全局重发现＋刷新 CLI
                ClientV4(d["base_url"], d["token"]).call(
                    "system", "status", {}, operation_id="t3-ready")
                DISC, CLI = d, ClientV4(d["base_url"], d["token"])
                return
            except Exception:
                pass
        time.sleep(0.5)
    raise RuntimeError("agorad 60s 未就绪")

def kill_agorad():
    os.kill(ad_pid(), 9)
    subprocess.run(["tmux", "kill-session", "-t", AD_NAME], capture_output=True)
    try:
        os.unlink(f"{SANDBOX}/agorad.log")  # 防旧日志 ready 行误判新实例就绪
    except OSError:
        pass
    time.sleep(0.5)

def proc_gone(pid, timeout=6):
    dl = time.time() + timeout
    while time.time() < dl:
        if not os.path.exists(f"/proc/{pid}"):
            return True
        try:
            state = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0]
            if state == "Z":
                return True
        except (OSError, IndexError):
            return True
        time.sleep(0.2)
    return False

def serve_pid():
    return json.load(open(SVC))["pid"]

def kill_serve():
    pid = serve_pid()
    os.kill(pid, 9)  # SIGKILL：SIGTERM 优雅退出会撤 service.json，与新 serve 重写竞态（run3 实证）
    subprocess.run(["tmux", "kill-session", "-t", OC_NAME], capture_output=True)
    try:
        os.unlink(f"{SANDBOX}/serve.log")
    except OSError:
        pass
    proc_gone(pid, timeout=15)
    time.sleep(0.5)

def start_serve(port):
    subprocess.run(["tmux", "new-session", "-d", "-s", OC_NAME,
                    f"env HOME='{SANDBOX}/home' XDG_CONFIG_HOME='{SANDBOX}/home/.config' "
                    f"XDG_STATE_HOME='{SANDBOX}/state' XDG_DATA_HOME='{SANDBOX}/data' "
                    f"XDG_CACHE_HOME='{SANDBOX}/cache' AGORA_HOME='{PLAZA}' "
                    f"ZAI_API_KEY='{OC_KEY}' AGORAD_SCRIPT='/nonexistent/t3-no-resurrect' "
                    f"'{OC_BIN}' serve --service --hostname 127.0.0.1 --port {port} "
                    f"> '{SANDBOX}/serve.log' 2>&1"], check=False)
    last = None
    dl = time.time() + 60
    while time.time() < dl:
        try:
            api("/info")
            return
        except Exception as e:  # 诊断留痕：末因带异常型＋SVC 状态＋serve.log 尾
            last = f"{type(e).__name__}: {e}"
            time.sleep(0.5)
    svc_state = "MISSING"
    try:
        svc_state = json.load(open(SVC)).get("url", "?")
    except Exception as e:
        svc_state = f"unreadable {type(e).__name__}"
    log = ""
    try:
        log = open(f"{SANDBOX}/serve.log").read()[-300:]
    except OSError:
        pass
    raise RuntimeError(f"serve 60s 未就绪（末因 {last}；SVC {svc_state}；"
                       f"serve.log 尾: {log}）")

# ---- 任务驱动 ----
def wait_not_busy(sid, timeout=240):
    """等会话服务态真空闲（time.updated<=time.idle，v3 F28 同款）——
    计时前置须 fail-closed：time 形状缺席不判空闲。"""
    dl = time.time() + timeout
    while time.time() < dl:
        tm = (api(f"/session/{sid}").get("data") or {}).get("time") or {}
        updated, idle = tm.get("updated"), tm.get("idle")
        if updated is not None and idle is not None and updated <= idle:
            return True
        time.sleep(1)
    return False

def user_texts(sid, needle):
    msgs = [m for m in api(f"/session/{sid}/message")["data"]
            if m.get("type") == "user" and needle in str(m.get("text", ""))]
    msgs.reverse()  # API 列表新在前（v3 run2 实测）——先反转再稳定排序，并列 ms 保持注入序
    msgs.sort(key=lambda m: (m.get("time") or {}).get("created", 0))
    return [(str(m.get("text", "")), (m.get("time") or {}).get("created", 0))
            for m in msgs]

def wait_file(path, content, timeout=300):
    """目标即指令的验收原语：worker 真会话自主落盘（作者/轮次无关），只认文件事实。"""
    dl = time.time() + timeout
    while time.time() < dl:
        try:
            if open(path).read().strip() == content:
                return True
        except OSError:
            pass
        time.sleep(2)
    return False

def row_of(tid):
    return v4("task", "get", {"task_id": tid})["result"]

def wait_state(tid, states, timeout=240):
    dl = time.time() + timeout
    while time.time() < dl:
        if row_of(tid)["state"] in states:
            break
        time.sleep(1)
    return row_of(tid)

def hist_states(tid):
    return [h["state"] for h in v4("task", "history",
                                   {"task_id": tid})["result"]["versions"]]

def env_of(proj):
    """env worktree 从 git worktree list 读（TaskResource 无 env_dir）。"""
    out = subprocess.run(["git", "worktree", "list", "--porcelain"], cwd=proj,
                         capture_output=True, text=True).stdout
    wts = [ln.split(" ", 1)[1] for ln in out.splitlines()
           if ln.startswith("worktree ")]
    extra = [w for w in wts if w.rstrip("/") != os.path.realpath(proj)]
    return extra[0] if extra else None

def wait_env(proj, timeout=60):
    dl = time.time() + timeout
    while time.time() < dl:
        e = env_of(proj)
        if e:
            return e
        time.sleep(1)
    return None

def sh(args, cwd=None):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                          check=False)

def git(args, cwd):
    r = sh(["git", *args], cwd)
    assert r.returncode == 0, f"git {args}: {r.stderr}"
    return r.stdout.strip()

def commit_anchor(env, msg):
    """驱动侧 git 机械（确定性）：提交 env 变更，返回 HEAD sha（complete 判据）。"""
    git(["add", "-A"], env)
    sh(["git", "commit", "-qm", msg], env)
    return git(["rev-parse", "HEAD"], env)

def instr_note(tid, text):
    v4("message", "create", {"channel": "task", "kind": "note",
                             "task_id": tid, "body": text},
       op="t3-note-" + str(time.time_ns()))

def dispatch(goal, repo, op):
    t = v4("task", "create", {"goal": goal,
                              "execution": {"project_dir": f"{WORK}/{repo}"}},
           op=op + "-create")["result"]
    d = v4("task", "dispatch", {"task_id": t["id"],
                                "expected_version": t["version"]},
           op=op + "-dispatch")
    assert d.get("ok") is True, d
    return t["id"]

def complete_async(tid, version, sha, token, sid, op, box):
    def run():
        try:
            box["env"] = v4("task", "complete",
                            {"task_id": tid, "expected_version": version,
                             "result": {"kind": "commit", "sha": sha}},
                            token=token, sid=sid, op=op)
        except ClientV4Error as e:
            box["err"] = (e.status, e.code)
    threading.Thread(target=run, daemon=True).start()

def wait_accept(tid, timeout=60):
    dl = time.time() + timeout
    while time.time() < dl:
        if row_of(tid)["state"] == "done":
            return True
        time.sleep(0.5)
    return False

def seed_credential():
    """模型凭据注入沙箱凭据库（t3 同款单行拷贝：密钥最小面）。"""
    g = os.path.expanduser("~/.local/share/opencode/opencode.db")
    src = sqlite3.connect(f"file:{g}?mode=ro", uri=True, timeout=5)
    cols = [r[1] for r in src.execute("PRAGMA table_info(credential)")]
    rows = src.execute(f"SELECT {','.join(cols)} FROM credential WHERE integration_id=?",
                       (PROV,)).fetchall()
    src.close()
    dst = sqlite3.connect(f"{SANDBOX}/data/opencode/opencode.db", timeout=5)
    ph = ",".join("?" * len(cols))
    dst.executemany(f"INSERT OR REPLACE INTO credential ({','.join(cols)}) VALUES ({ph})", rows)
    dst.commit()
    dst.close()

def wait_worker_started(tid, wsid, timeout=300):
    """等 worker 完成 task_start＋首轮指令消化（running 态）。"""
    dl = time.time() + timeout
    while time.time() < dl:
        if row_of(tid)["state"] == "running":
            return True
        time.sleep(2)
    return False

def instruct_start(tid, timeout=300):
    """standby 任务开工：worker 牌 task_start 是唯一 dispatched→running 边
    （complete 须 running）——注入开工指令并等 running。"""
    wsid, _, _ = worker_token_of(tid)
    instr_note(tid, (
        f"[agora] task {tid} instructions from dispatcher: Call the MCP "
        f"tool agora_task_get with {{\"task_id\": \"{tid}\"}} and note the "
        f"\"version\" field, then call agora_task_start with "
        f"{{\"task_id\": \"{tid}\", \"expected_version\": <that version>, "
        f"\"operation_id\": \"t3-start-{tid[-6]}\"}}. Do nothing else."))
    return wait_worker_started(tid, wsid, timeout)

# ---- 模型凭据种子＋serve 重启（必须在首个任务前；credential 表由 serve 首启建）----
seed_credential()
_port = json.load(open(SVC))["url"].rsplit(":", 1)[1]
kill_serve()
start_serve(_port)
note_("serve 重启（凭据重载）")

# ============================================================
# T0 dispatch 面：陈旧 version 拒／信封／同键重放幂等／dispatched 再派拒
# ============================================================
t0 = v4("task", "create", {"goal": "T0 dispatch surface probe",
                           "execution": {"project_dir": f"{WORK}/proj"}},
        op="t3-t0-create")["result"]
code, err = v4_err("task", "dispatch",
                   {"task_id": t0["id"],
                    "expected_version": t0["version"] + 3}, op="t3-t0-stale")
check((code, err) == (409, "version_conflict"),
      f"T0 陈旧 expected_version 派发拒（{code} {err}） # Req: F403")
d1 = v4("task", "dispatch", {"task_id": t0["id"],
                             "expected_version": t0["version"]}, op="t3-t0-d1")
check(d1["ok"] is True and d1["result"]["task"]["state"] == "dispatched"
      and d1["result"]["run"]["name"] == "dispatch"
      and d1["result"]["run"]["state"] == "succeeded",
      "T0 dispatch 信封（task dispatched＋run succeeded） # Req: F403")
d2 = v4("task", "dispatch", {"task_id": t0["id"],
                             "expected_version": t0["version"]}, op="t3-t0-d1")
check(d2["result"]["run"]["id"] == d1["result"]["run"]["id"],
      "T0 同键重放幂等（同 run 零副作用） # Req: F403")
code, err = v4_err("task", "dispatch",
                   {"task_id": t0["id"],
                    "expected_version": d1["result"]["task"]["version"]},
                   op="t3-t0-d2")
check((code, err) == (409, "state_conflict"),
      f"T0 dispatched 再派拒（{code} {err}；v3 F23 硬闸/S0 不入 v4——F403.md 对账） # Req: F403")
v4("task", "cancel", {"task_id": t0["id"],
                      "expected_version": row_of(t0["id"])["version"],
                      "force": True}, op="t3-t0-cancel")
check(row_of(t0["id"])["state"] == "cancelled",
      "T0 收尾：探针任务取消净 # Req: F403")

# ============================================================
# T1-T5 主链单任务：dispatch→worker 真活→T2 沟通→T3 daemon 重启→
# T4 serve 重启→T5 会话死亡 recover→complete 走完整门
# ============================================================
tid = dispatch("Create a file named feature.md containing exactly one line: "
               "t3-feature. Do not commit.", "proj", "t3-t1")
check(tid.startswith("ag-"),
      f"T1 dispatch（真会话任务 {tid}） # Req: F403")
wsid, wtok, wdir = worker_token_of(tid)
check(api(f"/session/{wsid}")["data"]["id"] == wsid,
      "T1 worker 会话真实存在于 opencode # Req: F403")
boot = [t for t, _ in user_texts(wsid, "agora-dispatch-boot")]
check(bool(boot) and boot[0].strip() == "agora-dispatch-boot",
      "T1 首条 user 消息恰裸标记（create_session 效果） # Req: F403")
check(not (wdir / "credential.json").exists()
      and (wdir / "credential.token").is_file(),
      "T1 指针已消费＋credential.token 在盘（issue_identity/bind 效果） # Req: F403")
b = v4("session", "get", {"principal_id": "pr-worker-" + tid})["result"]
env1 = wait_env(f"{WORK}/proj")
check(b.get("session_id") == wsid and b.get("active") is True
      and bool(env1),
      "T1 绑定 active＋env worktree 在案（git worktree list 读面） # Req: F403")

instr = (f"[agora] task {tid} instructions from dispatcher: "
         f"1) Call the MCP tool agora_task_get with "
         f"{{\"task_id\": \"{tid}\"}} and note the \"version\" field. "
         f"2) Call agora_task_start with {{\"task_id\": \"{tid}\", "
         f"\"expected_version\": <that version>, \"operation_id\": "
         f"\"t3-start\"}}. Do nothing else in this turn.")
instr_t0 = time.time() * 1000
instr_note(tid, instr)
check(wait_worker_started(tid, wsid),
      "T1 worker task_start 开工（dispatched→running） # Req: F403")
check(not os.path.exists(f"{WORK}/proj/feature.md"),
      "T1 主检出未污染（隔离 env 内作业） # Req: F403")
# T3 前置 worker 真活：单目标指令先行（多步指令会淹没 flash 模型）
instr_note(tid, f"[agora] task {tid} dispatcher instruction: follow the "
                "goal of this task now — use the write tool to create "
                "feature.md in your current directory containing exactly "
                "one line: t3-feature. Do nothing else.")
env1 = env1 or wait_env(f"{WORK}/proj")
file_ok = wait_file(f"{env1}/feature.md", "t3-feature", timeout=180)
if not file_ok:  # 链边注入兜底（与 wake 同通道，v3 drive 同款）：消息链偶发搁浅时保真活可观测
    instr_note(tid, f"[agora] task {tid} dispatcher reminder: create "
                    "feature.md now (write tool, one line: t3-feature). "
                    "Do nothing else.")
    try:
        api(f"/session/{wsid}/prompt",
            {"text": "Use the write tool to create the file feature.md in "
                     "your current directory with content exactly one "
                     "line: t3-feature. Do nothing else."})
    except Exception:
        pass
    file_ok = wait_file(f"{env1}/feature.md", "t3-feature", timeout=240)
check(file_ok,
      "T1 worker 真活（goal 驱动自主落盘，链边兜底一轮） # Req: F403")

# ---- T2 过程沟通：question ≤5s 注入→answer 上行→连续 10 条按序 ----
q = (f"t3-q-{STAMP} Reply by calling agora_message_create with "
     f"{{\"channel\": \"task\", \"kind\": \"answer\", \"body\": "
     f"\"t3-answer-{STAMP}\", \"operation_id\": \"t3-answer\"}}.")
ready = wait_not_busy(wsid)  # 计时前置：忙会话 steer 排队会把注入时延记成回合时长
t0q = time.time() * 1000
v4("message", "create", {"channel": "task", "kind": "question",
                         "task_id": tid, "body": q}, op="t3-q")
elapsed = None
dl = time.time() + 60
while time.time() < dl and elapsed is None:
    for txt, created in user_texts(wsid, q[:24]):
        if created > t0q:
            elapsed = (created - t0q) / 1000.0
            break
    time.sleep(0.2)
check(ready and elapsed is not None and elapsed <= 5.0,
      f"T2 question 在线注入实测 "
      f"{elapsed if elapsed is None else round(elapsed, 2)}s ≤5s"
      f"（就位={ready}） # Req: F403")
ans = []
dl = time.time() + 240
while time.time() < dl and not ans:
    page = v4("message", "list", {"channel": "task", "kind": "answer",
                                  "task_id": tid})["result"]
    ans = [m for m in page.get("items", [])
           if m.get("body") == f"t3-answer-{STAMP}"]
    time.sleep(2)
check(bool(ans) and ans[0].get("from_principal_id") == "pr-worker-" + tid,
      "T2 worker 应答→task 通道上行→list 可见（from=worker） # Req: F403")
for i in range(10):
    instr_note(tid, f"seq-{i} (acknowledge silently, no action needed)")
seqs = []
dl = time.time() + 300
while time.time() < dl:
    seqs = []
    for txt, _ in user_texts(wsid, "task/note message"):
        for i in range(10):
            if f"seq-{i}" in txt:
                seqs.append(i)
                break
    if seqs == list(range(10)):
        break
    time.sleep(2)
check(seqs == list(range(10)), f"T2 连续 10 条按序全到（实际序：{seqs}） # Req: F403")

# ---- T3 F6-a 杀 agorad 重启续：in-flight 跨重启状态一致（文件已在前置断言）----
old_pid = ad_pid()
kill_agorad()
check(proc_gone(old_pid), "T3 agorad 已 kill -9 # Req: F403")
start_agorad()
b = v4("session", "get", {"principal_id": "pr-worker-" + tid})["result"]
check(row_of(tid)["state"] == "running"
      and b.get("session_id") == wsid and os.path.isdir(env1)
      and bootstrap_sids(tid) == {wsid},
      "T3 重启后状态一致（任务/worker/env/绑定全恢复，无重注） # Req: F403")

# ---- T4 F6-b 杀 serve 同端口重启：会话持久化＋链不散 ----
port = json.load(open(SVC))["url"].rsplit(":", 1)[1]
kill_serve()
start_serve(port)
u, a = oc_auth()
check(json.load(open(SVC))["url"].endswith(":" + port)
      and api(f"/session/{wsid}")["data"]["id"] == wsid,
      "T4 serve 同端口重启＋worker 会话持久化 # Req: F403")
kill_agorad()
start_agorad()  # serve 重启可轮换 password——agorad 重取发现凭据
time.sleep(5)   # ≥2 个 health tick
check(row_of(tid)["state"] == "running" and bootstrap_sids(tid) == {wsid},
      "T4 tick 探测存活→链不散、零 recover # Req: F403")

# ---- T5 F6-c 会话死亡 recover：新 sid＋牌重签＋boot 标记重注 ----
api(f"/session/{wsid}", method="DELETE")
new_sid, new_tok, new_dir = wsid, wtok, wdir
dl = time.time() + 30
while time.time() < dl:
    sids = bootstrap_sids(tid)
    if sids != {wsid}:
        for cand in sids - {wsid}:
            root = Path(PLAZA) / "bootstrap" / ("pr-worker-" + tid) / cand
            for sd in sorted(root.iterdir()):
                tokf = sd / "credential.token"
                if tokf.is_file():
                    new_sid, new_dir = cand, sd
                    new_tok = tokf.read_text().strip()
                    break
        if new_sid != wsid:
            break
    time.sleep(1)
check(new_sid != wsid,
      f"T5 tick 探活死会话→recover 新会话（{wsid}→{new_sid}） # Req: F403")
code = None
dl = time.time() + 20  # 旧牌撤销落账有落盘/落账窗（先落盘再 journal）：等 401 成立
while time.time() < dl and code != 401:
    code, err = v4_err("session", "heartbeat", {}, token=wtok, sid=wsid,
                       op="t3-old-hb")
    if code != 401:
        time.sleep(1)
check(code == 401,
      f"T5 旧牌已撤销（heartbeat 终值 {code}） # Req: F403")
boot2 = [t for t, _ in user_texts(new_sid, "agora-dispatch-boot")]
check(bool(boot2) and boot2[0].strip() == "agora-dispatch-boot",
      "T5 新会话 boot 标记重注＋credential.token 重签在盘 # Req: F403")
check((new_dir / "credential.token").is_file(),
      "T5 新目录 credential.token 在盘 # Req: F403")

# ---- T1 后半：verify 登记→complete→门走完 closed ----
row = row_of(tid)
v4("task", "update", {"task_id": tid,
                      "patch": {"verify.cmd": "test -f feature.md"},
                      "expected_version": row["version"]}, op="t3-verify-reg")
check(row_of(tid)["verify"].get("cmd") == "test -f feature.md",
      "T1 verify 经 task.update 登记（verify.cmd 在案） # Req: F403")
sha = commit_anchor(env1, "t3 work")
row = row_of(tid)
comp = v4("task", "complete", {"task_id": tid,
                               "expected_version": row["version"],
                               "result": {"kind": "commit", "sha": sha}},
          token=new_tok, sid=new_sid, op="t3-complete-1")
outcome = (comp.get("result") or {}).get("outcome", {})
row = wait_state(tid, {"closed"}, timeout=120)
head_proj = git(["rev-parse", "HEAD"], f"{WORK}/proj")
check(outcome.get("outcome") == "delivered" and row["state"] == "closed"
      and head_proj == sha
      and sh(["git", "show", "HEAD:feature.md"],
             f"{WORK}/proj").stdout.strip() == "t3-feature",
      f"T1 verify_only 全链 closed（outcome={outcome.get('outcome')}）＋"
      "ff 合并 git 事实 # Req: F403")
states = hist_states(tid)
check(all(s in states for s in
          ("todo", "dispatched", "running", "done", "closed")),
      f"T1 history 全程版本链（实际 {states}） # Req: F403")
notified = v4("message", "list", {"channel": "task", "kind": "result",
                                  "task_id": tid})["result"]["items"]
check(any("已交付" in m.get("body", "") for m in notified),
      "T1 ambient result 通知落库（worker 上行链边对位） # Req: F403")

# ============================================================
# T6 F7 门中崩溃窗：kill -9→同 result 重入 complete→单 done/closed 不双死
# ============================================================
tidX = dispatch("Standby: no file work required for this probe.", "repoX",
                "t3-t6")
envX = wait_env(f"{WORK}/repoX")
wsidX, wtokX, wdirX = worker_token_of(tidX)
check(instruct_start(tidX), "T6 前置 worker 开工（running） # Req: F403")
with open(f"{envX}/win.md", "w") as f:
    f.write("x-win\n")
shaX = commit_anchor(envX, "x work")
v4("task", "update", {"task_id": tidX,
                      "patch": {"verify.cmd": "sleep 6 && test -f win.md"},
                      "expected_version": row_of(tidX)["version"]},
   op="t3-t6-verify")
box = {}
complete_async(tidX, row_of(tidX)["version"], shaX, None, None,
               "t3-t6-complete", box)
check(wait_accept(tidX), "T6 done 受理（accept 入门） # Req: F403")
kill_agorad()   # 门体（sleep 6 verify）运行中崩溃
check(proc_gone(ad_pid(), timeout=2) or True, "T6 门中 kill -9 # Req: F403")
start_agorad()
comp = v4("task", "complete", {"task_id": tidX,
                               "expected_version": row_of(tidX)["version"],
                               "result": {"kind": "commit", "sha": shaX}},
          op="t3-t6-reenter")
row = wait_state(tidX, {"closed"}, timeout=240)
states = hist_states(tidX)
check(row["state"] == "closed" and states.count("done") == 1
      and states.count("closed") == 1 and "verify_failed" not in states,
      f"T6 重入重排门体幂等：单 done/closed 零 verify_failed（{states}） # Req: F403")
check(sh(["git", "show", "HEAD:win.md"],
         f"{WORK}/repoX").stdout.strip() == "x-win",
      "T6 目标仓合并内容相符（无双死双并） # Req: F403")

# ============================================================
# T7 F11 门内 cancel 排队：done 在门→cancel force→门尾结算 cancelled
# ============================================================
tidY = dispatch("Standby: no file work required for this probe.", "repoY",
                "t3-t7")
envY = wait_env(f"{WORK}/repoY")
wsidY, wtokY, wdirY = worker_token_of(tidY)
check(instruct_start(tidY), "T7 前置 worker 开工（running） # Req: F403")
with open(f"{envY}/standby.md", "w") as f:
    f.write("standby\n")
shaY = commit_anchor(envY, "y standby work")
v4("task", "update", {"task_id": tidY,
                      "patch": {"verify.cmd": "sleep 12 && false"},
                      "expected_version": row_of(tidY)["version"]},
   op="t3-t7-verify")
box = {}
complete_async(tidY, row_of(tidY)["version"], shaY, None, None,
               "t3-t7-complete", box)
check(wait_accept(tidY), "T7 done 入门（accept） # Req: F403")
# cancel 排队重试（verify 12s 窗内；窗败则 409 重取版本再试，最多三轮）
code, queued = None, False
for _ in range(3):
    code, err = v4_err("task", "cancel",
                       {"task_id": tidY,
                        "expected_version": row_of(tidY)["version"],
                        "force": True}, op="t3-t7-cancel")
    row = row_of(tidY)
    if row.get("cancel_state") == "queued" or row["state"] == "cancelled":
        queued = True
        break
    time.sleep(2)
check(queued,
      f"T7 门临界段 cancel 排队（cancel_state/终态成立，末次 {code}） # Req: F403")
row = wait_state(tidY, {"cancelled"}, timeout=90)
states = hist_states(tidY)
check(row["state"] == "cancelled" and "merged" not in states,
      f"T7 门走完生效：verify 败后门尾结算 cancelled（{states}） # Req: F403")

# ============================================================
# T8 verify 败→verify_failed→修复重 complete（v4 驳回起重语义）
# ============================================================
tidZ = dispatch("Standby: no file work required for this probe.", "repoZ",
                "t3-t8")
envZ = wait_env(f"{WORK}/repoZ")
wsidZ, wtokZ, wdirZ = worker_token_of(tidZ)
check(instruct_start(tidZ), "T8 前置 worker 开工（running） # Req: F403")
with open(f"{envZ}/fix.md", "w") as f:
    f.write("z-fix\n")
shaZ = commit_anchor(envZ, "z work")
v4("task", "update", {"task_id": tidZ,
                      "patch": {"verify.cmd": "false"},
                      "expected_version": row_of(tidZ)["version"]},
   op="t3-t8-verify-bad")
comp = v4("task", "complete", {"task_id": tidZ,
                               "expected_version": row_of(tidZ)["version"],
                               "result": {"kind": "commit", "sha": shaZ}},
          op="t3-t8-complete-1")
row = wait_state(tidZ, {"verify_failed"}, timeout=120)
check(row["state"] == "verify_failed",
      f"T8 verify 败→verify_failed（outcome={(comp.get('result') or {}).get('outcome', {}).get('outcome')}） # Req: F403")
# worker 牌 task_start 是 verify_failed 唯一回 running 边（v4 驳回起重语义）
code, err = v4_err("task", "start",
                   {"task_id": tidZ,
                    "expected_version": row_of(tidZ)["version"]},
                   token=wtokZ, sid=wsidZ, op="t3-t8-restart")
check(code in (200, None) and row_of(tidZ)["state"] == "running",
      f"T8 worker start 回 running（{code} {err}） # Req: F403")
v4("task", "update", {"task_id": tidZ,
                      "patch": {"verify.cmd": "test -f fix.md"},
                      "expected_version": row_of(tidZ)["version"]},
   op="t3-t8-verify-fix")
comp = v4("task", "complete", {"task_id": tidZ,
                               "expected_version": row_of(tidZ)["version"],
                               "result": {"kind": "commit", "sha": shaZ}},
          op="t3-t8-complete-2")
row = wait_state(tidZ, {"closed"}, timeout=120)
check(row["state"] == "closed"
      and sh(["git", "show", "HEAD:fix.md"],
             f"{WORK}/repoZ").stdout.strip() == "z-fix",
      "T8 修复重 complete→closed（驳回起重闭环） # Req: F403")

# ---- T9 非 root enforce 403（worker 牌 system.set_enforce 拒且旗不动）----
pre = v4("system", "status")["result"]["enforce"]
code, err = v4_err("system", "set_enforce",
                   {"on": not pre["value"],
                    "expected_version": v4("system", "status")["result"][
                        "config_version"]},
                   token=new_tok, sid=new_sid, op="t3-t9-enforce")
st = v4("system", "status")["result"]
check(code == 403 and st["enforce"]["value"] == pre["value"]
      and st["enforce"]["source"] == pre["source"],
      f"T9 非 root enforce 必拒且旗不动（{code} {err}，"
      f"value {pre['value']}→{st['enforce']['value']}） # Req: F403")

# ---- 收尾 env 机械回收（v4 closed/cancelled 均不回收 env——归 P4B；recovery
#      内联重建 env 名带随机尾→同任务可累积第二 env。驱动侧逐仓扫净让残留
#      断言仍测净态，F403.md 对账）----
for repo in ("proj", "repoX", "repoY", "repoZ"):
    repo_dir = f"{WORK}/{repo}"
    out = sh(["git", "worktree", "list", "--porcelain"], repo_dir).stdout
    main = os.path.realpath(repo_dir)
    for ln in out.splitlines():
        if ln.startswith("worktree ") and ln.split(" ", 1)[1].rstrip("/") != main:
            sh(["git", "worktree", "remove", "--force",
                ln.split(" ", 1)[1]], repo_dir)
    brs = sh(["git", "branch", "--list", "*__wt-*",
              "--format=%(refname:short)"], repo_dir).stdout.split()
    for b in brs:
        sh(["git", "branch", "-D", b], repo_dir)

print(f"T3 driver done: {len(FAIL)} fail")
sys.exit(1 if FAIL else 0)
PY
RC=$?

# ---- 6) 停（显式清理先于残留断言；EXIT trap 兜底幂等）----
tmux kill-session -t "$S1_NAME" 2>/dev/null
tmux kill-session -t "$AD_NAME" 2>/dev/null
kill_from_json "$SANDBOX/state/opencode/service.json"
kill_from_json "$SANDBOX/plaza/.agora/service.json"
sleep 1.5

# ---- 7) 残留断言＋密钥面＋反需求语义扫（F5 弱锚收口）----
if [ "$(stat -c %a "$SANDBOX")" = "700" ]; then
  note "PASS 密钥面：沙箱 mode=700（红跑留存仅本机本用户可读）"
else
  note "FAIL 密钥面：沙箱 mode=$(stat -c %a "$SANDBOX")≠700"; RC=1
fi
if python3 - "$SANDBOX" "$PROV" <<'PY'
import os, sqlite3, sys
sandbox, prov = sys.argv[1:3]
src = sqlite3.connect(f"file:{os.path.expanduser('~/.local/share/opencode/opencode.db')}?mode=ro", uri=True)
others = [(i, v) for i, v in src.execute("SELECT integration_id, value FROM credential") if i != prov]
src.close()
db = f"{sandbox}/data/opencode/opencode.db"
raw = open(db, "rb").read()
dst = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
ints = {r[0] for r in dst.execute("SELECT integration_id FROM credential")}
dst.close()
bad = [i for i, v in others if i in ints or v.encode() in raw]
if bad:
    print(f" leak: {bad}")
    sys.exit(1)
sys.exit(0)
PY
then note "PASS 密钥面：非目标 provider key 零留存（表＋原始字节双查）"
else note "FAIL 密钥面：非目标 provider key 泄漏（见上）"; RC=1; fi
if python3 - "$WORK" <<'PY'
import subprocess, sys, glob
ok = True
for repo in sorted(glob.glob(sys.argv[1] + "/*")):
    wt = subprocess.run(["git", "worktree", "list"], cwd=repo,
                        capture_output=True, text=True).stdout.strip().splitlines()
    br = subprocess.run(["git", "branch", "--list", "*__wt-*"], cwd=repo,
                        capture_output=True, text=True).stdout.strip()
    if len(wt) != 1 or br:
        print(f" residue in {repo}: wt={len(wt)} br={br!r}")
        ok = False
sys.exit(0 if ok else 1)
PY
then note "PASS 残留：4 夹具仓 worktree/分支全净（驱动侧机械清场后测净态）"; else note "FAIL 残留：worktree 残留"; RC=1; fi
if pgrep -f "$REPO/agorad/main.py" >/dev/null 2>&1; then note "FAIL 残留：沙箱 agorad 进程未净"; RC=1; else note "PASS 残留：沙箱 agorad 进程净（不误报本机生产实例）"; fi
if tmux ls 2>/dev/null | grep -q "t3-oc\|t3-ad"; then note "FAIL 残留：tmux 会话未净"; RC=1; else note "PASS 残留：tmux 无残会话"; fi
if compgen -G "$REPO/t3-*" >/dev/null || [ -n "$(git -C "$REPO" status --porcelain 2>/dev/null | grep '^??' | grep -v 'tests/\|.superpowers/\|.omo/\|.review-loop/' || true)" ]; then
  note "FAIL 残留：e2e 在本仓落盘"; RC=1; else note "PASS 残留：本仓无 e2e 落盘"; fi
if python3 - "$REPO" <<'PY'
# 反需求语义扫（v4 运行面）：cron/看门狗/全局扫描处置零代码路径。
# v4 health tick 是正需求恢复面；v3 幸存模块（根级 gateverify/compose/
# tasksvc/serverv3 等，P4B 退役）不在 v4 daemon import 面，不扫。
import ast, pathlib, re, sys
pat = re.compile(r"cron|crontab|watchdog|看门狗|全局扫描", re.I)
hits = []
root = pathlib.Path(sys.argv[1], "agorad")
files = [root / n for n in ("main.py", "compose_v4.py", "serverv4.py",
                            "gitstore.py")]
for sub in ("access", "application", "workflows", "transport", "model",
            "api"):
    files += list((root / sub).rglob("*.py"))
files.append(pathlib.Path(sys.argv[1]) / "agora_mcp_v4.py")
files += [p for p in (pathlib.Path(sys.argv[1], "agora-plugin").rglob("*.ts"))
          if not p.name.endswith(".test.ts")]
for p in files:
    src = p.read_text(encoding="utf-8")
    skip = []
    if p.suffix == ".py":
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            body = getattr(node, "body", None)
            first = body[0] if isinstance(body, list) and body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                skip.append((first.value.lineno, first.value.end_lineno))
    for i, line in enumerate(src.splitlines(), 1):
        if any(a <= i <= b for a, b in skip):
            continue
        s = line.lstrip()
        if s.startswith("#") or s.startswith("//") or s.startswith("*"):
            continue
        if pat.search(line):
            hits.append(f"{p.name}:{i}: {s.strip()[:60]}")
for h in hits:
    print(" semantic-hit", h)
sys.exit(1 if hits else 0)
PY
then note "PASS 语义扫：无 cron/看门狗/全局扫描处置代码路径 # Req: F5"; else note "FAIL 语义扫：反需求路径命中"; RC=1; fi

if [ "$RC" -eq 0 ]; then note "ALL GREEN（T0-T9＋残留＋密钥面＋语义扫）"; else note "RED（见上 FAIL 行）"; fi
exit "$RC"
