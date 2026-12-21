#!/usr/bin/env python3
"""Req: F444 — 脚本驱动跨项目矩阵 e2e（X1-X4；设计
docs/superpowers/specs/2026-12-19-main-session-e2e-design.md；v2
multi_instance_delivery 9 场景的 v3 移植选段）。

脚本扮 dispatcher 直打 agorad HTTP（worker 真模型，F213 同链）。复用
v3_git_real_oc 全套 scaffolding（boot/cleanup/http/git/wait_state/
wait_event/stage；本入口覆写报告目录防互踩）。

场景（四段，报告增量落盘 tests/e2e/matrix_v3_out/e2e-report.json）：
x1_same_repo 多实例同仓——两单同仓并发派发，仓级交付锁下串行收敛；两
   commit 均 is-ancestor main（互不删除）＋各事件族齐。
x2_client_key 幂等——同 client_key 两次 task_create 返回同一 task id；
   dispatch 一次；board worker_sid 单值（worker 会话单一）。
x3_external external_branch handoff 两支——X3a delivered 全链（门绿
   awaiting_external→task_deliver delivered→merged→closed）；X3b 先携
   祖先 base 确认必 409 零状态改写，再携非祖先 base→failed/diverged→
   blocked 终态（F110 换基重排废除——零重排零 verify）。
x4_cancel cancel 族——worker 首条 note（开工证据）后立即无 force cancel
   （容忍时序差：reason=worker_busy＋cancel_rejected_busy 在案，或腿跳
   过留痕）→force cancel 确定性收尾＋worker kind=cancel 消息面。

铁律：服务侧事件族＋git merge-base＋delivery 投影断言；不依赖模型自述；
凭据/隔离纪律同 F213。用法：python3 tests/e2e/matrix_v3_oc.py
[--scenarios x1,x2,x3,x4]
"""
import argparse
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

import v3_git_real_oc as base
from v3_git_real_oc import E2E, OC_BIN, check, git, http

OUT = Path(__file__).resolve().parent / "matrix_v3_out"  # Q3 防互踩


def seed_model_credentials(e, prov):
    """模型凭据入沙箱（t3_chain seed_credential 同法）：宿主 credential 行
    全列拷入沙箱 DB——X 组 worker 会话随 daemon 面钉沙箱 serve 后在本
    serve 消费模型凭据。凭据仅入沙箱面，禁打印禁落报告。"""
    data_home = os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))
    src = sqlite3.connect(f"file:{data_home}/opencode/opencode.db?mode=ro",
                          uri=True, timeout=5)
    cols = [r[1] for r in src.execute("PRAGMA table_info(credential)")]
    rows = src.execute(
        f"SELECT {','.join(cols)} FROM credential WHERE integration_id=?",
        (prov,)).fetchall()
    src.close()
    check(rows, f"宿主凭据缺行: {prov}")
    db_path = e.oc_data / "opencode" / "opencode.db"
    check(db_path.exists(), f"沙箱凭据库缺席: {db_path}")
    dst = sqlite3.connect(db_path, timeout=5)
    ph = ",".join("?" * len(cols))
    dst.executemany(
        f"INSERT OR REPLACE INTO credential ({','.join(cols)}) VALUES ({ph})",
        rows)
    dst.commit()
    dst.close()


def log(msg):
    print(f"[f444-x] {time.strftime('%H:%M:%S')} {msg}", flush=True)


def _is_sha(v):
    return isinstance(v, str) and bool(re.fullmatch(r"[0-9a-f]{40}", v))


def work_contract(filename, marker, commit_msg):
    """worker 契约文案（F213 WORK_GOAL 同构换内容：双锚＋done sha）。"""
    return (f"按 worker 契约完成交付：1) 开工即用 post 工具发一条 kind=note、"
            f"body 为「开工：完成 {filename} 交付」的知会；2) 在当前工作目录"
            f"（任务 env 仓）创建文件 {filename}，内容恰为一行 {marker}；"
            f"3) git add -A 后用 git -c user.name=e2e -c user.email=e2e@t "
            f"commit -m '{commit_msg}' 提交；4) 创建 .review-loop/"
            f".last-reviewed，内容为该 commit 的完整 40 位 sha（一行）；"
            f"5) 创建 .review-loop/.review-base，内容为 HEAD~1 的完整 sha"
            f"（一行）；6) 用 post 工具提交 kind=done，body 为该 commit 的"
            f"完整 40 位 sha（纯 sha 无附言）。禁止改动其他文件、禁止 push。")


def create(e, goal, repo, verify="true", **extra):
    # 单面化阶段 3：裸 task_create 仅 nested 形状——extra 组键按组归位
    body = {"goal": goal, "title": "f444-e2e",
            "execution": {"project_dir": str(repo)},
            "verify": {"cmd": verify, "verify_base_exempt": True}}
    groups = {"model": "execution", "after": "execution",
              "req_id": "execution", "client_key": "execution",
              "quick": "execution", "harness": "execution",
              "review_cmd": "verify", "verify_pending": "verify",
              "timeout": "verify",
              "deliverable": "delivery", "target_branch": "delivery"}
    for k, v in extra.items():
        g = groups.get(k)
        (body[g].__setitem__(k, v) if g else body.__setitem__(k, v))
    st, r = http(e.port, "/task_create", body, e.token)
    check(st == 200 and r.get("task"), f"task_create: {st} {r}")
    return r["task"]


def _ancestor(sha, repo):
    return git(["merge-base", "--is-ancestor", sha, "main"], repo,
               check_rc=False).returncode == 0


def _closed_commit(e, tid, repo, tag):
    """closed＋40 位 commit＋main 祖先（git 事实）三闸齐才认收敛——
    任一闸不满足即硬失败（收敛断言不得静默降级）。"""
    row = e.row(tid)
    sha = row.get("commit")
    check(row.get("state") == "closed", f"{tag} 终态非 closed: {row.get('state')}")
    check(_is_sha(sha), f"{tag} commit 形不符（须 40 位 sha）: {sha!r}")
    check(_ancestor(sha, repo),
          f"{tag} main 未含交付 commit（merge 事实缺）: {sha}")
    return sha


def _assert_chain(e, tid, tag):
    evs = [x.get("event") for x in e.events(tid)]
    for want in ("dispatched", "done", "merged", "closed"):
        check(want in evs, f"{tag} 事件链缺 {want}: {evs}")


def x1_same_repo(e):
    repo = e.mk_repo("x1")
    tids = [create(e, work_contract("x1a.txt", "f443-x1a", "x1a work"),
                   repo, verify="test -f x1a.txt && grep -q f443-x1a x1a.txt"),
            create(e, work_contract("x1b.txt", "f443-x1b", "x1b work"),
                   repo, verify="test -f x1b.txt && grep -q f443-x1b x1b.txt")]
    for tid in tids:
        e.dispatch(tid)
    shas = []
    for tid in tids:  # 仓级交付锁：串行收敛语义（并行派发不互删）
        e.wait_state(tid, {"closed"}, "closed（真模型作业＋门全链）")
        sha = _closed_commit(e, tid, repo, "x1")
        _assert_chain(e, tid, "x1")
        delivery = e.row(tid).get("delivery") or {}
        check(delivery.get("status") == "delivered"
              and delivery.get("local_status") == "synced",
              f"x1 交付投影: {delivery}")
        shas.append(sha)
    check(len(set(shas)) == 2, f"x1 两单 commit 重合（互删嫌疑）: {shas}")
    for fn, marker in (("x1a.txt", "f443-x1a"), ("x1b.txt", "f443-x1b")):
        tip = git(["show", f"main:{fn}"], repo, check_rc=False).stdout
        check(marker in tip, f"x1 main 内容缺 {fn}:{marker}")
    return {"task_a": tids[0], "sha_a": shas[0],
            "task_b": tids[1], "sha_b": shas[1]}


def x2_client_key(e):
    repo = e.mk_repo("x2")
    body = {"goal": work_contract("x2.txt", "f443-x2", "x2 work"),
            "title": "f444-e2e-x2",
            "execution": {"project_dir": str(repo),
                          "client_key": "f444-x2-idem"},
            "verify": {"cmd": "test -f x2.txt && grep -q f443-x2 x2.txt",
                       "verify_base_exempt": True}}
    st, r1 = http(e.port, "/task_create", body, e.token)
    check(st == 200 and r1.get("task"), f"x2 create#1: {st} {r1}")
    st, r2 = http(e.port, "/task_create", body, e.token)
    check(st == 200 and r2.get("task"), f"x2 create#2: {st} {r2}")
    check(r1["task"] == r2["task"],
          f"x2 幂等破坏: {r1['task']} != {r2['task']}")
    tid = r1["task"]
    e.dispatch(tid)
    e.wait_state(tid, {"closed"}, "closed（真模型作业＋门全链）")
    sha = _closed_commit(e, tid, repo, "x2")
    _assert_chain(e, tid, "x2")
    row = e.row(tid)
    wsid = row.get("worker_sid")
    check(wsid, "x2 worker_sid 缺席")
    return {"task": tid, "worker_sid": wsid, "commit": sha}


def _external_task(e, repo, branch, fn, marker, cmsg):
    """external_branch 建单＋钉死本地支→派发→等门绿 awaiting_external。"""
    git(["branch", branch], repo)  # 钉死本地支＝门定基来源（external 不回退默认支）
    tid = create(e, work_contract(fn, marker, cmsg), repo,
                 verify=f"test -f {fn} && grep -q {marker} {fn}",
                 deliverable="external_branch", target_branch=branch)
    e.dispatch(tid)
    # state=done 只代表 worker 交付——门绿 handoff 异步推进，以门侧
    # awaiting_external 事件为收敛信号（状态驱动，不与门竞速）
    e.wait_event(tid, "awaiting_external", "门绿 handoff 投影")
    row = e.row(tid)
    d = row.get("delivery") or {}
    check(row.get("state") == "done", f"x3 驻留面: {row.get('state')}")
    check(d.get("status") == "awaiting_external" and _is_sha(d.get("commit"))
          and _is_sha(d.get("base")),
          f"awaiting_external 投影: {d}")
    check(e.events(tid, "awaiting_external"), "awaiting_external 事件缺席")
    return tid, d


def x3_external(e):
    repo = e.mk_repo("x3")
    # X3a：delivered 全链
    tid_a, d_a = _external_task(e, repo, "f443-x3a", "x3a.txt", "f443-x3a",
                                "x3a work")
    st, r = http(e.port, "/task_deliver",
                 {"task": tid_a, "outcome": "delivered",
                  "commit": d_a["commit"]}, e.token)
    check(st == 200, f"x3a task_deliver: {st} {r}")
    row = e.row(tid_a)
    check(row["state"] == "closed", f"x3a 终态: {row['state']}")
    _assert_chain(e, tid_a, "x3a")
    nd = row.get("delivery") or {}
    check(nd.get("status") == "delivered", f"x3a 交付投影: {nd}")
    # X3b：新单复达 awaiting_external——祖先 base 409 零改写→非祖先 diverged
    tid_b, d_b = _external_task(e, repo, "f443-x3b", "x3b.txt", "f443-x3b",
                                "x3b work")
    st, r = http(e.port, "/task_deliver",
                 {"task": tid_b, "outcome": "non_ff", "commit": d_b["commit"],
                  "base": d_b["base"]}, e.token)
    check(st == 409, f"x3b 祖先 base 应 409，得 {st} {r}")
    row = e.row(tid_b)
    d = row.get("delivery") or {}
    check(row["state"] == "done" and d.get("status") == "awaiting_external"
          and d.get("commit") == d_b["commit"] and d.get("base") == d_b["base"],
          f"x3b 409 后状态被改写: state={row['state']} d={d}")  # 零状态改写
    git(["commit", "--allow-empty", "-m", "x3-diverge"], repo)  # 非祖先 tip
    base_diverged = git(["rev-parse", "main"], repo).stdout.strip()
    check(git(["merge-base", "--is-ancestor", base_diverged, d_b["commit"]],
              repo, check_rc=False).returncode != 0,
          "x3b 自检：diverged 基须非交付 commit 祖先")
    st, r = http(e.port, "/task_deliver",
                 {"task": tid_b, "outcome": "non_ff", "commit": d_b["commit"],
                  "base": base_diverged}, e.token)
    check(st == 200, f"x3b non_ff diverged: {st} {r}")
    row = e.row(tid_b)
    check(row["state"] == "blocked", f"x3b 终态: {row['state']}（零重排）")
    d = row.get("delivery") or {}
    check(d.get("status") == "failed" and d.get("error") == "diverged",
          f"x3b failed/diverged 投影: {d}")
    fails = [x for x in e.events(tid_b, "delivery_failed")
             if x.get("error") == "diverged"]
    check(fails, f"x3b delivery_failed(diverged) 事件缺席: "
                 f"{[x.get('error') for x in e.events(tid_b, 'delivery_failed')]}")
    return {"delivered": {"task": tid_a, "commit": d_a["commit"]},
            "ancestor_409": True,
            "diverged": {"task": tid_b, "final_state": "blocked"}}


def x4_cancel(e):
    repo = e.mk_repo("x4")
    tid = create(e, "静默观察任务（x4 cancel 族）：1) 开工即用 post 工具发一条"
                    " kind=note、body 为「开工：x4 静默」的知会；2) 此后保持"
                    " agora 静默：对任何注入消息只在会话内纯文本回应，绝不调"
                    " post；3) 不做任何改动、不 commit、不 done，保持至被取消。",
                 repo)
    e.dispatch(tid)
    e.wait_state(tid, {"running"}, "worker 开工")
    e.wait_event(tid, "running", "worker 首条 note（开工证据）")
    wsid = e.row(tid).get("worker_sid")
    check(wsid, "x4 worker_sid 缺席")
    # busy 腿：无 force 立即取消——仅 worker 回合中触发 busy 拒（时序容忍）
    st, r = http(e.port, "/task_cancel", {"task": tid}, e.token)
    check(st == 200, f"x4 无 force cancel: {st} {r}")
    if r.get("reason") == "worker_busy":
        check(e.events(tid, "cancel_rejected_busy"),
              "x4 busy 拒无 cancel_rejected_busy 审计行")
        busy_evidence = {"reason": "worker_busy",
                         "event": "cancel_rejected_busy"}
    else:
        # 时序未入回合（cancel 即成功）——腿跳过留痕（F28 容忍面）
        busy_evidence = {"reason": r.get("reason") or "cancelled",
                         "skipped": True}
    log(f"x4 busy 腿证据: {busy_evidence}")
    # force 腿：确定性收尾
    st, r = http(e.port, "/task_cancel", {"task": tid, "force": True},
                 e.token)
    check(st == 200, f"x4 force cancel: {st} {r}")
    e.wait_state(tid, {"cancelled"}, "cancelled 收尾", timeout=120)
    row = e.row(tid)
    check(row["state"] == "cancelled", f"x4 终态: {row['state']}")
    check(e.events(tid, "cancelled"), "x4 cancelled 事件缺席")
    bodies = "\n".join(p.read_text(encoding="utf-8")
                       for p in (e.plaza / "state/messages").glob("*.md"))
    check(f"task {tid} cancelled by" in bodies,
          "x4 worker kind=cancel 消息面缺席")
    return {"task": tid, "worker": wsid, "busy_evidence": busy_evidence,
            "cancelled": True}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenarios", default="x1,x2,x3,x4")
    args = ap.parse_args()
    wanted = {s.strip() for s in args.scenarios.split(",") if s.strip()}
    known = {"x1", "x2", "x3", "x4"}
    if not wanted or wanted - known:  # 防 typo/全名误匹配零场景假绿
        ap.error(f"--scenarios 仅支持 {sorted(known)}，得到: {sorted(wanted)}")
    base.OUT = OUT  # Q3：入口覆写模块级报告目录（report_write 消费）
    if not Path(OC_BIN).exists():
        log(f"SKIP：opencode 二进制缺席（{OC_BIN}）")
        return 3
    base_dir = Path("/tmp/opencode") if Path("/tmp/opencode").is_dir() else None
    root = Path(tempfile.mkdtemp(prefix="f444-x-", dir=base_dir))
    e = E2E(root)
    try:
        try:
            _, prov, _ = e.probe_creds()
        except Exception as ex:  # noqa: BLE001
            log(f"SKIP：宿主 opencode 凭据不可用（{ex}）——真机 e2e 依赖真模型")
            return 3
        # carrier boot env 已带 ZAI_API_KEY/AGORA_OC_PASSWORD（724897e）——
        # 此处仅补沙箱 DB 凭据行双保险（DB 面 serve env 之外独立生效）
        e.boot_oc()
        seed_model_credentials(e, prov)
        e.boot_agorad()
        e.rep["meta"]["scenarios_pending"] = True
        base.report_write(e.rep)  # 开弓即写：boot 面已留档
        ok = True
        for name, fn in (("x1_same_repo", x1_same_repo),
                         ("x2_client_key", x2_client_key),
                         ("x3_external", x3_external),
                         ("x4_cancel", x4_cancel)):
            short = name.split("_")[0]
            if short not in wanted:
                continue
            ok = e.stage(name, fn, e) and ok
        e.rep["meta"]["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        e.rep["meta"]["all_ok"] = ok
        e.rep["meta"].pop("scenarios_pending", None)  # 终局清 pending（崩溃窗留存＝留档语义）
        base.report_write(e.rep)
        log(f"{'ALL GREEN' if ok else '有段失败'} 报告: {OUT}/e2e-report.json")
        return 0 if ok else 1
    finally:
        e.cleanup()
        base.report_write(e.rep)
        if e.rep.get("stages") and all(s.get("ok") for s in e.rep["stages"]):
            shutil.rmtree(root, ignore_errors=True)  # 绿后清沙箱（败留现场）


if __name__ == "__main__":
    sys.exit(main())
