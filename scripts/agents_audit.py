#!/usr/bin/env python3
# AGENTS.md 规范审计（ag-6b387da2）——monorepo 子目录规范质量的机械审计面：引用存在性＋
# 时效对比＋覆盖面缺口三检查，只读零修复；供派发者 dispatch workdir 任务前判读子目录
# AGENTS.md 可信度。LLM 语义冲突对照与命令存在性检查不在本单（语义面归评审环/人）。
# 照 scripts/agora-checkup.py 工程先例：零第三方依赖、统一子进程边界、坏输入折算不崩。
import json
import os
import re
import subprocess
import sys

STALE_DAYS = 90      # AGENTS.md 落后所在目录最新提交 >90 天＝stale（过期规范先于派发重读）
MAX_DEPTH = 3        # 覆盖面扫描深度（仓根起算目录层数）：深扫噪音大，浅层才是规范面
CODE_EXTS = (".py", ".ts", ".js", ".go", ".java", ".rs")
BACKTICK = re.compile(r"`([^`\n]+)`")      # 反引号引用 span（路径引用不跨行）
BARE = re.compile(r"[A-Za-z0-9_.\-/]+")    # 裸 token＝路径常见字符最长连续跑（散文里的 docs/x.md）


def sh(args, **kw):
    """统一子进程边界：git 失联（OSError）/超时折算非零 rc，审计本体不因外部工具失联而崩
    （照 checkup sh 同款）。显式 utf-8 解码：quotepath=off 吐裸 UTF-8，非 UTF-8 locale 下
    缺省编解码会 UnicodeDecodeError 崩或乱串（checkup OCR-3 同口径）。"""
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=60,
                              encoding="utf-8", errors="replace", check=False, **kw)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, returncode=124, stdout="", stderr="timeout")
    except OSError as e:
        return subprocess.CompletedProcess(args, returncode=127, stdout="", stderr=str(e))


def path_tokens(text):
    """候选路径 token 提取（启发式，零误报方向）：反引号 span 按词拆后取含 / 者（./ ../ 形自然覆盖；
    命令 span 如 `git pull && ./install.sh` 整串当路径必伪报）、裸 token 须含 / 且含 . 者；
    锚/查询段截断＋词尾标点截尾；机器锚定形（绝对 /、home ~）与带冒号（URL://、pytest node id ::）不可核验，跳过防误报。"""
    cands = []
    for span in BACKTICK.findall(text):
        for t in span.split():       # 命令 span 整串当路径必伪报（ag-6b387da2 评审环），按词拆
            if "/" in t:             # ./ ../ 形自然含 /（goal 逐字的或支实为同一判据）
                cands.append(t)
    for t in BARE.findall(BACKTICK.sub("", text)):   # 裸扫描前抹反引号段，防同串双计
        if "/" in t and "." in t:
            cands.append(t)
    out = []
    for t in cands:
        t = t.split("#", 1)[0].split("?", 1)[0]   # markdown 锚/查询串截断（docs/x.md#setup → docs/x.md，评审环）
        t = t.rstrip(",.;，；、")                  # 词尾粘标点截尾（句点/逗号/顿号等）
        if t.startswith(("/", "~")) or ":" in t:
            continue         # 机器锚定/带冒号（URL、pytest node id :: 等）不可核验，跳过不报（零误报方向）
        out.append(t)
    return out


def audit(repo):
    """三检查主流程，返回 (rc, 结果)；rc=2＝仓不可读（非 git 仓），0＝审计完成（发现项在结果内）。
    结果键恒在：files[].{path,broken_refs,stale_days}＋missing_agents＋untracked。"""
    r = sh(["git", "-C", repo, "-c", "core.quotepath=off", "ls-files", "*AGENTS.md"])
    if r.returncode != 0:
        return 2, None                       # 非 git 仓/不可读：整单拒审（findings 无从谈起）
    tracked = sorted(filter(None, r.stdout.splitlines()))
    u = sh(["git", "-C", repo, "-c", "core.quotepath=off",
            "ls-files", "--others", "--exclude-standard", "*AGENTS.md"])
    untracked = sorted(u.stdout.splitlines()) if u.returncode == 0 else []
    root = os.path.abspath(repo)
    files = []
    for rel in tracked:
        try:
            with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            text = ""                        # tracked 后被删：检查面无从谈起，按零发现处理不崩
        broken = []
        for t in path_tokens(text):
            # 双向基准消歧：AGENTS.md 所在目录（subdir 相对）与仓根（仓根相对）任一命中即存在
            bases = (os.path.dirname(os.path.join(root, rel)), root)
            if not any(os.path.exists(os.path.join(b, t)) for b in bases):
                broken.append(t)
        stale = None
        # 时效对比：AGENTS.md 末次提交 vs 所在目录（含子树）最新提交；目录含自身故差值恒 ≥0
        a = sh(["git", "-C", repo, "log", "-1", "--format=%ct", "--", rel])
        d = sh(["git", "-C", repo, "log", "-1", "--format=%ct", "--", os.path.dirname(rel) or "."])
        if a.returncode == d.returncode == 0 and a.stdout.strip() and d.stdout.strip():
            days = (int(d.stdout) - int(a.stdout)) // 86400
            if days > STALE_DAYS:
                stale = days
        files.append({"path": rel, "broken_refs": sorted(set(broken)), "stale_days": stale})
    # 覆盖面走 git 面（tracked＋非忽略 untracked）：gitignored vendor/build 目录（node_modules 等）
    # 不属规范面，防 missing_agents 伪报（ag-6b387da2 评审环）；git 失联退化 None＝不计 git 面
    inv = sh(["git", "-C", repo, "-c", "core.quotepath=off",
              "ls-files", "--cached", "--others", "--exclude-standard"])
    spec_face = set(inv.stdout.splitlines()) if inv.returncode == 0 else None
    missing = []
    for dirpath, dirs, names in os.walk(root, followlinks=False):    # 不递归 follow symlink（边界）
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))   # 先滤隐藏（.git 等不属规范面）再剪枝：两语句顺序无关化
        rel = os.path.relpath(dirpath, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth >= MAX_DEPTH:
            dirs[:] = []                     # 达深即剪枝：只审深度 ≤3 的目录
        code = sum(1 for n in names
                   if n.endswith(CODE_EXTS) and os.path.isfile(os.path.join(dirpath, n))
                   and (spec_face is None
                        or os.path.relpath(os.path.join(dirpath, n), root).replace(os.sep, "/")
                        in spec_face))
        if code >= 3 and "AGENTS.md" not in names:
            missing.append("." if rel == "." else rel.replace(os.sep, "/"))
    return 0, {"files": files, "missing_agents": missing, "untracked": untracked}


def render(res):
    """人读文本：逐文件引用/时效＋覆盖面缺口＋untracked 注明；零发现也落 ok 行（跑没跑看得见）。"""
    lines = []
    for f in res["files"]:
        line = f["path"]
        if f["broken_refs"]:
            line += " broken_refs=" + ",".join(f["broken_refs"])
        if f["stale_days"] is not None:
            line += f" stale_days={f['stale_days']}"
        lines.append(line if line != f["path"] else line + " ok")
    lines.append("missing_agents: " + (", ".join(res["missing_agents"]) or "-"))
    if res["untracked"]:
        lines.append("untracked（未入 git ls-files，仅注明不审计）: " + ", ".join(res["untracked"]))
    return "\n".join(lines)


def main(argv=None):
    # 输出面显式 UTF-8：中文文案/中文路径键在非 UTF-8 locale stdout 下 print 会 UnicodeEncodeError 崩
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:] if argv is None else list(argv)
    as_json = "--json" in argv
    args = [a for a in argv if a != "--json"]
    if len(args) != 1 or not os.path.isdir(args[0]):
        print("用法: python3 agents_audit.py <repo_path> [--json]", file=sys.stderr)
        return 2
    _rc, res = audit(args[0])   # rc 与 res is None 同信息，本函数只按 None 分叉
    if res is None:
        print(f"仓不可读（非 git 仓）: {args[0]}", file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False) if as_json else render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
