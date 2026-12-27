#!/usr/bin/env python3
"""journal 账本不变量体检（只读拍人，不修任何东西）——Req: F458。

对 HEAD 全史快照 objects/tasks/<bucket>/<tid>/<20位零补版本>.json 对账：
①任务版本号 1..N 连续；②相邻版本状态迁移 ∈ domain.TASK_LEGAL 或三族
设计内绕表放行（声明面见 agorad/domain.py）；③状态值全为已知态。另 delivery.commit
存在且非 None 时须 40 位 hex 字符串（None＝未交付跳过；非 str 或 delivery 形状异常归
违例）。同态相邻版本＝字段更新（心跳 touch_seen 节流持久高频产生）
放行。新 plaza 空账本（journal.git 在但 HEAD 无提交）＝干净非不可读。

另凭据全史四性质对账（objects/credentials/…/<20位版本>.json，Req: F462；
性质清单、豁免链与真账本基态口径见 audit_credentials 与
docs/reqs/entries/F462.md）。

另回执全史两性质对账（objects/receipts/…/<20位版本>.json，Req: F464）：
版本链 1..N 连续＋status ∈ domain.RECEIPT_LEGAL（表驱动收口后的账本侧
对账腿；回执版本族高频同态更新——lease 重租/记账列，不立迁移对账，
见 audit_receipts）。

用法：AGORA_HOME=<plaza> python3 scripts/journal-invariants.py
退出码 0＝干净，1＝违例（逐行打印 tid/sid＋版本＋性质名），2＝journal 不可读。

设计内绕表三族（7 写点）＝domain 审计声明面单源（agorad/domain.py
JOURNAL_BYPASS_* 常量＋journal_bypass_ok 谓词；三族溯源与写点指针见
彼处）——本脚本不自持清单（Req: F459 收口，后人加绕表同步声明面）。

shortcut: git archive 全量入内存（实测 ~375MB、archive ~1.6s）超限再换流式。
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
# 与 gitstore._RE_CRED 同串（互锁同上；命名加 SNAPSHOT 后缀避 _RE_CRED 本名）
_RE_CRED_SNAPSHOT = re.compile(
    r"^objects/credentials/([0-9a-f]{2}/[0-9a-f]{2})/(?P<id>.+)/(?P<v>[0-9]{20})\.json$")
# 与 gitstore._RE_RECEIPT 同串（互锁同上；命名加 SNAPSHOT 后缀避 _RE_RECEIPT 本名）
_RE_RECEIPT_SNAPSHOT = re.compile(
    r"^objects/receipts/([0-9a-f]{2}/[0-9a-f]{2})/(?P<id>[0-9]{20})/(?P<v>[0-9]{20})\.json$")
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
    append-only，gc 只 pack 不删）；任务/凭据/回执快照由路径正则滤出
    （tar 目录项与 pax 头天然滤掉）。返回 (tasks, creds, receipts)＝
    {tid/sid/mid: [(version, data)]}，不可读返回 None。"""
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
            return {}, {}, {}  # unborn HEAD＝新 plaza 健康空账本
        # 仓形完好但 archive 仍败（对象损坏/pruned 等）＝不可读（C 册 Finding 1）
        print(f"journal 不可读（rc={r.returncode}）："
              f"{r.stderr.decode(errors='replace').strip()}", file=sys.stderr)
        return None
    tasks, creds, receipts = {}, {}, {}
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tar:
        for m in tar:
            mm = _RE_TASK.match(m.name)
            cm = _RE_CRED_SNAPSHOT.match(m.name)
            rm = _RE_RECEIPT_SNAPSHOT.match(m.name)
            if not mm and not cm and not rm:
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
            key, ver = (mm or cm or rm)["id"], int((mm or cm or rm)["v"])
            (tasks if mm else creds if cm else receipts).setdefault(
                key, []).append((ver, obj.get("data") or {}))
    return tasks, creds, receipts


def _transition_ok(frm, to):
    if frm == to:  # 同态相邻＝字段更新（心跳 touch_seen 节流持久）
        return True
    if to in domain.TASK_LEGAL.get(frm, frozenset()):
        return True
    return domain.journal_bypass_ok(frm, to)  # 三族绕表声明面单源（F459）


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


def _cred_live(data):
    """活牌判定：含 deleted 键均非活（恰形 tombstone 与形状坏 tombstone 都
    不参与对账面；形状坏已另报）。"""
    return "deleted" not in data


def audit_credentials(creds, task_states):
    """纯函数：creds＝{sid: [(version, data_dict)]}、task_states＝{tid:
    当前态}（main 汇入＝各任务最大版本 state）。返回违例行列表（空＝
    干净）。四性质见模块 docstring（Req: F462）；删后同 sid 重签发属合法
    链（rotate 同款），性质③④只对活牌（各 sid 最大版本）判——历史版本
    不参与单射与冻结对账。"""
    bad = []
    for sid in sorted(creds):  # 性质① 版本链连续
        snaps = creds[sid]
        versions = sorted(v for v, _ in snaps)
        if versions != list(range(1, len(versions) + 1)):
            bad.append(f"cred {sid} 版本不连续: {versions[:5]}"
                       f"{'...' if len(versions) > 5 else ''}")
        for v, data in sorted(snaps, key=lambda sv: sv[0]):  # 性质② 全版本
            if data.keys() == {"deleted"} and data["deleted"] is True:
                # is True 防 1==True 布尔吞并（bool 子类 quirk，B 册注记）
                continue
            if "deleted" in data:
                bad.append(f"cred {sid} v{v} tombstone 形状非恰: "
                           f"{sorted(data)}")
            elif (not isinstance(data.get("token_sha256"), str)
                  or not isinstance(data.get("secret_path"), str)):
                # get None 双覆盖键缺席/空值；isinstance 闸非串值（list/dict
                # 等）同报成行——坏类型进下游查表即 TypeError 崩 rc=1（与
                # 「有违例」不可区分，fail-closed 契约；终闸 C 册修复锚）
                bad.append(f"cred {sid} v{v} 活牌缺键/空值/非串"
                           "（token_sha256/secret_path）")
    latest = {sid: max(snaps, key=lambda sv: sv[0])
              for sid, snaps in creds.items()}
    seen = {}  # 性质③ 活牌 secret_path→token_sha256 单射
    for sid, (v, data) in sorted(latest.items()):
        if not _cred_live(data):
            continue
        sp, tok = data.get("secret_path"), data.get("token_sha256")
        if not isinstance(sp, str) or not isinstance(tok, str):
            continue  # 坏形状已由性质②另报成行，不参与单射（防不可哈希崩）
        prev = seen.setdefault(sp, (sid, tok))
        if prev[1] != tok:
            bad.append(f"cred {prev[0]}/{sid} v{v} secret_path 单射冲突: "
                       f"{sp}")
    frozen = domain.FROZEN_TASK_STATES  # 性质④ 判据单源（禁字面量副本）
    for sid, (v, data) in sorted(latest.items()):
        tid = data.get("task_id")
        if not isinstance(tid, str) or not tid or not _cred_live(data):
            continue  # task_id 非空串即 worker 牌；root/dispatcher 豁免；
            # 非 str tid＝账外坏形状，跳过不查表（防不可哈希崩，同③闸）
        st = task_states.get(tid)
        # isinstance 先行：坏态值（list/dict）进 frozenset 查表即崩
        if isinstance(st, str) and st in frozen:
            bad.append(f"cred {sid} v{v} 冻结任务活牌未撤: {tid}"
                       f"（state={st}）")
    return bad


def audit_receipts(receipts):
    """纯函数：receipts＝{mid: [(version, data_dict)]}。两性质（Req: F464）：
    ①版本链 1..N 连续；②status ∈ domain.RECEIPT_LEGAL 键集（表驱动收口
    单源，禁字面量副本）。回执版本族高频同态更新（lease 重租/attempts
    记账列），相邻版本不立迁移对账——status 已知即放行（自环
    inflight→inflight 表内合法同此口径）。isinstance fail-closed 照抄
    F462 两轮修先例：非 str 值归未知状态违例，不进查表防不可哈希崩。"""
    bad = []
    for mid in sorted(receipts):
        snaps = receipts[mid]
        versions = sorted(v for v, _ in snaps)
        if versions != list(range(1, len(versions) + 1)):
            bad.append(f"receipt {mid} 版本不连续: {versions[:5]}"
                       f"{'...' if len(versions) > 5 else ''}")
        for v, data in sorted(snaps, key=lambda sv: sv[0]):
            status = data.get("status")
            # isinstance 先行：list/dict 等不可哈希值进 dict 查表即 TypeError
            # 崩 rc=1——非 str 归未知状态违例（F462 同款 fail-closed 契约）
            if (not isinstance(status, str)
                    or status not in domain.RECEIPT_LEGAL):
                bad.append(f"receipt {mid} v{v} 未知状态: {status!r}")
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
    snaps = load_snapshots(os.path.join(home, "state", "journal.git"))
    if snaps is None:
        return 2
    tasks, creds, receipts = snaps
    bad = []
    for tid in sorted(tasks):
        bad.extend(audit_task(tid, tasks[tid]))
    # 冻结对账任务态源：各任务最大版本 state（逐版本体检仍归 audit_task）
    states = {tid: max(sv, key=lambda s: s[0])[1].get("state")
              for tid, sv in tasks.items()}
    bad.extend(audit_credentials(creds, states))
    bad.extend(audit_receipts(receipts))
    if bad:
        print("\n".join(bad))
        print(f"共 {len(bad)} 条违例（已体检 {len(tasks)} 任务"
              f"＋{len(creds)} sid 凭据＋{len(receipts)} 回执）")
        return 1
    print(f"ok：{len(tasks)} 任务全史三性质＋delivery.commit 对账干净；"
          f"凭据全史 {len(creds)} sid 四性质对账干净；"
          f"回执全史 {len(receipts)} 条两性质对账干净")
    return 0


if __name__ == "__main__":
    sys.exit(main())
