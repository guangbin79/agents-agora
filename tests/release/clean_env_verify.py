#!/usr/bin/env python3
"""Req: F416 — 验证脚本（phase 由 shell 在夹具 env 内调用）。只读夹具内路径；
牌值只进内存、永不打印；零 systemctl/docker/bun 触点。"""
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
import urllib.request
import uuid
import zipfile

import tomllib

HOME = pathlib.Path(os.environ["AGORA_HOME"])  # 夹具 AGORA_HOME（缺即崩＝误用）
OUT = pathlib.Path(os.environ["AGORA_RELEASE_OUT"])  # 归档目录（records.json）
V4_KEYS = {"backend", "api_version", "url", "port", "pid", "version", "started_at_ms"}
def _fail(msg):
    print(f"verify FAIL: {msg}", file=sys.stderr)
    sys.exit(1)
def record(key, value):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "records.json"
    doc = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    doc[key] = value
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
def _v4_service_json():
    doc = json.loads((HOME / ".agora" / "service.json").read_text())
    if not (isinstance(doc, dict) and set(doc) == V4_KEYS and doc["backend"] == "v4"):
        _fail("service.json 非 v4 七键形")
    return doc
def _root_token():
    root = json.loads((HOME / ".agora" / "root.json").read_text())
    tp = (HOME / root["token_file"]).resolve()
    if not tp.is_relative_to(HOME.resolve()):  # 绝对/越界 token_file 拒读（对齐 installer 闸，评审 R1）
        _fail(f"token_file 越出夹具 home: {root['token_file']!r}")
    token = tp.read_text(encoding="utf-8").strip()
    if not token:
        _fail("root credential.token 空")
    return token  # 只进内存，禁止打印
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
def _worker_token():
    # bind 消费指针后 token 文件留存；session 段取自路径 bootstrap/<principal>/<session>/s<digest>/
    for _ in range(50):
        cands = [p for p in glob.glob(str(HOME / "bootstrap" / "*" / "*" / "s*" / "credential.token"))
                 if "pr-root-bootstrap" not in p]
        if cands:
            p = pathlib.Path(max(cands))
            return {"token": p.read_text(encoding="utf-8").strip(), "session_id": p.parent.parent.name}
        time.sleep(0.2)
    _fail("bootstrap 下无 worker 牌文件")
class Mcp:
    """已装公共面壳（PIPX_BIN_DIR 的 agora-mcp）客户端：毒变量先闸；牌只经 stdin 带外。"""
    def __init__(self):
        exe = shutil.which("agora-mcp")
        bin_dir = os.environ.get("PIPX_BIN_DIR", "")
        if not exe:
            _fail("PATH 无 agora-mcp——PIPX_BIN_DIR 未挂或 pipx 安装未落")
        if bin_dir and not exe.startswith(bin_dir): _fail(f"agora-mcp 解析到夹具外: {exe}")
        for poison in ("AGORAD_URL", "AGORA_MCP_V4_NO_COLD_START"):
            if os.environ.get(poison):
                _fail(f"毒变量 {poison} 未净化")
        self.p = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=os.environ.copy())
        self.n = 0
    def rpc(self, method, params=None, timeout=120):
        self.n += 1
        frame = {"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}
        self.p.stdin.write(json.dumps(frame) + "\n")
        self.p.stdin.flush()
        end = time.monotonic() + timeout
        while True:  # 有界读：壳卡死不挂死 harness（评审 R1）
            r, _, _ = select.select([self.p.stdout], [], [], 1.0)
            if not r:
                if time.monotonic() > end:
                    _fail(f"MCP 响应超时（method={method}）——壳无响应")
                continue
            line = self.p.stdout.readline()
            break
        if not line:
            _fail(f"MCP 壳 EOF（method={method}）stderr=" + self.p.stderr.read()[:400])
        obj = json.loads(line)
        if obj.get("id") != self.n:
            _fail(f"MCP 帧序错位（期望 id={self.n}）")
        return obj
    def call(self, name, arguments, agora):
        # tools/call：牌经 _meta.agora 带外（stdin）；mutation 须带 operation_id（读动作容忍）
        out = self.rpc("tools/call", {"name": name, "arguments": dict(
            arguments, _meta={"agora": agora}, operation_id="vfy-" + uuid.uuid4().hex)})
        if "error" in out:
            _fail(f"{name} 错误帧: {json.dumps(out['error'])[:300]}")
        env = out["result"].get("structuredContent") or {}
        if env.get("ok") is not True:
            _fail(f"{name} 信封非 ok: {json.dumps(env)[:300]}")
        return env["result"]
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
        except subprocess.TimeoutExpired:  # 壳不退即杀——不留孤儿（评审 R1）
            self.p.kill()
            self.p.wait(timeout=5)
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
        _fail(f"wheel RECORD 缺件: {missing}")
    # 完整 agorad 包：wheel 内 .py 集合 == 仓内 agorad 树 .py 集合
    repo_py = {str(p.relative_to(repo)) for p in pathlib.Path(repo).glob("agorad/**/*.py")}
    wheel_py = {n for n in names if n.startswith("agorad/") and n.endswith(".py")}
    if repo_py != wheel_py:
        _fail(f"agorad 包不完整：仅仓有={sorted(repo_py - wheel_py)[:5]} 仅 wheel 有={sorted(wheel_py - repo_py)[:5]}")
    record("wheel", {"name": wheel.name, "files": len(names), "agorad_py": len(wheel_py), "version": wheel.name.split("-")[1]})
    print(f"wheel: {len(names)} 文件 RECORD 全件在位（agorad {len(wheel_py)} py）")
def phase_catalog(wheel_path, old_pid=None):
    # 契约 7/8：MCP initialize+tools/list 先行（冷启动段它即拉起手段），daemon
    # 在位后对账 GET /api/v4/catalog；版本单源（wheel==agorad.main._VERSION==service.json）；
    # old_pid 段断言冷启动新 pid≠旧 pid
    mcp = Mcp()
    try:
        info, tools = mcp.init_and_list()
    finally:
        mcp.close()
    if info["name"] != "agora-mcp-v4": _fail(f"initialize serverInfo.name={info['name']!r} ≠ agora-mcp-v4")
    sj = _v4_service_json()
    if old_pid is not None and int(sj["pid"]) == int(old_pid):
        _fail(f"service.json pid 未换（仍 {old_pid}）——冷启动未发生")  # 评审 R1 前置：GET 移至拉起后
    try:
        doc = json.loads(urllib.request.urlopen(
            sj["url"].rstrip("/") + "/api/v4/catalog", timeout=10).read().decode())
    except OSError as e:  # daemon 不可达＝被验证面故障——响亮而非裸 traceback（评审 R1）
        _fail(f"catalog 拉取失败（{sj['url']}）: {e}")
    actions = {a["resource"] + "_" + a["action"] for a in doc["actions"]}
    if tools != actions:
        _fail(f"tools/list 与 catalog 不等：仅 tools={sorted(tools - actions)[:5]} 仅 catalog={sorted(actions - tools)[:5]}")
    if old_pid is None:  # 首装目录面＋版本单源（运行时读已装 agorad.main._VERSION）
        sys.path.insert(0, _venv_site())
        import agorad.main as m
        wheel_ver = pathlib.Path(wheel_path).name.split("-")[1]
        if not (wheel_ver == m._VERSION == info["version"] == sj["version"]):
            _fail(f"version 漂移: wheel={wheel_ver} installed={m._VERSION} shell={info['version']} service.json={sj['version']}")
        record("catalog", {"actions": len(actions), "tools": len(tools), "equal": True, "serverInfo": info["name"], "version": m._VERSION})
        print(f"catalog: actions={len(actions)} tools={len(tools)} 集合相等 version={m._VERSION}")
        return
    record("upgrade", {"old_pid": int(old_pid), "new_pid": int(sj["pid"]), "serverInfo": info["name"], "tools": len(tools)})
    print(f"coldstart: pid {old_pid}→{sj['pid']} serverInfo={info['name']} tools={len(tools)}")
def phase_lifecycle(repo_dir):
    # 契约 6：root→create→dispatch（桩接管 spawn）→worker 牌→start→complete(out_of_band)
    # →closed；断言终态/completion_result/verify_only 记录（形状对齐 deployed 入口测试）
    root = {"token": _root_token()}
    repo = pathlib.Path(repo_dir)
    mcp = Mcp()
    try:
        def cur():
            # mutation 响应的 task.version 可能是变更前投影——权威版本恒经读面回读
            return mcp.call("task_get", {"task_id": tid}, root)
        task = mcp.call("task_create", {
            "goal": "clean-env lifecycle probe（verify_only 全链）", "title": "clean-env-probe",
            "execution": {"project_dir": str(repo), "harness": "opencode"},
            "verify": {"cmd": "cat marker.txt"}, "delivery": {"deliverable": "out_of_band"}}, root)
        tid = task["id"]
        mcp.call("task_dispatch", {"task_id": tid, "expected_version": cur()["version"]}, root)
        ver = cur()["version"]
        print(f"lifecycle: dispatched v{ver}")
        pointer = _worker_token()
        worker = {"token": pointer["token"], "session_id": pointer["session_id"]}
        mcp.call("task_start", {"task_id": tid, "expected_version": ver}, worker)
        ver = cur()["version"]
        done = mcp.call("task_complete", {"task_id": tid, "expected_version": ver, "result": {"kind": "out_of_band", "reference": "clean-env"}}, worker)
        after = cur()
    finally:
        mcp.close()
    if after["state"] != "closed": _fail(f"终态 {after['state']} ≠ closed")
    if after.get("completion_result") != {"kind": "out_of_band", "reference": "clean-env"}:
        _fail(f"completion_result 形状不符: {after.get('completion_result')}")
    metas = sorted((HOME / "state" / "gate-artifacts" / tid).rglob("meta.json"))
    phases = sorted(json.loads(m.read_text())["phase"] for m in metas)
    if phases != ["verify_env", "verify_integration"]:
        _fail(f"verify_only 记录 meta 形状不符: {phases}")
    record("lifecycle", {"task_id": tid, "final_version": after["version"], "state": after["state"], "phases": phases, "run_id": done["run"]["id"]})
    print(f"lifecycle: {tid} closed v{after['version']} verify_only meta={phases}")
def phase_payload():
    # 契约 8/10＋Req: F417：载荷哈希==新 venv site-packages/agorad；不写
    # PAYLOAD_VERSION；解析面 fail 闸（旧口径「报告 finding」已废除——解析
    # 错位或凭据在场一律 harness 失败）
    payload = HOME / ".agora" / "agorad"
    venv_pkg = pathlib.Path(_venv_site()) / "agorad"
    if not venv_pkg.is_dir() or not payload.is_dir():
        _fail("载荷或 venv site-packages/agorad 缺失")
    if (payload / "PAYLOAD_VERSION").exists():
        _fail("pkg 模式不应写 PAYLOAD_VERSION")
    hp, hv = _tree_hash(payload), _tree_hash(venv_pkg)
    if hp != hv:
        _fail(f"载荷哈希 ≠ 新 venv site-packages/agorad（{hp[:12]}≠{hv[:12]}）")
    # Req: F417 解析面：在已装 venv 解释器内取 payload_root() 结果（网关
    # 生产语义＝console script 跑在 venv python——sys.prefix 才是 venv 根；
    # 本 verify 进程是系统 python，直调会拿 /usr 当 prefix 误判）。
    # 断言：三布局解析结果含全部容器载荷件且零 root 凭据；安装态（daemon
    # 从 .agora 载荷运行）必须解析到 worker-share 而非 .agora
    venv_py = pathlib.Path(_venv_site()).parents[2] / "bin" / "python"
    probe = (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from agorad.access import dsh as dsh_acc, pi as pi_acc\n"
        "root = dsh_acc.payload_root()\n"
        "daemon = dsh_acc.payload_root(sys.argv[2])\n"
        "print(json.dumps({\n"
        "    'dsh': str(root), 'pi': str(pi_acc.payload_root()),\n"
        "    'daemon': str(daemon),\n"
        "    'sentinel': dsh_acc.credential_sentinel(root),\n"
        "    'daemon_sentinel': dsh_acc.credential_sentinel(daemon)}))\n"
    )
    try:
        out = subprocess.run(
            [str(venv_py), "-c", probe, _venv_site(),
             str(payload / "access" / "dsh.py")],
            capture_output=True, text=True, timeout=120, check=True).stdout
    except subprocess.CalledProcessError as e:  # 子解释器败因带 stderr 尾（评审 R1）
        _fail(f"已装适配器解析探针失败 rc={e.returncode}: "
              f"{(e.stderr or '')[-400:]}")
    except (OSError, subprocess.SubprocessError) as e:
        _fail(f"已装适配器解析探针失败: {e}")
    try:  # 解码/取键同收口（评审 R1：stdout 污染场景裸 traceback≠fail-loud）
        view = json.loads(out)
        root = pathlib.Path(view["dsh"])
        daemon_root = pathlib.Path(view["daemon"])
        sentinels = {"venv": view["sentinel"], "daemon": view["daemon_sentinel"]}
    except (ValueError, KeyError) as e:
        _fail(f"解析探针输出形状不符: {e}; stdout[:200]={out[:200]!r}")
    if view["dsh"] != view["pi"]:
        _fail(f"dsh/pi 解析不一致: {view['dsh']} != {view['pi']}")
    need = ["dsh-shim/cordis.worker.yml", "pi-shim/agora-pi-shim.ts",
            "agora_mcp_v4.py", "agora-plugin/index.ts"]  # 评审 R1：plugin 件同查
    missing = [n for n in need if not (root / n).is_file()]
    if missing:
        _fail(f"解析挂载位 {root} 缺载荷件: {missing}")
    for where, sentinel in sentinels.items():  # 评审 R1：daemon 根（worker-share，
        if sentinel:  # 生产真正挂的那个）与 venv 根同闸——两个挂载源各自零凭据
            _fail(f"{where} 挂载位含 root 凭据（{sentinel}）——拒挂（F417）")
    if root == HOME / ".agora":
        _fail(".agora 本身成了挂载源——凭据闸应拒（F417）")
    share = HOME / ".agora" / "worker-share"  # agora-install 拷出的独立目录
    missing = [n for n in need if not (share / n).is_file()]
    if missing:
        _fail(f"安装态 worker-share 载荷缺失 {share}: {missing}")
    if daemon_root != share:
        _fail(f"安装态布局解析未落 worker-share: {daemon_root}")
    record("payload", {"payload_sha256": hp,
                       "payload_root_resolves": True,
                       "worker_share_in_place": True,
                       "credential_free": True})
    print("payload: 哈希一致；解析挂载位含全部载荷件零凭据；worker-share 在位"
          "（安装态解析 worker-share，.agora 非挂载源）")
def phase_procaudit(label):
    # 契约 8 收尾（夹具范围——生产面与本机其他 agora 进程不在本夹具生命周期内）：
    # 夹具进程无 v3 壳 agora_mcp.py 引用、无已删除载荷可执行
    fix = os.environ["AGORA_RELEASE_FIX"]
    bad, ours = [], 0
    for pid, argv in _proc_argv():
        if not any(fix in a for a in argv):
            continue
        ours += 1
        if any("agora_mcp.py" in a for a in argv):
            bad.append(f"pid {pid} 引用 v3 壳 agora_mcp.py: {argv[:3]}")
        if any(a.endswith("agorad/main.py") and not pathlib.Path(a).exists() for a in argv[1:]):
            bad.append(f"pid {pid} 载荷已删仍在跑: {argv[:3]}")
    record(f"proc_audit_{label}", {"fixture_processes": ours, "violations": bad})
    if bad:
        _fail("活进程违规: " + "; ".join(bad))
    print(f"proc-audit[{label}]: 夹具 agora 进程 {ours} 个全部干净")
def phase_uninstalled(port):
    # 契约 9：足迹移除＋注册摘＋指针移＋单元删＋home 保留＋释锁＋等待探测无复活
    user = pathlib.Path(os.environ["HOME"])
    for base, rels in ((HOME, (".agora/agorad", ".agora/service.json", "bin/agora-checkup.py",
                               ".agora/worker-share")),  # Req: F417 容器载荷随卸（评审 R1）
                       (user, (".config/opencode/plugins/agora", ".local/bin/agora",
                               ".agora-home", ".config/systemd/user/agorad.service",
                               ".config/systemd/user/agorad.path"))):
        for rel in rels:
            if (base / rel).exists():
                _fail(f"未移除: {base / rel}")
    ocj = user / ".config/opencode/opencode.json"
    if json.loads(ocj.read_text()).get("mcp", {}).get("agora"):
        _fail("mcp.agora 注册仍在")
    if not HOME.exists():
        _fail("夹具 home 被删（缺省应保留）")
    lock = HOME / "agorad.lock"
    if lock.exists():
        fd = None
        try:
            fd = os.open(lock, os.O_RDWR)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError as e:  # 锁被占＝未死透/复活——恰是本探测要抓的失败面（评审 R1）
            _fail(f"agorad.lock 不可开或仍被占: {e}")
        finally:
            if fd is not None:
                os.close(fd)
    record("uninstall", {"footprint_removed": True, "home_kept": True, "lock_free": True, "mcp_deregistered": True, "units_deleted": True})
    print("uninstall: 足迹净＋注册摘＋指针移＋单元删＋home 保留＋锁空")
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
