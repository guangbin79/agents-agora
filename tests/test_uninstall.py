"""Req: F453 卸载自验收：活服务停且不复活／缺省保留 home／--purge-home 四道闸／
文件缺失幂等／部分安装卸载／MCP 外科手术／无指纹单元保留。
Req: F415 平移确认闸：非交互无显式确认＝任何动作之前拒绝（拒则零动土）。

隔离硬规则：每测试临时 HOME＋AGORA_HOME（monkeypatch），假 systemctl shim 在
PATH 首位（purge/拒绝类用零 systemctl 的最小 PATH 双保险）；零触真机
systemctl、零读真实 opencode.json、零写真实 home；模块级 autouse 哨兵钉真机
单元（sha256＋is-active/is-enabled）前后不变。测试串行（pytest 缺省）。
"""
import fcntl
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

_ENV_POISON = ("AGORA_PORT", "AGORA_OC_URL", "AGORA_OC_PASSWORD", "AGORAD_URL")


def _u():
    """lazy import（test_installer 同款）：仓内/仓外 cwd 的 isort 归类两全。"""
    import agorad.uninstaller
    return agorad.uninstaller


def _real_unit_state():
    """真机哨兵快照：两单元 sha256＋is-active/is-enabled（夹具窗外＝真实 HOME/PATH）。"""
    d = Path.home() / ".config/systemd/user"
    parts = []
    for u in ("agorad.path", "agorad.service"):
        f = d / u
        parts.append(f"{u}={hashlib.sha256(f.read_bytes()).hexdigest()}"
                     if f.exists() else f"{u}=absent")
    try:
        for u in ("agorad.path", "agorad.service"):
            for verb in ("is-active", "is-enabled"):
                r = subprocess.run(["systemctl", "--user", verb, u],
                                   check=False, capture_output=True, text=True,
                                   timeout=10)
                parts.append(f"{verb}:{u}={r.stdout.strip()}/{r.returncode}")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        parts.append("systemctl=absent")
    return ";".join(parts)


@pytest.fixture(scope="module", autouse=True)
def _real_machine_sentinel():
    """模块级 autouse——首测前快照真机单元态，末测后断言不变；systemctl 不可用
    或两单元皆缺席时如实记录，等值断言即「仍然 absent」。"""
    before = _real_unit_state()
    yield
    after = _real_unit_state()
    assert after == before, f"真机单元状态漂移\nbefore={before}\nafter={after}"


def _mkfix(tmp_path, monkeypatch, shim_dir=None, path_only=False):
    """临时 HOME/AGORA_HOME；PATH 前缀 shim（path_only＝最小 PATH 零 systemctl，
    即使实现顺序 bug 也触不到真机——purge/拒绝类双保险）。
    F415 确认变量随夹具设为 plaza realpath（无按路径豁免，测试一律显式确认）。"""
    home = tmp_path / "home"
    plaza = tmp_path / "plaza"
    home.mkdir()
    plaza.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AGORA_HOME", str(plaza))
    monkeypatch.setenv("AGORA_UNINSTALL_CONFIRM", os.path.realpath(str(plaza)))
    if path_only:
        nosys = tmp_path / "nosysctl"
        nosys.mkdir()
        assert not (nosys / "systemctl").exists()
        monkeypatch.setenv("PATH", str(nosys))
    else:
        monkeypatch.setenv("PATH", shim_dir + os.pathsep + os.environ["PATH"])
    for k in _ENV_POISON:
        monkeypatch.delenv(k, raising=False)
    return home, plaza


def _run_install(home, plaza):
    env = {k: v for k, v in os.environ.items() if k not in _ENV_POISON}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    r = subprocess.run(["bash", str(REPO / "install.sh")], check=False, env=env,
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, f"install 失败: {r.stdout[-400:]} {r.stderr[-400:]}"


def _alive(port):
    s = socket.socket()
    s.settimeout(0.5)
    try:
        s.connect(("127.0.0.1", int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _lock_free(plaza):
    fd = os.open(plaza / "agorad.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _kill_leftover(plaza):
    """断言中途失败也不在真机留孤儿 daemon（夹具自扫，与 test_install.sh 同口径）。"""
    try:
        pid = json.loads((plaza / ".agora/service.json").read_text()).get("pid")
        if pid:
            os.kill(int(pid), signal.SIGTERM)
    except (OSError, ValueError):
        pass


def _tree(root):
    """零副作用断言用：目录树 rel 路径排序＋文件内容 sha256。"""
    return [f"{p.relative_to(root)}:{hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else 'dir'}"
            for p in sorted(root.rglob("*"))]


def test_confirm_gate_pure_matrix():
    """F415 纯函数矩阵：终端/非终端 × 匹配/不匹配——匹配放行 None，不匹配返拒因。"""
    g = _u()._confirm_gate
    assert g(False, "/x/plaza", "/x/plaza") is None           # 非交互恰等→放行
    assert g(True, "/x/plaza", "/x/plaza") is None            # 交互原样输入→放行
    assert g(False, None, "/x/plaza") is not None             # 非交互无变量→拒
    assert g(False, "wrong", "/x/plaza") is not None          # 非交互错值→拒
    assert g(True, "wrong", "/x/plaza") is not None           # 交互输错→拒


def test_noninteractive_no_confirm_refused(tmp_path, monkeypatch, sysctl_shim_dir,
                                           capsys):
    """F415：非交互且无确认变量——任何动作之前拒绝：rc1、shim 调用日志为空
    （第一步 systemctl 都没碰）、home 与 plaza 树前后全等；拒因含解析 home 的
    realpath 与确切的确认命令。"""
    home, plaza = _mkfix(tmp_path, monkeypatch, sysctl_shim_dir)
    (plaza / ".agora/agorad").mkdir(parents=True)
    (plaza / ".agora/agorad/main.py").write_text("# payload\n")
    (plaza / ".agora/service.json").write_text('{"pid": 4194304, "port": 1}')
    (home / ".local/bin").mkdir(parents=True)
    (home / ".local/bin/agora").write_text("#!/bin/sh\n")
    monkeypatch.delenv("AGORA_UNINSTALL_CONFIRM", raising=False)
    before = (_tree(home), _tree(plaza))
    assert _u().main([]) == 1
    err = capsys.readouterr().err
    want = os.path.realpath(str(plaza))
    assert f"AGORA_UNINSTALL_CONFIRM={want} agora-uninstall" in err
    assert want in err
    assert not (plaza / ".sysctl-calls.log").exists()
    assert (_tree(home), _tree(plaza)) == before               # 零副作用


def test_noninteractive_wrong_confirm_refused(tmp_path, monkeypatch,
                                              sysctl_shim_dir):
    """F415：非交互但变量值错误——同上拒则零动土（home 与 plaza 双树前后全等）。"""
    home, plaza = _mkfix(tmp_path, monkeypatch, sysctl_shim_dir)
    (plaza / ".agora/agorad").mkdir(parents=True)
    (plaza / ".agora/agorad/main.py").write_text("# payload\n")
    (plaza / ".agora/service.json").write_text('{"pid": 4194304, "port": 1}')
    (home / ".local/bin").mkdir(parents=True)
    (home / ".local/bin/agora").write_text("#!/bin/sh\n")
    monkeypatch.setenv("AGORA_UNINSTALL_CONFIRM", str(plaza) + "-other")
    before = (_tree(home), _tree(plaza))
    assert _u().main([]) == 1
    assert not (plaza / ".sysctl-calls.log").exists()
    assert (_tree(home), _tree(plaza)) == before


def test_noninteractive_correct_confirm_uninstalls(tmp_path, monkeypatch,
                                                   sysctl_shim_dir):
    """F415：非交互且确认变量恰为 plaza realpath——照常完成卸载（既有行为保持）。"""
    _home, plaza = _mkfix(tmp_path, monkeypatch, sysctl_shim_dir)  # 夹具已设正确确认
    (plaza / ".agora/agorad").mkdir(parents=True)
    (plaza / ".agora/agorad/main.py").write_text("# payload\n")
    (plaza / ".agora/service.json").write_text('{"pid": 4194304, "port": 1}')
    assert _u().main([]) == 0
    assert not (plaza / ".agora/agorad").exists()
    assert not (plaza / ".agora/service.json").exists()
    assert (plaza / ".sysctl-calls.log").exists()


def test_purge_gate1_sole_defender_realpath(tmp_path, monkeypatch):
    """（F414 终审破坏试验平移）闸① 唯一防线钉：AGORA_HOME 含「链接/..」词面折叠
    ——abspath 把链接段折没、realpath 却经链接落到别处——②④皆放行，唯①拦得住。"""
    _home, _plaza = _mkfix(tmp_path, monkeypatch, path_only=True)
    t = tmp_path
    (t / "real/sub").mkdir(parents=True)                     # 链接落点须嵌套，.. 才折回 real/
    (t / "real/plaza/.agora").mkdir(parents=True)
    (t / "real/plaza/keepme").write_text("x")
    (t / "jump").symlink_to(t / "real/sub")
    monkeypatch.setenv("AGORA_UNINSTALL_CONFIRM",
                       os.path.realpath(str(t / "real/plaza")))
    monkeypatch.setenv("AGORA_HOME", f"{t}/jump/../plaza")   # abspath=t/plaza，realpath=t/real/plaza
    assert _u().main(["--purge-home"]) == 1                  # ① 唯一防线：拒
    assert (t / "real/plaza/keepme").exists()                # canonical 本尊完好
    assert (t / "real/plaza/.agora").is_dir()


def test_purge_gate2_sole_defender_home_body(tmp_path, monkeypatch):
    """（F414 终审破坏试验平移）闸② 唯一防线钉：AGORA_HOME 恰为 HOME 本体且带
    .agora——①③④皆放行，唯②（拒 $HOME 本体）拦得住。全程临时目录零触真实家。"""
    base = tmp_path / "homebase"
    (base / ".agora").mkdir(parents=True)
    (base / "keepme").write_text("x")
    monkeypatch.setenv("HOME", str(base))
    monkeypatch.setenv("AGORA_HOME", str(base))
    monkeypatch.setenv("AGORA_UNINSTALL_CONFIRM", os.path.realpath(str(base)))
    assert _u().main(["--purge-home"]) == 1                  # ② 唯一防线：拒
    assert (base / "keepme").exists()
    assert (base / ".agora").is_dir()


def test_discriminating_literals_and_packaging():
    """判别门（正向）＋打包面：卸载器/薄壳在位、pyproject 入口与数据面、sdist 清单同源。"""
    assert (REPO / "agorad" / "uninstaller.py").exists()
    assert (REPO / "uninstall.sh").exists()
    py = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert 'agora-uninstall = "agorad.uninstaller:main"' in py
    assert '"uninstall.sh"' in py
    assert "uninstall.sh" in (REPO / "MANIFEST.in").read_text(encoding="utf-8")


def test_source_level_locks():
    """源级锁：无 pgrep/pkill（禁组级扫描）、无绝对路径 systemctl、无 shutil.which
    （裸名让 shim 拦得住）；expanduser 不在 import 层捕获（顶层赋值零调用）。"""
    import ast
    src = (REPO / "agorad" / "uninstaller.py").read_text(encoding="utf-8")
    assert "/usr/bin/systemctl" not in src
    assert "shutil.which" not in src
    assert "pgrep" not in src and "pkill" not in src
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            assert "expanduser" not in ast.dump(node), ast.dump(node)[:120]


def test_fingerprints_match_install_heredoc():
    """删除条件指纹行与 install.sh 单元 heredoc 同源（漂移即红）。"""
    inst = (REPO / "install.sh").read_text(encoding="utf-8")
    assert _u().SERVICE_UNIT_FINGERPRINT in inst
    assert _u().PATH_UNIT_FINGERPRINT in inst


def test_live_service_stopped_and_no_revival(tmp_path, monkeypatch, sysctl_shim_dir):
    """活服务被停、不复活（等待探测后锁与端口皆空）；缺省保留 home（root.token/
    worker-home 用户数据）；两拉起路径（载荷直启＝path 触发与壳 lift 唯一 spawn
    目标、MCP 壳冷启动）皆哑；disable 序＝先 path 后 service。"""
    home, plaza = _mkfix(tmp_path, monkeypatch, sysctl_shim_dir)
    (home / ".local/state/opencode").mkdir(parents=True)
    (home / ".local/state/opencode/service.json").write_text(
        '{"url":"http://127.0.0.1:4096"}')
    (home / ".config/opencode").mkdir(parents=True)
    (home / ".config/opencode/opencode.json").write_text(json.dumps(
        {"theme": "dark",
         "mcp": {"other": {"type": "local", "command": ["echo", "hi"]}},
         "plugins": [{"package": str(home / ".config/opencode/plugins/agora"),
                      "options": {"model": {}}},
                     {"package": str(home / ".config/opencode/plugins/other")}]}))
    (plaza / ".agora/worker-home/t").mkdir(parents=True)
    (plaza / ".agora/worker-home/t/token").write_text("staged-token-copy")
    _run_install(home, plaza)
    svc = json.loads((plaza / ".agora/service.json").read_text())
    pid, port = svc["pid"], svc["port"]
    assert _pid_alive(pid)                        # 活服务在跑（前提）
    assert _alive(port)
    log = plaza / ".sysctl-calls.log"
    log_len = len(log.read_text().splitlines()) if log.exists() else 0
    try:
        assert _u().main([]) == 0
        assert not _pid_alive(pid)                # 记录 pid 已停
        assert not _alive(port)                   # 端口空（等待探测之后）
        assert _lock_free(plaza)                  # 锁空
        for gone in (plaza / ".agora/agorad", plaza / ".agora/board_tui.py",
                     plaza / ".agora/service.json", plaza / "bin/agora-checkup.py",
                     home / ".config/opencode/plugins/agora",
                     home / ".local/bin/agora", home / ".local/bin/agora-board",
                     home / ".config/systemd/user/agorad.path",
                     home / ".config/systemd/user/agorad.service",
                     home / ".config/systemd/user/default.target.wants/agorad.path",
                     home / ".config/systemd/user/default.target.wants/agorad.service",
                     home / ".agora-home"):
            assert not gone.exists(), gone
        assert (plaza / ".agora/root.token").exists()          # 缺省保留 home
        assert (plaza / ".agora/worker-home/t/token").read_text() == "staged-token-copy"
        cfg = json.loads((home / ".config/opencode/opencode.json").read_text())
        assert "agora" not in cfg["mcp"]
        assert cfg["mcp"]["other"]["command"] == ["echo", "hi"]   # 他 server 保留
        assert cfg["plugins"] == [{"package": str(home / ".config/opencode/plugins/other")}]  # install 手笔 entry 摘除，他 entry 原样
        assert cfg["theme"] == "dark"
        calls = log.read_text().splitlines()[log_len:]
        ip = next(i for i, l in enumerate(calls) if "disable --now agorad.path" in l)
        isv = next(i for i, l in enumerate(calls) if "disable --now agorad.service" in l)
        ir = next(i for i, l in enumerate(calls) if "daemon-reload" in l)
        assert ip < isv < ir                      # 先 path 后 service
        # 拉起路径 1：载荷直启（path 触发/插件 lift/壳 lift 的 spawn 目标）——没了即拉不起
        r = subprocess.run([sys.executable, str(plaza / ".agora/agorad/main.py")],
                           check=False, capture_output=True, timeout=15)
        assert r.returncode != 0
        time.sleep(0.3)
        assert not (plaza / ".agora/service.json").exists()
        assert not _alive(port)
        # 拉起路径 2：MCP 壳冷启动自 lift——壳拷贝件无 dev 布局可回落，载荷未发现零拉起
        shell = tmp_path / "shell"
        shell.mkdir()
        shutil.copy(REPO / "agora_mcp.py", shell / "agora_mcp.py")
        env = {k: v for k, v in os.environ.items() if k not in _ENV_POISON}
        env["AGORA_HOME"] = str(plaza)
        env["HOME"] = str(home)
        feed = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
        r2 = subprocess.run([sys.executable, str(shell / "agora_mcp.py")],
                            check=False, input=feed, capture_output=True,
                            text=True, env=env, timeout=60)
        assert "脚本未发现" in r2.stderr
        assert not (plaza / ".agora/agorad").exists()
        assert not (plaza / ".agora/service.json").exists()
        assert not _alive(port)
    finally:
        _kill_leftover(plaza)


def test_partial_install_uninstall(tmp_path, monkeypatch, sysctl_shim_dir):
    """部分安装（无 daemon：记录 pid 已死）之后的卸载；agora-board 仅载荷位链接
    被删（pipx 形活链接不误伤）；指针首行非本 home 则保留。"""
    home, plaza = _mkfix(tmp_path, monkeypatch, sysctl_shim_dir)
    (plaza / ".agora/agorad").mkdir(parents=True)
    (plaza / ".agora/agorad/main.py").write_text("# payload\n")
    (plaza / ".agora/service.json").write_text(json.dumps(
        {"pid": 4194304, "port": 1, "started": 1, "version": "1.0.0",
         "oc_version": "0", "api_version": 3, "storage_version": 1,
         "backend": "git"}))
    (plaza / "bin").mkdir()
    (plaza / "bin/agora-checkup.py").write_text("#!/usr/bin/env python3\n")
    (home / ".config/opencode/plugins/agora").mkdir(parents=True)
    (home / ".config/opencode/plugins/agora/index.ts").write_text("x")
    (home / ".local/bin").mkdir(parents=True)
    (home / ".local/bin/agora").write_text("#!/bin/sh\n")
    (home / ".local/bin/agora-board").symlink_to(plaza / ".agora/board_tui.py")
    (home / ".local/bin/pipx-board").symlink_to(tmp_path / "venv/agora-board")
    ud = home / ".config/systemd/user"
    (ud / "default.target.wants").mkdir(parents=True)
    fp_svc = _u().SERVICE_UNIT_FINGERPRINT
    fp_path = _u().PATH_UNIT_FINGERPRINT
    (ud / "agorad.service").write_text(f"[Unit]\n{fp_svc}\n[Service]\nExecStart=/bin/true\n")
    (ud / "agorad.path").write_text(f"[Path]\n{fp_path}\nUnit=agorad.service\n")
    (ud / "default.target.wants/agorad.service").symlink_to(ud / "agorad.service")
    (ud / "default.target.wants/agorad.path").symlink_to(ud / "agorad.path")
    (home / ".agora-home").write_text(str(tmp_path / "other-home") + "\n")
    log = plaza / ".sysctl-calls.log"
    assert _u().main([]) == 0
    for gone in (plaza / ".agora/agorad", plaza / ".agora/service.json",
                 plaza / "bin/agora-checkup.py",
                 home / ".config/opencode/plugins/agora",
                 home / ".local/bin/agora", home / ".local/bin/agora-board",
                 ud / "agorad.service", ud / "agorad.path",
                 ud / "default.target.wants/agorad.service",
                 ud / "default.target.wants/agorad.path"):
        assert not gone.exists(), gone
    assert (home / ".local/bin/pipx-board").is_symlink()   # 非载荷位活链接不误伤
    assert (home / ".agora-home").read_text().startswith(str(tmp_path / "other-home"))
    assert plaza.exists()                                  # home 缺省保留
    calls = log.read_text().splitlines()
    ip = next(i for i, l in enumerate(calls) if "disable --now agorad.path" in l)
    isv = next(i for i, l in enumerate(calls) if "disable --now agorad.service" in l)
    ir = next(i for i, l in enumerate(calls) if "daemon-reload" in l)
    assert ip < isv < ir


def test_unit_without_fingerprint_kept_with_warning(tmp_path, monkeypatch,
                                                    sysctl_shim_dir, capsys):
    """单元文件不带安装器指纹行＝disable＋告警保留（非安装器手笔不可删）；wants 链接照摘。"""
    home, _plaza = _mkfix(tmp_path, monkeypatch, sysctl_shim_dir)
    ud = home / ".config/systemd/user"
    (ud / "default.target.wants").mkdir(parents=True)
    (ud / "agorad.service").write_text("[Unit]\nDescription=my own agorad\n")
    (ud / "agorad.path").write_text(
        "[Path]\nPathExists=%h/.local/state/opencode/service.json\nUnit=agorad.service\n")
    (ud / "default.target.wants/agorad.service").symlink_to(ud / "agorad.service")
    (ud / "default.target.wants/agorad.path").symlink_to(ud / "agorad.path")
    assert _u().main([]) == 0
    assert (ud / "agorad.service").exists()
    assert (ud / "agorad.path").exists()
    assert not (ud / "default.target.wants/agorad.service").exists()
    assert not (ud / "default.target.wants/agorad.path").exists()
    out = capsys.readouterr().out
    assert "指纹行" in out and "保留" in out


def test_invalid_mcp_json_refused_with_zero_destruction(tmp_path, monkeypatch,
                                                        sysctl_shim_dir):
    """opencode.json 非法 JSON 拒绝——拒则零动土（足迹/单元/注册全不动），逐字节不变。"""
    home, plaza = _mkfix(tmp_path, monkeypatch, sysctl_shim_dir)
    (plaza / ".agora/agorad").mkdir(parents=True)
    (plaza / ".agora/service.json").write_text('{"pid": 4194304, "port": 1}')
    ocj = home / ".config/opencode/opencode.json"
    ocj.parent.mkdir(parents=True)
    ocj.write_text("{not json")
    log = plaza / ".sysctl-calls.log"
    assert _u().main([]) == 1
    assert ocj.read_text() == "{not json"
    assert (plaza / ".agora/agorad").exists()              # 零动土
    assert (plaza / ".agora/service.json").exists()
    assert not log.exists()                                # 单元步骤也未触（拒在最前）


def test_idempotent_when_files_missing(tmp_path, monkeypatch, sysctl_shim_dir):
    """文件缺失时的幂等——连跑两遍皆 0，无载荷/注册复活。"""
    home, plaza = _mkfix(tmp_path, monkeypatch, sysctl_shim_dir)
    assert _u().main([]) == 0
    assert _u().main([]) == 0
    for gone in (plaza / ".agora/agorad", plaza / ".agora/service.json",
                 home / ".config/opencode/plugins/agora",
                 home / ".local/bin/agora"):
        assert not gone.exists(), gone


def test_purge_home_success(tmp_path, monkeypatch):
    """--purge-home 一次成功清除（仅临时目录），指针随 purge 一并移除（首行即本 home）。"""
    home, plaza = _mkfix(tmp_path, monkeypatch, path_only=True)
    (plaza / ".agora").mkdir()
    (plaza / ".agora/root.token").write_text('{"token": "t"}')
    (home / ".agora-home").write_text(str(plaza) + "\n")
    assert _u().main(["--purge-home"]) == 0
    assert not plaza.exists()
    assert not (home / ".agora-home").exists()


def test_purge_gates_refuse(tmp_path, monkeypatch):
    """四道闸各拒一次（仅临时目录）——拒则零动土、目标完好：①realpath 别名；
    ②$HOME 本体／其祖先／"/"；③lstat 见符号链接；④缺 .agora（那不是 agora home）。"""
    home, plaza = _mkfix(tmp_path, monkeypatch, path_only=True)
    (plaza / ".agora").mkdir()
    (plaza / ".agora/root.token").write_text('{"token": "t"}')
    monkeypatch.setenv("AGORA_HOME", str(home))
    monkeypatch.setenv("AGORA_UNINSTALL_CONFIRM", os.path.realpath(str(home)))
    assert _u().main(["--purge-home"]) == 1          # ② $HOME 本体
    assert home.exists() and plaza.exists()
    monkeypatch.setenv("AGORA_HOME", "/")
    monkeypatch.setenv("AGORA_UNINSTALL_CONFIRM", "/")                        # ② "/"
    assert _u().main(["--purge-home"]) == 1
    monkeypatch.setenv("AGORA_HOME", str(tmp_path))         # ② $HOME 的祖先
    monkeypatch.setenv("AGORA_UNINSTALL_CONFIRM", os.path.realpath(str(tmp_path)))
    assert _u().main(["--purge-home"]) == 1
    assert home.exists()
    real = tmp_path / "realplaza"
    (real / ".agora").mkdir(parents=True)
    (real / "keepme").write_text("x")
    link = tmp_path / "linkdir"
    link.symlink_to(real)
    monkeypatch.setenv("AGORA_HOME", str(link / "inside"))  # ① realpath 别名
    monkeypatch.setenv("AGORA_UNINSTALL_CONFIRM",
                       os.path.realpath(str(link / "inside")))
    assert _u().main(["--purge-home"]) == 1
    assert (real / "keepme").exists()
    flink = tmp_path / "plaza-link"
    flink.symlink_to(real)
    monkeypatch.setenv("AGORA_HOME", str(flink))            # ③ 末段符号链接
    monkeypatch.setenv("AGORA_UNINSTALL_CONFIRM", os.path.realpath(str(flink)))
    assert _u().main(["--purge-home"]) == 1
    assert (real / "keepme").exists()
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "notagorahome").write_text("x")
    monkeypatch.setenv("AGORA_HOME", str(plain))            # ④ 缺 .agora
    monkeypatch.setenv("AGORA_UNINSTALL_CONFIRM", os.path.realpath(str(plain)))
    assert _u().main(["--purge-home"]) == 1
    assert (plain / "notagorahome").exists()


def test_purge_default_layout_inside_home(tmp_path, monkeypatch):
    """缺省装位 $HOME/.agents-agora-plaza 是 $HOME 的后代——四道闸必须放行
    （gate② 只拒本体/祖先/根，后代放行）。"""
    home, _plaza = _mkfix(tmp_path, monkeypatch, path_only=True)
    monkeypatch.delenv("AGORA_HOME", raising=False)          # 走缺省发现链
    monkeypatch.setenv("AGORA_UNINSTALL_CONFIRM",
                       os.path.realpath(str(home / ".agents-agora-plaza")))
    assert not (home / ".agora-home").exists()
    plaza = home / ".agents-agora-plaza"
    (plaza / ".agora").mkdir(parents=True)
    (plaza / "keepme").write_text("x")
    assert _u().main(["--purge-home"]) == 0
    assert not plaza.exists()


def test_service_json_malformed_tolerated(tmp_path, monkeypatch, sysctl_shim_dir):
    """service.json 坏形（顶层非对象/NaN/超大整数/字符串 pid）＝(None, None) 优雅路径
    ——不裸崩，照常卸载其余足迹。"""
    _home, plaza = _mkfix(tmp_path, monkeypatch, sysctl_shim_dir)
    (plaza / ".agora/agorad").mkdir(parents=True)
    for raw in ("[]", '{"pid": NaN, "port": 1}', f'{{"pid": {2 ** 63}, "port": 1}}',
                '{"pid": "str", "port": true}', f'{{"pid": {2 ** 40}, "port": 1}}',
                '{"pid": 4194304, "port": -1}'):
        (plaza / ".agora/service.json").write_text(raw)
        assert _u().main([]) == 0, raw
    assert not (plaza / ".agora/agorad").exists()


def test_recorded_pid_refused(tmp_path, monkeypatch, sysctl_shim_dir):
    """记录 pid≤1（组级信号语义）拒绝发信号——响亮 Fail rc1，绝不卷入全用户进程。"""
    _home, plaza = _mkfix(tmp_path, monkeypatch, sysctl_shim_dir)
    (plaza / ".agora").mkdir(parents=True)
    (plaza / ".agora/service.json").write_text('{"pid": 0, "port": 1}')
    assert _u().main([]) == 1
    assert _pid_alive(os.getpid())                            # 自身无恙


def test_purge_partial_failure_loud(tmp_path, monkeypatch):
    """purge 部分删除失败＝响亮 Fail rc1，不假报「已 purge」。（不可删夹具仅临时目录。）"""
    _home, plaza = _mkfix(tmp_path, monkeypatch, path_only=True)
    locked = plaza / ".agora/locked"
    locked.mkdir(parents=True)
    (locked / "f").write_text("x")
    os.chmod(locked, 0o000)
    try:
        assert _u().main(["--purge-home"]) == 1
        assert plaza.exists()                                 # 未假报清净
    finally:
        os.chmod(locked, 0o700)


def test_wants_not_a_directory_tolerated(tmp_path, monkeypatch, sysctl_shim_dir):
    """default.target.wants 为普通文件时摘链接不裸崩（NotADirectoryError 容忍）。"""
    home, _plaza = _mkfix(tmp_path, monkeypatch, sysctl_shim_dir)
    ud = home / ".config/systemd/user"
    ud.mkdir(parents=True)
    (ud / "default.target.wants").write_text("not a dir")
    (ud / "agorad.path").write_text(f"[Path]\n{_u().PATH_UNIT_FINGERPRINT}\n")
    assert _u().main([]) == 0
