"""agorad 常驻入口（Req: F380——v4 唯一贯穿装配文件；v3 入口已删）。

main 次序：load_env_file→env_config（AGORA_OC_URL 显式优先，缺席
oc.discover 自动发现；缺发现可行动报错 return 2 在 flock 前，零
agorad.lock/state 动土）→旋钮 fail-fast→_flock_singleton（撞锁
return 0＝单例目标已达成）→V4Stack(host=ProductionCompletionHost)
→serve_forever_v4（stack.start root bootstrap→root.json 五键→
service.json 七键→ready 行恰在其后；stdout 仅 ready 行零 token）。
真效果件（DiskArtifactSink/AmbientNotifier/Gitx）构造注入宿主；
store/sessions/gate_resources 由组合根 V4Stack 单源构造后迟绑同实例
（GitStore 单写者要求 gate UoW join 同一实例）。
"""
import fcntl
import hashlib
import math
import os
import signal
import socket
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):  # 脚本直启（lift/T4 拉起形态）：补包检索路径
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agorad.access.completion_host import AmbientNotifier, ProductionCompletionHost
from agorad.access.gitx import Gitx
from agorad.access.oc import Oc, discover
from agorad.compose_v4 import V4Stack, _Spawns, gate_max_concurrent_from_env
from agorad.gateverify import DiskArtifactSink
from agorad.gitstore import StorageError
from agorad.serverv4 import lifecycle_log, serve_forever_v4

_VERSION = "4.0.0"  # Req: F420——P4B-14a 版本对齐（pyproject 动态 version 唯一源）
_LOCK_PATH = "agorad.lock"  # 与 v2 时代同锁位（跨版本互斥语义沿名保留）
_HOME = None  # ag-2c7555：死行落点启动定格（~/.agora-home 指针可被升级改写，信号时重解析会拆散 started/dead 配对）


def _flock_singleton(home) -> bool:
    """flock 单实例（v2 access.store.flock_singleton 平移）：非阻塞独占
    $home/agorad.lock，fd 持有至进程退出（关闭即释放，进程死内核回收
    ——不留死锁）；占用中 False。"""
    lock = Path(home) / _LOCK_PATH
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    return True  # fd 故意不关：持锁＝进程生命周期（v2 同语义）


def pointer_home():
    """~/.agora-home 指针回退（gt-32c051：MCP 壳/install 写入的统一发现桥）；缺失/空白＝无。"""
    try:
        return ((Path.home() / ".agora-home").read_text(encoding="utf-8")
                .split("\n", 1)[0].strip() or None)  # 首行：多行指针不内嵌换行进 home
    except (OSError, ValueError):  # ValueError＝坏字节（UnicodeDecodeError 非 OSError 族）
        return None


def resolve_home():
    """AGORA_HOME 优先级 env > ~/.agora-home 指针 > 缺省 ~/.agents-agora-plaza（设计 §3）。"""
    return os.environ.get("AGORA_HOME") or pointer_home() or str(Path.home() / ".agents-agora-plaza")


def load_env_file(home=None):
    """$AGORA_HOME/.agora/agorad.env 旋钮缺省层：KEY=VALUE 逐行、# 注释、缺文件静默；
    已有 os.environ 值优先（env > env 文件 > 代码默认）。事故根因（ag-fc67bc）：
    daemon 由 supervisor 代管重生，环境干净，手工 export 随重启丢失——此层让旋钮
    （AGORA_VERIFY_TIMEOUT/AGORA_GATE_ARTIFACT_KEEP 等读取点）免疫任意重启。"""
    if home is None:
        home = resolve_home()
    try:
        lines = (Path(home) / ".agora" / "agorad.env").read_text(
            encoding="utf-8").splitlines()
    except (OSError, ValueError):  # 缺文件静默；ValueError＝坏字节（非 OSError 族）
        return {}
    loaded = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue  # 空行/注释/坏行容错跳过
        key, _, value = line.partition("=")
        key = key.strip()
        if not (key.isidentifier() and key.isascii()) or key == "AGORA_HOME":
            # 坏键容错跳过（含 export KEY=… 前缀误写：键含空格不成名）；AGORA_HOME
            # 保留键：env 文件不可重定向自身所在 home（防指针被经其发现的值反超）
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]  # 一对成对引号脱壳（手写防呆：值不需引号）
        if key in loaded:
            continue  # 重复键：首见生效，与 os.environ.setdefault 口径一致
        os.environ.setdefault(key, value)
        loaded[key] = value
    return loaded


def env_config():
    """env 解析：home 经 resolve_home（env > 指针 > 缺省）；
    OC 服务＝AGORA_OC_URL 显式优先，
    缺省读 $XDG_STATE_HOME/opencode/service.json（T5 实证发现源，password 随取）。"""
    home = resolve_home()
    url = os.environ.get("AGORA_OC_URL")
    password = os.environ.get("AGORA_OC_PASSWORD")
    if not url:
        url, found = discover()
        if password is None:
            password = found
    return home, url, password


def verify_timeout_from_env():
    """单次 env/集成 verify 上限（秒）；坏值/非有限值/非正数 fail-fast。"""
    raw = os.environ.get("AGORA_VERIFY_TIMEOUT", "300")
    try:
        timeout = float(raw)
    except ValueError:
        raise ValueError(f"AGORA_VERIFY_TIMEOUT 须为正数秒（收到 {raw!r}）") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError(f"AGORA_VERIFY_TIMEOUT 须为正数秒（收到 {raw!r}）")
    return timeout


def verify_ceiling_from_env():
    """F36 verify 硬顶（秒）；未设＝None（Gate 内缺省 4×软顶）；坏值 fail-fast 同款。
    v4 栈暂无消费点（门硬顶语义归生产 verify 单）——纯旋钮解析锚保留。"""
    raw = os.environ.get("AGORA_VERIFY_CEILING")
    if raw is None:
        return None
    try:
        ceiling = float(raw)
    except ValueError:
        raise ValueError(f"AGORA_VERIFY_CEILING 须为正数秒（收到 {raw!r}）") from None
    if not math.isfinite(ceiling) or ceiling <= 0:
        raise ValueError(f"AGORA_VERIFY_CEILING 须为正数秒（收到 {raw!r}）")
    return ceiling


def verify_infra_grace_from_env():
    """Req: F130 verify_infra 驻留宽限（秒）；坏值/非有限值/非正数 fail-fast。
    v4 栈暂无消费点（infra 宽限语义归生产 verify 单）——纯旋钮解析锚保留。"""
    raw = os.environ.get("AGORA_VERIFY_INFRA_GRACE", "1800")
    try:
        grace = float(raw)
    except ValueError:
        raise ValueError(f"AGORA_VERIFY_INFRA_GRACE 须为正数秒（收到 {raw!r}）") from None
    if not math.isfinite(grace) or grace <= 0:
        raise ValueError(f"AGORA_VERIFY_INFRA_GRACE 须为正数秒（收到 {raw!r}）")
    return grace


def quick_limits_from_env():
    """F65 quick 包络旋钮（文件数/行数，正整数）；坏值 fail-fast 同款文案风格。
    v4 栈暂无消费点（quick 门语义归生产 verify 单）——纯旋钮解析锚保留。"""
    limits = []
    for name, default in (("AGORA_QUICK_MAX_FILES", 3),
                           ("AGORA_QUICK_MAX_LINES", 30)):
        raw = os.environ.get(name, str(default))
        try:
            v = int(raw)
        except ValueError:
            raise ValueError(f"{name} 须为正整数（收到 {raw!r}）") from None
        if v <= 0:
            raise ValueError(f"{name} 须为正整数（收到 {raw!r}）")
        limits.append(v)
    return tuple(limits)


def artifact_keep_from_env():
    """F291 门产物保留旋钮（每任务最新 N 个执行产物目录，正整数）；坏值 fail-fast。"""
    raw = os.environ.get("AGORA_GATE_ARTIFACT_KEEP", "50")
    try:
        v = int(raw)
    except ValueError:
        raise ValueError(
            f"AGORA_GATE_ARTIFACT_KEEP 须为正整数（收到 {raw!r}）") from None
    if v <= 0:
        raise ValueError(f"AGORA_GATE_ARTIFACT_KEEP 须为正整数（收到 {raw!r}）")
    return v


def dispatch_probe_timeout_from_env():
    """F305 派发时 base 探针上限旋钮（秒，正整数，缺省 30）；坏值 fail-fast。
    v4 栈暂无消费点（dispatch 生产接线归 F382 族）——纯旋钮解析锚保留。"""
    raw = os.environ.get("AGORA_DISPATCH_PROBE_TIMEOUT", "30")
    try:
        v = int(raw)
    except ValueError:
        raise ValueError(
            f"AGORA_DISPATCH_PROBE_TIMEOUT 须为正整数秒（收到 {raw!r}）") from None
    if v <= 0:
        raise ValueError(
            f"AGORA_DISPATCH_PROBE_TIMEOUT 须为正整数秒（收到 {raw!r}）")
    return v


def instance_identity(home):
    """F96 稳定实例身份：hostname + AGORA_HOME realpath 的 sha256 前 8 位——
    同机同 home 跨重启恒等、异机/异 home 互异；入 Gitx 属主化 env 命名。"""
    digest = hashlib.sha256(os.path.realpath(str(home)).encode("utf-8")
                            ).hexdigest()[:8]
    return f"{socket.gethostname()}-{digest}"


def health_interval_from_env():
    """health/timer tick 节拍（秒，正数）；坏值 fail-fast（B 册 R1：serve
    段裸 float 裸穿 rc1 traceback 且已动土——旋钮 fail-fast 收敛 flock 前
    单源）。"""
    raw = os.environ.get("AGORA_HEALTH_INTERVAL", "300")
    try:
        interval = float(raw)
    except ValueError:
        raise ValueError(
            f"AGORA_HEALTH_INTERVAL 须为正数秒（收到 {raw!r}）") from None
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError(
            f"AGORA_HEALTH_INTERVAL 须为正数秒（收到 {raw!r}）")
    return interval


def port_from_env():
    """监听端口旋钮（非负 int，0＝临时口）；坏值 fail-fast（B 册 R1 同上）。"""
    raw = os.environ.get("AGORA_PORT", "0")
    try:
        port = int(raw)
    except ValueError:
        raise ValueError(f"AGORA_PORT 须为非负整数（收到 {raw!r}）") from None
    if port < 0:
        raise ValueError(f"AGORA_PORT 须为非负整数（收到 {raw!r}）")
    return port


def payload_drift_note(payload_dir=None):
    """P2-13 版本漂移自检：载荷指纹（install.sh 写入 PAYLOAD_VERSION）对
    源仓当前 HEAD——不一致＝源码已前进但未重装（重跑 install.sh＋重启
    生效）。指纹缺失（源码树直跑/pkg 模式）静默跳过；一切读取/git 失败
    静默。返回提示文本或 None（v4 main 不打 stdout——仅 ready 行纪律）。"""
    try:
        vf = (Path(payload_dir) if payload_dir
              else Path(__file__).resolve().parent) / "PAYLOAD_VERSION"
        if not vf.is_file():
            return None
        repo, pinned = (ln.strip() for ln in
                        vf.read_text(encoding="utf-8").splitlines()[:2])
        if not repo or not pinned:
            return None
        r = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                           check=False, capture_output=True, text=True,
                           timeout=2)
        if r.returncode != 0:
            return None
        head = r.stdout.strip()
        if head and head != pinned:
            return (f"版本漂移：运行载荷 {pinned[:8]} ≠ 源仓 HEAD "
                    f"{head[:8]}（{repo} 已前进——重跑 install.sh＋重启生效）")
    except Exception:  # noqa: BLE001 — 观测面静默不拦启动（v3 同口径）
        return None
    return None


def _log_signal_exit(signum, _frame):
    """信号死因留痕（gt-e38e41）：默认处置无声死，先在 stderr 记因再退。"""
    print(f"agorad exit signal={signal.Signals(signum).name}", file=sys.stderr,
          flush=True)
    if _HOME:  # 未定格＝尚无 started 行可配对，不落 dead（ag-2c7555）
        lifecycle_log(_HOME, f"dead reason={signal.Signals(signum).name}")
    raise SystemExit(128 + signum)


def main():
    """Req: F380 v4 唯一入口：旋钮解析先于一切动土（flock/存储/绑端口）
    →V4Stack 装配（host=ProductionCompletionHost 生产宿主）→serve_forever_v4
    （root bootstrap→root.json→service.json→ready 行；stdout 仅 ready）。"""
    global _HOME
    for _sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(_sig, _log_signal_exit)
    load_env_file()  # agorad.env 旋钮缺省层先行（env > 文件 > 代码默认，ag-fc67bc）
    home, oc_url, oc_password = env_config()
    _HOME = home  # 死行落点启动定格（ag-2c7555，B-F2：指针漂移防错家）
    if not oc_url:
        print("需要 AGORA_OC_URL（或 $XDG_STATE_HOME/opencode/service.json 服务发现）",
              file=sys.stderr)
        return 2  # 缺发现可行动报错在 flock 前：零 agorad.lock/state 动土
    try:  # 旋钮 fail-fast 先于 flock（坏配置零动土）
        verify_timeout = verify_timeout_from_env()
        artifact_keep = artifact_keep_from_env()
        gate_max_concurrent_from_env()
        port = port_from_env()
        health_interval = health_interval_from_env()
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    if not _flock_singleton(home):
        # 撞锁＝单例目标已达成＝成功语义（判例 108 遗留条收口，ag-b4db76）：
        # systemd Restart=on-failure 只重生非零退出，return 0 终结双出生
        # 通道撞锁循环自启。
        print("agorad 已在运行", file=sys.stderr)
        return 0
    try:  # 生产宿主与真效果件先构（store/sessions 迟绑组合根单源）
        spawns = _Spawns()  # Req: F418 到期收杀簿——gitx tracker 与三 gitx 侧代理同实例
        gitx = Gitx(instance_id=instance_identity(home),
                    spawn_tracker=spawns)
        sink = DiskArtifactSink(
            os.path.join(home, "state", "gate-artifacts"),
            keep=artifact_keep)  # 与 ArtifactService 同路径（sink 唯一长驻记录者）
        host = ProductionCompletionHost(
            gitx, sink, AmbientNotifier(), verify_timeout=verify_timeout)
        stack = V4Stack(home, host=host,
                        oc=Oc(oc_url, oc_password), gitx=gitx,
                        artifact_keep=artifact_keep, spawns=spawns)
        host.store = stack.store  # gate UoW join 语义要求同一 GitStore 实例
        host.sessions = stack.sessions
        host.gate_resources = stack.gate_resources
    except (ValueError, StorageError, OSError) as e:
        # 旋钮坏/外来账本拒开（StorageError 族）/git 缺席·坏权限·盘满等
        # 环境面（OSError 族）——干净 rc=2 报因，不泼 traceback（v3 同口径）
        print(str(e), file=sys.stderr)
        return 2
    try:  # start 内 root 落盘/账本提交同受环境保护（评审环 B-F2 平移）
        return serve_forever_v4(stack, port=port,
                                health_interval=health_interval)
    except (StorageError, OSError) as e:
        print(str(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
