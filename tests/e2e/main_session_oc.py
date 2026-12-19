#!/usr/bin/env python3
"""Req: F443 — 真主会话驱动 e2e（M1-M4；设计 docs/superpowers/specs/
2026-12-19-main-session-e2e-design.md）。

链路：脚本经 opencode API 建主会话（POST /session，cwd 绑工作区）＋发自然
语言目标（POST /session/{sid}/prompt）——主会话自己调 agora MCP 工具完成
task_create/task_dispatch/等通知/收结果全链（派发后结束回合，merged/审批
WAKE 经 dispatcher_sid 注入拍醒）；worker 真模型作业；门绿 merge。

场景（四段，报告增量落盘 tests/e2e/main_session_out/e2e-report.json）：
m1_single_repo 单仓全链——主会话派一单（建文件＋commit）→closed；断言事件族
   dispatched/done/merged/closed＋delivery delivered/synced＋commit 在 main。
m2_cross_repo 跨项目双仓——两仓各一单；双双 closed＋两仓 git 事实＋投影。
m3_approval 审批闭环——未派发 approval_request 必 409（零状态改写负断言）；
   主会话 approval_request→WAKE→approval_reply approve→decided 落账。
m4_self_cancel 自派自消——主会话派单后 task_cancel；断言 cancelled＋cancel
   actor＝主会话 sid＋worker kind=cancel 消息面。

铁律：不依赖模型自述——服务侧事件族＋git merge-base＋delivery 投影断言；
transcript/session API 数据仅诊断留档不作断言；idle 连续 ≥3 拍记 idle_cycle
但不中断（容忍 idle→wake→idle 多循环）。凭据/隔离纪律同 F213（import
v3_git_real_oc 复用 E2E scaffolding；本入口覆写报告目录防互踩）。

用法：python3 tests/e2e/main_session_oc.py [--scenarios m1,m2,m3,m4]
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

import v3_git_real_oc as base
from v3_git_real_oc import _ROUND_TIMEOUT, E2E, OC_BIN, check, git, http, oc_api

OUT = Path(__file__).resolve().parent / "main_session_out"  # Q3 防互踩


def log(msg):
    print(f"[f443-m] {time.strftime('%H:%M:%S')} {msg}", flush=True)


def _is_sha(v):
    return isinstance(v, str) and bool(re.fullmatch(r"[0-9a-f]{40}", v))


def _transcript(e, sid, limit=6, cap=400):
    """尽力留诊断（不作断言依据）：末尾若干条会话消息截断。"""
    try:
        st, r = oc_api(e.svc, "GET", f"/session/{sid}/message")
        if st != 200:
            return []
        return [{"role": m.get("type"), "text": str(m.get("text") or "")[:cap]}
                for m in (r.get("data") or [])[-limit:]]
    except Exception:  # noqa: BLE001——诊断面永不致命
        return []


def host_model_key(prov):
    """宿主 credential DB 取该 provider 的模型 key（值仅回传 env/沙箱，
    禁打印禁落报告）。t3_chain 同源：value 为 JSON 含 key 字段。"""
    data_home = os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))
    src = sqlite3.connect(f"file:{data_home}/opencode/opencode.db?mode=ro",
                          uri=True, timeout=5)
    (value,) = src.execute(
        "SELECT value FROM credential WHERE integration_id=?", (prov,)).fetchone()
    src.close()
    v = json.loads(value) if isinstance(value, str) and value.startswith("{") else value
    return v["key"] if isinstance(v, dict) else str(value)


def seed_model_credentials(e, prov):
    """模型凭据入沙箱（t3_chain seed_credential 同法）：宿主 credential 行
    全列拷入沙箱 DB——opencode auth 已迁 credential DB，不播种则本文件
    直建的会话 provider.auth 拒（worker 经 daemon 401 自愈滑宿主故独活）。
    凭据仅入沙箱面（serve 进程内消费），禁打印禁落报告。"""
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


def probe_session_api(e):
    """Step 0 探针实证（oc_probe.ts 记录形态参照）：session/prompt/active
    三端点形态各验一次——任一不符即 AssertionError（main 捕获停上报），
    不烧场景重试预算。"""
    st, r = oc_api(e.svc, "POST", "/session", {"title": "f443-probe"})
    check(st == 200 and isinstance(r.get("data"), dict)
          and r["data"].get("id"), f"探针 POST /session 形态不符: {st} {r}")
    sid = r["data"]["id"]
    try:
        st, r = oc_api(e.svc, "POST", f"/session/{sid}/prompt",
                       {"text": "探针：只回复两个字「就绪」。"})
        check(st in (200, 201), f"探针 POST prompt 形态不符: {st} {r}")
        st, r = oc_api(e.svc, "GET", "/session/active")
        check(st == 200 and isinstance(r.get("data"), dict),
              f"探针 GET /session/active 形态不符: {st} {r}")
    finally:
        oc_api(e.svc, "DELETE", f"/session/{sid}")
    log("Step0 探针通过：session/prompt/active 三形态实证")


def drive_main(e, goal, converged, timeout_s=_ROUND_TIMEOUT):
    """建主会话→发目标→轮询收敛：converged()（服务侧事实闭包）为真即返；
    GET /session/active absent/idle 连续 ≥3 拍记一次 idle_cycle 但不中断
    （容忍 wake）；超时 AssertionError（transcript 随异常留诊断）。"""
    st, r = oc_api(e.svc, "POST", "/session", {"cwd": str(e.work)})
    check(st == 200 and isinstance(r.get("data"), dict)
          and r["data"].get("id"), f"建主会话形态: {st} {r}")
    sid = r["data"]["id"]
    st, r = oc_api(e.svc, "POST", f"/session/{sid}/prompt", {"text": goal})
    check(st in (200, 201), f"prompt 形态: {st} {r}")
    idle_cycles, absent = 0, 0
    deadline = time.time() + timeout_s
    while True:
        if converged():
            log(f"主会话收敛 sid={sid} idle_cycles={idle_cycles}")
            return {"sid": sid, "idle_cycles": idle_cycles,
                    "transcript": _transcript(e, sid)}
        if time.time() >= deadline:
            raise AssertionError(
                f"主会话收敛超时（{timeout_s}s） sid={sid} "
                f"idle_cycles={idle_cycles} transcript={_transcript(e, sid)}")
        st, a = oc_api(e.svc, "GET", "/session/active")
        live = (a.get("data") or {}).get(sid) if st == 200 else None
        if live and live.get("type") != "idle":
            absent = 0
        else:
            absent += 1
            if absent >= 3:
                idle_cycles += 1
                absent = 0
        time.sleep(2.0)


def _find_by_title(e, marker):
    """board full 投影按 title 子串发现任务：优先存活候选（模型重试可留
    同 title 的 cancelled 残留行——字典序先到会锁死发现面），无存活才回
    退最新终态行（m4 收敛终态即 cancelled）。回 (tid, 终态标记)。"""
    st, r = http(e.port, "/board", {"view": "full"}, e.token)
    if st != 200:
        return None, False
    live, dead = None, None  # (created, tid)
    for tid, row in (r.get("tasks") or {}).items():
        if marker not in str(row.get("title") or ""):
            continue
        created = row.get("created") or 0
        if row.get("state") in ("cancelled", "blocked"):
            if dead is None or created > dead[0]:
                dead = (created, tid)
        elif live is None or created > live[0]:
            live = (created, tid)
    if live is not None:
        return live[1], False
    if dead is not None:
        return dead[1], True
    return None, False


def work_contract(filename, marker, commit_msg):
    """worker 契约文案（F213 WORK_GOAL 同构换内容：F427 双锚＋done sha）。"""
    return (f"按 worker 契约完成交付：1) 开工即用 post 工具发一条 kind=note、"
            f"body 为「开工：完成 {filename} 交付」的知会；2) 在当前工作目录"
            f"（任务 env 仓）创建文件 {filename}，内容恰为一行 {marker}；"
            f"3) git add -A 后用 git -c user.name=e2e -c user.email=e2e@t "
            f"commit -m '{commit_msg}' 提交；4) 创建 .review-loop/"
            f".last-reviewed，内容为该 commit 的完整 40 位 sha（一行）；"
            f"5) 创建 .review-loop/.review-base，内容为 HEAD~1 的完整 sha"
            f"（一行）；6) 用 post 工具提交 kind=done，body 为该 commit 的"
            f"完整 40 位 sha（纯 sha 无附言）。禁止改动其他文件、禁止 push。")


def _closed_in_main(e, box, repo):
    """收敛子闸：任务 discovered＋closed＋commit 是 main 祖先（git 事实）。"""
    if "tid" not in box:
        return False
    row = e.row(box["tid"])
    sha = row.get("commit")
    if row.get("state") != "closed" or not _is_sha(sha):
        return False
    if git(["merge-base", "--is-ancestor", sha, "main"], repo,
           check_rc=False).returncode != 0:
        return False
    box["sha"] = sha
    return True


def m1_single_repo(e):
    repo = e.mk_repo("m1")
    goal = (
        "你是主会话（dispatcher 角色）。用 agora MCP 工具完成一单派发并收结果："
        "1) task_create：title 恰传 \"f443-m1\"；execution 组传 project_dir="
        f"\"{repo}\"；verify 组传 cmd=\"test -f hello.txt && grep -q f443-m1 "
        "hello.txt\" 与 verify_base_exempt=true；goal 恰传以下全文：\n"
        + work_contract("hello.txt", "f443-m1", "m1 work")
        + "\n2) task_dispatch 派发该单。"
        "3) 派发后立即结束本回合：不要 task_wait、不要轮询 board——merged "
        "通知会自动注入本会话拍醒你。"
        "4) 收到 merged 通知后：用 board 工具（传该 task id）确认 state="
        "closed，然后用 post 工具发一条 kind=note、body 为该任务交付 commit "
        "的完整 40 位 sha（纯 sha 无附言），随后结束回合。")
    box = {}

    def converged():
        tid, term = _find_by_title(e, "f443-m1")
        if tid is None or term:
            return False
        box["tid"] = tid
        return _closed_in_main(e, box, repo)

    d = drive_main(e, goal, converged)
    tid, sha = box["tid"], box["sha"]
    evs = [x.get("event") for x in e.events(tid)]
    for want in ("dispatched", "done", "merged", "closed"):
        check(want in evs, f"m1 事件链缺 {want}: {evs}")
    delivery = e.row(tid).get("delivery") or {}
    check(delivery.get("status") == "delivered"
          and delivery.get("local_status") == "synced",
          f"m1 交付投影: {delivery}")
    return {"task": tid, "commit": sha, "sid": d["sid"],
            "idle_cycles": d["idle_cycles"]}


def m2_cross_repo(e):
    repo_a, repo_b = e.mk_repo("m2a"), e.mk_repo("m2b")

    def order(title, repo, fn, marker, cmsg):
        return (f"task_create：title 恰传 \"{title}\"；execution 组传 "
                f"project_dir=\"{repo}\"；verify 组传 cmd=\"test -f {fn} && "
                f"grep -q {marker} {fn}\" 与 verify_base_exempt=true；goal "
                f"恰传以下全文：\n" + work_contract(fn, marker, cmsg))

    goal = ("你是主会话（dispatcher 角色）。分别给两个项目各派一单，两单都 "
            "closed 后汇报两个完整 sha。单 A：" + order(
                "f443-m2a", repo_a, "a.txt", "f443-m2a", "m2a work")
            + " 建单后立即 task_dispatch。单 B：" + order(
                "f443-m2b", repo_b, "b.txt", "f443-m2b", "m2b work")
            + " 建单后立即 task_dispatch。两单都派发后结束回合等通知——不要 "
            "task_wait、不要轮询；两单的 merged 通知都到达后，用 board 确认"
            "两单都 state=closed，然后 post 一条 kind=note、body 为两个完整"
            " 40 位 sha（逗号分隔），随后结束回合。")
    box_a, box_b = {}, {}

    def converged():
        ok = True
        for box, marker, repo in ((box_a, "f443-m2a", repo_a),
                                  (box_b, "f443-m2b", repo_b)):
            tid, term = _find_by_title(e, marker)
            if tid is None or term:
                ok = False
                continue
            box["tid"] = tid
            if not _closed_in_main(e, box, repo):
                ok = False
        return ok

    d = drive_main(e, goal, converged)
    out = {}
    for side, box, repo in (("a", box_a, repo_a), ("b", box_b, repo_b)):
        tid, sha = box["tid"], box["sha"]
        evs = [x.get("event") for x in e.events(tid)]
        for want in ("dispatched", "done", "merged", "closed"):
            check(want in evs, f"m2{side} 事件链缺 {want}: {evs}")
        delivery = e.row(tid).get("delivery") or {}
        check(delivery.get("status") == "delivered"
              and delivery.get("local_status") == "synced",
              f"m2{side} 交付投影: {delivery}")
        out[f"task_{side}"] = tid
        out[f"sha_{side}"] = sha
    out.update(sid=d["sid"], idle_cycles=d["idle_cycles"])
    return out


def m3_approval(e):
    repo = e.mk_repo("m3")
    # 负断言：approval_request 对未派发即取消（todo→cancelled，从未派发）
    # 的任务必 409 终态闸＋零状态改写（未派发活任务 approval_request 实为
    # 200——dispatcher_sid 在 create 即定死，approvalsvc 未派发 409 分支
    # 经公开建单路径不可达；409 时序拒的可达面＝终态闸，语义同为「先派发
    # 且存活再挂起」）
    tid_neg = e.create("静默占位任务（m3 负断言用，永不派发）：收到指令后保持"
                       "空闲，不做任何改动。", repo)
    st, r = http(e.port, "/task_cancel", {"task": tid_neg}, e.token)
    check(st == 200, f"m3 占位单取消: {st} {r}")
    st, r = http(e.port, "/v3/approval_request", {
        "task": tid_neg, "business_action": "f443-m3-negative-probe"}, e.token)
    check(st == 409, f"m3 负断言：终态（未派发即取消）approval_request 应 "
                     f"409，得 {st} {r}")
    row = e.row(tid_neg)
    check(row["state"] == "cancelled",
          f"m3 负断言 409 后状态被改写: {row['state']}")  # 零状态改写
    goal = (
        "你是主会话（dispatcher 角色）。完成一次「派发→审批挂起→批准」闭环："
        "1) task_create：title 恰传 \"f443-m3\"；execution 组传 project_dir="
        f"\"{repo}\"；verify 组恰传 verify_base_exempt=true（本单是等待审批"
        "的空闲任务，无需 verify.cmd——缺省或判别力不足会被派发闸驳回）；"
        "goal 恰传：「等待审批任务：收到指令后不要做任何改动，"
        "用 post 工具提交一条 kind=note、body 为「开工」的知会后保持空闲。」"
        "2) task_dispatch 派发该单。"
        "3) 对该单调用 approval_request 工具：business_action 恰传 "
        "\"f443-m3-drill\"，reason 恰传 \"f443 e2e\"。"
        "4) 然后结束本回合等待——审批 WAKE 会自动注入拍醒你。"
        "5) 收到审批消息后：用 approval_reply 工具对该审批 approve（"
        "approval_id 用消息里的审批 id、decision 恰传 \"approve\"），然后 "
        "post 一条 kind=note、body 为该审批 id，随后结束回合。")
    box = {}

    def converged():
        tid, term = _find_by_title(e, "f443-m3")
        if tid is None or term:
            return False
        box["tid"] = tid
        return bool(e.events(tid, "approval_decided"))

    d = drive_main(e, goal, converged)
    tid = box["tid"]
    created = e.events(tid, "approval_created")
    decided = e.events(tid, "approval_decided")
    check(created and decided,
          f"m3 审批事件族: created={bool(created)} decided={bool(decided)}")
    aid = created[0].get("approval") or decided[0].get("approval")
    check(aid, f"m3 审批 id 缺席: {created[:1]}")
    check(decided[0].get("decision") == "approved",
          f"m3 裁决面: {decided[0]}")
    check(any("approval" in p.read_text(encoding="utf-8")
              for p in (e.plaza / "state/messages").glob("*.md")),
          "m3 审批 WAKE 消息面缺席")
    st, r = http(e.port, "/task_cancel", {"task": tid, "force": True},
                 e.token)
    check(st == 200, f"m3 收尾取消: {st} {r}")
    return {"task": tid, "approval": aid, "ancestor_409": True,
            "sid": d["sid"], "idle_cycles": d["idle_cycles"]}


def m4_self_cancel(e):
    repo = e.mk_repo("m4")
    goal = (
        "你是主会话（dispatcher 角色）。完成一次自派自消："
        "1) task_create：title 恰传 \"f443-m4\"；execution 组传 project_dir="
        f"\"{repo}\"；goal 恰传：「静默任务：收到指令后不做任何改动、不调用"
        " post，保持空闲直至任务被取消。」"
        "2) task_dispatch 派发该单。"
        "3) 用 board 确认该单已派发（state 非 todo）后，用 task_cancel 取消"
        "它；若结果里 reason 为 worker_busy，等几秒重试 task_cancel，直至"
        "取消成功。"
        "4) 用 board 确认 state=cancelled 后，post 一条 kind=note、body 为"
        "该任务 id，随后结束回合。")
    box = {}

    def converged():
        tid, term = _find_by_title(e, "f443-m4")
        if tid is None or not term:
            return False  # m4 收敛面＝终态行（cancelled）
        box["tid"] = tid
        row = e.row(tid)
        return row.get("state") == "cancelled" and bool(row.get("worker_sid"))

    d = drive_main(e, goal, converged)
    tid = box["tid"]
    row = e.row(tid)
    check(row["state"] == "cancelled", f"m4 终态: {row['state']}")
    wsid = row.get("worker_sid")
    check(wsid, "m4 worker_sid 缺席（取消未过 worker 会话）")
    cancelled = e.events(tid, "cancelled")
    check(cancelled, "m4 cancelled 事件缺席")
    check(any(x.get("actor") == d["sid"] for x in cancelled),
          f"m4 cancel actor 非主会话: {[x.get('actor') for x in cancelled]}")
    bodies = "\n".join(p.read_text(encoding="utf-8")
                       for p in (e.plaza / "state/messages").glob("*.md"))
    check(f"task {tid} cancelled by" in bodies,
          "m4 worker kind=cancel 消息面缺席")
    return {"task": tid, "actor": d["sid"], "worker": wsid,
            "sid": d["sid"], "idle_cycles": d["idle_cycles"]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenarios", default="m1,m2,m3,m4")
    args = ap.parse_args()
    wanted = {s.strip() for s in args.scenarios.split(",") if s.strip()}
    base.OUT = OUT  # Q3：入口覆写模块级报告目录（report_write 消费）
    if not Path(OC_BIN).exists():
        log(f"SKIP：opencode 二进制缺席（{OC_BIN}）")
        return 3
    base_dir = Path("/tmp/opencode") if Path("/tmp/opencode").is_dir() else None
    root = Path(tempfile.mkdtemp(prefix="f443-m-", dir=base_dir))
    e = E2E(root)
    try:
        try:
            _, prov, _ = e.probe_creds()
        except Exception as ex:  # noqa: BLE001
            log(f"SKIP：宿主 opencode 凭据不可用（{ex}）——真机 e2e 依赖真模型")
            return 3
        # 模型凭据播种（t3 先例）：serve env 带 ZAI_API_KEY（子进程继承）
        os.environ["ZAI_API_KEY"] = host_model_key(prov)
        e.boot_oc()
        seed_model_credentials(e, prov)
        # daemon 面钉沙箱 serve：漏传密码会让 agorad 401 自愈滑宿主 serve
        #（worker 会话全落宿主、主会话 WAKE 注入错投——boot_agorad 在
        # v3_git_real_oc 内受 diff 帽不补，此处经 env 继承面补齐）
        os.environ["AGORA_OC_PASSWORD"] = e.svc.get("password") or ""
        e.boot_agorad()
        try:
            probe_session_api(e)  # Step 0：形态不符即停上报，不烧场景预算
        except AssertionError as ex:
            e.rep["meta"]["probe_failed"] = str(ex)
            base.report_write(e.rep)
            log(f"STOP：serve API 形态与探针记录不符——停上报：{ex}")
            return 4
        report_at_start(e)
        ok = True
        for name, fn in (("m1_single_repo", m1_single_repo),
                         ("m2_cross_repo", m2_cross_repo),
                         ("m3_approval", m3_approval),
                         ("m4_self_cancel", m4_self_cancel)):
            short = name.split("_")[0]
            if short not in wanted:
                continue
            ok = e.stage(name, fn, e) and ok
        e.rep["meta"]["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        e.rep["meta"]["all_ok"] = ok
        base.report_write(e.rep)
        log(f"{'ALL GREEN' if ok else '有段失败'} 报告: {OUT}/e2e-report.json")
        return 0 if ok else 1
    finally:
        e.cleanup()
        base.report_write(e.rep)
        if e.rep.get("stages") and all(s.get("ok") for s in e.rep["stages"]):
            shutil.rmtree(root, ignore_errors=True)  # 绿后清沙箱（败留现场）


def report_at_start(e):
    """开弓即写：boot 面已留档（F213 同法）。"""
    e.rep["meta"]["scenarios_pending"] = True
    base.report_write(e.rep)


if __name__ == "__main__":
    sys.exit(main())
