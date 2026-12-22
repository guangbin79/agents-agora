"""Req: F453 卸载单源：停服务＋移除 systemd 单元/MCP 注册/bin 链接/插件/载荷/服务元数据；缺省保留 AGORA_HOME。

顺序即防复活设计（不得调换）：disable --now agorad.path 先行（PathExists 即触发）→disable service／摘 wants／
daemon-reload（无 systemctl 跳过；单元仅带安装器指纹行才删）→按 service.json pid 精确 kill（pid≤1 拒发）→持
agorad.lock 窗口（拉起撞锁即 0 退出不服务）→删足迹（path 触发与 MCP 壳冷启动两条拉起路径随之关闭——spawn 目标
同为此载荷位）→摘 mcp.agora→条件移指针→释锁终检锁与端口，被占即响亮失败。裸名 systemctl；home/expanduser 只在
函数体内解析，不在 import 时捕获。v3 与 v4 形态差异：凭据 root.token（JSON 形）非 root.json；足迹含 repo 模式
board_tui.py 载荷与其 bin 链接（readlink 等于载荷路径才删）；无 worker-share。skills 目录（纯 markdown 剧本）
非复活路径不进足迹（README 注明可手动删）。
"""
import argparse
import fcntl
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

SERVICE_UNIT_FINGERPRINT = "# B 面刹车（判例 108 遗留条）：真失败风暴限 60s 内 3 次"  # install.sh service heredoc 原行
PATH_UNIT_FINGERPRINT = "PathModified=%h/.local/state/opencode/service.json"  # install.sh path heredoc 原行
HOME_FOOTPRINT = (".agora/agorad", ".agora/board_tui.py",  # 载荷（两拉起路径唯一 spawn 目标）＋board 载荷（repo 模式）
                  ".agora/service.json", "bin/agora-checkup.py")  # 服务元数据＋体检脚本（相对 $AGORA_HOME）
USER_FOOTPRINT = (".config/opencode/plugins/agora", ".local/bin/agora")  # 插件＋CLI（相对 HOME）

class Fail(Exception):
    pass  # 响亮失败（退出 1）

def _resolve_home():  # AGORA_HOME env > ~/.agora-home 指针首行 > 缺省（main.resolve_home 同链）
    home = os.environ.get("AGORA_HOME")
    if not home:
        try:
            home = (Path.home() / ".agora-home").read_text(encoding="utf-8").split("\n", 1)[0].strip()
        except (OSError, ValueError):
            home = ""
    return home or str(Path.home() / ".agents-agora-plaza")

def _sysctl(*args):  # 裸名 systemctl（PATH 查找）：缺席 False；rc 非零不视为败（|| true 同语义）
    try:
        return subprocess.run(["systemctl", "--user", *args], check=False, capture_output=True) is not None
    except FileNotFoundError:
        return False

def _unit_steps(user_home, log):
    """契约 (1)(2)：path 先于 service disable --now、摘 wants、daemon-reload；单元仅带指纹行才删，缺席整段跳过。"""
    if not _sysctl("disable", "--now", "agorad.path"):
        return False
    _sysctl("disable", "--now", "agorad.service")
    ud = Path(user_home, ".config", "systemd", "user")
    for name in ("agorad.path", "agorad.service"):
        try:
            (ud / "default.target.wants" / name).unlink(missing_ok=True)
        except OSError:
            pass  # wants 位形异常（如普通文件）不挡卸载——单元禁用在先
    _sysctl("daemon-reload")
    for name, fp in (("agorad.path", PATH_UNIT_FINGERPRINT), ("agorad.service", SERVICE_UNIT_FINGERPRINT)):
        f = ud / name
        try:
            marked = fp in f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if marked:
            f.unlink()
        else:
            log(f"uninstall: {f} 不带安装器指纹行（非安装器手笔）——保留未删（已 disable）")
    return True

def _read_service_json(home):
    """(早于一切处置读取) 记录的 (pid, port)；缺席/坏形（含 NaN/超大整数/非对象）＝(None, None)——同样可卸。"""
    try:
        d = json.loads(Path(home, ".agora", "service.json").read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            return None, None
    except (OSError, ValueError):
        return None, None

    def _int(key, lo, hi):
        v = d.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        try:
            iv = int(v)
        except (ValueError, OverflowError):
            return None
        return iv if lo <= iv < hi else None  # pid 域＝int32（os.kill 限）；port 域＝0..65535（getaddrinfo 限）；越域＝坏形 None；负/0 pid 留给 kill 闸响亮拒
    return _int("pid", -2 ** 31, 2 ** 31), _int("port", 0, 65536)

def _pid_gone(pid, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
            time.sleep(0.1)
        except OSError:
            return True
    return False

def _kill_recorded(pid, log):
    """契约 (3)：只按记录 pid 精确 kill：TERM→限等落定→KILL 兜底。"""
    if pid <= 1:  # 0/负数＝进程组语义（组级信号），1＝init——绝不发信号
        raise Fail(f"service.json 记录 pid {pid} 非法——请手动处置后重试")
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError as e:
        raise Fail(f"记录 pid {pid} 无权停（{e}）——请手动处置后重试")
    if _pid_gone(pid, 5.0):
        return
    log("uninstall: 记录 pid TERM 5s 未落定，KILL 兜底")
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    if not _pid_gone(pid, 2.0):
        raise Fail(f"pid {pid} KILL 后仍未落定——中止（不在活实例脚下删载荷）")

def _take_lock(home):
    """契约 (4)：持 flock 至卸载终了——窗口期任何拉起撞锁即 0 退出不服务。"""
    if not os.path.isdir(home):
        return None  # home 本体缺席＝无可锁（幂等卸载）
    fd = None
    try:
        fd = os.open(os.path.join(home, "agorad.lock"), os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        if fd is not None:
            os.close(fd)
        raise Fail("agorad.lock 被占/不可开——有实例在跑或无法持锁窗口，中止卸载")
    return fd

def _footprint(home, user_home):
    """契约 (5)：足迹按常量位置枚举删；agora-board 仅指向本 home 载荷位才删（pipx 链接不误伤）。"""
    for base, rels in ((home, HOME_FOOTPRINT), (user_home, USER_FOOTPRINT)):
        for rel in rels:
            p = Path(base) / rel
            try:
                if p.is_symlink() or p.is_file():
                    p.unlink()
                elif p.is_dir():
                    shutil.rmtree(p)
            except OSError as e:
                raise Fail(f"{p} 删除失败（{e}）——手动处置后重跑（幂等收敛）")
    board = Path(user_home, ".local", "bin", "agora-board")
    if board.is_symlink() and os.readlink(board) == str(Path(home, ".agora", "board_tui.py")):
        board.unlink()  # pipx 形活链接不误伤：仅指向本 home 的 board 载荷位才删

def _load_oc_json(user_home):  # 契约 (6) 前置校验（非法即拒、拒则零动土）：返回 doc|None（缺席＝None）
    p = Path(user_home, ".config", "opencode", "opencode.json")
    if not p.exists():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Fail(f"{p} 不可读/非法 JSON（{e}）——拒改，请手修后重试")
    if not isinstance(doc, dict):  # 显式检查（assert 在 python -O 下剥除——外输入校验不得走 assert）
        raise Fail(f"{p} 顶层须为 JSON 对象——拒改，请手修后重试")
    return doc

def _deregister_mcp(user_home, doc):
    """契约 (6)：外科手术摘 mcp.agora 与 install.sh 手笔的 plugins entry（package==插件目录，
    同款匹配器防误伤他 entry），其余原样保留（写法同 install.sh；一次写盘）。"""
    changed = False
    if doc:  # doc None＝opencode.json 缺席，无注册可摘
        mcp = doc.get("mcp")
        if isinstance(mcp, dict) and "agora" in mcp:
            del mcp["agora"]
            changed = True
        plugins = doc.get("plugins")
        plugin_dir = str(Path(user_home, ".config", "opencode", "plugins", "agora"))
        if isinstance(plugins, list):
            kept = [e for e in plugins
                    if not (isinstance(e, dict) and e.get("package") == plugin_dir)]
            if len(kept) != len(plugins):
                doc["plugins"] = kept
                changed = True
    if changed:
        Path(user_home, ".config", "opencode", "opencode.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def _drop_pointer(user_home, home):
    """契约 (7)：~/.agora-home 首行恰为本 home 才移除。"""
    p = Path(user_home, ".agora-home")
    try:
        first = p.read_text(encoding="utf-8").split("\n", 1)[0].strip()
    except (OSError, ValueError):
        return
    if first == home:
        p.unlink(missing_ok=True)

def _purge_gates(home):
    """契约 3 四道闸（拒则零动土）：①realpath 相等；②拒 /、$HOME 及其祖先（后代＝标准装位放行）；③lstat 拒链接；④缺 .agora 拒。"""
    rp = os.path.realpath(home)
    if rp != os.path.abspath(home):
        raise Fail(f"purge 拒: {home} 经符号链接别名解析到 {rp}——只清发现链解析出的本尊")
    rel = os.path.relpath(os.path.realpath(os.path.expanduser("~")), rp)
    if rel == "." or not rel.startswith(".."):
        raise Fail(f"purge 拒: {rp} 是 /、$HOME 或其祖先")
    p = os.path.abspath(home)
    while not os.path.islink(p) and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    if os.path.islink(p):
        raise Fail(f"purge 拒: {p} 是符号链接")
    if not os.path.isdir(os.path.join(home, ".agora")):
        raise Fail(f"purge 拒: {home} 缺 .agora——那不是 agora home")

def _probe(home, port):
    """契约 (8)：释锁终检——锁应可再取、端口不应答；被占即响亮失败（探测自建的空锁即抹）。"""
    if os.path.isdir(home):
        lp = os.path.join(home, "agorad.lock")
        try:
            fresh = not os.path.exists(lp)
            fd = os.open(lp, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError:
            fd = None
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                raise Fail(f"终检: {lp} 仍被占——卸载窗有实例存活，服务未死透")
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
            if fresh:
                os.unlink(lp)
    try:
        socket.create_connection(("127.0.0.1", int(port)), timeout=0.5).close()
    except (OSError, TypeError, ValueError):  # port None/坏值＝无记录可探
        pass
    else:
        raise Fail(f"终检: 端口 {port} 仍应答——有 daemon 复活，卸载未完成")

def _confirm_gate(is_tty, value, home):
    """Req: F415 平移确认闸（纯函数，拒则零动土）：放行 None，否则拒因。
    确认值（非交互＝AGORA_UNINSTALL_CONFIRM，交互＝原样输入）须恰等于解析 home
    的 realpath；无按路径豁免（临时/测试/空目录同闸）。"""
    want = os.path.realpath(home)
    if value == want:
        return None
    if is_tty:
        return f"输入与 home realpath 不一致——拒绝（期望原样输入 {want}）"
    return (f"非交互调用未确认：解析 home={want}，"
            f"确切的确认命令: AGORA_UNINSTALL_CONFIRM={shlex.quote(want)} agora-uninstall"
            f"（一次无意的运行会停掉服务，故须显式确认）")

def main(argv=None):  # 入口（console script 与 uninstall.sh 薄壳共用）：返回 0/1
    ap = argparse.ArgumentParser(description="停 agorad 服务并移除 systemd 单元、MCP 注册、bin 链接、插件、载荷与服务元数据（缺省保留 AGORA_HOME）。")
    ap.add_argument("--purge-home", action="store_true", help="连发现链解析出的 AGORA_HOME 一起清除（不接路径值；过四道闸）")
    args = ap.parse_args(argv)
    home = _resolve_home()
    # F415 确认闸最先：先于 --purge-home 四道闸与第一步 systemctl，拒则零动土
    try:  # fd0 关闭/坏形＝按非交互拒（isatty 裸崩收口）
        interactive = sys.stdin.isatty()
    except (AttributeError, OSError, ValueError):
        interactive = False
    value = os.environ.get("AGORA_UNINSTALL_CONFIRM")
    if interactive:
        print(f"uninstall: 解析 home={os.path.realpath(home)}——原样输入该路径以确认卸载（其余输入即拒绝）")
        try:
            value = input()
        except (EOFError, KeyboardInterrupt, UnicodeDecodeError):
            value = None
    deny = _confirm_gate(interactive, value, home)
    if deny:
        print(f"uninstall: 确认闸拒: {deny}", file=sys.stderr)
        return 1
    user_home = os.path.expanduser("~")
    try:
        if args.purge_home:
            _purge_gates(home)  # 四道闸先行：拒则零动土
        oc_doc = _load_oc_json(user_home)  # 开闸校验：非法即拒（零动土）
        _unit_steps(user_home, print)
        pid, port = _read_service_json(home)
        if pid is not None:
            _kill_recorded(pid, print)
        fd = _take_lock(home)
        try:
            _footprint(home, user_home)    # (5) 进程落定之后才删载荷
            _deregister_mcp(user_home, oc_doc)  # (6)
            _drop_pointer(user_home, home)      # (7)
            if args.purge_home:
                try:
                    shutil.rmtree(home)
                except OSError as e:
                    raise Fail(f"purge 未净（{e}）——残留请手动处置后重跑")
        finally:
            if fd is not None:
                os.close(fd)               # 关闭即释放（与 daemon 同语义）
        _probe(home, port)                 # (8)
    except Fail as e:
        print(f"uninstall: {e}", file=sys.stderr)
        return 1
    kept = "已 purge" if args.purge_home else "保留（root.token/worker-home 等用户数据随 home）"
    print(f"uninstall: 完成（{home}）——home {kept}；不回收任务 env、不停 worker 容器（回收器职责）")
    return 0
