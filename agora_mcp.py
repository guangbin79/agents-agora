#!/usr/bin/env python3
"""agora MCP 壳：stdio newline-JSON-RPC ↔ agorad HTTP 薄代理（零自身逻辑）。

独立单文件（Python 3 stdlib ONLY，不进 agorad 包——opencode 拉起的独立
stdio 进程）。每行一请求一应答；通知（无 id）不应答；stderr 留诊断。
Req: F218——v3+git 唯一栈（v2 静态面已删，恒 v3 模式）：tools/list 由服务端
contracts 单源生成（GET /tools：21＋sleep＝22 件；⑧ 旧名退役零广告，
ag-8015ce）；tools/call 路由 `POST /<name>` 裸正名（单面化阶段 3，
ag-a0cd5b——/v3 面删除；服务端拒旧名＝unknown_action
附正名提示；`sleep` 壳层本地休眠不走 HTTP）；arguments 内 `_token` 剥除→
X-Agora-Token 头。服务地址：
env AGORAD_URL 优先，缺省读 `$AGORA_HOME/.agora/service.json` 的 port
（lift 惰性拉起后每调用重读）。
Req: F230——冷启动竞态容错：tools 面首败（连接拒/未发现）＝daemon 未
就绪，自 lift agorad 恰一次（flock 单实例保与插件 lift 并发无害）＋3 次
退避重试（每试重读 service.json——lift 换口自愈），耗尽才报 -32000。
错误映射（负数区，message 服务原文）：400→-32602、401→-32001、403→-32003、
404→-32004、409→-32009、500→-32603；未知工具/缺牌壳内直错；服务不可达→
-32000（默认拒，安全方向）。
Req: F447——壳层模型回填（传输无关；opencode 2.6.6 插件层结构性失效）：task_create
建单前裸探 /cred_for_sid 定角色（200 worker 跳/404 回填/余安全跳），语义与两档配置
读取同 agora-plugin/core/model.ts 现行权威（无档＝禁用＝零行为差）。
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROTOCOL_VERSION = "2024-11-05"
_VERSION = "1.0.0"  # Req: F223 对齐 pyproject 单源（agorad.main._VERSION；独立单文件不 import agorad——字面量防再漂移）

_ERROR_CODES = {400: -32602, 401: -32001, 403: -32003, 404: -32004,
                409: -32009, 500: -32603}
# 测试锚（常量别名）；映射全档负数区且互异
ERROR_CODES = _ERROR_CODES

# 壳层本地 ready 面（ag-6b3783cb）：d91f8a6 动词进 MCP 广告——tools/list 服务端单源外追加（22→23 件），tools/call 本地跑 CLI（sleep 先例）
_READY_SPEC = {"name": "ready",
               "description": "全板 todo 任务可派/受阻判定（续派脚手架；本地面——壳层本地跑 agora ready --json，不经服务端）",
               "inputSchema": {"type": "object", "properties": {}, "required": []}}


def _err(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid,
            "error": {"code": code, "message": message}}


def _home():
    """AGORA_HOME 优先，缺省 ~/.agents-agora-plaza（发现/指针/lift 共源）。"""
    return os.environ.get("AGORA_HOME") or str(Path.home() / ".agents-agora-plaza")


def resolve_service():
    """服务地址：AGORAD_URL 优先；缺省读 $AGORA_HOME/.agora/service.json
    的 port（lift 惰性拉起后每调用重读）。"""
    url = os.environ.get("AGORAD_URL")
    if url:
        return url.rstrip("/")
    path = Path(_home()) / ".agora" / "service.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        port = data.get("port")
    except (OSError, ValueError, AttributeError, TypeError):
        port = None
    if not port:
        raise OSError(f"agorad 未发现（{path} 无 port 且未设 AGORAD_URL）")
    return f"http://127.0.0.1:{port}"


_V3_TOOLS = None
_TOOLS_RETRY_BACKOFF = (0.5, 1.0, 2.0)  # Req: F230 冷启动退避重试（backoff retry 覆盖 lift 就绪窗口）
_LIFTED = False  # Req: F230——本壳进程至多自 lift 一次（lift.ts ensureOnce memo 同款）


def strip_jsonc(s):
    """jsonc 注释剥离（F425 串感知同款移植：串段原样含转义，注释仅串外剥——值内 // 不误伤）。"""
    out = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == '"':  # 串段原样拷贝含转义
            j = i + 1
            while j < n and s[j] != '"':
                j += 2 if s[j] == "\\" else 1
            out.append(s[i:min(j + 1, n)])
            i = j + 1
        elif c == "/" and s[i + 1:i + 2] == "/":  # 行注释：剥至行界（\n 留给结构）
            i = s.find("\n", i)
            if i < 0:
                break
        elif c == "/" and s[i + 1:i + 2] == "*":  # 块注释：剥至 */
            e = s.find("*/", i + 2)
            i = n if e < 0 else e + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def normalize_model_options(raw):
    """非对象/两档全空→None；档值 trim、空→缺；单档缺失仅存档（model.ts 同款）。"""
    if not isinstance(raw, dict):
        return None
    out = {k: raw[k].strip() for k in ("default", "complex")
           if isinstance(raw.get(k), str) and raw[k].strip()}
    return out or None


def read_config_model_options(read=None, cwd=None):
    """F447 配置读取（独立纯函数可测）：项目级 cwd/.opencode/opencode.jsonc→.json
    覆盖全局级 XDG_CONFIG_HOME‖~/.config 下 opencode/opencode.json→.jsonc；各层
    plugins dict 项 package basename=="agora" 即匹配取 options.model（坏形落下一层）；
    裸解析败→串感知剥注释重试；坏 JSON/读失败→跳层不抛；无档＝禁用＝零行为差。
    cwd 缺省壳进程 cwd（项目层仅当壳 cwd=项目根，serve/异 cwd 部署退全局）。"""
    read = read or (lambda p: Path(p).read_text(encoding="utf-8"))
    cwd = os.getcwd() if cwd is None else cwd
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    paths = (Path(cwd) / ".opencode" / "opencode.jsonc",
             Path(cwd) / ".opencode" / "opencode.json",
             Path(base) / "opencode" / "opencode.json",
             Path(base) / "opencode" / "opencode.jsonc")
    for path in paths:
        try:
            text = read(str(path))
            try:
                cfg = json.loads(text)
            except ValueError:
                cfg = json.loads(strip_jsonc(text))  # jsonc 重试，仍败跳层
        except (OSError, ValueError):
            continue
        plugins = cfg.get("plugins") if isinstance(cfg, dict) else None
        if not isinstance(plugins, list):
            continue
        hit = next((e for e in plugins if isinstance(e, dict)
                    and isinstance(e.get("package"), str)
                    and os.path.basename(e["package"].rstrip("/")) == "agora"),
                   None)
        if hit is None:
            continue
        options = hit.get("options")
        tiers = normalize_model_options(
            options.get("model") if isinstance(options, dict) else None)
        if tiers:
            return tiers  # 首匹配坏形→本层无档，落下一层
    return None


_MODEL_OPTS = None  # Req: F447 壳 startup 读一次（惰性 memo，main() 预热）
_MODEL_OPTS_LOADED = False


def model_options():
    """两档配置（startup 读一次 memo）：None＝回填禁用。"""
    global _MODEL_OPTS, _MODEL_OPTS_LOADED
    if not _MODEL_OPTS_LOADED:
        _MODEL_OPTS_LOADED = True
        _MODEL_OPTS = read_config_model_options()
    return _MODEL_OPTS


def probe_worker_role(sid, url, timeout=2.0):
    """裸 POST /cred_for_sid 角色探测（契约已核）：严禁携 X-Agora-Token——携
    有效牌会分流 _cred_issue 对非 worker 签发 dispatcher 牌恒 200→回填静默全灭。
    纯状态码判定：200＝在飞 worker；404＝非 worker；其余/超时/异常→None
    （安全向跳过）。无牌 404 每发落一条 cred_pull 审计行（tid=None，低频可接受）。"""
    req = urllib.request.Request(
        f"{url}/cred_for_sid", method="POST",
        headers={"Content-Type": "application/json"},
        data=json.dumps({"sid": sid}, ensure_ascii=False).encode())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return None


def resolve_model_fill(args, opts):
    """就地回填 args["execution"]["model"]（model.ts resolveModelFill 权威）：
    execution 缺失→创建；在场非对象→跳过（现行守卫）；harness 显式非
    opencode（dsh/pi）→跳过；model 缺省/空→default 档、"default"/"complex"→
    换对应档（档缺失不填不动）；全名透传。"""
    if not opts:  # model.ts 同款首行守卫（backfill_model 已前置，双保险）
        return False
    raw = args.get("execution")
    has = raw is not None
    if has and not isinstance(raw, dict):
        return False
    exec_ = raw if has else {}
    harness = exec_.get("harness")
    if isinstance(harness, str) and harness != "opencode":
        return False
    model = exec_.get("model")
    if model in (None, "") or model == "default":
        tier = opts.get("default")
    elif model == "complex":
        tier = opts.get("complex")
    else:
        return False  # 全名透传（关键字无对应档已在 tier=None 落 false）
    if not tier:
        return False
    exec_["model"] = tier
    if not has:
        args["execution"] = exec_
    return True


def backfill_model(args, url):
    """F447 task_create 回填面（http_call 前改 args）：_sid 缺席/无档→跳过；
    探测 404＝非 worker→回填；200＝在飞 worker/其余→安全向跳过。"""
    opts = model_options()
    sid = args.get("_sid")
    if not opts or not sid or probe_worker_role(sid, url) != 404:
        return
    resolve_model_fill(args, opts)


def _agorad_script():
    """agorad 脚本解析序（lift.ts resolveScript 同款）：AGORAD_SCRIPT env
    逐字生效——/dev/null＝worker 隔离面毒丸防拉契约（F182，dsh/pi 容器
    传此值防误拉真 agorad；is_file 过滤会击穿它回退真脚本）；其后候选
    （$AGORA_HOME/.agora/agorad/main.py install 载荷位 → 同仓 dev 布局）
    须在盘才算。"""
    script = os.environ.get("AGORAD_SCRIPT")
    if script:
        return script
    for cand in (Path(_home()) / ".agora" / "agorad" / "main.py",
                 Path(__file__).resolve().parent / "agorad" / "main.py"):
        if cand.is_file():
            return str(cand)
    return None


def _maybe_lift():
    """Req: F230 冷启动自 lift：daemon 不在跑（tools 面首败信号）时 detached
    拉起 agorad 一次。flock 单实例（agorad.lock）保与插件 lift 并发在飞只
    活一个；AGORAD_URL 显式定位面（测试/远程）不越权代拉；OC 发现由
    agorad 自解析（main.env_config），壳零复制。"""
    global _LIFTED
    if _LIFTED or os.environ.get("AGORAD_URL"):
        return
    _LIFTED = True
    script = _agorad_script()
    if script is None:
        print("[agora_mcp] self-lift: agorad 脚本未发现（载荷位/dev 布局均缺）",
              file=sys.stderr)
        return
    try:
        subprocess.Popen(  # 故意不 wait（短命子进程成 zombie 持至壳退——每壳恰一、零 fd，评审 B 册 suggestion 接受面）
            ["python3", script], start_new_session=True,  # 脱会话（lift.ts detached 同款）
            env={**os.environ, "AGORA_HOME": _home()},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
    except OSError as e:
        # 诊断留痕（模块约定「stderr 留诊断」）：最终 -32000 只含连接层因，
        # lift 失败因不经此即丢失
        print(f"[agora_mcp] self-lift 失败: {e}", file=sys.stderr)


def _fetch_v3_tools(url):
    """单次 GET /tools：应答形状异常 raise ValueError。"""
    with urllib.request.urlopen(f"{url}/tools", timeout=30) as r:
        data = json.loads(r.read() or b"{}")
    if not isinstance(data, dict) or not isinstance(data.get("tools"), list):
        raise ValueError(f"/tools 应答形状异常: {str(data)[:80]}")
    return [t for t in data["tools"] if isinstance(t, dict)]


def _v3_tools():
    """tools/list：服务端 contracts 单源生成面（惰性缓存一次）；
    应答形状异常 raise ValueError（调用方守卫 OSError|ValueError→rid 内
    -32000，不落 serve 兜底的 id:null 应答）。
    Req: F230 冷启动竞态：opencode 会话先于 daemon lift 就绪——首败（连接
    拒/发现失）自 lift 一次＋退避重试（每试重解析 service.json，lift 换口
    自愈），重试期间不抛错不退出（stdio 挂起等就绪属正常冷启动语义），
    耗尽才抛最后错误；HTTPError/ValueError＝服务已应答，非竞态不重试。"""
    global _V3_TOOLS
    if _V3_TOOLS is not None:
        return _V3_TOOLS
    last = None
    for i, backoff in enumerate((0.0,) + _TOOLS_RETRY_BACKOFF):
        time.sleep(backoff)  # 首轮 0：零重试路径（立即成功）零新增延迟
        try:
            tools = _fetch_v3_tools(resolve_service())  # 每试重读（半写/换口自愈）
        except (urllib.error.HTTPError, ValueError):
            raise  # 服务已应答（4xx/5xx/坏形状）：非冷启动竞态
        except OSError as e:
            last = e
            if i == 0:
                _maybe_lift()
            continue
        _V3_TOOLS = tools
        return _V3_TOOLS
    raise last


def http_call(name, arguments, url=None):
    """POST <name> 裸正名：_token/_sid 剥除→头（_sid＝R25-A
    调用者真实会话 sid，服务绑主会话）；返回 (status, body)。HTTPError 亦为值。
    url＝调用方已解析位（免二次读盘＋校验/路由同源）；缺省自解析。"""
    args = dict(arguments)
    token = args.pop("_token", None)
    sid = args.pop("_sid", None)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Agora-Token"] = token
    if sid:
        headers["X-Agora-Sid"] = sid
    if url is None:
        url = resolve_service()
    req = urllib.request.Request(
        f"{url}/{name}",
        data=json.dumps(args, ensure_ascii=False).encode(),
        headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def handle(msg):
    """一条请求→一条应答 dict；通知（无 id 的非 initialize 面）返回 None。"""
    if not isinstance(msg, dict):
        return _err(None, -32600, "请求须为 JSON 对象")
    rid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        params = msg.get("params") or {}
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "agora", "version": _VERSION}}}
    if method == "tools/list":
        try:
            tools = _v3_tools()  # 冷启动容错（Req: F230）：内含自 lift＋退避重试
        except (OSError, ValueError) as e:  # 不可达/形状异常（rid 内报因）
            return _err(rid, -32000, f"服务不可达（tools）: {e}")
        return {"jsonrpc": "2.0", "id": rid,
                "result": {"tools": tools + [_READY_SPEC]}}
    if method == "tools/call":
        return _tools_call(rid, msg.get("params") or {})
    if rid is None:  # 其余通知：静默
        return None
    if method is None:
        return _err(rid, -32600, "缺 method")
    return _err(rid, -32601, f"未知方法: {method}")


def _tools_call(rid, params):
    args = params.get("arguments")
    if args is not None and not isinstance(args, dict):
        # Req: F296 非对象 arguments 回协议错带原请求 id（旧态：sleep 分支
        # AttributeError 落 id=null 的 -32603，普通工具误报 -32001 缺 _token）
        return _err(rid, -32602, "arguments 须为 JSON 对象")
    args = args or {}  # 缺席/null 同空对象（行为与现状一致）
    name = params.get("name")
    if name == "sleep":  # 壳层本地休眠（Code Mode 无 setTimeout 的补偿）
        secs = max(0, min(args.get("seconds", 30), 120))
        time.sleep(secs)
        return {"jsonrpc": "2.0", "id": rid,
                "result": {"content": [{"type": "text",
                                        "text": json.dumps({"ok": True, "waited": secs})}]}}
    if name == "ready":  # 壳层本地续派脚手架（ag-6b3783cb）：agora ready --json 全板可派/受阻
        exe = shutil.which("agora")
        if exe is None:
            return _err(rid, -32603, "PATH 未见 agora CLI——ready 为壳层本地面，"
                                     "需 agora 可执行在 PATH（或改用 CLI agora ready --json）")
        try:
            p = subprocess.run([exe, "ready", "--json"], capture_output=True,
                               text=True, encoding="utf-8", timeout=60, check=False)
            if p.returncode == 0:  # --json 恰一行（run_ready 单行 json.dumps）
                line = (p.stdout or "").strip().splitlines()[-1]
                return {"jsonrpc": "2.0", "id": rid,
                        "result": {"content": [{"type": "text",
                                                "text": json.dumps(json.loads(line), ensure_ascii=False)}]}}
            return _err(rid, -32603, f"agora ready 失败（rc={p.returncode}）: "
                                     f"{(p.stderr or '').strip()[-200:]}")
        except subprocess.TimeoutExpired:
            return _err(rid, -32603, "agora ready 超时（>60s）")
        except (OSError, ValueError, IndexError) as e:  # 拉起失败/应答非 JSON/空 stdout
            return _err(rid, -32603, f"agora ready 失败: {e}")
    if not args.get("_token"):
        return _err(rid, -32001, "缺 _token（插件未附牌）——本次调用未送达 agorad（非服务拒），稍候重试即自愈")
    try:
        tools = _v3_tools()  # 冷启动容错同 tools/list（Req: F230）
        url = resolve_service()  # 名集校验用缓存面、调用用本次读（异读无害：contracts 服务端单源）
        if name not in {t.get("name") for t in tools}:
            return _err(rid, -32602, f"未知工具: {name}")  # 服务端名集壳内直错（不烧服务 404）
        if name == "task_create":  # Req: F447 壳层模型回填（http_call 前改 args）
            backfill_model(args, url)
        status, body = http_call(name, args, url)
    except OSError as e:  # 连接拒/发现失败：lift 线索报因
        return _err(rid, -32000, f"服务不可达: {e}")
    except ValueError as e:  # tools 应答形状异常（rid 内报因，不落 id:null）
        return _err(rid, -32000, f"服务不可达（tools）: {e}")
    print(f"[agora_mcp] {name} -> {status}", file=sys.stderr)
    if status != 200:
        return _err(rid, _ERROR_CODES.get(status, -32000),
                    str(body.get("error", body)) if isinstance(body, dict)
                    else str(body))
    text = json.dumps(body, ensure_ascii=False)
    return {"jsonrpc": "2.0", "id": rid,
            "result": {"content": [{"type": "text", "text": text}]}}


def serve(lines=None, out=None):
    """stdio 主循环：一行一请求一应答；EOF 即退；坏行报 -32700 不死循环。"""
    lines = sys.stdin if lines is None else lines
    out = sys.stdout if out is None else out
    while True:
        line = lines.readline()
        if not line:  # EOF
            break
        line = line.strip()
        if not line:
            continue
        try:
            resp = handle(json.loads(line))
        except ValueError:
            resp = _err(None, -32700, f"坏 JSON 行: {line[:80]}")
        except Exception as e:  # 壳内兜底：不让单请求杀进程
            resp = _err(None, -32603, f"壳内错误: {e}")
        if resp is not None:
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()


def _is_dir(path):
    """现存目录判定（守卫专用，Req: F278）：stat 异常（EACCES/ENAMETOOLONG 等）
    一律 False＝无法确认现存即不守——只双向确认才保留指针，其余照写。"""
    try:
        return Path(path).is_dir()
    except (OSError, ValueError):
        return False


def write_pointer():
    """启动桥（gt-32c051）：解析出的 AGORA_HOME 落 ~/.agora-home 指针（单行覆盖）——
    MCP 壳是配置 env 的唯一必有进程，写指针供插件/agorad/board 无 env 时统一发现。
    Req: F278——解析出的 home 非现存目录且现指针首行指向现存目录时不写（坏 home
    不覆盖好指针，堵跨任务污染）；无指针/不可读/坏字节/旧指针失效/新 home 现存
    照写（契约不变）。
    桥面失败（HOME 只读等）不阻壳启动。"""
    home = _home()
    target = Path.home() / ".agora-home"
    tmp = target.with_name(target.name + ".tmp")
    try:
        if not _is_dir(home):  # Req: F278 守卫（留痕只走 stderr，stdout 是 JSON-RPC 通道）
            try:
                cur = target.read_text(encoding="utf-8").split("\n", 1)[0].strip()
            except (OSError, ValueError):  # ValueError＝坏字节指针，消费方同款读法：不可读即视为无好指针
                cur = ""
            if cur and _is_dir(cur):
                print(f"[agora_mcp] write_pointer: {home} 非现存目录，保留指针 {cur}",
                      file=sys.stderr)
                return
        tmp.write_text(home + "\n", encoding="utf-8")
        os.replace(tmp, target)  # 原子替换：并发读者不见 truncate 空窗（评审环 B3）
    except (OSError, ValueError):  # ValueError＝env 含坏字节的 UnicodeEncodeError 同不阻壳
        pass  # 残留 tmp 无害：下次启动覆盖


def main():
    write_pointer()
    model_options()  # Req: F447 startup 预热两档配置（惰性 memo 首读）
    serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
