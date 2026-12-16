#!/usr/bin/env python3
"""board_tui——Agent View（F10/F5/F383）：curses 链树仪表盘，vi motion（less 形态）。

模型层纯函数与 curses 壳分离：build_rows（五桶计数行＋链树任务行＋升级事件
行）与 handle_key（键位表→Action）可测；壳只拉数据、画行、执行 Action。
数据面＝client_v4（task.list view=board 按 next_page_token 翻页至尾或
20 页上限＋session.list 绑定映射＋message.list system/escalate
latest 尾窗）；root 牌经 client_v4.discover 读 F380
工件（七键 service.json＋五键 root.json），端口漂移自愈比较 base_url；
会话 tail 只读 $XDG_DATA_HOME/opencode/opencode.db（sqlite ro，失败降级
为提示行）。桶归属/着色全按服务端 buckets 成员查，TUI 零分类逻辑。
边界：无模式切换（less 同款）；p/P 手动 worker 提示；x 取消须 y 确认行；
:命令行不做。
"""
import curses
import json
import locale
import os
import sqlite3
import sys
import time
import unicodedata
from collections import namedtuple
from pathlib import Path

# 升级词表（F383）：v4 唯一 escalate kind＝"escalate"（真源 TaskService.
# escalate 落 system 通道 escalate 消息，agorad/application/task.py），本单
# 测试钉住；v3 十类词表随 v3 看板事件面退役（F383 dropped）。
_KINDS = frozenset(("escalate",))

# 五桶固序＝服务端键位（TaskProjection.board_summary 单源）；桶归属＝
# 服务端 buckets 成员查（零本地分类兜底，F383）
_BUCKETS = ("active", "attention", "done", "merged", "cancelled")
# 桶显示名（中文标签，键位顺序跟服务端）
_LABELS = {"active": "在飞", "attention": "需关注", "done": "已完成",
           "merged": "已合并", "cancelled": "已取消"}
# 桶→着色域（attention 沿用 v3 blocked 色；done 保持 v3 在飞青色）
_DOMAIN = {"active": "fly", "attention": "blocked", "done": "fly",
           "merged": "merged", "cancelled": "gone"}

Action = namedtuple("Action", "op task arg")
Action.__new__.__defaults__ = (None, None)
Row = namedtuple("Row", "kind tid depth state title worker last_seen note domain repo")
Row.__new__.__defaults__ = (None, 0, "", "", None, "", "", "", "")


# ---------------- 渲染模型（纯函数） ----------------


def _pad(s, width):
    """Truncate to display width then pad to width."""
    out, w = [], 0
    for c in s:
        cw = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if w + cw > width:
            break
        out.append(c)
        w += cw
    return "".join(out) + " " * (width - w)


def _flat(lines):
    """页行拍平（Req: F178）：拆 splitlines 视觉行＋丢空白段＋tab 展开——
    一次 addnstr＝一视觉行，换行不再驱动 waddnwstr 游标跳行（末格 ERR 崩）。"""
    out = []
    for ln in lines or ():
        for seg in str(ln).splitlines():
            seg = seg.expandtabs(4).replace("\x00", "")  # NUL：curses wide 编码即 ValueError
            if seg.strip():
                out.append(seg)
    return out


def _domain(tid, sbuckets):
    """状态着色域（F383）：按服务端桶成员查，零本地分类逻辑。"""
    for name in _BUCKETS:
        if tid in (sbuckets or {}).get(name, ()):
            return _DOMAIN[name]
    return "fly"


def _gkey(t):
    """项目分组键＝仓 basename（Path 尾段）；缺 project_dir 归 "?" 组。"""
    return Path(t["project_dir"]).name if t.get("project_dir") else "?"


def _sname(sid, titles):
    """会话显示名（F115）：titles 命中用标题；真实 sid（ses_/ses- 前缀）退尾
    8 位辨识段，合成派发名（issue-agent/root 等）整串；空 sid "?"。"""
    hit = (titles or {}).get(sid)
    if hit:
        return hit
    sid = sid or "?"
    return sid[-8:] if sid.startswith(("ses_", "ses-")) else sid


def rel_time(ts, now=None):
    """last_seen 相对时间：- / 5s / 1m / 2h / 2d。"""
    if ts is None:
        return "-"
    d = max(0.0, (now if now is not None else time.time()) - ts)
    if d < 60:
        return f"{int(d)}s"
    if d < 3600:
        return f"{int(d // 60)}m"
    if d < 86400:
        return f"{int(d // 3600)}h"
    return f"{int(d // 86400)}d"


def build_rows(snap, events, filt="", now=None, expanded=None, bucket=None,
               group=None, gexpanded=None, titles=None, scollapsed=None):
    """渲染模型：五桶计数行＋链树任务行（缩进/着色域/相对时间）＋升级事件行。

    snap＝client_v4 board 汇合（tasks 全集＋chain 序＋parents 森林拍平映射
    ＋服务端 buckets＋sessions principal→session 绑定）；events＝system/
    escalate 单页消息，按 kind 过滤紧随其任务行高亮；filt 子串滤（tid/
    title/state，桶行恒在）；bucket＝激活桶视图（数字键 1-5）：只显该桶
    （服务端成员集）任务行，与文本过滤 AND 叠加、同样穿透折叠，计数行恒
    全局口径；桶行带键位数字前缀（"N Label count"，gt-87f3c2），激活桶头
    并置 "*"。
    group＝项目分组视图（0 键）：按 _gkey（仓 basename）分组渲染，组头行
    （kind="group"，题＝标签＋组员数，样式同桶行）按组内最新 created_at_ms
    降序，组员保持 forest DFS 近序；gexpanded＝组展开集，缺省空＝全折叠
    只显组头，文本/桶过滤与分组叠加且穿透组折叠（命中组员照显，组头恒在）；
    组展开即全显组员（组折叠语义取代子树折叠）。
    链深按 parents 映射上溯，环有界。行序 DFS 子树聚簇（子代紧随父代，
    同层保持 chain 原序）；expanded＝展开集，任务行仅当全部严格祖先都在
    其中才显示（空集＝默认折叠只显根层），escalate 事件行随任务行同显隐；
    过滤非空时穿透折叠，命中行照常显示。
    titles（F115）＝sid→会话标题映射：forest 根层 ≥2 绑定会话时按绑定
    会话分组出头（会话名＋可见根任务数，根任务 depth+1 挂头下、嵌套不重
    挂），单会话不激活板面不变；owner 无绑定归 "?" 块（tail 目标 None）。
    scollapsed（F131）＝折叠会话头集：缺省空＝全展开（保 F115 既有板面）；
    过滤/桶视图穿透会话折叠、会话头恒在（同组折叠语义）。
    """
    now = time.time() if now is None else now
    expanded = expanded if expanded is not None else set()
    gexp = gexpanded if gexpanded is not None else set()
    scol = scollapsed if scollapsed is not None else set()
    tasks = snap.get("tasks", {})
    chain = [tid for tid in snap.get("chain", []) if tid in tasks]
    parents = snap.get("parents") or {}       # forest 拍平（load_board 单源）
    sessions = snap.get("sessions") or {}     # principal→session 绑定
    sb = snap.get("buckets") or {}            # 服务端五键桶成员
    esc = {}
    for e in events:
        if e.get("kind") in _KINDS and e.get("task_id") in chain:
            esc.setdefault(e["task_id"], []).append(e["kind"])
    depth = {}
    for tid in chain:
        seen, d, cur = set(), 0, tid
        while cur not in seen:
            seen.add(cur)
            up = parents.get(cur)
            if up is None:
                break
            d, cur = d + 1, up
        depth[tid] = d
    kids = {tid: [] for tid in chain}
    roots = []
    for tid in chain:
        (roots if parents.get(tid) is None else kids[parents[tid]]).append(tid)
    order = []
    stack = roots[::-1]
    while stack:                       # 显式栈 DFS：链深由远端 JSON 定，不触递归上限
        tid = stack.pop()
        order.append(tid)
        stack.extend(reversed(kids[tid]))
    order += [tid for tid in chain if tid not in set(order)]  # 环上孤岛 DFS 不可达，保链序兜底

    def _shown(tid):
        cur, seen = parents.get(tid), set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            if cur not in expanded:
                return False
            cur = parents.get(cur)
        return True

    buckets = {name: len(sb.get(name, [])) for name in _BUCKETS}
    rows = [Row("bucket", title=f"{'*' if name == bucket else ''}"
                f"{_BUCKETS.index(name) + 1} {_LABELS.get(name, name)} {n}",
                domain="bucket")  # 数字前缀＝键位 1-5 可发现性（gt-87f3c2）
            for name, n in buckets.items()]
    f = filt.lower()

    def _emit(out, tid):
        t = tasks[tid]
        # note 列（F383）：escalate > waiting_on；v4 无 in_gate/
        # gate_artifact/awaiting_external 投影（dropped 记 F383）。
        note = " ".join(esc.get(tid, [])) or (
            f"wait:{t['waiting_on']}" if t.get("waiting_on") else "")
        out.append(Row("task", tid, depth[tid], t["state"], t.get("title", ""),
                       sessions.get(t.get("assignee_principal_id")),
                       rel_time(t["updated_at_ms"] / 1000
                                if t.get("updated_at_ms") else None, now),
                       note, _domain(tid, sb),
                       Path(t["project_dir"]).name if t.get("project_dir")
                       else ""))
        for kind in esc.get(tid, []):
            out.append(Row("event", tid, depth[tid] + 1, "",
                           "↑ escalate", note=kind, domain="warn"))

    if group:                  # 0 键分组视图：组头＝组内最新 created_at_ms 降序
        gmap = {}
        for tid in order:
            gmap.setdefault(_gkey(tasks[tid]), []).append(tid)
        keys = sorted(gmap, key=lambda k: max(tasks[t].get("created_at_ms")
                                              or 0 for t in gmap[k]),
                      reverse=True)
        for k in keys:
            members = gmap[k]
            rows.append(Row("group", k, title=f"{k} {len(members)}",
                            domain="bucket"))
            if not f and bucket is None and k not in gexp:
                continue       # 缺省全折叠；过滤/桶视图穿透组折叠（组头恒在）
            for tid in members:
                t = tasks[tid]
                if f and f not in f"{tid} {t.get('title', '')} {t['state']}".lower():
                    continue
                if bucket is not None and tid not in sb.get(bucket, ()):
                    continue
                _emit(rows, tid)
        return rows

    def _vis(tid):
        # 三闸单点（F115 抽谓词复用，禁两份漂移）：filt 子串/bucket 桶/_shown 折叠
        t = tasks[tid]
        if f and f not in f"{tid} {t.get('title', '')} {t['state']}".lower():
            return False    # 过滤穿透折叠：命中行全部照常显示，不看 expanded
        if bucket is not None and tid not in sb.get(bucket, ()):
            return False    # 桶视图同语义穿透折叠（口径＝服务端成员集）
        return bool(f) or bucket is not None or _shown(tid)

    sess_tids, cur = {}, None
    for tid in order:  # 会话块（F115/F383）：根开块（键＝owner 绑定 sid）子归当前块
        if parents.get(tid) is None:
            cur = sessions.get(tasks[tid].get("owner_principal_id"))
        sess_tids.setdefault(cur, []).append(tid)

    if len(sess_tids) > 1:  # 多派发会话才分组；单会话走既有循环形态不变
        for tid in order:
            if parents.get(tid) is None:
                depth[tid] += 1     # 根挂会话头下；嵌套保持任务树不重挂
        for sid, block in sess_tids.items():
            nroot = sum(1 for t in block if parents.get(t) is None and _vis(t))
            if nroot:               # 无可见根任务（桶/过滤）的会话整组不出头
                rows.append(Row("session", sid, domain="bucket",
                                title=f"{_pad(_sname(sid, titles), 28)} {nroot}"))
            if sid in scol and not f and bucket is None:
                continue            # F131 会话折叠：过滤/桶穿透（同组折叠语义）
            for tid in block:
                if _vis(tid):
                    _emit(rows, tid)    # 子行照三闸显隐，与出头与否无关
        return rows

    for tid in order:
        if _vis(tid):
            _emit(rows, tid)
    return rows


def _sel_row(m):
    rows = m.get("rows") or []
    return rows[m["sel"]] if 0 <= m.get("sel", 0) < len(rows) else None


def _skip_bucket(m, down=True, origin=None):
    """桶头只作分隔：越过后滑到最近任务/事件行；该方向全程无行动行则退回 origin
    （按键前行，防 k 在首个任务行空滑后光标停桶头隐身），缺省＝进入时行。"""
    rows = m.get("rows") or []
    d = 1 if down else -1
    origin = m["sel"] if origin is None else origin
    while 0 <= m["sel"] < len(rows) and rows[m["sel"]].kind == "bucket":
        if not 0 <= m["sel"] + d < len(rows):
            break
        m["sel"] += d
    if 0 <= m["sel"] < len(rows) and rows[m["sel"]].kind == "bucket":
        m["sel"] = origin


def clamp_view(m, visible, nb=0):
    """视口滚动：保证 sel 落在 [top, top+visible) 窗口内（就地改，无返回值语义）。

    nb＝固顶桶行数：滚动窗只盖 body 行，top 钳在 [nb, len-visible]，桶行恒可见。
    """
    if m["sel"] < m["top"]:
        m["top"] = m["sel"]
    elif m["sel"] >= m["top"] + visible:
        m["top"] = m["sel"] - visible + 1
    m["top"] = min(max(nb, m["top"]),
                   max(nb, len(m.get("rows") or []) - visible))  # 行流收缩后回收 top


def handle_key(m, key):
    """vi 键位→Action，model 就地演进（less 形态，无模式切换）。

    键位：j/k 移动（桶头只作分隔不停驻） g/G 跳顶底 Enter 明细 h 返回 l 会话 tail d doctor
    p 内置提示 P 自定义提示（任务锁定） ! 手动升级（root） x cancel（y/n 确认行） z 折叠/展开（任务子树/组头成员/会话块）
    Z 全折全展 / 过滤（单行输入态） 1-5 桶视图（同键复原） 0 项目分组模式 r 即刷 q 退出。
    """
    if m.get("input") is not None:            # 过滤/提示单行输入态
        if key in ("\n", "\r", "KEY_ENTER"):
            prompt, text = bool(m.get("prompt")), m["buf"]
            target = m.get("prompt_task")
            m["prompt"], m["input"], m["buf"] = False, None, ""
            m["prompt_task"] = None
            if prompt:                         # F73：锁定 P 时目标任务；消失即取消
                exists = any(x.kind == "task" and x.tid == target
                             for x in (m.get("rows") or []))
                return (Action("nudge", task=target, arg=text or None)
                        if target and exists else Action("noop"))
            m["filter"] = text
            return Action("apply")
        if key == "\x1b":
            m["prompt"], m["input"], m["buf"] = False, None, None
            m["prompt_task"] = None
            return Action("noop")
        if key in ("\x7f", "\b", "KEY_BACKSPACE"):
            m["buf"] = m["buf"][:-1]
        elif isinstance(key, str) and len(key) == 1 and key.isprintable():
            m["buf"] += key                    # 其余功能键忽略
        return Action("noop")
    if m.get("confirm"):                       # x 破坏性确认行：y 才放行
        tid = m["confirm"]
        m["confirm"] = None
        return Action("cancel", task=tid) if key == "y" else Action("noop")
    r = _sel_row(m)
    if key in ("j", "KEY_DOWN"):
        origin = m["sel"]
        m["sel"] = min(m["sel"] + 1, max(0, len(m.get("rows") or []) - 1))
        _skip_bucket(m, down=True, origin=origin)
        return Action("move")
    if key in ("k", "KEY_UP"):
        origin = m["sel"]
        m["sel"] = max(m["sel"] - 1, 0)
        _skip_bucket(m, down=False, origin=origin)
        return Action("move")
    if key == "g":
        m["sel"] = 0
        _skip_bucket(m, down=True)
        return Action("move")
    if key in ("G", "KEY_END"):
        m["sel"] = max(0, len(m.get("rows") or []) - 1)
        return Action("move")
    if key in ("\n", "\r", "KEY_ENTER"):
        if r and r.kind == "task":
            m["view"] = "detail"
            return Action("detail", task=r.tid)
        return Action("noop")
    if key == "h":
        if m.get("view") != "board":
            m["view"] = "board"
            return Action("back")
        return Action("noop")
    if key == "l":                              # F133/F383：l 专 tail，arg＝绑定 sid（可 None＝降级提示）
        if r and r.kind == "task":
            m["view"] = "tail"
            return Action("tail", arg=r.worker)
        return Action("noop")
    if key == "d":
        m["view"] = "doctor"
        return Action("doctor")
    if key == "p":
        if m.get("view") == "board" and r and r.kind == "task":
            return Action("nudge", task=r.tid)  # F73：直发内置自检
        return Action("noop")
    if key == "P":
        if m.get("view") == "board" and r and r.kind == "task":
            m["prompt"], m["input"], m["buf"] = True, "", ""
            m["prompt_task"] = r.tid  # 锁定武装目标任务，输入期 reflow 不换人
            return Action("noop")
        return Action("noop")
    if key == "!":
        if m.get("view") == "board" and r and r.kind == "task":
            return Action("escalate", task=r.tid)  # F77/F383：root 手动升级（服务端细授权）
        return Action("noop")
    if key == "x":
        if m.get("view") == "board" and r and r.kind == "task":
            m["confirm"] = r.tid
            return Action("confirm", task=r.tid)
        return Action("noop")                  # 全屏页不武装确认（旁路门）
    if key == "z":
        if m.get("view") == "board" and r and r.kind == "task":
            m["expanded"].symmetric_difference_update({r.tid})  # set 就地 toggle
            return Action("fold", task=r.tid)
        if m.get("view") == "board" and r and r.kind == "group":
            m.setdefault("gexpanded", set()).symmetric_difference_update(
                {r.tid})                       # 组展开态就地 toggle（缺省空＝全折叠）
            return Action("fold", task=r.tid)
        if m.get("view") == "board" and r and r.kind == "session":
            m.setdefault("scollapsed", set()).symmetric_difference_update(
                {r.tid})                       # F131 会话折叠就地 toggle（缺省空＝全展开）
            return Action("fold", task=r.tid)
        return Action("noop")
    if key == "Z":
        if m.get("view") == "board":
            if m.get("gexpanded") or m.get("expanded"):    # 任一展开→全折
                m.setdefault("gexpanded", set()).clear()
                m.setdefault("expanded", set()).clear()
                m["scollapsed"] = set(m.get("sids") or ())  # F131 会话面同折
            else:                          # 全折→全展（分组＋子树＋会话三层面）
                m["gexpanded"] = set(m.get("groups") or ())
                m["expanded"] = set(m.get("tids") or ())
                m["scollapsed"] = set()
            return Action("fold")
        return Action("noop")
    if key == "r":
        return Action("refresh")
    if key == "q":
        return Action("quit")
    if key == "/":
        if m.get("view") == "board":
            m["input"], m["buf"] = "", ""
        return Action("noop")
    if key in ("0", "1", "2", "3", "4", "5"):
        if m.get("view") == "board":
            if key == "0":
                m["proj"] = not m.get("proj")  # 项目分组模式开关（桶视图可叠加）
            else:
                cur = _BUCKETS[int(key) - 1]
                m["bucket"] = None if m.get("bucket") == cur else cur  # 同键复原
            return Action("apply")             # 与过滤 apply 同路：缓存帧即时重建
        return Action("noop")
    return Action("noop")                      # 非引导键忽略


# ---------------- 数据面（client_v4＋会话 tail 只读） ----------------


def _pointer_home():
    """~/.agora-home 指针回退（gt-32c051：MCP 壳/install 写入的统一发现桥）；缺失/空白＝无。"""
    try:
        return ((Path.home() / ".agora-home").read_text(encoding="utf-8")
                .split("\n", 1)[0].strip() or None)  # 首行：多行指针不内嵌换行进 home
    except (OSError, ValueError):  # ValueError＝坏字节（UnicodeDecodeError 非 OSError 族）
        return None


def _home_path(home=None):
    """home 解析链单点（main 启动与 run 失败自愈共用，Req: F168/F383）：
    显式 home → $AGORA_HOME → ~/.agora-home 指针 → 缺省 plaza。"""
    return Path(home or os.environ.get("AGORA_HOME") or _pointer_home()
                or Path.home() / ".agents-agora-plaza")


def _boot_client(home=None):
    """v4 client 引导（F383，repo/pkg/载荷三安装形态）：本文件所在目录入
    sys.path——repo 根/site-packages 根/载荷目录三处 agorad 包均与本文件
    同层；client_v4.discover 读真 F380 工件（七键 service.json＋五键
    root.json，零 v3 root.token 回退）建 ClientV4。"""
    d = str(Path(__file__).resolve().parent)
    if d not in sys.path:
        sys.path.insert(0, d)
    from agorad.client_v4 import ClientV4, discover
    info = discover(home)
    return ClientV4(info["base_url"], info["token"], info["session_id"])


def load_board(client):
    """board 全帧（F48/F383/F402）：task.list(view=board, limit=50) 按
    next_page_token 翻页至尾或 20 页上限（1000 任务；summary 各页相同恒
    取首页）＋一次 session.list（root 作用域建 principal→session 绑定
    映射，供 tail 目标与会话头）＋一次 message.list（system/escalate
    limit=50 latest=True——int token 场景尾窗读，超 50 条后新升级仍在
    窗内高亮）。summary.forest 显式栈拍平为 {task_id: parent_id}，父不在
    可见集→根（镜像服务端投影规则，防跨页父子联接 KeyError）；离线由壳
    兜住。"""
    top = client.call("task", "list",
                      {"view": "board", "limit": 50})["result"]
    items = list(top.get("items", []))
    tok = top.get("next_page_token")
    for _ in range(19):
        # shortcut: 20 页上限截断（>1000 任务余量不可见），更大仓再续翻
        if not tok:
            break
        page = client.call("task", "list",
                           {"view": "board", "limit": 50,
                            "page_token": tok})["result"]
        items.extend(page.get("items", []))
        tok = page.get("next_page_token")
    ids = {t["id"] for t in items}
    parents = {}
    stack = [(n, None)
             for n in (top.get("summary") or {}).get("forest") or ()]
    while stack:               # 显式栈拍平：链深由远端 JSON 定，不触递归上限
        n, up = stack.pop()
        tid = n["id"]
        if tid in ids:         # 上限截断面外任务不进映射
            parents[tid] = up if up in ids else None
        stack.extend((c, tid) for c in n.get("children") or ())
    bindings = client.call("session", "list", {})["result"].get("bindings", [])
    escalates = client.call("message", "list",
                            dict(channel="system", kind="escalate",
                                 limit=50, latest=True))["result"] \
        .get("items", [])
    return {"tasks": {t["id"]: t for t in items},
            "chain": [t["id"] for t in items],
            "parents": parents,
            "buckets": (top.get("summary") or {}).get("buckets") or {},
            "sessions": {b["principal_id"]: b["session_id"]
                         for b in bindings}}, escalates


def try_cancel(client, task):
    """task.get→task.cancel 两跳并回状态文本（F383）：force 直透（x→y
    确认行已是人为破坏性门，等价 CLI --force）；版本竞态只报不重试。
    取消失败≠离线（离线只由轮询上报）。"""
    try:
        cur = client.call("task", "get", {"task_id": task})["result"]
        r = client.call("task", "cancel",
                        {"task_id": task,
                         "expected_version": cur["version"],
                         "force": True})["result"]
        if r.get("cancel_state") == "queued":  # F330 门内排队＝受理非拒
            return f"cancel {task}: queued（门走完由服务结算）"
        if r.get("state") == "cancelled":
            return f"cancel {task}: cancelled=True"
        return f"cancel {task}: 拒 noop"
    except Exception as e:
        d = getattr(e, "details", None)
        if isinstance(d, dict) and d.get("reason") == "worker_busy":
            return f"cancel {task}: 拒 worker_busy"
        code = getattr(e, "code", None)
        if code:  # 失败信封（state_conflict 版本竞态/not_found/…）直显不重试
            return f"cancel {task}: 拒 {code}（{getattr(e, 'message', '')}）"
        return f"cancel failed: {e}"


def try_nudge(client, task, body=None):
    """提示一次并回状态文本（F383）：内置 p＝task.nudge（无正文）；P 自
    定义文本＝message.create（channel="task"、kind="note"、task_id、body
    ——wake 由服务端 channel=task 派生，wire schema 无 wake 键）。发送
    失败≠离线（离线只由轮询上报）。"""
    try:
        if body is None:
            r = client.call("task", "nudge", {"task_id": task})["result"]
            ok, why = r.get("nudged"), r.get("reason")
        else:
            r = client.call("message", "create",
                            {"channel": "task", "kind": "note",
                             "task_id": task, "body": body})["result"]
            ok, why = bool(r.get("id")), None
        if ok:
            return f"prompt {task}: sent"
        return f"prompt {task}: {why or 'failed'}"
    except Exception as e:
        code = getattr(e, "code", None)
        if code:
            return f"prompt failed: {code}（{getattr(e, 'message', '')}）"
        return f"prompt failed: {e}"


def try_escalate(client, task):
    """task.escalate 一次并回状态文本（F77/F383，try_alarm 更名随迁）：
    发送失败≠离线（离线只由轮询上报）。"""
    try:
        r = client.call("task", "escalate", {"task_id": task})["result"]
        if r.get("escalated"):
            return f"escalate {task}: sent"
        return f"escalate {task}: {r.get('reason', 'failed')}"
    except Exception as e:
        code = getattr(e, "code", None)
        if code:
            return f"escalate failed: {code}（{getattr(e, 'message', '')}）"
        return f"escalate failed: {e}"


def _tail_clock(tc):
    """行首时间前缀（Req: F170）：当日 HH:MM:SS、隔日及以上 MM-DD HH:MM。"""
    t = time.localtime((tc or 0) / 1000)
    if time.strftime("%F", t) == time.strftime("%F"):
        return time.strftime("%H:%M:%S", t)
    return time.strftime("%m-%d %H:%M", t)


def _part_line(typ, data):
    """session_part 单行渲染（Req: F170）：text 整段；reasoning 首 120 字
    （换行压空格，空串跳过）；tool→⚡name+输入摘要（command 键优先，合计截 100）。"""
    try:
        d = json.loads(data)
    except ValueError:
        return None
    if typ == "text":
        return d.get("text") or None
    if typ == "reasoning":
        txt = " ".join((d.get("text") or "").split())[:120]
        return f"💭 {txt}" if txt else None
    if typ == "tool":
        inp = (d.get("state") or {}).get("input") or {}
        summ = (inp["command"] if isinstance(inp, dict) and "command" in inp
                else json.dumps(inp, ensure_ascii=False))
        return f"⚡{d.get('name')} {summ}"[:100]
    return None


def _inline_text(data):
    """内联消息正文（旧实现解析口径）：content 列表拼 text 段，否则整体串。"""
    try:
        d = json.loads(data)
    except ValueError:
        return ""
    c = d.get("content")
    return (" ".join(x.get("text", "") for x in c
                     if isinstance(x, dict) and x.get("type") == "text").strip()
            if isinstance(c, list) else str(c or d.get("text") or "").strip())


def tail_session(sid, limit=40):
    """opencode 会话只读 tail（Req: F170）：主读 session_part（v2 流式正文
    真源——envelope content 为空 []），内联 session_message 兜底（互斥不双驻留）；
    两路按 time_created 升序归并回尾段 limit 行，无文本行不吃文本预算。"""
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    db = Path(data_home) / "opencode" / "opencode.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
    try:
        parts = con.execute(
            "SELECT type, time_created, data FROM session_part"
            " WHERE session_id=?"
            " ORDER BY time_created DESC, message_id DESC, ordinal DESC"
            " LIMIT ?", (sid, limit * 2)).fetchall()
        msgs = con.execute(
            "SELECT type, time_created, data FROM session_message"
            " WHERE session_id=? ORDER BY seq DESC LIMIT ?",
            (sid, limit * 5)).fetchall()
    finally:
        con.close()
    out = []
    for typ, tc, data in reversed(parts):  # 反转归升序：同刻行保 ordinal 正序
        ln = _part_line(typ, data)
        if ln is not None:
            out.append((tc, ln))
    for typ, tc, data in reversed(msgs):
        txt = _inline_text(data)
        if txt:
            out.append((tc, f"[{typ}] {txt}"))
    out.sort(key=lambda e: e[0])
    return [f"{_tail_clock(tc)} {ln}" for tc, ln in out[-limit:]] or [
        "(no text messages)"]


def session_titles(sids):
    """F115 会话标题只读查询：opencode.db session_v2 表 id/title。

    失败一律降级 {}（板面优先于标题）；空标题/None 滤除；任何情况不得抛。
    """
    sids = [s for s in sids if s]
    if not sids:
        return {}
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    p = Path(data_home) / "opencode" / "opencode.db"
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2)
        try:
            found = con.execute(
                f"SELECT id, title FROM session_v2"
                f" WHERE id IN ({','.join('?' * len(sids))})",
                sids).fetchall()
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return {}
    return {i: t for i, t in found if t}


# v4 TaskResource 明细列（F383：v3 dispatcher_sid/worker_sid/created/
# last_seen/env_dir/fail_streak/chain_depth 键集随 v3 面退役）
_DETAIL_KEYS = ("id", "version", "state", "title", "owner_principal_id",
                "assignee_principal_id", "parent_task_id", "req_id",
                "created_at_ms", "updated_at_ms", "project_dir", "model",
                "group", "waiting_on", "cancel_state")


def detail_page(d):
    """明细页文本（F383）：v4 TaskResource 键集子集投影（15 键）＋
    task.history 末 10 版＋completion_result 结论投影（v3 done_body 与
    events tail 退役）。"""
    t = d.get("task", {})
    lines = [f"{k}: {t.get(k)}" for k in _DETAIL_KEYS]
    lines.append("---- history tail ----")
    lines += [f"v{h.get('version')} {h.get('state')} @{h.get('updated_at_ms')}"
              for h in (d.get("history") or [])[-10:]]
    if t.get("completion_result"):
        lines += ["---- done verdict ----", str(t["completion_result"])[:2000]]
    return lines


def doctor_page(v, now=None):
    """doctor 页文本（F383）：分类／任务龄排行（rel_time(age_seconds)）／
    逾期 timer（due_at_ms 渲染）／系统态。v3 last_seen_rank/
    stale_candidates/env/verify_hygiene_findings 四节无 v4 数据源已
    dropped（记 F383）。"""
    now = time.time() if now is None else now
    lines = ["---- classification ----"]
    lines += [f"{tid}  {cls if cls is not None else '-'}"
              for tid, cls in (v.get("classification") or {}).items()]
    lines.append("---- task age ----")
    lines += [f"{tid}  {rel_time(now - age, now)}"
              for tid, age in v.get("age_rank", [])]
    lines.append("---- overdue timers ----")
    lines += [f"{t.get('id')} {t.get('task_id')}  overdue "
              f"{max(0, int((now * 1000 - (t.get('due_at_ms') or 0)) // 1000))}s"
              for t in v.get("timers_overdue", [])] or ["（无）"]
    lines.append("---- system ----")
    lines += [f"{k}={s}" for k, s in sorted((v.get("system") or {}).items())] \
        or ["（无）"]
    return lines


# ---------------- curses 壳 ----------------

_PAIR = {"fly": 1, "merged": 2, "blocked": 3, "gone": 4, "warn": 5, "bucket": 6}


def _init_colors():
    if not curses.has_colors():
        return
    curses.start_color()
    curses.use_default_colors()
    for i, fg in enumerate((curses.COLOR_CYAN, curses.COLOR_GREEN,
                            curses.COLOR_YELLOW, curses.COLOR_MAGENTA,
                            curses.COLOR_RED, curses.COLOR_BLUE), 1):
        curses.init_pair(i, fg, -1)


def _color(domain):
    return curses.color_pair(_PAIR[domain]) if domain in _PAIR and curses.has_colors() else 0


def _row_text(r):
    """任务/事件行文本：列全部定宽，last_seen 宽度浮动不漂移 repo 列。
    note（升级/受控等待事实）仅任务行渲染。"""
    return (f"{'  ' * r.depth}{r.tid}: {_pad(r.title or '', 32)}"
            f"     {_pad(r.state, 13)} {_pad(r.last_seen or '-', 5)}"
            + (f"  {r.repo}" if r.repo else "")
            + (f"  {r.note}" if r.kind == "task" and r.note else ""))


def _clean(s):
    """单行消毒（评审环 R1 C 册）：服务端字符串（错误信封 message 等）可
    含控制字符， curses 单行 addnstr 前剔 NUL、tab 展开、拆行取首段。"""
    parts = str(s).expandtabs(4).replace("\x00", "").splitlines()
    return parts[0] if parts else ""


def draw_board(stdscr, m, status="", err=None):
    """一帧板面：头行＋固顶桶行＋滚动行流（选中反白/着色域）＋底行提示＋输入/确认行。"""
    h, w = stdscr.getmaxyx()
    stdscr.erase()
    if w < 2:  # Req: F188 单列守卫：n=w-1=0＝waddnwstr 不限长全串→1 列窗溢出 ERR
        stdscr.refresh()
        return
    head = _clean(f" agora board  {status}"
                  + (f"  offline: {err}" if err else ""))
    stdscr.addnstr(0, 0, head, w - 1, curses.A_REVERSE)
    rows = m["rows"]
    nb = sum(1 for r in rows if r.kind == "bucket")
    visible = max(0, h - 4 - nb)           # 矮屏任务区可为 0：宁缺毋挤，不越提示行
    clamp_view(m, visible or 1, nb)        # 0 仍钳 top，空切片不画任务行
    for i in range(min(nb, max(0, h - 4))):  # 桶行也止于提示行上方
        stdscr.addnstr(i + 1, 0, f"─ {rows[i].title}", w - 1,
                       _color(rows[i].domain) | curses.A_BOLD)
    for i, r in enumerate(rows[m["top"]:m["top"] + visible]):
        attr = _color(r.domain)
        if r.kind in ("event", "group", "session"):
            attr |= curses.A_BOLD
        # 组/会话头＝桶行式短题（F115 会话头同组头渲染）；行文本消毒
        # （评审环 R2：服务端 title/note/repo 自由串不越单行契约）
        text = _clean(r.title if r.kind in ("group", "session")
                      else _row_text(r))
        if m["top"] + i == m["sel"]:
            attr |= curses.A_REVERSE
        stdscr.addnstr(i + nb + 1, 0, text, w - 1, attr)
    if h >= 3:  # F177 矮窗守卫：行 h-3/h-2 不存在时 addnstr 即 addnwstr ERR
        stdscr.addnstr(h - 3, 0,
                       " j/k move | g/G jump | Enter detail | l tail | d doctor"
                       " | p/P prompt | ! escalate | x cancel | r refresh | z/Z fold"
                       " | q quit",
                       w - 1, curses.A_DIM)
    if h >= 2:
        stdscr.addnstr(h - 2, 0,
                       f" 1-5 bucket | 0 proj | / filter[{m['filter']}]",
                       w - 1, curses.A_DIM)
    line = (f"prompt {m['buf']}▌" if m.get("prompt") and m.get("input") is not None
            else f"/{m['buf']}▌" if m.get("input") is not None else
            (f"cancel {m['confirm']} ? y/n" if m.get("confirm") else None))
    if line:
        stdscr.addnstr(h - 1, 0, _clean(line), w - 1, curses.A_REVERSE)
    stdscr.refresh()


def draw_page(stdscr, title, lines, follow=False):
    """全屏页（明细/doctor/会话 tail）：文本流＋底行 h 返回。
    follow＝尾随渲染（tail -f）：显末尾 h-2 行，新进展恒可见。
    Req: F178 渲染前 _flat 拍平：n 按视觉行计（follow 取末 n／非 follow 取前 n）。"""
    h, w = stdscr.getmaxyx()
    stdscr.erase()
    if w < 2:  # Req: F188 单列守卫：n=w-1=0＝waddnwstr 不限长全串→1 列窗溢出 ERR
        stdscr.refresh()
        return
    stdscr.addnstr(0, 0, f" {title}", w - 1, curses.A_REVERSE)
    vis = _flat(lines)
    n = max(0, h - 2)
    shown = vis[max(0, len(vis) - n):] if follow else vis[:n]
    for i, ln in enumerate(shown):
        stdscr.addnstr(i + 1, 0, ln, w - 1, 0)
    stdscr.addnstr(h - 1, 0, " h back | q quit", w - 1, curses.A_DIM)
    stdscr.refresh()


def run(stdscr, client, home=None):
    """主循环：画→getch 阻塞 interval（AGORA_BOARD_INTERVAL 可配）；按键即时用
    内存模型重画，仅超时 -1 或 r 才 poll 拉 HTTP（避免每键 N+1 卡顿）。
    home 在手时轮询失败重新 discover 重建 client 自愈（Req: F168/F383，
    base_url 漂移才切换）；缺省不自愈。"""
    interval = max(0.2, float(os.environ.get("AGORA_BOARD_INTERVAL", "5")))
    curses.curs_set(0)
    _init_colors()
    stdscr.timeout(int(interval * 1000))
    m = {"rows": [], "sel": 0, "top": 0, "view": "board", "confirm": None,
         "input": None, "buf": "", "filter": "", "expanded": set(),
         "bucket": None, "proj": False, "gexpanded": set(), "prompt": False,
         "prompt_task": None, "tids": set(), "groups": set(), "titles": {},
         "scollapsed": set(), "sids": set()}
    snap, events, page_tid, page_sid = None, None, None, None
    status, err, page = "loading…", None, []
    last_ok = None                          # 末次成功帧时刻（Req: F168 陈旧可感知）

    def _fetch():
        """单次取帧入模型；成功才清离线横幅（缓存重建不洗掉 err）。"""
        nonlocal snap, events, err, last_ok
        snap, events = load_board(client)
        last_ok = time.time()
        m["titles"] = session_titles(  # F115/F383 会话头标题：owner 绑定 sid
            {snap.get("sessions", {}).get(t.get("owner_principal_id"))
             for t in snap.get("tasks", {}).values()} - {None})
        _rebuild()
        err = None                     # 仅新帧成功才清离线横幅；缓存重建不洗掉 err

    def poll():
        """拉一帧刷新内存模型；失败保旧行置 err（err 语义＝轮询离线）。
        Req: F168/F383 自愈：home 在手时失败重新 discover 重建 client，
        base_url 漂移即换新端点重试一次（daemon 重启换端口即恢复）；未漂移
        或工件不可读＝真不可达，仍保旧帧＋离线横幅。"""
        nonlocal err, client
        try:
            _fetch()
            return
        except Exception as e:                 # 离线/坏帧：保旧行＋报因
            err = str(e)
        if home is None:
            return                             # 缺省不自愈
        try:
            nb = _boot_client(home)
        except Exception:
            return                             # 工件坏/缺＝真离线
        if nb.base_url == client.base_url:
            return                             # 端口未漂移＝真不可达
        client = nb
        try:
            _fetch()
        except Exception as e:
            err = str(e)                       # 新端点仍败：横幅换新因

    def _rebuild():
        """用当前（缓存）帧按 m['filter'] 重建行＋刷新状态头。"""
        nonlocal status
        m["rows"] = build_rows(snap, events, m["filter"], expanded=m["expanded"],
                               bucket=m["bucket"], group=m["proj"],
                               gexpanded=m["gexpanded"], titles=m.get("titles"),
                               scollapsed=m.get("scollapsed"))
        m["tids"] = set(snap.get("tasks", {}))     # Z 全展宇宙：tid 与分组键全集
        m["groups"] = {_gkey(t) for t in snap.get("tasks", {}).values()}
        m["sids"] = {snap.get("sessions", {}).get(   # F131 Z 全折宇宙（绑定
            t.get("owner_principal_id"))             # 超集，折空块无副作用）
            for t in snap.get("tasks", {}).values()}
        m["sel"] = min(m["sel"], max(0, len(m["rows"]) - 1))
        _skip_bucket(m, down=True)
        status = (f"{len(m['rows'])} rows  poll {interval:g}s"
                  # Req: F168 末次成功帧时刻：离线期横幅常驻、帧时刻冻结＝陈旧可感知
                  + (f"  frame {time.strftime('%H:%M:%S', time.localtime(last_ok))}"
                     if last_ok is not None else ""))

    def _pull_detail():
        """F127 明细取新帧（F383：task.get＋task.history 追末页取版本尾
        ——history 升序分页，首页＝最旧，尾＝末页；cursor 缺省不发，wire
        严检拒 null——评审环 R2；重复 token 环守卫同 all_pages 口径）：
        失败保旧页，空页降级提示（doctor/tail 同款）。"""
        nonlocal page
        try:
            t = client.call("task", "get", {"task_id": page_tid})["result"]
            vers, cur, seen = [], None, set()
            while True:  # 版本升序分页：追到末页才是「尾」
                params = {"task_id": page_tid, "limit": 50}
                if cur is not None:
                    params["cursor"] = cur
                h = client.call("task", "history", params)["result"]
                vers += h.get("versions", [])
                cur = h.get("next_page_token")
                if cur is None or cur in seen:  # 环守卫（同 all_pages 口径）
                    break
                seen.add(cur)
            page = detail_page({"task": t, "history": vers[-10:]})
        except Exception as e:
            if not page:
                page = [f"detail unavailable: {e}"]

    def _pull_tail():
        """F131/F383 tail 取新帧：无绑定降级提示行；失败保旧页，空页降级
        提示（同 _pull_detail）。"""
        nonlocal page
        try:
            page = tail_session(page_sid) if page_sid else ["（无会话绑定）"]
        except Exception as e:
            if not page:
                page = [f"session tail unavailable: {e}"]

    poll()                                         # 首帧先拉，免空板白等一个周期
    while True:
        if m["view"] == "board":
            draw_board(stdscr, m, status, err)
        else:
            draw_page(stdscr, m["view"], page, follow=m["view"] == "tail")
        key = stdscr.getch()
        if key == -1:
            poll()                                 # 到点轮询刷一帧
            if m["view"] == "detail":
                _pull_detail()                     # F127：明细页与看板同帧率活刷
            elif m["view"] == "tail":
                _pull_tail()                       # F131：tail 页同帧率活刷
            continue
        k = curses.keyname(key).decode() if key >= 256 else chr(key)
        a = handle_key(m, k)
        if a.op == "quit":
            return
        if a.op == "cancel":
            msg = try_cancel(client, a.task)
            poll()                                 # cancel 本就发 HTTP，顺势刷一帧
            status = msg                           # 保住取消回执不被轮询状态覆盖
        elif a.op == "nudge":
            msg = try_nudge(client, a.task, a.arg)
            poll()                                 # 提示已发 HTTP，顺势刷一帧
            status = msg
        elif a.op == "escalate":
            msg = try_escalate(client, a.task)
            poll()                                 # 升级已发 HTTP，顺势刷一帧
            status = msg
        elif a.op == "refresh":
            poll()                                 # r 手动刷：立即拉一帧
            if m["view"] == "detail":
                _pull_detail()                     # F127：明细页同刷
            elif m["view"] == "tail":
                _pull_tail()                       # F131：tail 页同刷
        elif a.op in ("apply", "fold"):        # 过滤回车/z 折叠：用缓存帧即时重建，零 HTTP
            if snap is not None:
                try:
                    _rebuild()
                except Exception as e:             # 与 poll 同口径：坏帧保旧行＋报因
                    err = str(e)
        elif a.op == "detail":
            page = []                          # F127：换页先清——首取失败必落降级提示
            page_tid = a.task                  # F127：进页必取新帧，F48 缓存退役
            _pull_detail()
        elif a.op == "doctor":
            try:
                page = doctor_page(client.doctor())
            except Exception as e:
                page = [f"doctor unavailable: {e}"]
        elif a.op == "tail":
            page = []                          # F131：换页先清（同 detail），首取失败必落降级提示
            page_sid = a.arg
            _pull_tail()
        elif a.op == "back":
            page = []


def selftest():
    """smoke：真连一次＋curses 画一帧即退（0＝帧成）。"""
    err = None
    try:
        snap, events = load_board(_boot_client())
        rows = build_rows(snap, events)
    except Exception as e:
        rows, err = [], str(e)
    m = {"rows": rows, "sel": 0, "top": 0, "view": "board", "confirm": None,
         "input": None, "buf": "", "filter": "", "expanded": set()}

    def once(stdscr):
        curses.curs_set(0)
        _init_colors()
        draw_board(stdscr, m, "selftest", err)

    curses.wrapper(once)
    print(f"selftest ok rows={len(m['rows'])}" + (f" err={err}" if err else ""))
    return 0


def _tty_setup():
    """ curses 前置：locale（CJK 宽字符/中文过滤输入）＋Esc 快速应答。"""
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        _tty_setup()
        if "--selftest" in argv:
            return selftest()
        home = _home_path()   # Req: F168/F383：解析一次传 run，轮询失败自愈重 discover
        client = _boot_client(home)
        curses.wrapper(run, client, home)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as e:
        print(f"board_tui: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
