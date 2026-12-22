"""F31 PyPI 分发：agora-install 入口。

pipx install agents-agora 后本命令定位安装记录内 wheel 数据面 share/agents-agora，
注入 AGORA_PKG_ROOT（plugin/skills/install.sh/agora 拷贝源）与 AGORA_AGORAD_SRC
（site-packages 的 agorad 包＝lift 载荷拷贝源）后原样转跑 install.sh——
repo 模式（env 缺省）行为零变，pkg 分支仅由本命令的两个 env 触发。
"""

import json
import os
import site
import subprocess
import sys
from importlib import metadata
from pathlib import Path, PurePosixPath

# ---- 残留拒装判据（Req: F452②，单源：install.sh 拒装与后续卸载器共用）----
# 键集与 serverv3._write_service_json 写面 8 键对账；消费面只新增，不改写面。
SERVICE_JSON_V3_KEYS = {"pid", "port", "started", "version", "oc_version",
                        "api_version", "storage_version", "backend"}


def is_v3_service_json(doc):
    """本版形判据：恰 8 键且 api_version==3（键集不符即非本版残留）。"""
    return (isinstance(doc, dict) and set(doc) == SERVICE_JSON_V3_KEYS
            and doc.get("api_version") == 3)


def install_refusal(home):
    """非本版形状残留判据：返回拒装原因列表，空＝放行（全新／空 .agora／本版形）。
    覆盖：service.json 键集非本版形（含坏形 JSON）／v4 凭据残留（root.json）／
    异版载荷目录（main.py 在位而无 serverv3.py）。"""
    reasons = []
    dot = os.path.join(home, ".agora")
    doc = None
    read = False
    try:
        with open(os.path.join(dot, "service.json"), encoding="utf-8") as f:
            doc = json.load(f)
            read = True
    except FileNotFoundError:
        pass  # 无 service.json＝键集判不触发（其余判据照查）
    except (OSError, ValueError):
        reasons.append("service.json 不可读/非法 JSON（无法验明本版形）")
    if read and not is_v3_service_json(doc):  # read 旗而非 None 哨兵：JSON null 形亦判非本版（评审环 R1）
        reasons.append("service.json 键集非本版形（须恰 8 键且 api_version==3）")
    if os.path.exists(os.path.join(dot, "root.json")):
        reasons.append("root.json 在位（v4 凭据形态残留）")
    payload = os.path.join(dot, "agorad")
    if (os.path.isdir(payload) and os.path.exists(os.path.join(payload, "main.py"))
            and not os.path.exists(os.path.join(payload, "serverv3.py"))):
        reasons.append("载荷目录异版（有 main.py 而无 serverv3.py）")
    return reasons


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
