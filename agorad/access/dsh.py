"""dsh worker 北向适配器（Req: F184；F428 原生化）——agorad 多 harness 指挥通道。

形态（F428 裁定：产品执行路径弃 docker）：create 宿主直拉原生进程
``dsh --profile sdk --patch <payload>/dsh-shim/cordis.worker.host.yml``——即
DeepSeek Harness SDK 运行时：stdout 专承载 newline-delimited JSON-RPC 2.0 帧，
本适配器在其 stdin/stdout 上指挥 worker 全生命周期：

- ``initialize{cwd,provider,model}``＝握手；须等应答后才能 prompt（RC
  实证：竞发直接被「SDK server is not initialized」拒）。cwd＝宿主 env
  目录（行 env_dir 原样——shim 写闸判定的会话根，与 /cred_for_sid 回流
  的 envDir 同源字串，serverv3 F428/R1）。
- ``session/prompt{sessionId,contentBlocks}``＝排一条 user 消息并唤醒
  （followup：idle 起新 turn、busy 排队）；sessionId 由客户端提供（未知
  id 惰性建 agent+session 对），故适配器自造 ``session-<uuid>`` 作为
  worker_sid 记账单值来源（与 agorad authsvc 按 sid 解析天然同源）。
- ``session.event``/``session.status`` 通知流＝会话事实（消息/工具回合/
  用量/running-idle 转换），适配器累计为 last_message/messages/session
  （健康摘要与用量原料）。

注入语义映射（任务页设计定则＋本任务容器实证落地）：
inject/inject_notify→session/prompt（唤醒 idle 起 turn）＝定则原样；
inject_silent→同通道落地——SDK 协议 0.2.2-rc.5 无免唤醒输入面
（agent.inject 仅进程内 API、jsonrpc-server handleRequest 为封闭
switch），偏差＝silent 类低频 note digest 以一次 turn 代价落上下文
（部署注记在 docs/reqs F184 条目）。

worker 进程 env：HOME/DSH_HOME＝<env>/.dsh-worker-home（每任务独立、随
env 回收）；AGORA_HOME 宿主直传；GLM key 只经进程 env 透传（部署/测试
侧供给——agorad 零凭据库接触，禁打印禁落盘）。进程 cwd＝载荷根（
host overlay 的 agora-mcp command/cwd 宿主相对解析基，F428/R2）。
MCP 接线：``dsh-shim/cordis.worker.host.yml``（宿主形态）；既有
cordis.worker.yml 留作容器夹具参照不删。

git 面（F428 原生形态自然成立）：worker＝宿主进程，任务 env＝linked
worktree，git 普通操作只信 .git 文件指针——ex-F187 的 .git 挂载面随
docker 面退役，零代码即达同语义。

PID 持久句柄（Req: F428/R3，ex-F231 容器探针/收割的进程形态化）：
``<AGORA_HOME>/state/<kind>-worker-<sha256(realpath(env))[:16]>.pid`` 记
pid＋cmdline 期望形＋starttime；判死/收割前经 /proc 复核 cmdline＋
starttime 匹配预期 worker 形态，失配＝不杀＋审计（防 PID 投毒
fail-closed）；create 前残留复核兼防同 env 双 worker（活锁在→拒 spawn
并报）。tasksvc._confirmed_dead/_harvest_prev_container 的重启后语境
语义保持（句柄全在盘，探针零内存态）。
网络故障/进程死亡→DshUnavailable（OcUnavailable 同角色）；死会话
inject 返回 False 不抛（oc 契约同款）。

HarnessRouter＝harness 分流面（create 按任务 harness 路由；注入/探活
按 sid 路由——dsh 注册表命中走 dsh，否则透传 oc；v2 main 与 v3 compose
共用本面，dispatch/health/messaging 由此分流）。
"""
import collections
import hashlib
import itertools
import json
import os
import pathlib
import signal
import stat
import subprocess
import threading
import time
import uuid

HARNESSES = ("opencode", "dsh", "pi")  # 权威值域在 contracts.HARNESSES（本处仅供
# 文档注记；路由判定用字面 "dsh"——OCR round2 #15：消双源漂移）
_DEFAULT_MODEL = "glm-gptload/glm-5.3"
_INIT_TIMEOUT = 180.0   # 握手：profile 装载＋插件树就绪
_REQ_TIMEOUT = 30.0     # 请求应答（prompt 回执即时返回）
_EVENT_CAP = 4000       # 每会话累计事件上限（用量原料/健康摘要足够，防无界内存）
_STDERR_TAIL = 60       # worker 诊断尾舱行数（失败报因用）
_KILL_GRACE_S = 10.0    # 进程组 TERM→KILL 宽限（ex-容器 10s 同口径）
_ENV_PASS = ("PATH", "LANG", "LANGUAGE", "LC_ALL", "TERM", "TMPDIR",
             "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
             "http_proxy", "https_proxy", "no_proxy")  # 白名单透传面
# （worker env 零整包继承——daemon 服务面凭据不进 worker，OCR 环 [3]）


def payload_root():
    """dsh 载荷根（仓/安装 payload 顶层：dsh-shim/＋agora-plugin/ 所在）。"""
    return pathlib.Path(__file__).resolve().parents[2]


# ---- PID 持久句柄（Req: F428/R3；pi 同源复用，禁拷贝） ----

def env_digest(env_dir):
    """确定性 env 指纹：``sha256(realpath(env))[:16]``——pidfile 判据
    （spawn/判死/收割共一判据，同 env 跨 agorad 重启稳定）。"""
    return hashlib.sha256(
        os.path.realpath(str(env_dir)).encode("utf-8")).hexdigest()[:16]


def worker_pidfile(agora_home, env_dir, kind):
    """pid 持久句柄路径：``<AGORA_HOME>/state/<kind>-worker-<digest>.pid``。"""
    return pathlib.Path(agora_home) / "state" / (
        f"{kind}-worker-{env_digest(env_dir)}.pid")


def _proc_cmdline(pid):
    with open(f"/proc/{pid}/cmdline", "rb") as f:
        return [p.decode("utf-8", "replace")
                for p in f.read().split(b"\0") if p]


def _proc_starttime(pid):
    """/proc/<pid>/stat 第 22 域——PID 复用免疫：cmdline 同形＋starttime
    同值才认活（回收 pid 换壳即失配）。comm 可含括号——取末个 ')' 后解析。"""
    with open(f"/proc/{pid}/stat", "rb") as f:
        text = f.read().decode("utf-8", "replace")
    return int(text[text.rindex(")") + 2:].split()[19])


def _pidfile_write(path, pid, argv):
    """落句柄（spawn 后即写）：pid＋cmdline 期望形＋starttime（读不到
    ＝None→复核恒失配→判死走慢通道，不阻断 create）。tmp+rename 原子
    替换（终闸 F-3：SIGKILL 崩溃窗零半截句柄）；tmp O_EXCL 防预植
    FIFO 阻塞写、rename 换目录项不跟 symlink（终闸 C-2）。"""
    try:
        starttime = _proc_starttime(pid)
    except (OSError, ValueError, IndexError):
        starttime = None
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"pid": pid, "argv": list(argv),
                       "starttime": starttime,
                       "ts_ms": int(time.time() * 1000)})
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _pidfile_read(path):
    """句柄读（worker 同 uid 可写面小文件守卫——F187 _read_gitdir_file
    同款复位，终闸 C-2）：同 inode 打开＋O_NONBLOCK＋4K 帽；非普通文件
    /超帽/坏 JSON 一律 None（fail-closed，读侧零阻塞零无界）。"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except (OSError, ValueError):
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 4096:
            return None
        raw = os.read(fd, 4097)
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)
    try:
        rec = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None


def _pidfile_clear(path):
    try:
        path.unlink()
    except OSError:
        pass


def _pid_probe(rec):
    """pidfile 复核：'alive'（进程在＋cmdline 尾段＋starttime 匹配）／
    'gone'（进程不在/僵尸——确认死）／'mismatch'（进程在但形态不符＝
    PID 复用或投毒句柄——worker 必已不在，fail-closed 不杀）。

    cmdline 尾段比对（OCR 环 [8]/[1]）：dsh/pi 为 npm 装的 Node CLI，
    binfmt_script 把 /proc/cmdline 改写为 ``[interpreter, script, args…]``
    ——精确等值恒失配（活 worker 误判死）。记帐 argv 去首后作 live
    cmdline 的尾段比对：原生二进制（全等）与 shebang 形同覆盖；PID 复
    用防线仍在 starttime 精确匹配。"""
    pid = rec.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        return "mismatch"
    if not _pid_exists(pid):
        return "gone"
    argv = rec.get("argv")
    if not isinstance(argv, list) or not argv:
        return "mismatch"
    try:
        if _proc_cmdline(pid)[-len(argv) + 1:] != argv[1:]:
            return "mismatch"
        if _proc_starttime(pid) != rec.get("starttime"):
            return "mismatch"
        return "alive"
    except (OSError, ValueError, IndexError):
        return "gone"


def _pid_exists(pid):
    """进程在且非僵尸（Z＝已亡待收——组收割语义下即死；os.kill(pid,0)
    对僵尸仍成功，不能作存活性判据）。"""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            text = f.read().decode("utf-8", "replace")
        return text[text.rindex(")") + 2:].split()[0] != "Z"
    except (OSError, ValueError, IndexError):
        return False


def _kill_group(pid):
    """进程组收割：TERM→宽限等退→KILL（create 用 start_new_session，
    pgid=pid，MCP 子进程同组同收）；组杀落空（pgid≠pid 异形）退化单杀。
    只有目标消失（含僵尸）＝True；EPERM（他 uid 世代遗物）＝False——
    活物未收不谎报（OCR 环 [5] fail-closed）；组长亡后补一发组 KILL，
    防 TERM-immune 组员溜过兜底（OCR 环 [6]）。"""
    if not _pid_exists(pid):
        return True
    denied = False
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return not _pid_exists(pid)
    except (PermissionError, OSError):
        try:
            os.kill(pid, signal.SIGTERM)  # 退化单杀（非本组形态兜底）
        except ProcessLookupError:
            return True
        except (PermissionError, OSError):
            denied = True
    deadline = time.monotonic() + _KILL_GRACE_S
    while time.monotonic() < deadline:
        if not _pid_exists(pid):
            if not denied:
                try:  # 组员幸存兜底：组长亡≠组亡，补一发组 KILL
                    os.killpg(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            return not denied
        time.sleep(0.05)
    for fn in (os.killpg, os.kill):  # 组 KILL→单杀兜底（同上异形）
        try:
            fn(pid, signal.SIGKILL)
        except ProcessLookupError:
            if fn is os.killpg:
                continue  # 组空≠目标亡（pgid≠pid 异形）——落单杀复核
            return not _pid_exists(pid)
        except (PermissionError, OSError):
            continue
    time.sleep(0.1)
    return not _pid_exists(pid) and not denied


def _audit_pidfile(agora_home, kind, env_dir, event, rec):
    """句柄复核异常审计（失配不杀等 fail-closed 动作落 jsonl——排障
    报因面；全程 best-effort：半可信句柄的畸形域不穿透收割链，
    终闸 F-4）。"""
    try:
        argv = rec.get("argv")
        line = json.dumps({
            "ts_ms": int(time.time() * 1000), "kind": kind, "event": event,
            "env": str(env_dir)[:200],
            "recorded_pid": rec.get("pid"),
            "recorded_argv": (argv if isinstance(argv, list) else [])[:8]},
            ensure_ascii=False, default=str)
        p = pathlib.Path(agora_home) / "state" / (
            f"{kind}-worker-pidfile-audit.jsonl")
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass  # 审计尽力而为（盘满/畸形域不阻断收割主链）


def _ensure_alive_or_refuse(agora_home, env_dir, kind, exc):
    """create 前句柄复核（Req: F428/R3 双 worker 防线）：活锁在→拒
    spawn 并报；残留（死/失配/坏形）即清零放行（幂等回收）。"""
    if not agora_home:
        return
    pf = worker_pidfile(agora_home, env_dir, kind)
    rec = _pidfile_read(pf)
    if rec is None:
        return
    if _pid_probe(rec) == "alive":
        raise exc(f"同 env 活 worker 在场（pid={rec.get('pid')}）"
                  "——拒 spawn 防双 worker")
    _pidfile_clear(pf)


def _probe_dead(agora_home, env_dir, kind):
    """判死探针（进程形态，ex-F231 容器探针）：句柄缺席＝False 免判
    fail-open（ex-无名容器口径）；进程不在/形态失配＝True 确认死。"""
    if not agora_home:
        return False
    rec = _pidfile_read(worker_pidfile(agora_home, env_dir, kind))
    if rec is None:
        return False
    return _pid_probe(rec) != "alive"


def _terminate_by_handle(agora_home, env_dir, kind):
    """收割（进程形态，ex-docker rm -f）：句柄复核匹配才杀（进程组
    TERM→KILL）；失配＝不杀＋审计（防 PID 投毒 fail-closed）；句柄
    缺席＝False no-op。杀/清句柄后回执。读→判→清入 spawn 串行锁
    （终闸 F-2：与 create 落账互斥——并发收割不得删新落账句柄）。"""
    if not agora_home:
        return False
    pf = worker_pidfile(agora_home, env_dir, kind)
    with _spawn_lock(kind, env_dir):
        rec = _pidfile_read(pf)
        if rec is None:
            return False
        verdict = _pid_probe(rec)
        if verdict == "alive":
            ok = _kill_group(rec["pid"])
        else:
            ok = verdict == "gone"  # 已死即无事可收；失配＝拒杀（负例）
            _audit_pidfile(agora_home, kind, env_dir,
                           f"harvest_skip_{verdict}", rec)
        _pidfile_clear(pf)
        return ok


def _terminate_proc(proc):
    """Popen 持有的活 worker 收口：进程组 TERM→宽限→KILL；组杀无对象
    时退化单杀（Popen 竞窗兜底）。stdin EOF 关停归调用方持锁执行
    （终闸 F-1：无锁 close 与 _rpc 写帧竞窗——pi 同款教训）。"""
    if proc.poll() is not None:
        return
    _kill_group(proc.pid)
    try:
        proc.wait(timeout=_KILL_GRACE_S)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        try:
            proc.kill()
        except OSError:
            pass


# ---- 同 env spawn 串行锁（OCR 环 TOCTOU 修复）：refuse 复核→spawn→
# pidfile 落账的临界区 per env 串行——并发车道（HTTP 派发线程×health
# tick 重派）双双过复核的窗即同 env 双 worker；ex-docker --name 硬冲突
# 的原子拒斥由锁恢复（跨进程双 daemon 不在本锁域——同 docker 面同域）。
# 有界条带池（OCR 环 R2 [2]）：per-env 建锁无淘汰＝长驻 daemon 逐任务
# 累计；64 条带同 env 恒同带（互斥保持）、跨 env 概率并串（无害）。 ----
_SPAWN_STRIPE_N = 64
_SPAWN_LOCKS = [threading.Lock() for _ in range(_SPAWN_STRIPE_N)]


def _spawn_lock(kind, env_dir):
    digest = env_digest(env_dir) + kind
    return _SPAWN_LOCKS[int(digest[:8], 16) % _SPAWN_STRIPE_N]


class DshUnavailable(Exception):
    """dsh worker 不可达/应答错误（OcUnavailable 同角色）。"""

    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


class _Pending:
    __slots__ = ("event", "result", "error")

    def __init__(self):
        self.event = threading.Event()
        self.result = None
        self.error = None


class _Worker:
    """一个原生 worker 会话：dsh 进程＋JSON-RPC 传输＋事件账。"""

    def __init__(self, sid, env_dir, dsh_home, created_ms):
        self.sid = sid
        self.env_dir = str(env_dir)
        self.dsh_home = str(dsh_home)
        self.created_ms = created_ms
        self.pidfile = None         # 句柄路径（spawn 落账回填——单一真源）
        self.proc = None            # spawn 后回填
        self.status = None          # session.status：running/idle
        self.idle_ms = 0            # 末次 idle 转换时刻（busy=updated>idle 口径）
        self.last_event_ms = created_ms
        self.events = []            # session.event 的 event 体（顺序累计）
        self.calls = {}             # tool callId -> 工具名（tool/result 配名）
        self.pending = {}           # rpc id -> _Pending
        self.ids = itertools.count(1)
        self.lock = threading.Lock()
        self.stderr_tail = collections.deque(maxlen=_STDERR_TAIL)
        self.dead_reason = None


class Dsh:
    """dsh worker 原生会话适配器：Oc 同形消费面（create/inject×3/alive/
    session/last_message/messages/probe/models）；spawn 可注入桩（测试）。"""

    def __init__(self, repo_root=None, home=None, *,
                 model=None, glm_key_env="GLM_API_KEY", spawn=None):
        self.repo_root = str(pathlib.Path(repo_root or payload_root()))
        self.home = home  # None＝create 时取进程 env AGORA_HOME
        self.model = model or _DEFAULT_MODEL
        self._glm_key_env = glm_key_env
        self._spawn = spawn or subprocess.Popen
        self._workers = {}          # sid -> _Worker
        self._lock = threading.RLock()

    # ---- Oc 同形消费面 ----

    def create(self, env_dir, boot, title=None, model=None) -> str:
        """建原生 worker 会话：boot 文本作首条 prompt（followup 起首 turn）。

        dsh-home＝<env>/.dsh-worker-home（每任务独立、随 env 回收）；
        会话 cwd＝宿主 env 目录（行 env_dir 原样——shim 写闸比对域）；
        进程 cwd＝载荷根（host overlay MCP 相对解析基）。返回自造 sid
        （session-<uuid>）。title 无 SDK 通道（运行时禁模型标题）——接受
        形参但不落地。"""
        env_dir = str(pathlib.Path(env_dir))
        agora_home = str(self.home or os.environ.get("AGORA_HOME") or "")
        if not os.path.isdir(env_dir):
            raise DshUnavailable(f"env 不在盘: {env_dir}")
        if not agora_home or not os.path.isdir(agora_home):
            raise DshUnavailable(f"AGORA_HOME 不可用（{agora_home!r}）")
        key = self._glm_key()
        if not key:
            raise DshUnavailable(
                "GLM key 缺失（进程 env GLM_API_KEY 或 opencode 凭据库）")
        dsh_home = pathlib.Path(env_dir) / ".dsh-worker-home"
        dsh_home.mkdir(parents=True, exist_ok=True)
        route = model or self.model
        if "/" not in route:  # OCR round2 #13：坏形早拒（契约口径）
            raise DshUnavailable(
                f"model 须为 provider/model 形（收到 {route!r}）")
        provider, mname = route.split("/", 1)
        sid = f"session-{uuid.uuid4()}"
        w = _Worker(sid, env_dir, dsh_home, _now_ms())
        # Req: F428/R3 spawn 临界区（同 env 串行）：句柄复核（活锁在→拒
        # spawn 防双 worker；残留即清零）→spawn→pidfile 落账——原子域防
        # 并发车道双双过复核（OCR 环 TOCTOU）
        with _spawn_lock("dsh", env_dir):
            _ensure_alive_or_refuse(agora_home, env_dir, "dsh",
                                    DshUnavailable)
            try:  # spawn 纳入契约 try（评审 B 册 S1：dsh 缺失→DshUnavailable
                # 而非裸 FileNotFoundError 穿透 OcUnavailable 同角色契约）
                argv = self._argv()
                w.proc = self._spawn(argv,
                                     stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True,
                                     encoding="utf-8", errors="replace",
                                     env=self._worker_env(dsh_home,
                                                          agora_home, key),
                                     cwd=self.repo_root,  # 载荷根（MCP 相对基）
                                     start_new_session=True)  # 组收割（R3）
            except OSError as e:
                raise DshUnavailable(f"dsh worker 拉起失败: {e}") from e
            w.pidfile = worker_pidfile(agora_home, env_dir, "dsh")
            try:  # 句柄落账败＝worker 失管（双 worker 防线盲区）——即收口
                _pidfile_write(w.pidfile, w.proc.pid, argv)
            except OSError as e:  # OCR 环 [4]：契约内报因＋无孤儿
                self._kill(w)
                raise DshUnavailable(f"pidfile 落盘失败: {e}") from e
        threading.Thread(target=self._read, args=(w,), daemon=True,
                         name=f"dsh-io-{sid[:16]}").start()
        threading.Thread(target=self._drain_stderr, args=(w,), daemon=True,
                         name=f"dsh-err-{sid[:16]}").start()
        try:
            self._rpc(w, "initialize", {
                "cwd": env_dir, "provider": provider,
                "model": mname}, timeout=_INIT_TIMEOUT)
            self._rpc(w, "session/prompt", {
                "sessionId": sid,
                "contentBlocks": [{"type": "text", "text": boot}]})
        except Exception as e:
            self._kill(w)
            raise DshUnavailable(f"dsh worker 启动失败: {e}") from e
        with self._lock:
            self._workers[sid] = w
        return sid

    def inject(self, sid, text, model=None) -> bool:
        """唤醒注入（定则 inject/inject_notify→session_prompt）：排 user 消息。"""
        return self._prompt(sid, text)

    def inject_notify(self, sid, text) -> bool:
        return self._prompt(sid, text)

    def inject_silent(self, sid, text) -> bool:
        """免通知注入→同通道落地（SDK 协议无免唤醒面，模块 docstring 偏差注）。"""
        return self._prompt(sid, text)

    def _prompt(self, sid, text) -> bool:
        w = self._get(sid)
        if w is None:
            return False  # 未知会话：oc inject 契约同款（False 不抛）
        try:
            self._rpc(w, "session/prompt", {
                "sessionId": sid,
                "contentBlocks": [{"type": "text", "text": text}]})
            return True
        except DshUnavailable:
            return False  # 进程死/传输败＝死会话口径（上游同败兜底）

    def alive(self, sid) -> bool:
        w = self._get(sid)
        return w is not None and w.proc is not None and w.proc.poll() is None

    def session(self, sid):
        """会话态（F28 busy 口径：time.updated>idle＝回合进行中）。"""
        w = self._get(sid)
        if w is None or not self.alive(sid):
            return None
        with w.lock:
            return {"id": sid, "status": w.status,
                    "time": {"created": w.created_ms,
                             "updated": w.last_event_ms, "idle": w.idle_ms}}

    def last_message(self, sid):
        """会话末条消息投影（F52 stalled 摘要原料：role/type＋tool 名＋created）。"""
        w = self._get(sid)
        if w is None:
            return None
        with w.lock:
            for ev in reversed(w.events):
                m = _message_view(ev, w.calls)
                if m is not None:
                    return m
        return None

    def messages(self, sid) -> list:
        """会话消息投影全量（F57 用量原料：assistant 带用量字段）。"""
        w = self._get(sid)
        if w is None:
            return []
        with w.lock:
            calls = dict(w.calls)
            events = list(w.events)
        return [m for m in (_message_view(ev, calls) for ev in events)
                if m is not None]

    def probe(self) -> dict:
        return {"ok": True}

    def worker_dead(self, env_dir) -> bool:
        """Req: F428/R3 判死探针（进程形态）：pidfile＋/proc 复核——
        进程不在/形态失配＝确认死；活锁在＝False；句柄缺席＝False 免判
        （fail-open，ex-无名容器口径）。"""
        return _probe_dead(self._agora_home(), env_dir, "dsh")

    def terminate_env(self, env_dir) -> bool:
        """Req: F428/R3 收割面：句柄复核匹配→进程组杀；失配→不杀＋审计
        （fail-closed 防投毒）；句柄缺席＝False no-op。"""
        return _terminate_by_handle(self._agora_home(), env_dir, "dsh")

    def models(self) -> list:
        """候选模型最小面（host overlay 钉死的 gpt-load 路由单模）。"""
        return [self.model]

    # ---- 装配/测试面 ----

    def has(self, sid) -> bool:
        """sid 注册表命中（HarnessRouter 按 sid 分流的判据）。"""
        with self._lock:
            return sid in self._workers

    def close(self):
        """收口：shutdown 全部 worker（进程组杀＋句柄清）。"""
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for w in workers:
            self._kill(w)

    # ---- 内部 ----

    def _argv(self):
        """原生 worker argv（Req: F428）：宿主直拉 dsh sdk profile，patch
        指宿主形态 overlay（MCP command/cwd 宿主相对——载荷根解析）。"""
        return ["dsh", "--profile", "sdk", "--patch",
                str(pathlib.Path(self.repo_root) / "dsh-shim"
                    / "cordis.worker.host.yml")]

    def _worker_env(self, dsh_home, agora_home, key):
        """worker 进程 env——白名单面（OCR 环 [3]：ex-docker -e 同域，
        不整包继承 daemon env；AGORA_OC_PASSWORD 等服务面凭据零透出）。
        GLM key 只经进程 env；HOME/DSH_HOME＝任务级 dsh-home；
        AGORAD_SCRIPT=/dev/null 防拉真 agorad 毒丸；代理/局域网形态显式
        透传（gpt-load 127.0.0.1 直达）。"""
        env = {k: os.environ[k] for k in _ENV_PASS if k in os.environ}
        env.update({
            self._glm_key_env: key,
            "HOME": str(dsh_home), "DSH_HOME": str(dsh_home),
            "AGORA_HOME": str(agora_home),
            "AGORAD_SCRIPT": "/dev/null",
            "DSH_PERMISSION_MODE": "danger-full-access",
            "DSH_APPROVAL_POLICY": "never"})
        return env

    def _agora_home(self):
        home = str(self.home or os.environ.get("AGORA_HOME") or "")
        return home if home and os.path.isdir(home) else None

    def _get(self, sid):
        with self._lock:
            return self._workers.get(sid)

    def _glm_key(self):
        """GLM key 只经进程 env（部署/测试侧供给——提取式纪律归调用方，
        agorad 自身零凭据库接触；禁打印禁落盘）。"""
        return os.environ.get(self._glm_key_env, "").strip()

    def _rpc(self, w, method, params, timeout=_REQ_TIMEOUT):
        if w.proc is None or w.proc.poll() is not None:
            raise DshUnavailable(f"{w.sid}: dsh 进程已退出")
        with w.lock:  # rid 分配与帧写同锁：并发 _rpc 的 write+flush 原子化
            # （OCR round2 #11：JSON-RPC 帧常超 PIPE_BUF，无锁串行即交错帧）
            rid = next(w.ids)
            p = _Pending()
            w.pending[rid] = p
            frame = json.dumps({"jsonrpc": "2.0", "id": rid,
                                "method": method, "params": params})
            try:
                w.proc.stdin.write(frame + "\n")
                w.proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError) as e:
                # ValueError＝对已 close 的 stdin 写（_kill 竞窗，B 册 D 同款）
                w.pending.pop(rid, None)
                raise DshUnavailable(
                    f"{w.sid}: stdin 断（进程死亡）: {e}") from e
        if not p.event.wait(timeout):
            with w.lock:
                w.pending.pop(rid, None)
            raise DshUnavailable(f"{w.sid}: {method} 应答超时 {timeout}s")
        if p.error is not None:
            raise DshUnavailable(
                f"{w.sid}: {method} 拒: {p.error}", status=-32603)
        return p.result

    def _read(self, w):
        """stdout 读者：按帧分派（id→pending 应答；method→通知记账）。"""
        try:
            for line in w.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    frame = json.loads(line)
                except ValueError:
                    continue  # 坏帧忽略（协议口径：格式错误行被忽略）
                if not isinstance(frame, dict):
                    continue
                rid = frame.get("id")
                if "method" not in frame and rid is not None:
                    with w.lock:
                        p = w.pending.pop(rid, None)
                    if p is not None:
                        err = frame.get("error")
                        if err is not None and not isinstance(err, dict):
                            err = {"message": str(err)}  # OCR round2 #14
                        if err is not None:
                            p.error = (err or {}).get(
                                "message", "unknown error")
                        else:
                            p.result = frame.get("result")
                        p.event.set()
                    continue
                try:
                    self._notify(w, frame)
                except Exception:
                    # 评审环 B 册 W2：单帧形状漂移只丢该帧不杀读线程——
                    # 读线程死＝进程活而无人应答（inject 恒超时的僵尸态）。
                    continue
        except Exception:
            pass  # 进程退出/管道关闭：读者自然收尾（alive 由 proc.poll 判）
        finally:
            with w.lock:
                for p in w.pending.values():
                    p.error = "dsh 进程退出"
                    p.event.set()
                w.pending.clear()
                # 评审环 B 册 W3：进程亡后注册表条目瘦身（保留近窗诊断史，
                # 防 daemon 长驻逐任务累计内存）
                del w.events[:-50]
                w.calls.clear()

    def _notify(self, w, frame):
        method = frame.get("method")
        params = frame.get("params")
        if not isinstance(params, dict):  # B 册 W2：形状守卫
            params = {}
        if method == "session.status":
            with w.lock:
                w.status = params.get("status")
                if params.get("status") == "idle":
                    w.idle_ms = _now_ms()
                w.last_event_ms = _now_ms()
            return
        if method == "session.event":
            ev = params.get("event")
            if not isinstance(ev, dict):
                return
            data = ev.get("data")
            if not isinstance(data, dict):  # B 册 W2：形状守卫
                data = {}
            with w.lock:
                w.last_event_ms = max(w.last_event_ms, _safe_ms(
                    ev.get("time"), w.last_event_ms))
                if ev.get("type") == "tool/call":
                    name = data.get("name")
                    call_id = data.get("callId")
                    if name and call_id:
                        w.calls[call_id] = name
                w.events.append(ev)
                if len(w.events) > _EVENT_CAP:
                    del w.events[:-_EVENT_CAP]
                if len(w.calls) > _EVENT_CAP:  # 与 events 同窗截断（评审
                    # C 册 suggestion：防长驻会话 callId 无界累计）
                    for stale in list(w.calls)[:len(w.calls) - _EVENT_CAP // 2]:
                        del w.calls[stale]

    def _drain_stderr(self, w):
        try:
            for line in w.proc.stderr:
                with w.lock:
                    w.stderr_tail.append(line.rstrip("\n"))
        except Exception:
            pass

    def _kill(self, w):
        try:
            if w.proc is not None and w.proc.poll() is None:
                try:
                    with w.lock:  # 与 _rpc 写帧互斥（终闸 F-1，pi 同款）
                        w.proc.stdin.close()  # EOF＝SDK 有界关停
                except (OSError, ValueError):
                    pass
                _terminate_proc(w.proc)
        finally:
            if w.pidfile is not None:  # 句柄单一真源（OCR 环 [7]）
                _pidfile_clear(w.pidfile)
            with self._lock:
                self._workers.pop(w.sid, None)


def _now_ms():
    return int(time.time() * 1000)


def _safe_ms(value, fallback):
    """数值时间戳宽容提取（评审 B 册 W2：ISO 串/布尔/None 回退不抛）。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    return fallback


def _message_view(ev, calls):
    """session.event→Oc 消息投影（role/type＋content parts＋time.created）。

    F52 摘要消费面：role 或 type；content 内 tool part 带 name（opencode
    形状）；assistant 附 usage（F57 用量原料）。非消息类事件回 None。"""
    etype = ev.get("type")
    data = ev.get("data")
    if not isinstance(data, dict):  # 评审 B 册 W2：形状守卫
        data = {}
    # user/message 载荷直落 data（实测）；assistant/tool 包在 data.message。
    msg = data.get("message")
    if not isinstance(msg, dict):
        msg = data
    if etype in ("user/message", "assistant/message"):
        content = []
        for blk in (msg.get("content")
                    if isinstance(msg.get("content"), list) else []):
            if isinstance(blk, str):  # 实测：纯文本 user 消息＝字符串块直落
                if blk:
                    content.append({"type": "text", "text": blk})
            elif isinstance(blk, dict):
                text = blk.get("text")
                if text:
                    content.append({"type": "text", "text": str(text)})
        if not content and not msg.get("role"):
            return None  # 无信号帧（形状漂移残余——B 册 W2 收口）
        out = {"type": etype.split("/")[0], "role": msg.get("role"),
               "content": content,
               "time": {"created": _safe_ms(ev.get("time"), _now_ms())}}
        if etype == "assistant/message":
            usage = msg.get("usage") or {}
            out["usage"] = {
                "inputTokens": usage.get("inputTokens"),
                "outputTokens": usage.get("outputTokens"),
                "totalTokens": usage.get("totalTokens")}
        return out
    if etype == "tool/result":
        name = calls.get(msg.get("toolCallId") or data.get("callId"), "tool")
        return {"type": "tool", "role": "tool",
                "content": [{"type": "tool", "name": name}],
                "time": {"created": _safe_ms(ev.get("time"), _now_ms())}}
    return None


class HarnessRouter:
    """harness 分流面（Req: F184/F191）——v2 main 与 v3 compose 共用。

    create 按任务 harness 路由（dsh/pi 缺席即拒＝can_spawn 熔断口径）；
    注入/探活按 sid 路由：dsh/pi 注册表命中各归其主，否则透传 oc。
    probe/models 恒走 oc（doctor 面口径不变）。model 仅显式携带时透传（
    v3 oc inject 两参面不被 v2 专属 kwarg 打爆）。Req: F231/F428 判死
    探针 confirmed_dead/世代 generation/收割 terminate_env 按 harness
    分流（探针路由与 create 同款——行 harness 权威，非 sid 注册表）。"""

    def __init__(self, oc, dsh=None, pi=None):
        self._oc = oc
        self._dsh = dsh
        self._pi = pi

    def _route(self, sid):
        if self._dsh is not None and self._dsh.has(sid):
            return self._dsh
        if self._pi is not None and self._pi.has(sid):
            return self._pi
        return self._oc

    def create(self, env, boot, title=None, model=None, harness=None):
        if harness == "dsh":
            if self._dsh is None:
                raise DshUnavailable(
                    "harness=dsh 未配置（Dsh 适配器缺席）——部署注记 docs/reqs")
            return self._dsh.create(env, boot, title=title, model=model)
        if harness == "pi":  # Req: F191
            if self._pi is None:
                from agorad.access.pi import PiUnavailable  # 惰性防环
                raise PiUnavailable(
                    "harness=pi 未配置（Pi 适配器缺席）——部署注记 docs/reqs")
            return self._pi.create(env, boot, title=title, model=model)
        return self._oc.create(env, boot, title=title, model=model)

    def inject(self, sid, text, model=None):
        r = self._route(sid)
        if model is None:
            return r.inject(sid, text)
        return r.inject(sid, text, model=model)

    def inject_silent(self, sid, text):
        return self._route(sid).inject_silent(sid, text)

    def inject_notify(self, sid, text):
        return self._route(sid).inject_notify(sid, text)

    def alive(self, sid):
        return self._route(sid).alive(sid)

    def session(self, sid):
        return self._route(sid).session(sid)

    def terminate(self, sid):
        # Req: F223 worker 收割终止面（v1＝oc 宿主；tasksvc 恒按任务
        # harness 闸在非 oc 宿主跳过收割，路由面仅 oc sid）
        return self._route(sid).terminate(sid)

    # ---- Req: F231/F428 判死探针/世代/收割（harness 路由） ----

    def generation(self):
        """oc 服务世代（发现面同源）；face 缺 generation 面/读失＝None 免判。"""
        fn = getattr(self._oc, "generation", None)
        if not callable(fn):
            return None
        try:
            return fn()
        except Exception:
            return None

    def confirmed_dead(self, harness, worker_gen=None, env_dir=None) -> bool:
        """Req: F231/F428 判死探针（宿主级证据，harness 路由——create
        同款按 harness 分流）：oc＝世代比对（行记世代 vs 当前世代，失配
        ＝服务重启前会话物理不可能存活）；dsh/pi＝进程句柄探针（pidfile
        ＋/proc 复核，进程不在/形态失配＝确认死）。恒 False＝活/免判
        （探测不可达 fail-open，③ 通道；行无世代证据＝免判——前代派发
        行）。"""
        if harness == "dsh" and self._dsh is not None:
            return bool(env_dir) and self._dsh.worker_dead(env_dir)
        if harness == "pi" and self._pi is not None:
            return bool(env_dir) and self._pi.worker_dead(env_dir)
        cur = self.generation()
        return bool(cur) and bool(worker_gen) and cur != worker_gen

    def terminate_env(self, harness, env_dir):
        """Req: F231/F428 dsh/pi 收割面（确认死旁路专用——进程组杀＋
        /proc 复核失配不杀）；oc 宿主收割走 terminate(sid) 既有面
        （本面恒 False）。"""
        if harness == "dsh" and self._dsh is not None:
            return self._dsh.terminate_env(env_dir)
        if harness == "pi" and self._pi is not None:
            return self._pi.terminate_env(env_dir)
        return False

    def last_message(self, sid):
        return self._route(sid).last_message(sid)

    def messages(self, sid):
        return self._route(sid).messages(sid)

    def probe(self):
        return self._oc.probe()

    def models(self):
        return self._oc.models()
