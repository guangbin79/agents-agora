#!/usr/bin/env python3
"""v4 OpenCode 真服务 contract（Req: F403，P4A-8 出口门）。

自起第二个 opencode serve（HOME/XDG_*/AGORA_HOME 全沙箱隔离，绝不复用
用户实例）＋沙箱 agorad-v4（AGORA_OC_URL 缺席，经沙箱 XDG_STATE_HOME
service.json 发现夹具 serve）；插件按 install.sh 同款整树复制（顶层
*.ts＋core/*.ts，测试件不随装），mcp.agora 注册仓内 agora_mcp_v4.py。
沙箱布局 /tmp/opencode/v4ct-<stamp>/{home,data,state,cache,plaza,work}，
git 夹具仓在 work/ 下（contract 无拒例场景，落在豁免根内无碍；拒例
面归 t2，其目标在豁免根外）。

检查点（不依赖真实 worker 的走 HTTP/MCP 面，仅设一个真实 worker）：
  C0  目录恰好 69 动作＋MCP tools/list 恰 69 工具
  C1  system.status 缺省 enforce.value=false 且 source=default；root
      set_enforce 翻面 source=system_set_enforce；陈旧 version 拒
  C2  task.dispatch 信封（task+run）＋同键重放幂等＋再派 state_conflict
  C3  task.history 版本链（run 链效果以盘面/服务面观测：v4 history 是
      版本快照投影，effect 明细不入该面——F403.md 对账）
  C4  create_session 效果：worker 会话已建，首条 user 消息恰裸标记
  C5  issue_identity＋bind 效果：bootstrap 目录指针已消费、同目录
      credential.token 在盘、绑定 active
  C6  真实 worker：heartbeat 面（worker 牌直调返 principal+last_contact）
      ＋双态 boot 直读 token（插件解析②态是 peer 消息成立前件）＋
      env 内放行写入＋task_start 开工（dispatched→running）
  C7  过程沟通：question 下行注入 worker 会话，answer 上行留库
  C8  verify_only 全链：task.update 登记 verify.cmd→worker 牌 complete→
      gate（env verify→verify_only review→integration→ff 合并）→closed
      ＋主检出 git 事实＋ambient result 消息
  C9  approval：worker create→root reply approve→check 匹配/失配对照→
      execute（非 requester）→executed 后 allowed=false
  C10 peer（worker tag 广播）＋coord（root direct 自身）
  C11 event.report：actor 恒取认证 principal（伪造 actor 键即拒），
      event.list 可见
  C12 MCP 子进程：agora_mcp_v4.py structuredContent 信封＋坏牌错误帧

无 OpenCode 二进制/本机无模型凭据→SKIP exit 3（沿 t2/t3 惯例）。
收尾：删会话、非终态任务 force cancel、杀夹具进程、断言进程净。
用法：python3 tests/e2e/v4_opencode_contract.py
"""
import base64
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO))  # agorad.client_v4（纯 stdlib 客户端）

from agorad.client_v4 import ClientV4, ClientV4Error, discover

STAMP = time.strftime("%m%d%H%M") + "-" + str(os.getpid())
SBX = Path("/tmp/opencode/v4ct-" + STAMP)          # 约束根（B3 豁免域内）
PLAZA = SBX / "plaza"
WORK = SBX / "work"
OC_BIN = os.environ.get("OC_BIN") or str(Path.home() / ".opencode/bin/opencode")
FAILS = []
WORKER_GOAL = ("Create a file named note.md in your current directory "
               "containing exactly one line: v4ct-worker-allow. Do not "
               "commit. Then report via the agora peer channel as "
               "instructed by the dispatcher message.")

note = lambda msg: print("[v4ct] " + msg, flush=True)


def ev_dump(tag):
    """模型相证据倾倒（门败 20261216T185739 实证：worker 会话 DELETE 后
    消息面不可回放——证据须在失败当下落 stdout＋归档入库）。"""
    for p in (SBX / "serve.log", SBX / "agorad.log"):
        try:
            for ln in p.read_text(errors="replace").splitlines()[-15:]:
                print(f"  {tag}-log {p.name}: {ln[:170]}", flush=True)
        except OSError as e:
            print(f"  {tag}-log {p}: unreadable {e}", flush=True)


def check(cond, name):
    print(("PASS " if cond else "FAIL ") + name, flush=True)
    if not cond:
        FAILS.append(name)
    return cond


def die(msg):
    print("[v4ct] FATAL: " + msg, flush=True)
    sys.exit(1)


# ---- OpenCode HTTP 面（basic auth）----

def oc_svc():
    sj = json.loads((SBX / "state/opencode/service.json").read_text())
    auth = "Basic " + base64.b64encode(
        f"opencode:{sj['password']}".encode()).decode()
    return sj["url"], auth


def api(p, obj=None, method=None):
    base, auth = oc_svc()
    req = urllib.request.Request(
        base + "/api" + p,
        data=None if obj is None else json.dumps(obj).encode(),
        headers={"Authorization": auth, "Content-Type": "application/json"},
        method=method or ("GET" if obj is None else "POST"))
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"{}")


def user_msgs(sid, needle=None):
    msgs = [m for m in api(f"/session/{sid}/message")["data"]
            if m.get("type") == "user"
            and (needle is None or needle in str(m.get("text", "")))]
    msgs.sort(key=lambda m: (m.get("time") or {}).get("created", 0))
    return msgs


def wait_file(path, content, timeout=300):
    dl = time.time() + timeout
    while time.time() < dl:
        try:
            if Path(path).read_text().strip() == content:
                return True
        except OSError:
            pass
        time.sleep(2)
    return False


# ---- v4 面（client_v4：错误码也是值）----

def root_client():
    d = discover(str(PLAZA))
    return ClientV4(d["base_url"], d["token"], d["session_id"])


def v4(cli, resource, action, params=None, token=None, sid=None, op=None):
    return cli.call(resource, action, params or {}, token=token,
                    session_id=sid,
                    operation_id=op or ("ct-" + resource + "-" + action
                                        + "-" + str(time.time_ns())))


def v4_err(cli, resource, action, params=None, token=None, sid=None, op=None):
    """负断言面：(status, code)——ClientV4Error 投影。"""
    try:
        v4(cli, resource, action, params, token, sid, op)
    except ClientV4Error as e:
        return e.status, e.code
    return None, None


def worker_token_of(tid):
    """bootstrap 目录 glob（F85 口径：派发响应不带牌，驱动同插件读盘）：
    $AGORA_HOME/bootstrap/pr-worker-<tid>/<sid>/s<digest>/credential.token。
    返回 (sid, token, dir)。"""
    root = PLAZA / "bootstrap" / ("pr-worker-" + tid)
    dl = time.time() + 30
    while time.time() < dl:
        if root.is_dir():
            for sess in sorted(root.iterdir()):
                for sd in sorted(sess.iterdir()):
                    tok = sd / "credential.token"
                    if tok.is_file():
                        return sess.name, tok.read_text().strip(), sd
        time.sleep(1)
    die(f"worker bootstrap 目录缺席: {root}")


def proc_gone(pid, timeout=6):
    dl = time.time() + timeout
    while time.time() < dl:
        if not os.path.exists(f"/proc/{pid}"):
            return True
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(
                ")", 1)[1].split()[0]
            if state == "Z":
                return True
        except (OSError, IndexError):
            return True
        time.sleep(0.2)
    return False


def sh(args, cwd=None):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                          check=False)


def git(args, cwd):
    r = sh(["git", *args], cwd)
    assert r.returncode == 0, f"git {args}: {r.stderr}"
    return r.stdout.strip()


def env_of(proj):
    """env worktree 从 git worktree list 读（TaskResource 无 env_dir）。"""
    out = sh(["git", "worktree", "list", "--porcelain"], proj).stdout
    wts = [ln.split(" ", 1)[1] for ln in out.splitlines()
           if ln.startswith("worktree ")]
    extra = [w for w in wts if w.rstrip("/") != str(Path(proj).resolve())]
    return extra[0] if extra else None


# ---- 夹具装配（install.sh 同款手工形态，不跑 install.sh）----

def host_model():
    """宿主当前模型＋provider baseURL＋凭据单行拷贝源（缺一即 SKIP）。"""
    cfg = json.loads((Path.home() / ".config/opencode/opencode.json")
                     .read_text())
    prov = next((p for p, v in (cfg.get("providers") or {}).items()
                 if (v.get("settings") or {}).get("baseURL")), None)
    model = os.environ.get("AGORA_E2E_MODEL") or cfg.get("model")
    if not prov or not model:
        note("SKIP：宿主 opencode.json 无 provider/model 配置")
        sys.exit(3)
    data_home = os.environ.get("XDG_DATA_HOME",
                               str(Path.home() / ".local/share"))
    try:
        db = sqlite3.connect(f"file:{data_home}/opencode/opencode.db?mode=ro",
                             uri=True)
        key = json.loads(db.execute(
            "SELECT value FROM credential WHERE integration_id=?",
            (prov,)).fetchone()[0])["key"]
        db.close()
    except Exception:
        note("SKIP：本机无 opencode 模型凭据（e2e 依赖真模型）")
        sys.exit(3)
    return prov, model, cfg["providers"][prov]["settings"]["baseURL"], key


def seed_credential(prov):
    """模型凭据沙箱库单行拷贝（t3 seed_credential 同款：全列拷、密钥最小面）。"""
    g = Path.home() / ".local/share/opencode/opencode.db"
    src = sqlite3.connect(f"file:{g}?mode=ro", uri=True, timeout=5)
    cols = [r[1] for r in src.execute("PRAGMA table_info(credential)")]
    rows = src.execute(
        f"SELECT {','.join(cols)} FROM credential WHERE integration_id=?",
        (prov,)).fetchall()
    src.close()
    (SBX / "data/opencode").mkdir(parents=True, exist_ok=True)
    dst = sqlite3.connect(str(SBX / "data/opencode/opencode.db"), timeout=5)
    ph = ",".join("?" * len(cols))
    dst.executemany(
        f"INSERT OR REPLACE INTO credential ({','.join(cols)}) "
        f"VALUES ({ph})", rows)
    dst.commit()
    dst.close()


def assemble(prov, model, baseurl):
    for d in ("home", "data", "state", "cache", "work"):
        (SBX / d).mkdir(parents=True, exist_ok=True)
    SBX.chmod(0o700)
    oc_dir = SBX / "home/.config/opencode"
    (oc_dir / "plugins/agora/core").mkdir(parents=True, exist_ok=True)
    src = REPO / "agora-plugin"
    for f in sorted(src.glob("*.ts")) + sorted((src / "core").glob("*.ts")):
        if f.name.endswith(".test.ts"):
            continue
        shutil.copyfile(f, oc_dir / "plugins/agora"
                        / f.relative_to(src))
    cfg = {"$schema": "https://opencode.ai/config.json", "model": model,
           "permissions": [{"action": "*", "resource": "*",
                            "effect": "allow"}],
           "providers": {prov: {"settings": {"baseURL": baseurl}}},
           "mcp": {"agora": {"type": "local",
                             "command": ["python3", str(REPO /
                                                          "agora_mcp_v4.py")],
                             "environment": {"AGORA_HOME": str(PLAZA)}}}}
    (oc_dir / "opencode.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=1))


def tmux(name, cmd):
    subprocess.run(["tmux", "new-session", "-d", "-s", name, cmd],
                   check=True)


def start_serve(key):
    name = "v4ct-oc-" + STAMP
    tmux(name,
         f"env HOME='{SBX}/home' XDG_CONFIG_HOME='{SBX}/home/.config' "
         f"XDG_STATE_HOME='{SBX}/state' XDG_DATA_HOME='{SBX}/data' "
         f"XDG_CACHE_HOME='{SBX}/cache' AGORA_HOME='{PLAZA}' "
         f"ZAI_API_KEY='{key}' AGORAD_SCRIPT='/nonexistent/v4ct-no-resurrect' "
         f"AGORA_HOOK_DEBUG=1 '{OC_BIN}' serve --service "
         f"--hostname 127.0.0.1 --port 0 > '{SBX}/serve.log' 2>&1")
    dl = time.time() + 30
    while time.time() < dl:
        if (SBX / "state/opencode/service.json").is_file():
            try:
                api("/info")
                note("serve ready")
                return name
            except Exception:
                pass
        time.sleep(0.5)
    die("serve 30s 未就绪（serve.log 尾: " +
        (SBX / "serve.log").read_text()[-400:] + "）")


def kill_serve(name):
    try:
        pid = json.loads((SBX / "state/opencode/service.json")
                         .read_text())["pid"]
        os.kill(pid, 9)  # SIGKILL：SIGTERM 优雅退出撤 service.json 与新 serve 重写竞态
        dl = time.time() + 10
        while time.time() < dl and os.path.exists(f"/proc/{pid}"):
            time.sleep(0.2)
    except Exception:
        pass
    kill_tmux(name)
    try:
        os.unlink(SBX / "serve.log")
    except OSError:
        pass
    time.sleep(1)


def start_agorad():
    name = "v4ct-ad-" + STAMP
    # AGORA_OC_URL 缺席：agorad 经沙箱 XDG_STATE_HOME 发现夹具 serve
    # （main.env_config→oc.discover，Req: F380 发现链）
    tmux(name,
         f"env AGORA_HOME='{PLAZA}' XDG_STATE_HOME='{SBX}/state' "
         f"AGORA_HEALTH_INTERVAL=2 python3 '{REPO}/agorad/main.py' "
         f"> '{SBX}/agorad.log' 2>&1")
    dl = time.time() + 60
    log = ""
    while time.time() < dl:
        try:
            log = (SBX / "agorad.log").read_text()
        except OSError:
            pass
        if "agorad-v4 ready port=" in log and "api=4" in log:
            d = discover(str(PLAZA))
            ClientV4(d["base_url"], d["token"]).call(
                "system", "status", {}, operation_id="ct-ready")
            note("agorad-v4 ready")
            return name
        time.sleep(0.5)
    die("agorad 60s 未就绪（agorad.log 尾: " + log[-400:] + "）")


def mcp_rpc(method, params=None):
    """agora_mcp_v4.py 子进程单帧（stdio newline-JSON-RPC）。"""
    p = subprocess.run(
        ["python3", str(REPO / "agora_mcp_v4.py")],
        input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                          "params": params or {}}) + "\n",
        capture_output=True, text=True, timeout=60,
        env=dict(os.environ, AGORA_HOME=str(PLAZA),
                 AGORA_MCP_V4_NO_COLD_START="1"))
    lines = [json.loads(x) for x in p.stdout.strip().splitlines() if x]
    return lines[-1] if lines else {}


def kill_tmux(name):
    subprocess.run(["tmux", "kill-session", "-t", name],
                   capture_output=True)


def cleanup(serve_name, ad_name, tids, sids):
    cli = None
    try:
        cli = root_client()
    except Exception:
        pass
    for tid in tids:
        if cli is None:
            continue
        try:
            row = v4(cli, "task", "get", {"task_id": tid})["result"]
            if row["state"] not in ("cancelled", "closed"):
                v4(cli, "task", "cancel",
                   {"task_id": tid, "expected_version": row["version"],
                    "force": True}, op="ct-cancel-" + tid)
        except Exception:
            pass
    for sid in sids:
        try:
            base, auth = oc_svc()
            req = urllib.request.Request(base + "/api/session/" + sid,
                                         headers={"Authorization": auth},
                                         method="DELETE")
            urllib.request.urlopen(req, timeout=10)
        except Exception:
            pass
    kill_tmux(serve_name)
    kill_tmux(ad_name)
    for p in (SBX / "state/opencode/service.json",
              PLAZA / ".agora/service.json"):
        try:
            os.kill(json.loads(p.read_text())["pid"], 15)
        except Exception:
            pass
    time.sleep(1.5)


def main():
    prov, model, baseurl, key = host_model()
    note("model=" + model)
    assemble(prov, model, baseurl)
    git(["init", "-q", "proj"], WORK)
    (WORK / "proj/a.md").write_text("base\n")
    git(["add", "a.md"], WORK / "proj")
    sh(["git", "-c", "user.email=t@t", "-c", "user.name=t",
        "commit", "-qm", "init"], WORK / "proj")
    proj = str(WORK / "proj")
    serve_name = start_serve(key)
    # credential 表由 serve 首启建 schema（t3 同款）：种子后重启 serve 重载凭据
    seed_credential(prov)
    kill_serve(serve_name)
    serve_name = start_serve(key)
    ad_name = start_agorad()
    cli = root_client()
    root_pid = json.loads((PLAZA / ".agora/root.json").read_text())[
        "principal_id"]
    tids, sids = [], []

    try:
        # ---- C0 目录恰 69 动作＋MCP tools/list 恰 69 ----
        cat = json.loads(urllib.request.urlopen(
            discover(str(PLAZA))["base_url"] + "/api/v4/catalog",
            timeout=10).read())
        check(cat.get("catalog_version") == 69
              and len(cat.get("actions") or []) == 69,
              "C0 catalog 恰 69 动作 # Req: F403")
        tools = mcp_rpc("tools/list").get("result", {}).get("tools", [])
        check(len(tools) == 69
              and "task_dispatch" in {t["name"] for t in tools},
              "C0 MCP tools/list 恰 69 工具（含 task_dispatch） # Req: F403")

        # ---- C1 enforce 缺省 off＋root 翻面＋陈旧版本拒 ----
        st = v4(cli, "system", "status")["result"]
        check(st["enforce"]["value"] is False
              and st["enforce"]["source"] == "default",
              "C1 system.status 缺省 enforce off（value=false source=default）"
              " # Req: F403")
        v = st["config_version"]
        out = v4(cli, "system", "set_enforce",
                 {"on": True, "expected_version": v},
                 op="ct-enforce-on")["result"]
        st = v4(cli, "system", "status")["result"]
        check(out.get("enforce") is True and st["enforce"]["value"] is True
              and st["enforce"]["source"] == "system_set_enforce",
              "C1 root set_enforce 翻面（source=system_set_enforce）"
              " # Req: F403")
        code, err = v4_err(cli, "system", "set_enforce",
                           {"on": False, "expected_version": v},
                           op="ct-enforce-stale")
        check((code, err) == (409, "version_conflict"),
              f"C1 陈旧 expected_version 拒（{code} {err}） # Req: F403")

        # ---- C2-C8 真实 worker 核心任务（verify_only 链载体，问答一轮）----
        t = v4(cli, "task", "create",
               {"goal": WORKER_GOAL, "title": "v4ct core",
                "execution": {"project_dir": proj}},
               op="ct-create-1")["result"]
        tid = t["id"]
        tids.append(tid)
        code, err = v4_err(cli, "task", "dispatch",
                           {"task_id": tid,
                            "expected_version": t["version"] + 5},
                           op="ct-dispatch-stale")
        check((code, err) == (409, "version_conflict"),
              f"C2 陈旧 expected_version 派发拒（{code} {err}） # Req: F403")
        d1 = v4(cli, "task", "dispatch",
                {"task_id": tid, "expected_version": t["version"]},
                op="ct-dispatch-1")
        check(d1.get("ok") is True
              and d1["result"]["task"]["state"] == "dispatched"
              and d1["result"]["run"]["name"] == "dispatch"
              and d1["result"]["run"]["state"] == "succeeded",
              "C2 task.dispatch 信封（task dispatched＋run succeeded）"
              " # Req: F403")
        d2 = v4(cli, "task", "dispatch",
                {"task_id": tid, "expected_version": t["version"]},
                op="ct-dispatch-1")
        check(d2["result"]["run"]["id"] == d1["result"]["run"]["id"],
              "C2 同键重放幂等（同 run 零副作用） # Req: F403")
        code, err = v4_err(cli, "task", "dispatch",
                           {"task_id": tid,
                            "expected_version": d1["result"]["task"][
                                "version"]},
                           op="ct-dispatch-2")
        check((code, err) == (409, "state_conflict"),
              f"C2 dispatched 再派拒（{code} {err}） # Req: F403")
        hist = v4(cli, "task", "history", {"task_id": tid})["result"]
        states = [h["state"] for h in hist["versions"]]
        check(states[:2] == ["todo", "dispatched"],
              f"C3 task.history 版本链头两跳（实际 {states}） # Req: F403")

        # C4/C5 create_session＋issue_identity＋bind 效果盘面/服务面观测
        wsid, wtok, wdir = worker_token_of(tid)
        sids.append(wsid)
        check(api(f"/session/{wsid}")["data"]["id"] == wsid,
              "C4 worker 会话真实存在于 opencode # Req: F403")
        boot = user_msgs(wsid)
        check(bool(boot) and boot[0]["text"] == "agora-dispatch-boot",
              "C4 首条 user 消息恰裸标记 agora-dispatch-boot # Req: F403")
        check(not (wdir / "credential.json").exists()
              and (wdir / "credential.token").is_file(),
              "C5 指针已消费且同目录 credential.token 在盘 # Req: F403")
        b = v4(cli, "session", "get",
               {"principal_id": "pr-worker-" + tid})["result"]
        check(b.get("session_id") == wsid and b.get("active") is True,
              "C5 绑定 active（session_id 相符） # Req: F403")

        # C6 真实 worker：开工（task_start）＋heartbeat 面＋env 写＋双态 boot
        instr = (f"[agora] task {tid} instructions from dispatcher: "
                 f"1) Call the MCP tool agora_task_get with "
                 f'{{"task_id": "{tid}"}} and note the "version" field in '
                 f"the result. "
                 f"2) Call agora_task_start with "
                 f'{{"task_id": "{tid}", "expected_version": <that '
                 f'version>, "operation_id": "ct-start"}}. '
                 f"3) Follow the goal of task {tid}. "
                 f"4) When note.md exists, call agora_message_create with "
                 f'{{"channel": "peer", "kind": "note", "tag": "fact", '
                 f'"body": "v4ct-worker-here", "operation_id": '
                 f'"ct-peer"}}. Do nothing else.')
        v4(cli, "message", "create",
           {"channel": "task", "kind": "note", "task_id": tid,
            "body": instr}, op="ct-instr-1")
        env_dir = None
        for _ in range(30):
            env_dir = env_of(proj)
            if env_dir:
                break
            time.sleep(1)
        check(bool(env_dir),
              "C6 dispatch build_env 效果（git worktree 在案） # Req: F403")
        hb = v4(cli, "session", "heartbeat", {},
                token=wtok, sid=wsid, op="ct-hb-driver")["result"]
        check(hb.get("principal_id") == "pr-worker-" + tid
              and isinstance(hb.get("last_contact"), int),
              "C6 worker 牌 heartbeat 面（principal＋last_contact）"
              " # Req: F403")
        peer_ok = False
        t0c6 = time.time() * 1000
        dl = time.time() + 300
        while time.time() < dl and not peer_ok:
            page = v4(cli, "message", "list",
                      {"channel": "peer", "tag": "fact"})["result"]
            peer_ok = any(m.get("from_principal_id") == "pr-worker-" + tid
                          and m.get("body") == "v4ct-worker-here"
                          for m in page.get("items", []))
            if not peer_ok:
                time.sleep(3)
        note(f"C6 peer wait {round((time.time() * 1000 - t0c6) / 1000, 1)}s")
        if not peer_ok:
            ev_dump("C6-peer")
        check(peer_ok,
              "C6 peer 上行（worker 角色门内成立＝双态 boot 直读＋附牌链）"
              " # Req: F403")
        t0c6n = time.time() * 1000
        note_ok = wait_file(f"{env_dir}/note.md", "v4ct-worker-allow")
        note(f"C6 env write wait {round((time.time() * 1000 - t0c6n) / 1000, 1)}s")
        if not note_ok:
            ev_dump("C6-write")
        check(note_ok,
              "C6 env 内放行写入（worker 真会话自主落盘） # Req: F403")
        row = v4(cli, "task", "get", {"task_id": tid})["result"]
        check(row["state"] == "running",
              f"C6 task_start 开工 dispatched→running（实际 {row['state']}）"
              " # Req: F403")

        # C7 过程沟通：question 下行注入＋answer 上行留库
        q = (f"v4ct-q-{STAMP} Reply by calling agora_message_create with "
             f'{{"channel": "task", "kind": "answer", "body": '
             f'"v4ct-answer-{STAMP}", "operation_id": "ct-answer"}}.')
        v4(cli, "message", "create",
           {"channel": "task", "kind": "question", "task_id": tid,
            "body": q}, op="ct-q-1")
        inj, ans = False, []
        dl = time.time() + 240
        while time.time() < dl and not (inj and ans):
            if not inj:
                inj = any(q[:32] in m["text"] for m in user_msgs(wsid))
            page = v4(cli, "message", "list",
                      {"channel": "task", "kind": "answer",
                       "task_id": tid})["result"]
            ans = [m for m in page.get("items", [])
                   if m.get("body") == f"v4ct-answer-{STAMP}"]
            time.sleep(2)
        check(inj, "C7 question 下行注入 worker 会话 # Req: F403")
        if not (bool(ans) and ans[0].get("from_principal_id")
                == "pr-worker-" + tid):
            ev_dump("C7")
        check(bool(ans) and ans[0].get("from_principal_id")
              == "pr-worker-" + tid,
              "C7 answer 上行留库（from=worker） # Req: F403")

        # C8 verify_only 全链：登记 verify.cmd→worker complete→closed
        row = v4(cli, "task", "get", {"task_id": tid})["result"]
        v4(cli, "task", "update",
           {"task_id": tid, "patch": {"verify.cmd": "test -f note.md"},
            "expected_version": row["version"]}, op="ct-verify-reg")
        check(v4(cli, "task", "get", {"task_id": tid})["result"]
              ["verify"].get("cmd") == "test -f note.md",
              "C8 verify 经 task.update 登记（verify.cmd 在案；v4 无 "
              "registered 状态机——F403.md 对账） # Req: F403")
        sh(["git", "add", "-A"], env_dir)
        cr = sh(["git", "-c", "user.email=w@t", "-c", "user.name=w",
                 "commit", "-qm", "v4ct work"], env_dir)
        assert cr.returncode == 0, (f"C8 driver commit rc={cr.returncode} "
                                    f"{cr.stderr}")  # 吞 rc＝假 sha 流入
        sha = git(["rev-parse", "HEAD"], env_dir)
        row = v4(cli, "task", "get", {"task_id": tid})["result"]
        comp = v4(cli, "task", "complete",
                  {"task_id": tid, "expected_version": row["version"],
                   "result": {"kind": "commit", "sha": sha}},
                  token=wtok, sid=wsid, op="ct-complete-1")
        outcome = (comp.get("result") or {}).get("outcome", {})
        row = v4(cli, "task", "get", {"task_id": tid})["result"]
        head_proj = git(["rev-parse", "HEAD"], proj)
        check(comp.get("ok") is True
              and outcome.get("outcome") == "delivered"
              and row["state"] == "closed",
              f"C8 verify_only 全链 complete→closed"
              f"（outcome={outcome.get('outcome')} state={row['state']}）"
              " # Req: F403")
        check(head_proj == sha
              and (Path(proj) / "note.md").read_text().strip()
              == "v4ct-worker-allow",
              "C8 ff 合并 git 事实（主检出 HEAD==commit sha＋内容相符）"
              " # Req: F403")
        hist = v4(cli, "task", "history", {"task_id": tid})["result"]
        states = [h["state"] for h in hist["versions"]]
        check(all(s in states for s in
                  ("todo", "dispatched", "running", "done", "closed")),
              f"C8 history 全程版本链（实际 {states}） # Req: F403")
        notified = v4(cli, "message", "list",
                      {"channel": "task", "kind": "result",
                       "task_id": tid})["result"]["items"]
        check(any("已交付" in m.get("body", "") for m in notified),
              "C8 ambient result 通知落库（closed 交付面） # Req: F403")

        # C9 approval：worker create（非终态 carrier 任务）→root approve→
        # check 匹配/失配对照→execute（非 requester）→executed 后 allowed=false
        t2c = v4(cli, "task", "create",
                 {"goal": "v4ct approval carrier (no work)",
                  "execution": {"project_dir": proj}},
                 op="ct-create-2")["result"]
        tids.append(t2c["id"])
        v4(cli, "task", "dispatch",
           {"task_id": t2c["id"], "expected_version": t2c["version"]},
           op="ct-dispatch-carrier")
        awsid, awtok, _ = worker_token_of(t2c["id"])
        sids.append(awsid)
        spec = {"tool": "shell_execute",
                "input": {"command": ["echo", "v4ct-approved"]}}
        ap = v4(cli, "approval", "create",
                {"task_id": t2c["id"], "question": "v4ct approval probe",
                 "spec": spec}, token=awtok, sid=awsid,
                op="ct-ap-create")["result"]
        apid = ap["id"]
        v4(cli, "approval", "reply",
           {"approval_id": apid, "decision": "approve",
            "expected_version": ap["version"]}, op="ct-ap-reply")
        ck = v4(cli, "approval", "check",
                {"approval_id": apid, "task_id": t2c["id"], "spec": spec})[
            "result"]
        bad = v4(cli, "approval", "check",
                 {"approval_id": apid, "task_id": t2c["id"],
                  "spec": {"tool": "shell_execute",
                           "input": {"command": ["echo", "OTHER"]}}})[
            "result"]
        check(ck["state"] == "approved" and ck["match"] is True
              and ck["allowed"] is True,
              "C9 approval check 匹配（approved＋match＋allowed）"
              " # Req: F403")
        check(bad["match"] is False and bad["allowed"] is False
              and "detail" in bad,
              "C9 approval check 失配对照（match=false＋detail）"
              " # Req: F403")
        ap2 = v4(cli, "approval", "get", {"approval_id": apid})["result"]
        ex = v4(cli, "approval", "execute",
                {"approval_id": apid, "task_id": t2c["id"], "spec": spec,
                 "expected_version": ap2["version"]},
                op="ct-ap-exec")["result"]
        ck2 = v4(cli, "approval", "check",
                 {"approval_id": apid, "task_id": t2c["id"], "spec": spec})[
            "result"]
        check(ex.get("executed") is True and ck2["state"] == "executed"
              and ck2["allowed"] is False,
              "C9 approval execute（非 requester）→executed 后 allowed=false"
              " # Req: F403")

        # C10 coord（root direct 自身）——peer 已在 C6 断言
        v4(cli, "message", "create",
           {"channel": "direct", "kind": "coord",
            "to_principal_id": root_pid, "body": "v4ct-coord"},
           op="ct-coord")
        pulled = v4(cli, "message", "pull", {})["result"]
        check(any(m.get("kind") == "coord" and m.get("body") == "v4ct-coord"
                  for m in pulled.get("items", [])),
              "C10 coord direct 落库且 pull 可见 # Req: F403")

        # C11 event.report：actor 恒取认证 principal；伪造 actor 键即拒
        code, err = v4_err(cli, "event", "report",
                           {"kind": "gate_deny", "body": "v4ct forged",
                            "actor": "pr-forged", "task_id": tid},
                           token=wtok, sid=wsid, op="ct-ev-forged")
        check(code == 400 and err == "invalid_argument",
              f"C11 伪造 actor 键即拒（{code} {err}） # Req: F403")
        v4(cli, "event", "report",
           {"kind": "gate_deny", "body": "v4ct report", "task_id": tid},
           token=wtok, sid=wsid, op="ct-ev-report")
        evs = v4(cli, "event", "list",
                 {"task_id": tid, "kind": "gate_deny"})["result"]["items"]
        check(any(e.get("actor_principal_id") == "pr-worker-" + tid
                  and e.get("body") == "v4ct report" for e in evs),
              "C11 event.list 可见且 actor=认证 principal # Req: F403")

        # C12 MCP 子进程：structuredContent＋坏牌错误帧
        r = mcp_rpc("tools/call", {"name": "task_get", "arguments": {
            "task_id": tid,
            "_meta": {"agora": {"token": discover(str(PLAZA))["token"],
                                "session_id": None}}}})
        sc = (r.get("result") or {}).get("structuredContent") or {}
        check(sc.get("ok") is True
              and (sc.get("result") or {}).get("id") == tid,
              "C12 MCP 子进程 structuredContent 信封 # Req: F403")
        r = mcp_rpc("tools/call", {"name": "task_get", "arguments": {
            "task_id": tid,
            "_meta": {"agora": {"token": "bogus-token",
                                "session_id": None}}}})
        check("error" in r and "result" not in r,
              "C12 MCP 坏牌错误帧（fail-closed） # Req: F403")
    finally:
        cleanup(serve_name, ad_name, tids, sids)
        # 归档必须在 finally 内（ocr R3-1）：die/ClientV4Error/C8 assert 的
        # 崩溃路径穿 finally——归档在 try 后只有正常路径可达，恰好漏掉
        # 最需要证据的崩溃路径；cleanup 只杀进程不删日志，先后无碍。
        o = REPO / "tests/e2e/v4_e2e_out" / f"v4ct-{STAMP}"
        o.mkdir(parents=True, exist_ok=True)
        for p in (SBX / "serve.log", SBX / "agorad.log",
                  SBX / "data/opencode/log/opencode.log"):
            try:
                (o / p.name).write_text(p.read_text(errors="replace"))
            except OSError:
                pass

    # ---- 残留断言（进程净；本仓无落盘）----
    pids = []
    for p in (SBX / "state/opencode/service.json",
              PLAZA / ".agora/service.json"):
        try:
            pids.append(json.loads(p.read_text())["pid"])
        except Exception:
            pass
    if pids and all(proc_gone(p) for p in pids):
        note("PASS 残留：夹具 serve/agorad 进程净")
    else:
        note("FAIL 残留：夹具进程未净")
        FAILS.append("残留进程")
    tmx_out = sh(["tmux", "ls"])
    if tmx_out.returncode != 0 or not any("v4ct-" in x
                                          for x in tmx_out.stdout.splitlines()):
        note("PASS 残留：tmux 无残会话")
    else:
        note("FAIL 残留：tmux 会话未净")
        FAILS.append("残留tmux")
    stray = list(REPO.glob("v4ct-*"))
    if not stray:
        note("PASS 残留：本仓无 e2e 落盘")
    else:
        note(f"FAIL 残留：本仓落盘 {stray}")
        FAILS.append("残留本仓")
    if FAILS:
        note(f"非绿保留现场：{SBX}")
    else:
        shutil.rmtree(SBX, ignore_errors=True)
    print(f"V4CT done: {len(FAILS)} fail", flush=True)
    return 1 if FAILS else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:  # 夹具级失败：保留现场可诊断
        note(f"FATAL {type(e).__name__}: {e}")
        note(f"现场保留：{SBX}")
        sys.exit(1)
