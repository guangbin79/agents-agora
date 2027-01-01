#!/usr/bin/env python3
"""Req: F454 — 验证脚本（phase 由 shell 在夹具 env 内调用；v4 F416 平移 v3 面）。
只读夹具内路径；牌值只进内存、永不打印；零 systemctl/docker/bun 触点。"""
import fcntl
import glob
import hashlib
import json
import os
import pathlib
import select
import shutil
import socket
import subprocess
import sys
import time
import zipfile

import tomllib

HOME = pathlib.Path(os.environ["AGORA_HOME"])  # 夹具 AGORA_HOME（缺即崩＝误用）
OUT = pathlib.Path(os.environ["AGORA_RELEASE_OUT"])  # 归档目录（records.json）
def _fail(msg):
    print(f"verify FAIL: {msg}", file=sys.stderr)
    sys.exit(1)
def record(key, value):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "records.json"
    doc = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    doc[key] = value
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
def _service_json():
    doc = json.loads((HOME / ".agora" / "service.json").read_text())
    if not (isinstance(doc, dict) and doc.get("api_version") == 3
            and isinstance(doc.get("pid"), int) and doc.get("port")):
        _fail(f"service.json 非 v3 八键形: {sorted(doc) if isinstance(doc, dict) else doc}")
    return doc
def _root_token():
    # v3 凭据面＝root.token JSON 形（token 键，authsvc 落 0600）；只进内存，禁止打印
    raw = json.loads((HOME / ".agora" / "root.token").read_text(encoding="utf-8"))
    token = raw.get("token") if isinstance(raw, dict) else None
    if not (isinstance(token, str) and token):
        _fail("root.token 缺 token 键或为空")
    return token
def _worker_token(tid):
    # F85：dispatch 公共响应不带牌——读凭据文件（JSON 形 token 键），同插件口径
    p = HOME / "credentials" / f"{tid}.token"
    for _ in range(50):
        if p.is_file():
            break
        time.sleep(0.1)
    raw = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
    token = raw.get("token") if isinstance(raw, dict) else None
    if not (isinstance(token, str) and token):
        _fail(f"worker 凭据文件缺失/坏形: {p}")
    return token
def _proc_argv():
    out = []
    for ent in pathlib.Path("/proc").iterdir():
        if not ent.name.isdigit() or int(ent.name) == os.getpid():
            continue
        try:
            argv = [a.decode(errors="replace") for a in (ent / "cmdline").read_bytes().split(b"\0") if a]
        except OSError:
            continue
        if argv:
            out.append((ent.name, argv))
    return out
def _tree_hash(root):
    h = hashlib.sha256()
    for p in sorted(pathlib.Path(root).rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            h.update(str(p.relative_to(root)).encode() + p.read_bytes())
    return h.hexdigest()
def _venv_site():
    sp = glob.glob(os.environ["PIPX_HOME"] + "/venvs/agents-agora/lib/python3.*/site-packages")
    if not sp:
        _fail("pipx venv site-packages 缺失")
    return sp[0]
class Mcp:
    """已装公共面壳（PIPX_BIN_DIR 的 agora-mcp）客户端：毒变量先闸；牌只经 stdin 带外。"""
    def __init__(self):
        exe = shutil.which("agora-mcp")
        bin_dir = os.environ.get("PIPX_BIN_DIR", "")
        if not exe:
            _fail("PATH 无 agora-mcp——PIPX_BIN_DIR 未挂或 pipx 安装未落")
        if bin_dir and not exe.startswith(bin_dir): _fail(f"agora-mcp 解析到夹具外: {exe}")
        for poison in ("AGORAD_URL", "AGORAD_SCRIPT", "AGORA_OC_URL",
                       "AGORA_OC_PASSWORD", "AGORA_PORT"):
            if os.environ.get(poison):
                _fail(f"毒变量 {poison} 未净化")
        self.p = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=os.environ.copy())
        self.n = 0
        self.buf = b""  # 字节级读缓冲：select 看不见 TextIO 缓冲，帧组装跨 rpc 续接
    def rpc(self, method, params=None, timeout=120):
        self.n += 1
        frame = {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}
        try:
            self.p.stdin.write(json.dumps(frame) + "\n")
            self.p.stdin.flush()
        except (BrokenPipeError, OSError):
            _fail(f"MCP 壳 stdin 断（method={method}）stderr=" + self.p.stderr.read()[:400])
        end = time.monotonic() + timeout
        while b"\n" not in self.buf:  # 有界读（字节级）：壳半行卡死/超帧缓冲均在 deadline 内收口，不挂死 harness
            r, _, _ = select.select([self.p.stdout], [], [], 1.0)
            if not r:
                if time.monotonic() > end:
                    _fail(f"MCP 响应超时（method={method}）——壳无响应")
                continue
            chunk = os.read(self.p.stdout.fileno(), 65536)
            if not chunk:
                _fail(f"MCP 壳 EOF（method={method}）stderr=" + self.p.stderr.read()[:400])
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        obj = json.loads(line.decode("utf-8", "replace"))
        if obj.get("id") != self.n:
            _fail(f"MCP 帧序错位（期望 id={self.n}）")
        return obj
    def call(self, name, arguments, token):
        # tools/call：牌经 arguments._token 带外（壳剥除转 X-Agora-Token 头——v3 现行通道）
        out = self.rpc("tools/call", {"name": name, "arguments": dict(arguments, _token=token)})
        if "error" in out:
            _fail(f"{name} 错误帧: {json.dumps(out['error'])[:300]}")
        try:
            body = json.loads(out["result"]["content"][0]["text"])
        except (KeyError, IndexError, TypeError, ValueError) as e:
            _fail(f"{name} 应答形状不符: {e}; frame={json.dumps(out)[:200]}")
        if isinstance(body, dict) and body.get("error") is not None:
            _fail(f"{name} 业务错误: {json.dumps(body)[:300]}")
        return body
    def init_and_list(self):
        init = self.rpc("initialize", {"protocolVersion": "2024-11-05"})
        return init["result"]["serverInfo"], \
            {t["name"] for t in self.rpc("tools/list")["result"]["tools"]}
    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:  # 壳不退即杀——不留孤儿
            self.p.kill()
            self.p.wait(timeout=5)
def _installed_face():
    """已装 venv 单源面：contracts.CATALOG＋installer 判据＋main._VERSION。"""
    sys.path.insert(0, _venv_site())
    import agorad.main as main_mod
    from agorad.contracts import CATALOG
    from agorad.installer import is_v3_service_json
    return CATALOG, is_v3_service_json, main_mod._VERSION
def phase_wheel(wheel_path, repo):
    # 契约 2：wheel RECORD 含 py-modules、完整 agorad 包与全部数据面（清单单源 pyproject）
    data = tomllib.loads(pathlib.Path(repo, "pyproject.toml").read_text(encoding="utf-8"))
    need = [m + ".py" for m in data["tool"]["setuptools"]["py-modules"]]
    for dest, values in data["tool"]["setuptools"]["data-files"].items():
        need.extend(f"{dest}/{pathlib.PurePosixPath(v).name}" for v in values)
    wheel = pathlib.Path(wheel_path)
    with zipfile.ZipFile(wheel) as z:  # 数据面走 <dist>.data/data/ scheme（装时落 sys.prefix）——归一对账
        raw = set(z.namelist())
    names = {n.split(".data/data/", 1)[1] if ".data/data/" in n else n for n in raw}
    if missing := [n for n in need if n not in names]:
        _fail(f"wheel RECORD 缺件: {missing}")  # 缺件需改 pyproject 数据面——触发任务停止条件
    # 完整 agorad 包：wheel 内 .py 集合 == 仓内 agorad 树 .py 集合
    repo_py = {str(p.relative_to(repo)) for p in pathlib.Path(repo).glob("agorad/**/*.py")}
    wheel_py = {n for n in names if n.startswith("agorad/") and n.endswith(".py")}
    if repo_py != wheel_py:
        _fail(f"agorad 包不完整：仅仓有={sorted(repo_py - wheel_py)[:5]} 仅 wheel 有={sorted(wheel_py - repo_py)[:5]}")
    record("wheel", {"name": wheel.name, "files": len(names), "agorad_py": len(wheel_py),
                     "version": wheel.name.split("-")[1]})
    print(f"wheel: {len(names)} 文件 RECORD 全件在位（agorad {len(wheel_py)} py）")
def phase_catalog(wheel_path, old_pid=None):
    # 契约 7/8：MCP initialize+tools/list（冷启动段 tools/list 即壳自 lift 拉起手段），
    # daemon 在位后断言 tools 集合==已装 CATALOG∪sleep；版本单源；old_pid 段断言冷启动
    mcp = Mcp()
    try:
        info = tools = None
        for attempt in range(5):  # 冷启动 lift 就绪窗兜底（壳内退避之上再兜）
            try:
                info, tools = mcp.init_and_list()
                break
            except SystemExit:
                raise
            except (OSError, ValueError, KeyError, IndexError, TypeError,
                    subprocess.SubprocessError) as e:
                if attempt == 4:
                    _fail(f"已装壳 initialize/tools/list 五试不就绪: {e}")
                time.sleep(2.0)
    finally:
        mcp.close()
    if info["name"] != "agora": _fail(f"initialize serverInfo.name={info['name']!r} ≠ agora")
    catalog, judge, installed_ver = _installed_face()
    expected = set(catalog) | {"sleep", "ready"}  # 21 服务端＋壳层 sleep/ready（contracts 单源投影＋壳本地面）
    if tools != expected:
        _fail(f"tools/list 与 CATALOG 不等：仅 tools={sorted(tools - expected)[:5]} 仅 CATALOG={sorted(expected - tools)[:5]}")
    sj = _service_json()
    if not judge(sj): _fail("service.json 键集非本版形（installer.is_v3_service_json 判据）")
    if old_pid is not None:
        if int(sj["pid"]) == int(old_pid):
            _fail(f"service.json pid 未换（仍 {old_pid}）——冷启动未发生")
        record("upgrade", {"old_pid": int(old_pid), "new_pid": int(sj["pid"]),
                           "serverInfo": info["name"], "tools": len(tools)})
        print(f"coldstart: pid {old_pid}→{sj['pid']} serverInfo={info['name']} tools={len(tools)}")
        return
    wheel_ver = pathlib.Path(wheel_path).name.split("-")[1]
    if not (wheel_ver == installed_ver == info["version"] == sj["version"]):
        _fail(f"version 漂移: wheel={wheel_ver} installed={installed_ver} shell={info['version']} service.json={sj['version']}")
    record("catalog", {"tools": len(tools), "equal": True, "serverInfo": info["name"],
                       "version": installed_ver})
    print(f"catalog: tools={len(tools)}==CATALOG∪sleep 集合相等 version={installed_ver}")
def phase_lifecycle(repo_dir):
    # 契约 6：root→create→dispatch（桩接管 spawn）→worker 牌文件→start→done→门→closed；
    # 断言事件链/merged commit/verify 产物/env 回收
    root = _root_token()
    repo = pathlib.Path(repo_dir)
    mcp = Mcp()
    try:
        def cur():
            return mcp.call("board", {"task": tid}, root)["task"]  # 权威投影恒经读面回读
        task = mcp.call("task_create", {
            "goal": "clean-env lifecycle probe（verify_only 全链）", "title": "clean-env-probe",
            "execution": {"project_dir": str(repo), "harness": "opencode"},
            "verify": {"cmd": "test -f feature.md"}}, root)  # MCP 边缘＝nested DTO（扁平字段属 HTTP 面）
        tid = task["task"]
        mcp.call("task_dispatch", {"task": tid}, root)
        wt = _worker_token(tid)
        mcp.call("message_post", {"task": tid, "kind": "note",
                                  "body": "开工（clean-env worker 腿）"}, wt)
        if cur()["state"] != "running":
            _fail(f"worker 首调后 state={cur()['state']} ≠ running（worker 调用即开工）")
        print(f"lifecycle: {tid} dispatched→running（worker 牌经凭据文件，牌只经 stdin）")
        env = cur()["env_dir"]
        (pathlib.Path(env) / "feature.md").write_text("s1-feature", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=env, check=True)
        subprocess.run(["git", "commit", "-qm", "clean-env work"], cwd=env, check=True)
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=env, check=True,
                             capture_output=True, text=True).stdout.strip()
        env_base = cur().get("env_base")  # F111 双件锚：链根取任务行投影
        if not env_base:
            _fail("任务行缺 env_base——评审链根锚不可写")
        loop = pathlib.Path(env) / ".review-loop"
        loop.mkdir(exist_ok=True)
        (loop / ".last-reviewed").write_text(sha, encoding="utf-8")
        (loop / ".review-base").write_text(env_base, encoding="utf-8")
        done = mcp.call("message_post", {"task": tid, "kind": "done", "body": sha}, wt)
        if done.get("result") != "accepted":
            _fail(f"done 受理异常: {done}")
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:  # 门体后台串行：轮询读面至 closed
            t = cur()
            if t["state"] in ("closed", "reopened", "cancelled"):
                break
            time.sleep(1.0)
        after = cur()
        evs = [e["event"] for e in mcp.call("board", {"task": tid}, root)["events"]]
    finally:
        mcp.close()
    if after["state"] != "closed": _fail(f"终态 {after['state']} ≠ closed")
    need = ["task_created", "dispatched", "running", "done", "merged", "closed"]
    if [e for e in need if e not in evs]: _fail(f"审计事件链缺: {[e for e in need if e not in evs]}（实际 {evs}）")
    if after.get("commit") != sha: _fail(f"merged commit {after.get('commit')} ≠ worker 提交 {sha}")
    arts = sorted((HOME / "state" / "gate-artifacts" / tid).glob("*/meta.json"))
    metas = [json.loads(m.read_text()) for m in arts]
    verify_ok = [m for m in metas if m.get("phase") == "verify" and m.get("rc") == 0]
    if not verify_ok:
        _fail(f"verify 产物缺失/非绿: {[(m.get('phase'), m.get('rc')) for m in metas]}")
    if pathlib.Path(env).exists(): _fail(f"env 未回收: {env}")
    wc = subprocess.run(["git", "worktree", "list"], cwd=repo, check=True,
                        capture_output=True, text=True).stdout
    br = subprocess.run(["git", "branch", "--list", "*__wt-*"], cwd=repo, check=True,
                        capture_output=True, text=True).stdout
    if len(wc.splitlines()) != 1 or br.strip():
        _fail(f"项目仓不净: worktree={wc.splitlines()} 分支={br.strip()!r}")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True,
                          capture_output=True, text=True).stdout.strip()
    if head != sha: _fail(f"ff 合并后主仓 HEAD {head} ≠ 交付 commit {sha}")
    record("lifecycle", {"task_id": tid, "state": after["state"], "commit": sha,
                         "verify_rc": verify_ok[-1]["rc"], "events": len(evs)})
    print(f"lifecycle: {tid} closed 交付={sha[:12]} verify rc=0 门走完 env 回收主仓净")
def phase_payload():
    # 契约 8：载荷哈希==新 venv site-packages/agorad；pkg 模式不写 PAYLOAD_VERSION；
    # 载荷为 v3 形（main.py＋serverv3.py 在位——installer 异版拒装判据同源）
    payload = HOME / ".agora" / "agorad"
    venv_pkg = pathlib.Path(_venv_site()) / "agorad"
    if not venv_pkg.is_dir() or not payload.is_dir():
        _fail("载荷或 venv site-packages/agorad 缺失")
    if (payload / "PAYLOAD_VERSION").exists():
        _fail("pkg 模式不应写 PAYLOAD_VERSION")
    for rel in ("main.py", "serverv3.py"):
        if not (payload / rel).is_file():
            _fail(f"载荷缺 v3 形要件 {rel}")
    hp, hv = _tree_hash(payload), _tree_hash(venv_pkg)
    if hp != hv:
        _fail(f"载荷哈希 ≠ 新 venv site-packages/agorad（{hp[:12]}≠{hv[:12]}）")
    record("payload", {"payload_sha256": hp, "v3_shape": True, "no_fingerprint": True})
    print("payload: 哈希一致；v3 形要件在位；零 PAYLOAD_VERSION（pkg 模式）")
def phase_procaudit(label):
    # 契约 8 收尾（夹具范围——生产面与本机其他 agora 进程不在本夹具生命周期内）：
    # 夹具进程无 repo 仓壳 agora_mcp.py 引用（pkg 纯度）、无已删除载荷可执行
    fix = os.environ["AGORA_RELEASE_FIX"]
    bad, ours = [], 0
    for pid, argv in _proc_argv():
        if not any(fix in a for a in argv):
            continue
        ours += 1
        if any("agora_mcp.py" in a for a in argv):
            bad.append(f"pid {pid} 引用 repo 仓壳 agora_mcp.py（pkg 面应走 console script）: {argv[:3]}")
        if any(a.endswith("agorad/main.py") and not pathlib.Path(a).exists() for a in argv[1:]):
            bad.append(f"pid {pid} 载荷已删仍在跑: {argv[:3]}")
    record(f"proc_audit_{label}", {"fixture_processes": ours, "violations": bad})
    if bad:
        _fail("活进程违规: " + "; ".join(bad))
    print(f"proc-audit[{label}]: 夹具 agora 进程 {ours} 个全部干净")
def phase_uninstalled(port):
    # 契约 9：足迹移除＋注册摘＋指针移＋单元删＋home 保留＋释锁＋等待探测无复活
    user = pathlib.Path(os.environ["HOME"])
    for base, rels in ((HOME, (".agora/agorad", ".agora/board_tui.py", ".agora/service.json",
                               "bin/agora-checkup.py")),
                       (user, (".config/opencode/plugins/agora", ".local/bin/agora",
                               ".local/bin/agora-board", ".agora-home",
                               ".config/systemd/user/agorad.service",
                               ".config/systemd/user/agorad.path",
                               ".config/systemd/user/default.target.wants/agorad.path",
                               ".config/systemd/user/default.target.wants/agorad.service"))):
        for rel in rels:
            if os.path.lexists(base / rel):  # 断链 symlink 亦属未移除足迹（wants/agora-board 皆为链接）
                _fail(f"未移除: {base / rel}")
    ocj = json.loads((user / ".config/opencode/opencode.json").read_text())
    if ocj.get("mcp", {}).get("agora"):
        _fail("mcp.agora 注册仍在")
    plugin_dir = str(user / ".config/opencode/plugins/agora")
    if any(isinstance(e, dict) and e.get("package") == plugin_dir for e in ocj.get("plugins", [])):
        _fail("plugins entry（package==插件目录）仍在")
    if not HOME.exists():
        _fail("夹具 home 被删（缺省应保留）")
    if not (HOME / ".agora" / "root.token").is_file():
        _fail("root.token 未随 home 保留（用户数据留存契约）")
    lock = HOME / "agorad.lock"
    if lock.exists():
        fd = None
        try:
            fd = os.open(lock, os.O_RDWR)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError as e:  # 锁被占＝未死透/复活——恰是本探测要抓的失败面
            _fail(f"agorad.lock 不可开或仍被占: {e}")
        finally:
            if fd is not None:
                os.close(fd)
    record("uninstall", {"footprint_removed": True, "home_kept": True, "lock_free": True,
                         "mcp_deregistered": True, "units_deleted": True})
    print("uninstall: 足迹净＋注册摘＋指针移＋单元删＋home 保留（root.token 在）＋锁空")
    time.sleep(2.5)
    if (HOME / ".agora" / "service.json").exists():
        _fail("service.json 复活")
    if port:
        try:
            socket.create_connection(("127.0.0.1", int(port)), timeout=1).close()
            _fail(f"端口 {port} 仍应答——daemon 复活")
        except OSError:
            pass
    fix = os.environ["AGORA_RELEASE_FIX"]
    strays = [pid for pid, argv in _proc_argv() if any(fix in a for a in argv)]
    record("revival", {"no_revival": True, "strays": strays})
    if strays:
        _fail(f"夹具进程残留: {strays}")
    record("unverified", "真实 opencode serve＋真实模型 leg：按任务契约以仓内 stub 零模型运行，真服务腿如实报未验证")
    print("revival: 等待探测后零复活零残留；unverified 清单已记录")
def main():
    a = sys.argv[2:]
    fn = {"wheel": lambda: phase_wheel(a[0], a[1]),
          "catalog": lambda: phase_catalog(a[0] if a else None, a[1] if len(a) > 1 else None),
          "lifecycle": lambda: phase_lifecycle(a[0]), "payload": phase_payload,
          "procaudit": lambda: phase_procaudit(a[0] if a else "final"),
          "uninstalled": lambda: phase_uninstalled(a[0] if a else "")}
    fn[sys.argv[1]]()
if __name__ == "__main__":
    main()
