"""F31 PyPI 分发：agora-install 入口。

pipx install agents-agora 后本命令定位安装记录内 wheel 数据面 share/agents-agora，
注入 AGORA_PKG_ROOT（plugin/skills/install.sh/agora 拷贝源）与 AGORA_AGORAD_SRC
（site-packages 的 agorad 包＝lift 载荷拷贝源）后原样转跑 install.sh——
repo 模式（env 缺省）行为零变，pkg 分支仅由本命令的两个 env 触发。
"""

import json
import os
import site
import socket
import stat
import subprocess
import sys
import urllib.request
from importlib import metadata
from pathlib import Path, PurePosixPath

SERVICE_JSON_V4_KEYS = {"backend", "api_version", "url", "port", "pid",
                        "version", "started_at_ms"}  # 与 serverv4 写面/agora_mcp_v4._url 读面同键集
V3_RESIDUE_LINE = "v3 残留：不在原地升级——把目录改名挪开，或把 AGORA_HOME 指到全新目录"


def is_v4_service_json(doc):
    """Req: F413 v4 形判据（恰七键且 backend=="v4"）——install.sh 拒装与
    checkup 形判共用的单源（消费面只新增，不改 serverv4/agora_mcp_v4 两处）。"""
    return (isinstance(doc, dict) and set(doc) == SERVICE_JSON_V4_KEYS
            and doc["backend"] == "v4")


def service_home_problems(home, user_home=None):
    """Req: F413 checkup v4 服务面体检（零副作用：os.kill(pid,0)＋connect_ex
    探活不启动进程；enforce 只报告不翻转）——返回问题列表；v3 形（非 v4
    service.json）只报 V3_RESIDUE_LINE 一行；健康面顺带 print 一行
    version/api_version/enforce 报告（stdout，非持久副作用）。"""
    user_home = user_home or os.path.expanduser("~")
    sj = os.path.join(home, ".agora", "service.json")
    try:
        with open(sj, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return ["服务探活：agorad 未运行（service.json 缺失/不可读）——勿盲拉起，先看 "
                + os.path.join(home, ".agora/install-agorad.log")]
    if not is_v4_service_json(doc):
        return [V3_RESIDUE_LINE]
    problems = []
    alive = True
    try:
        os.kill(int(doc["pid"]), 0)
        socket.create_connection(("127.0.0.1", int(doc["port"])), timeout=0.5).close()
    except (OSError, TypeError, ValueError, OverflowError):  # 坏形 pid/port＝死类（体检不崩，Req: F413 评审环 R1）
        alive = False
    if not alive:
        problems.append(f"服务探活：agorad 进程不在（pid {doc['pid']} 端口 "
                        f"{doc['port']} 不可达）——勿盲拉起，先看 "
                        + os.path.join(home, ".agora/install-agorad.log"))
    token = None
    rj = os.path.join(home, ".agora", "root.json")
    try:
        st = os.stat(rj)
        with open(rj, encoding="utf-8") as f:
            d = json.load(f)
        if not (isinstance(d, dict) and d.get("version") == 1 and d.get("role") == "root"):
            problems.append("root.json 非法 descriptor（须五键 v1 root 形）——install 的接管闸会 fail-loud")
        elif not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) != 0o600:
            problems.append(f"root.json 权限非 0600（{oct(stat.S_IMODE(st.st_mode))}）"
                            f"——收权：chmod 600 {rj}")
        elif isinstance(d.get("token_file"), str) and not os.path.isabs(d["token_file"]):
            tp = os.path.join(home, d["token_file"])
            try:
                stp = os.stat(tp)
                if not stat.S_ISREG(stp.st_mode) or stp.st_size > (1 << 20):
                    problems.append(f"credential.token 非普通文件或超大（{tp}）——探针跳过")
                else:
                    with open(tp, encoding="utf-8") as f:
                        token = f.read().strip()
            except OSError as e:  # 与 root.json 本体读败分开报（评审环 R1/A-F2）
                problems.append(f"credential.token 不可读（{e}）——探针跳过")
        else:
            problems.append("root.json token_file 缺失/非法（绝对路径视同非法）——探针跳过")
    except (OSError, ValueError) as e:
        problems.append(f"root.json 不可读（{e}）——install 的接管闸会 fail-loud")
    try:
        with open(os.path.join(user_home, ".config/opencode/opencode.json"),
                  encoding="utf-8") as f:
            cfg = json.load(f)
        mcp = cfg.get("mcp") if isinstance(cfg, dict) else None
        reg = mcp.get("agora") if isinstance(mcp, dict) else None
        if not reg:
            problems.append("MCP 注册缺失：opencode.json 无 mcp.agora——重跑 install.sh")
    except (OSError, ValueError):
        problems.append("MCP 注册缺失：opencode.json 不可读/非法——重跑 install.sh")
    if not os.path.exists(os.path.join(user_home, ".config/systemd/user/"
                                               "default.target.wants/agorad.path")):
        problems.append("可选面缺失（不挡服务）：agorad.path 未 enabled"
                        "（default.target.wants 链接缺）——不使用 systemd 可忽略")
    for base, rel in ((home, "bin/agora-checkup.py"), (user_home, ".local/bin/agora")):
        if not os.path.exists(os.path.join(base, rel)):
            problems.append(f"可选载荷缺失：{rel}——体检/CLI 面降级，重跑 install.sh 补齐")
    if alive and token:
        try:
            req = urllib.request.Request(
                str(doc["url"]).rstrip("/") + "/api/v4/system/status",
                data=json.dumps({"request_id": "checkup", "params": {}}).encode(),
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer " + token}, method="POST")
            with urllib.request.urlopen(req, timeout=10) as r:
                env = json.loads(r.read() or b"{}")
            res = env.get("result") or {}
            enforce = (res.get("enforce") or {}).get("value")
            print(f"服务在位：version={doc['version']} api_version="
                  f"{res.get('api_version')} enforce={enforce}")
            if env.get("ok") is not True or res.get("api_version") != 4:
                problems.append(f"system.status 信封异常（ok={env.get('ok')} "
                                f"api_version={res.get('api_version')}）——重装/重启")
        except (OSError, ValueError) as e:
            problems.append(f"带鉴权探针失败（system.status: {e}）——daemon 换口/换牌？重跑 install.sh")
    return problems


def probe_shell_v4(home, cmd):
    """Req: F413 install.sh 探针实现（单源）：起 v4 壳喂一帧带鉴权
    tools/call——root 牌只经 stdin（不上 argv/stdout）；信封 ok 且
    result.api_version==4 才过。返回 0/1。"""
    try:
        with open(os.path.join(home, ".agora", "root.json"), encoding="utf-8") as f:
            d = json.load(f)
        with open(os.path.join(home, d["token_file"]), encoding="utf-8") as f:
            token = f.read().strip()
        env = {k: v for k, v in os.environ.items()
               if k not in ("AGORAD_URL", "AGORA_MCP_V4_NO_COLD_START")}
        env["AGORA_HOME"] = home
        frame = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "system_status",
                                       "arguments": {"_meta": {"agora": {"token": token}}}}})
        p = subprocess.run(cmd, input=frame + "\n", capture_output=True,
                           text=True, env=env, timeout=60)
        out = [json.loads(line) for line in p.stdout.splitlines() if line.strip()]
        sc = (out[-1].get("result") or {}).get("structuredContent") or {}
        assert sc.get("ok") is True and sc.get("result", {}).get("api_version") == 4, \
            f"stdout={p.stdout[:200]!r} stderr={p.stderr[:200]!r}"
    except (OSError, ValueError, KeyError, IndexError, AttributeError,
            subprocess.TimeoutExpired, AssertionError) as e:
        print(f"agora-install 探针未过: {e}", file=sys.stderr)
        return 1
    return 0


def find_share_dir(entries):
    """RECORD 相对路径中命中 share/agents-agora 段的 install.sh → 返回自 share 段起的尾段；落空 None。"""
    for e in entries:
        parts = PurePosixPath(str(e)).parts
        if parts and parts[-1] == "install.sh" and "share" in parts and "agents-agora" in parts:
            return PurePosixPath(*parts[parts.index("share"):])
    return None


def main():
    dist = metadata.distribution("agents-agora")  # Req: F192——dist 名随 pyproject name（share/agents-agora 数据面键 Req: F228 更名）
    rel = find_share_dir(dist.files or ())
    if rel is None:
        sys.exit("agora-install: 安装记录缺 share/agents-agora 数据面——分发不完整，请重装 agents-agora")
    script = dist.locate_file(rel)
    if not os.path.isfile(script):
        # locate_file 以 site-packages 为基；数据面 RECORD 形态不带 ../.. 前缀时落 sys.prefix/share
        script = Path(sys.prefix) / rel
    if not os.path.isfile(script):
        # --user 安装态：数据面落 userbase（PYTHONUSERBASE 可重定向），前两态皆不中
        script = Path(site.getuserbase()) / rel
    if not os.path.isfile(script):
        sys.exit(f"agora-install: install.sh 缺失（{script}）——分发不完整，请重装 agents-agora")  # Req: F192
    import agorad
    env = {**os.environ,
           "AGORA_PKG_ROOT": str(script.parent),
           "AGORA_AGORAD_SRC": os.path.dirname(agorad.__file__)}
    return subprocess.call(["bash", str(script)], env=env)
