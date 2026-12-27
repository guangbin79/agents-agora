#!/usr/bin/env python3
"""journal 账本不变量体检（只读拍人，不修任何东西）——Req: F458。

对 HEAD 全史快照 objects/tasks/<bucket>/<tid>/<20位零补版本>.json 对账：
①任务版本号 1..N 连续；②相邻版本状态迁移 ∈ domain.TASK_LEGAL 或三族
设计内绕表放行（清单锚见下）；③状态值全为已知态。另 delivery.commit
存在且非 None 时须 40 位 hex 字符串（None＝未交付跳过；非 str 或 delivery 形状异常归
违例）。同态相邻版本＝字段更新（心跳 touch_seen 节流持久高频产生）
放行。新 plaza 空账本（journal.git 在但 HEAD 无提交）＝干净非不可读。

用法：AGORA_HOME=<plaza> python3 scripts/journal-invariants.py
退出码 0＝干净，1＝违例（逐行打印 tid＋版本＋性质名），2＝journal 不可读。

设计内绕表清单（后人再加绕表直写时对账面须同步本清单——此注释即锚）：
① bump_fail_streak 连败自动 blocked：非终态非 blocked 经
  dataclasses.replace 直写绕表（domain.bump_fail_streak）——放行集＝
  ACTIVE_TASK_STATES；done→blocked 旗标来源快照不可辨按表内边放行
  （不校验 F98/F130）；
② 合并门 merged 塌缩：deliver_ok_window/land_window/
  close_out_of_band_window 三路径「merged→closed 两跳同事务」只落终态
  任务版本（merged 跳留痕在 event 日志，任务版本快照全史零 merged，
  v3 建账以来如此）——放行经表单源推导：frm→merged 与 merged→to
  均在 TASK_LEGAL（天然只命中 done→closed）；
③ settle_cancel 驻留 done 直结取消：F36 R2 矩阵有意无 done→cancelled
  出边，dataclasses.replace 绕表（真账本实例 ag-6b2c96eb-a24398 v12）。

shortcut: git archive 全量入内存（gc 后 ~61M 量级）超限再换流式。
"""
import io
import json
import os
import re
import subprocess
import sys
import tarfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from agorad import domain  # 转移表单源禁字面量副本（F290 互锁哲学；sys.path 已插仓根）

# 与 gitstore._RE_TASK 同串（不 import gitstore——tests/test_journal_invariants.py 同串互锁）
_RE_TASK = re.compile(
    r"^objects/tasks/([0-9a-f]{2}/[0-9a-f]{2})/(?P<id>.+)/(?P<v>[0-9]{20})\.json$")
_COMMIT_RE = re.compile(r"[0-9a-f]{40}")


def sh(args, timeout=60):
    """统一子进程边界：缺失/超时折算非零 rc 不崩（agora-checkup.py 同款）。"""
    try:
        return subprocess.run(args, check=False, capture_output=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args, returncode=124, stdout=b"", stderr=b"timeout")
    except OSError as e:
        return subprocess.CompletedProcess(
            args, returncode=127, stdout=b"", stderr=str(e).encode())


def load_snapshots(journal_git):
    """git archive HEAD 整树一次取全（HEAD 树即全史：版本文件
    append-only，gc 只 pack 不删）；任务快照由路径正则滤出（tar 目录项
    与 pax 头天然滤掉）。返回 {tid: [(version, data_dict)]}，不可读返回 None。"""
    # 整树 archive（不带 objects/tasks pathspec）：journal 同仓承载多对象族
    # （gitstore.py:24），首笔事务可能零 task 路径——pathspec miss 会把健康
    # 账误报不可读；任务快照由下方路径正则滤出
    r = sh(["git", "--git-dir", journal_git, "archive", "--format=tar", "HEAD"])
    if r.returncode != 0:
        # archive 失败四分辨→不可读 rc=2；unborn HEAD＝健康空账本→{}
        # （A 册：git 缺失≠空账本；B 册：HEAD 损坏≠空账本；C 册：对象损坏≠空账本）
        g = sh(["git", "--git-dir", journal_git, "rev-parse", "--git-dir"])
        if g.returncode == 127:  # git 缺失（OSError）——无从体检，不可读
            print("journal 不可读：git 不可用（PATH 无 git）", file=sys.stderr)
            return None
        if g.returncode != 0:  # 目录在但非 git 仓（半损坏）
            print(f"journal 不可读（archive rc={r.returncode}）："
                  f"{r.stderr.decode(errors='replace').strip()}", file=sys.stderr)
            return None
        # 是仓再查 HEAD symref（损坏仓此处失败→rc=2）
        if sh(["git", "--git-dir", journal_git,
               "symbolic-ref", "HEAD"]).returncode != 0:
            print(f"journal 不可读（rc={r.returncode}）："
                  f"{r.stderr.decode(errors='replace').strip()}", file=sys.stderr)
            return None
        if sh(["git", "--git-dir", journal_git, "rev-parse", "--verify",
               "HEAD"]).returncode != 0:
            return {}  # unborn HEAD＝新 plaza 健康空账本
        # 仓形完好但 archive 仍败（对象损坏/pruned 等）＝不可读（C 册 Finding 1）
        print(f"journal 不可读（rc={r.returncode}）："
              f"{r.stderr.decode(errors='replace').strip()}", file=sys.stderr)
        return None
    tasks = {}
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tar:
        for m in tar:
            mm = _RE_TASK.match(m.name)
            if not mm:
                continue
            member = tar.extractfile(m)
            if member is None:  # 非常规 tar 成员（目录/pax 头已滤，此处兜底）
                print(f"journal 不可读：成员非常规文件 {m.name}", file=sys.stderr)
                return None
            try:
                obj = json.loads(member.read().decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                # 坏对象须报，不可崩成 rc=1（与「有违例」不可区分）
                print(f"journal 不可读：{m.name} 解析失败：{e}", file=sys.stderr)
                return None
            if not isinstance(obj, dict) or not isinstance(obj.get("data"), dict):
                # 非信封形状（null/[]/标量或 data 非 dict）必属损坏——同路
                # rc=2（gitstore 恒写 {schema_version…, data: dict} 信封）
                print(f"journal 不可读：{m.name} 信封形状异常", file=sys.stderr)
                return None
            tasks.setdefault(mm["id"], []).append((int(mm["v"]),
                                                   obj.get("data") or {}))
    return tasks


def _transition_ok(frm, to):
    if frm == to:  # 同态相邻＝字段更新（心跳 touch_seen 节流持久）
        return True
    if to in domain.TASK_LEGAL.get(frm, frozenset()):
        return True
    # 设计内绕表三族放行（清单锚见模块 docstring）：
    if to == "blocked" and frm in domain.ACTIVE_TASK_STATES:  # ① 连败自动
        return True
    if ("merged" in domain.TASK_LEGAL.get(frm, frozenset())  # ② merged 塌缩
            and to in domain.TASK_LEGAL.get("merged", frozenset())):
        return True
    return (frm, to) == ("done", "cancelled")  # ③ F36 R2 直结取消（字面量一对）


def audit_task(tid, snapshots):
    """纯函数：snapshots＝[(version, data_dict)]。返回违例行列表（空＝干净）。"""
    bad = []
    versions = sorted(v for v, _ in snapshots)
    if versions != list(range(1, len(versions) + 1)):
        bad.append(f"{tid} 版本不连续: {versions[:5]}"
                   f"{'...' if len(versions) > 5 else ''}")
    prev = None
    for v, data in sorted(snapshots, key=lambda sv: sv[0]):
        state = data.get("state")
        # isinstance 先行：list/dict 等不可哈希值进 dict 查表即 TypeError
        # 崩 rc=1（B 册 critical）——非 str 归未知状态违例
        if not isinstance(state, str) or state not in domain.TASK_LEGAL:
            bad.append(f"{tid} v{v} 未知状态: {state!r}")
        elif prev is not None and not _transition_ok(prev, state):
            bad.append(f"{tid} v{v} 非法迁移: {prev}->{state}")
        # 未知态不作迁移基（不可判；防一条损坏连带幻影违例）
        prev = (state if isinstance(state, str)
                and state in domain.TASK_LEGAL else None)
        delivery = data.get("delivery")
        if delivery is not None and not isinstance(delivery, dict):
            # 非 dict 非 None＝形状损坏，报违例不静默折算「未交付」（假阴性）
            bad.append(f"{tid} v{v} delivery 形状异常: {delivery!r}")
            continue
        commit = delivery.get("commit") if delivery is not None else None
        # 非 str 不经 str() 掩盖（40 位十进制整数可穿透 fullmatch）
        if commit is not None and (not isinstance(commit, str)
                                   or not _COMMIT_RE.fullmatch(commit)):
            bad.append(f"{tid} v{v} delivery.commit 非 40 位 hex 字符串: "
                       f"{commit!r}")
    return bad


def _discover_home():
    """AGORA_HOME 发现链：env → $HOME/.agora-home 指针首行 → 缺省
    ~/.agents-agora-plaza（与 agorad/main.resolve_home／agora-checkup.
    discover_home 同契约——跳过指针步会对错账本体检出假阴性）。"""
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


def main():
    home = _discover_home()
    tasks = load_snapshots(os.path.join(home, "state", "journal.git"))
    if tasks is None:
        return 2
    bad = []
    for tid in sorted(tasks):
        bad.extend(audit_task(tid, tasks[tid]))
    if bad:
        print("\n".join(bad))
        print(f"共 {len(bad)} 条违例（已体检 {len(tasks)} 任务）")
        return 1
    print(f"ok：{len(tasks)} 任务全史三性质＋delivery.commit 对账干净")
    return 0


if __name__ == "__main__":
    sys.exit(main())
