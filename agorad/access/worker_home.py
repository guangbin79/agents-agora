"""worker 容器暂存 home（Req: F409）——最小凭据面暂存（恰两样）。

生产 AGORA_HOME 整树只读挂进容器＝root 牌（0600 同 uid）、他 worker 牌与账本
全可读。容器只需两样，本模块把它们暂存到真实 home 的隔离子树
``<home>/.agora/worker-home/<sha16(realpath(env))>/``（与容器名同派生，
dsh.container_name 共用 env_key），以只读挂载顶替整 home 挂载——真实 home
永不进容器：

- ``.agora/service.json``：七键 v4 形整文件副本（F384 发现面恰七键 fail-closed，
  两键形弄断容器 MCP 面；七键均无密钥）。每次 spawn 重拷，daemon 重启换口由此覆盖。
- ``bootstrap/<pid>/<sid>/s<digest>/credential.token``：本 worker 自己的牌，
  0600 普通文件副本（禁符号/硬链接），bind 成功后由 compose_v4 的 identity 面补拷。
  只暂存 token 不暂存指针——指针残留会让容器恒走①态 bind 重放（operation 账
  过期后重执行必败）。

目录 0700、token 0600；真实 home 其余读取面（root.json/inactive-repos/
dangerous-tools/email.json/state 子树）零暴露；禁放进任务 env 目录（env 可写
挂载，worker 能改暂存 service.json 指向假 daemon）。会话登记行 sessions.jsonl
（worker-home 根，容器不可见）＝sid→env 持久映射，供 bind 面回退查询与清扫；
追加式不压缩重写（评审环 B 册 W1/S1：压缩读→replace 竞窗会吞并发新 env 唯一
行＝其暂存目录从此不可清扫、坏行全文件解析会永久禁用清扫——两者均不可接受，
行累积 ~100B/条换确定性，消失 env 陈旧行无害：暂存目录已删→stage_token no-op）。
"""
import hashlib
import json
import os
import pathlib
import shutil

_DIR_MODE = 0o700
_TOKEN_MODE = 0o600
_ROOT_REL = ".agora/worker-home"
_REGISTRY = "sessions.jsonl"


def env_key(env_dir):
    """sha256(realpath(env))[:16]——与 dsh.container_name 同派生（单源）。"""
    return hashlib.sha256(
        os.path.realpath(str(env_dir)).encode("utf-8")).hexdigest()[:16]


def staged_dir(home, env_dir):
    """暂存 home 绝对路径（真实 home 下隔离子树＝容器只读挂载点）。"""
    return pathlib.Path(home) / _ROOT_REL / env_key(env_dir)


def prepare(home, env_dir):
    """spawn 前暂存基座：建目录（0700）＋service.json 每次重拷（0600，覆写
    ＝daemon 重启换口由此进容器）。返回暂存路径 str；源缺失/盘错 OSError
    穿透——调用方按不可用契约转译（DshUnavailable 等）。"""
    data = (pathlib.Path(home) / ".agora" / "service.json").read_bytes()
    d = staged_dir(home, env_dir)
    d.mkdir(parents=True, exist_ok=True)
    (d / ".agora").mkdir(exist_ok=True)
    for p in (d.parent, d, d / ".agora"):  # mkdir mode 受 umask 影响，全链收紧
        os.chmod(p, _DIR_MODE)
    svc = d / ".agora" / "service.json"
    svc.write_bytes(data)
    os.chmod(svc, _TOKEN_MODE)
    return str(d)


def record_session(home, env_dir, sid):
    """登记行追加（O_APPEND 单行原子；worker-home 根，容器不可见）。"""
    row = json.dumps({"sid": str(sid), "env": os.path.realpath(str(env_dir))},
                     sort_keys=True) + "\n"
    root = pathlib.Path(home) / _ROOT_REL
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, _DIR_MODE)
    fd = os.open(root / _REGISTRY,
                 os.O_WRONLY | os.O_CREAT | os.O_APPEND, _TOKEN_MODE)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(row)


def session_env(home, sid):
    """登记行回退查询（内存映射缺失——跨重启 bind 重放缝）。末次命中优先。"""
    try:
        with open(pathlib.Path(home) / _ROOT_REL / _REGISTRY,
                  encoding="utf-8") as f:
            env = None
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("sid") == str(sid):
                    env = row.get("env")
            return env
    except OSError:
        return None


def _seg(name):
    seg = str(name)
    if not seg or seg in (".", "..") or "/" in seg or os.sep in seg:
        raise ValueError(seg)
    return seg


def stage_token(home, env_dir, principal_id, session_id):
    """bind 成功后补拷该 worker 自己的牌（0600 普通文件副本；多 s 目录取
    mtime 最新，与插件 locateBootstrap 同判据）。暂存基座缺席（oc 会话等未
    prepare 面）或源缺席→False no-op。"""
    d = staged_dir(home, env_dir)
    if not d.is_dir():
        return False
    try:
        pid, sid = _seg(principal_id), _seg(session_id)
        src_root = pathlib.Path(home) / "bootstrap" / pid / sid
        sdirs = sorted(
            (p for p in src_root.iterdir()
             if p.name.startswith("s") and (p / "credential.token").is_file()),
            key=lambda p: (p / "credential.token").stat().st_mtime, reverse=True)
        sdir = sdirs[0]
        token = (sdir / "credential.token").read_bytes()
    except (OSError, IndexError, ValueError):
        return False
    dst = d / "bootstrap" / pid / sid / sdir.name
    dst.mkdir(parents=True, exist_ok=True)
    for p in (d / "bootstrap", d / "bootstrap" / pid,
              d / "bootstrap" / pid / sid, dst):  # 中间链 umask 泄松全收紧
        os.chmod(p, _DIR_MODE)
    tf = dst / "credential.token"
    tf.write_bytes(token)
    os.chmod(tf, _TOKEN_MODE)
    return True


def drop_env(home, env_dir):
    """env 回收随行清扫（Req: F410）：rmtree 暂存子树（键单源 env_key）＋
    registry 追加墓碑行 {"sid": s, "env": null}——追加式不压缩重写口径不破
    （评审环 B 册 W1/S1）；session_env 末次命中 null＝解析落空（该 sid 不再
    解析到已回收 env），sweep 读非 str env 跳过。返回墓碑行数。"""
    target = os.path.realpath(str(env_dir))
    shutil.rmtree(staged_dir(home, env_dir), ignore_errors=True)
    root = pathlib.Path(home) / _ROOT_REL
    try:
        lines = (root / _REGISTRY).read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    sids = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue  # 坏行逐行容错（同 sweep/session_env）
        if (isinstance(row, dict) and row.get("env") == target
                and isinstance(row.get("sid"), str)):
            sids.append(row["sid"])
    for sid in sids:
        row = json.dumps({"sid": sid, "env": None}, sort_keys=True) + "\n"
        fd = os.open(root / _REGISTRY,
                     os.O_WRONLY | os.O_CREAT | os.O_APPEND, _TOKEN_MODE)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(row)
    return len(sids)


def sweep(home, on_disk=None):
    """create() 时清扫 env 已消失的条目：rmtree 暂存目录。判据 on_disk 注入
    gitx.env_on_disk（缺省同语义 is_dir，F71）。registry 追加式不压缩重写——
    压缩的读→replace 竞窗会吞并发新 env 唯一行（其暂存目录从此不可清扫）、
    全文件解析一条坏行会永久禁用清扫，两者均不可接受；行累积（~100B/条）
    换确定性，消失 env 的陈旧行无害（暂存目录已删→stage_token no-op）。
    坏行逐行跳过（与 session_env 同容错语义）。返回清扫的 env 列表。"""
    on_disk = on_disk or (lambda p: pathlib.Path(p).is_dir())
    root = pathlib.Path(home) / _ROOT_REL
    try:
        lines = (root / _REGISTRY).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    envs, seen = [], set()
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue  # 撕裂/坏行逐行容错（坏行不禁用清扫）
        env = row.get("env") if isinstance(row, dict) else None
        if isinstance(env, str) and env not in seen:
            seen.add(env)
            envs.append(env)
    swept = []
    for env in envs:
        if not on_disk(env):
            d = staged_dir(home, env)
            if not d.exists():
                continue  # 陈旧行：条目先前已清，零重报（registry 不压缩）
            swept.append(env)
            shutil.rmtree(d, ignore_errors=True)
    return swept
