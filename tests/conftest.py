"""Req: F453 共享夹具：假 systemctl shim 目录（session 级、非 autouse——
不进全量套件 PATH；各测试自行 monkeypatch 前缀）。零触真机 systemctl。
"""
import os
import shutil
import tempfile

import pytest

_SHIM = """#!/usr/bin/env bash
# Req: F453 假 systemctl（与 tests/test_install.sh 同形）：记录调用＋is-active
# （$AGORA_HOME/.sysctl-active 开关）＋enable --now 模拟 path 触发拉起（serve
# 落 service.json → PathExists 语义）＋disable --now 摘 wants 链接。零触真机。
printf '%s\\n' "$*" >> "$AGORA_HOME/.sysctl-calls.log"
case " $* " in
  *" is-active "*)
    [ -e "$AGORA_HOME/.sysctl-active" ] && exit 0
    exit 3 ;;
  *" is-enabled "*)
    set -- $*
    [ -L "$HOME/.config/systemd/user/default.target.wants/${*: -1}" ] && exit 0
    exit 1 ;;
  *" enable --now agorad.path "*)
    d="$HOME/.config/systemd/user/default.target.wants"; mkdir -p "$d" && ln -sf ../agorad.path "$d/agorad.path"
    if [ ! -e "$AGORA_HOME/.agora/service.json" ] && [ -e "$HOME/.local/state/opencode/service.json" ] && [ -f "$AGORA_HOME/.agora/agorad/main.py" ]; then
      ( umask 077; export AGORA_HOME="$AGORA_HOME" AGORA_OC_URL="http://127.0.0.1:4096" PYTHONDONTWRITEBYTECODE=1
        setsid nohup python3 "$AGORA_HOME/.agora/agorad/main.py" 2>&1 | sed -u '/^AGORA_ROOT_TOKEN: /d' >>"$AGORA_HOME/.agora/install-agorad.log" ) &
      for _ in $(seq 50); do [ -s "$AGORA_HOME/.agora/service.json" ] && break; sleep 0.1; done
    fi ;;
  *" disable --now agorad.path "*)
    rm -f "$HOME/.config/systemd/user/default.target.wants/agorad.path" ;;
  *" disable --now agorad.service "*)
    rm -f "$HOME/.config/systemd/user/default.target.wants/agorad.service" ;;
  *" disable agorad "*)
    rm -f "$HOME/.config/systemd/user/default.target.wants/agorad.path" \\
          "$HOME/.config/systemd/user/default.target.wants/agorad.service" ;;
esac
exit 0
"""


@pytest.fixture(scope="session")
def sysctl_shim_dir():
    """返回含假 systemctl 的目录；PATH 前缀由各测试自行 monkeypatch。"""
    d = tempfile.mkdtemp(prefix="f453-shim-")
    p = os.path.join(d, "systemctl")
    with open(p, "w", encoding="utf-8") as f:
        f.write(_SHIM)
    os.chmod(p, 0o755)
    yield d
    shutil.rmtree(d, ignore_errors=True)
