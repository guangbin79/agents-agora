#!/usr/bin/env python3
# agora 缺陷体检（只读＋异常拍人，不修任何东西）——入仓版（ag-a0812b，基线＝部署态 bin 脚本工程化）。
# 零调度面：本脚本不带 crontab/AGORA_CHECKUP 等任何调度触点，运行时机归宿主
# （dotfiles cron-dispatch 日检/周裁槽，或手跑）；安装面只落脚本与种子，见 README「自带能力」。
# 正常：checkup.log 一行 ok。异常：日志细节＋mail-bridge 邮件（桥缺失降级为日志 fallback 行）＋缺陷账本自动捕获。
# --weekly：汇总本周 checkup.log 异常条目＋ops/defects.md「自动捕获」节现存行，发周报邮件；无增量写「本周无新增」。
import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta

JOURNAL_MAX_BYTES = 1 << 30   # journal.git 体量上限（gc 后基线 ~61M，超 1G＝膨胀复发）
DONE_STALE_S = 1800           # state=done 滞留上限（合并门卡住）
FLY_STALE_S = 1800            # 在飞任务 updated 超 30min 才值得调 status CLI 细判
DEFECTS_SECTION = "## 自动捕获"  # 账本「自动捕获」节标题（--weekly 汇总位；裁决后移入账目表并删行）


def sh(args, **kw):
    """统一子进程边界：二进制缺失/执行失败（OSError）与超时（监控器不挂死）都折算成非零 rc，
    体检本体不因外部工具失联而崩（ag-a0812b 评审环 F3/F6）。"""
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=60, **kw)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, returncode=124, stdout="", stderr=f"timeout: {args[0]}")
    except OSError as e:
        return subprocess.CompletedProcess(args, returncode=127, stdout="", stderr=str(e))

def discover_home():
    """AGORA_HOME 发现链：env → $HOME/.agora-home 指针首行 → 缺省 ~/.agents-agora-plaza
    （与 install.sh 顶部同契约：空/坏指针严格解码失败→缺省）。"""
    env = os.environ.get("AGORA_HOME")
    if env:
        return env
    home = os.path.expanduser("~")
    pointer = os.path.join(home, ".agora-home")
    try:
        if os.path.isfile(pointer) and os.path.getsize(pointer) > 0:
            with open(pointer, encoding="utf-8") as fh:
                line = fh.read().split("\n", 1)[0].strip()
            if line:
                return line
    except (OSError, ValueError):  # UnicodeDecodeError ⊂ ValueError：坏指针归缺省
        pass
    return os.path.join(home, ".agents-agora-plaza")


class Paths:
    def __init__(self, agora_home, user_home=None):
        user_home = user_home or os.path.expanduser("~")
        self.home = agora_home
        self.src = os.path.join(user_home, "agents-agora")          # 部署漂移 diff 源（repo 模式）
        self.agora_cli = os.path.join(user_home, ".local/bin/agora")
        self.mail_bridge = os.path.join(agora_home, ".agora/mail-bridge.sh")
        self.log = os.path.join(agora_home, "checkup.log")
        self.view = os.path.join(agora_home, "view/tasks")
        self.defects = os.path.join(agora_home, "ops/defects.md")
        self.journal = os.path.join(agora_home, "state/journal.git")


DENY_EVENTS = ("auth_denied", "dispatch_rejected", "dispatch_rejected_verify_missing")


def deny_stats(p, stats):
    """journal 拒单分类统计（只读）：deny 总数/leaf 叶子撞限/overreach worker 越权按 tool 入 stats。
    口径：auth_denied 含 enforce 403 等非派发拒，刻意排除 dispatch_rejected_verify_nondiscriminating（F305）；
    叶子撞限只计 detail.note 以「叶子层」开头的事件（worker 建单面，tasksvc 建单闸；dispatch 面的
    "chain_depth>=" 拒不计入，两类无「或」逻辑，每事件至多计一次）。git 失败/仓库缺失/解析异常一律
    零值不崩（与 sh() 容错契约同形）。"""
    if stats is None:
        return
    r = sh(["git", "-C", p.journal, "ls-tree", "-r", "HEAD:objects/events"])
    if r.returncode != 0:
        return
    shas = [f.split()[2] for f in r.stdout.splitlines() if len(f.split()) >= 3]
    if not shas:
        return
    r = sh(["git", "-C", p.journal, "cat-file", "--batch"], input="\n".join(shas) + "\n",
           encoding="utf-8", errors="replace")  # OCR-3 同口径：blob 裸 UTF-8，非 UTF-8 locale 下须显式
    for line in r.stdout.splitlines():
        if not line.startswith("{"):
            continue
        try:
            raw = json.loads(line).get("data")
        except ValueError:
            continue
        d = raw if isinstance(raw, dict) else {}  # truthy 非 dict data 同折空（与 detail 守卫对称）
        det = d.get("detail") if isinstance(d.get("detail"), dict) else {}
        note = str(det.get("note", ""))
        if d.get("event") in DENY_EVENTS:
            stats["deny"] = stats.get("deny", 0) + 1
        if note.startswith("role=worker"):
            ov = stats.setdefault("overreach", {})
            tool = str(det.get("tool") or "?")
            ov[tool] = ov.get(tool, 0) + 1
        if note.startswith("叶子层"):
            stats["leaf"] = stats.get("leaf", 0) + 1
    # shortcut: 每小时全量 cat-file，journal <1G 前可接受，超膨胀线重访


def run_checks(p, now=None, *, stats=None):
    """五项只读体检（服务探活/在飞僵态/done 滞留/journal 体量/部署漂移），返回问题列表；
    stats 非空时顺带收集运营统计（chain_depth 分布＋journal 拒单分类）。"""
    now = time.time() if now is None else now
    problems = []

    # 1) 服务探活
    if sh(["pgrep", "-f", "agorad/main.py"]).returncode != 0:
        problems.append("服务探活：agorad 进程不在（pgrep agorad/main.py 空）——勿盲拉起，先看 "
                        + os.path.join(p.home, ".agora/install-agorad.log"))

    # 2+3) 在飞僵态候选＋done 滞留（view/ 只读账本面；实时判断以 status CLI 为准）
    for f in glob.glob(os.path.join(p.view, "*.json")):
        try:
            with open(f, encoding="utf-8") as fh:  # view 渲染 ensure_ascii=False：裸 UTF-8，非 UTF-8 locale 下须显式（OCR-3）
                d = json.load(fh)
        except (OSError, ValueError):
            continue
        if stats is not None:  # 运营统计顺带收集：chain_depth 分布（None 计入 none 桶）
            stats["tasks"] = stats.get("tasks", 0) + 1
            depth = d.get("chain_depth")
            dist = stats.setdefault("depth", {})
            key = depth if isinstance(depth, int) else "none"
            dist[key] = dist.get(key, 0) + 1
        tid, st = d.get("id", "?"), d.get("state")
        age = now - (d.get("updated_ms") or 0) / 1000  # 显式 null 与缺失同归 0（view 渲染可携 null）
        if st in ("running", "dispatched") and age > FLY_STALE_S:
            r = sh([p.agora_cli, "status", tid])
            if "stale_candidate" in r.stdout:
                problems.append(f"僵态候选：{tid} state={st}（status 判 stale_candidate）——处置走失控三选一"
                                f"\n  updated {int(age // 60)}min 前")  # 波动量入细节行：首行稳定才可按首行去重（OCR-6）
        elif st == "done" and age > DONE_STALE_S:
            problems.append(f"done 滞留：{tid} 未终态（合并门卡住？）——看 board 明细/verify 报因"
                            f"\n  updated {int(age // 60)}min 前")

    # 4) journal 体量
    r = sh(["du", "-sb", os.path.join(p.home, "state/journal.git")])
    if r.returncode == 0 and int(r.stdout.split()[0]) > JOURNAL_MAX_BYTES:
        problems.append(f"journal 膨胀：journal.git > 1G——手工 gc：git -C {p.home}/state/journal.git gc --quiet"
                        f"\n  当前 {int(r.stdout.split()[0]) >> 20}M")

    # 拒单/叶子撞限统计（pkg 模式照常收集：部署漂移早退 return 之前）
    deny_stats(p, stats)
    if stats is not None and stats.get("leaf"):
        problems.append("叶子禁派撞限：worker 子任务建单被拒（嵌套达上限）——拆单或上收编排"
                        f"\n  累计 {stats['leaf']} 次（历史累计口径，触发后每小时持续在案，与 done 滞留恒红同语义）")

    # 5) 部署漂移（拷贝部署 ≠ 引用：git pull 不重跑 install.sh 不生效）
    if not os.path.isdir(p.src):  # pkg 模式/仓不在缺省位：无漂移源可比，整项跳过（评审环 OCR-2）
        return problems
    for src, dep, excludes in [
        (os.path.join(p.src, "agorad"), os.path.join(p.home, ".agora/agorad"),
         ["-x", "__pycache__", "-x", "PAYLOAD_VERSION"]),
        (os.path.join(p.src, "agora-plugin"), os.path.join(os.path.expanduser("~"), ".config/opencode/plugins/agora"),
         ["-x", "__pycache__", "-x", "*.test.ts", "-x", "tests"]),
        (os.path.join(p.src, "agora"), p.agora_cli, []),
    ]:
        r = sh(["diff", "-rq", *excludes, src, dep])
        if r.returncode not in (0, 1):  # 2=diff 出错（缺目录等）
            problems.append(f"部署漂移检查失败：{src} vs {dep}：{r.stderr.strip()[:120]}")
        elif r.returncode == 1:
            problems.append("部署漂移：" + src + " 与部署副本不一致（git pull 后没重跑 "
                            "install.sh？）——diff 摘要：\n"
                            + "\n".join(r.stdout.splitlines()[:8]))
    return problems


def append_log(p, problems, now, *, stats=None):
    line = time.strftime("%m-%d %H:%M", time.localtime(now)) + (
        " ok" if not problems else f" 异常x{len(problems)}")
    if stats is not None:  # 统计行列 0 起头（非空格前缀：collect_weekly 不当异常细节行汇总）
        depth = stats.get("depth") or {}
        keys = sorted(k for k in depth if isinstance(k, int))
        if "none" in depth:
            keys.append("none")
        line += (f"\n统计 tasks={stats.get('tasks', 0)}"
                 f" depth={'|'.join(f'{k}:{depth[k]}' for k in keys) or '-'}"
                 f" 拒单={stats.get('deny', 0)} 叶子撞限={stats.get('leaf', 0)}")
        over = stats.get("overreach") or {}
        if over:  # 越权空省略该段
            line += " worker越权=" + ",".join(f"{k}:{over[k]}" for k in sorted(over))
    try:  # 坏指针/盘满不崩（与 capture_defects 同容错契约）
        with open(p.log, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
            for q in problems:
                fh.write("  - " + q + "\n")
    except OSError:
        pass


def capture_defects(p, problems, now):
    """缺陷账本自动捕获（按首行去重）；种子由 install 落盘，此处只追加。
    账本缺失或无「自动捕获」节先补节头——追加行须落节内才进周报汇总（OCR-5/R2-2）；
    人工编辑面坏字节按 ValueError 折算空账本（R2-1）；单写者假设：cron 槽不重叠，并发手跑属接受面（R2-3）。"""
    if not problems:
        return
    keys = {q.splitlines()[0] for q in problems}
    try:
        existing = ""
        if os.path.exists(p.defects):
            try:
                existing = open(p.defects, encoding="utf-8").read()
            except ValueError:  # 非 UTF-8 存盘：坏字节不容 crash，按空账本处理
                existing = ""
        if DEFECTS_SECTION not in existing:
            with open(p.defects, "a", encoding="utf-8") as fh:
                fh.write(DEFECTS_SECTION + "（体检脚本追加，裁决后移入上表并删除本节对应行）\n")
        with open(p.defects, "a", encoding="utf-8") as fh:
            for k in sorted(keys):
                if k not in existing:
                    fh.write(f"- {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))} {k}\n")
    except OSError:
        pass


def notify(p, subj, body):
    """mail-bridge 发信；桥缺失/不可执行/exec 失败/发信非零/超时＝只落日志 fallback 行，不 crash
    （ag-a0812b ②＋评审环 OCR-1/F4：走 sh() 统一边界，rc 门收口）。"""
    why = "缺失"
    if os.access(p.mail_bridge, os.X_OK):
        r = sh([p.mail_bridge], input=subj + "\n" + body)
        if r.returncode == 0:
            return
        why = r.stderr.strip()[:120] or f"rc={r.returncode}"
    try:
        with open(p.log, "a", encoding="utf-8") as fh:
            fh.write(f"  - mail-bridge 不可用（{why}）：邮件未发，fallback——{subj}\n")
    except OSError:
        pass


def run_hourly(p, now=None):
    now = time.time() if now is None else now
    stats = {"tasks": 0, "depth": {}, "deny": 0, "leaf": 0, "overreach": {}}
    problems = run_checks(p, now, stats=stats)
    append_log(p, problems, now, stats=stats)
    capture_defects(p, problems, now)
    if problems:
        subj = f"agora 体检异常 x{len(problems)}"
        notify(p, subj, subj + "\n\n" + "\n".join("- " + q for q in problems))


def parse_log_ts(line, now):
    """checkup.log 头行首「MM-DD HH:MM」→ epoch（无年份：归当前年，越过未来归上一年跨年残行；
    2000 闰年载体使 02-29 行可解析，归非闰年 ValueError→None，评审环 OCR-4）。"""
    try:
        dt = datetime.strptime("2000 " + line[:11], "%Y %m-%d %H:%M")
        dt = dt.replace(year=datetime.fromtimestamp(now).year)
        if dt.timestamp() > now + 86400:
            dt = dt.replace(year=dt.year - 1)
        return dt.timestamp()
    except ValueError:
        return None


def week_start(now):
    """本周起点＝周一 00:00（周裁槽语义）。"""
    dt = datetime.fromtimestamp(now)
    return (dt - timedelta(days=dt.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp()


def collect_weekly(p, now):
    """本周增量二元组：①checkup.log 本周异常条目（头行＋细节行）②账本「自动捕获」节现存行。"""
    start = week_start(now)
    anomalies, in_anomaly = [], False
    try:
        lines = open(p.log, encoding="utf-8").read().splitlines()
    except OSError:
        lines = []
    for raw in lines:
        if raw.startswith("统计 "):  # 运营统计行透明跳过：不重置 in_anomaly（细节行仍归属本条目）
            continue
        if raw[:1] in (" ", "\t"):  # 细节行归属上一个头行
            if in_anomaly:
                anomalies.append(raw)
            continue
        ts = parse_log_ts(raw, now)
        in_anomaly = ts is not None and ts >= start and not raw.endswith(" ok")
        if in_anomaly:
            anomalies.append(raw)
    ledger, in_section = [], False
    try:
        text = open(p.defects, encoding="utf-8").read()
    except (OSError, ValueError):  # 人工编辑面坏字节：周报按空账本处理（评审环 R2-1）
        text = ""
    for raw in text.splitlines():
        if raw.startswith("#"):
            in_section = raw.startswith(DEFECTS_SECTION)
            continue
        if in_section and raw.strip():
            ledger.append(raw)
    return anomalies, ledger


def weekly_report(p, now=None):
    """周报：本周异常行＋账本「自动捕获」新行发邮件；无增量写「本周无新增」（ag-a0812b ③）。"""
    now = time.time() if now is None else now
    anomalies, ledger = collect_weekly(p, now)
    if not anomalies and not ledger:
        subj, body = "agora 体检周报", "本周无新增"
    else:
        subj = f"agora 体检周报（异常x{sum(not a.startswith(' ') for a in anomalies)}" \
               f" 账本x{len(ledger)}）"
        body = "本周体检异常（checkup.log）\n" + "\n".join(anomalies) + \
               "\n\n缺陷账本「自动捕获」新行（待裁决）\n" + "\n".join(ledger)
    notify(p, subj, body)
    return subj, body


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    p = Paths(discover_home())
    if "--weekly" in argv:
        weekly_report(p)
    else:
        run_hourly(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
