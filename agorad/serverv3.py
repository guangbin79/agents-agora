"""Req: F142 — v3 HTTP 传输＋MCP 壳对接面（opencode-agora v3 P4-T13a）。

/v3/<tool>：contracts catalog 21 服务端工具（sleep 壳层本地不经服务端；
旧名 reverify/post/check_mail 拒收——⑧ RETIRED 面 unknown_action 附正名提示，
Req: F190 marks）；鉴权两段＝
X-Agora-Token→authsvc.identify→may 矩阵（归属细判在服务层）；结构化
错误 error{code,message,details,retryable}＋HTTP 码一处映射（contracts.
ERROR_TABLE；⑧ 例外：RETIRED 拒面 unknown_action 直构同形 error——加档会撞
golden error_codes 单射与 6 档互异双钉）；timer 两端点真接线（Req: F145）；approval 两端点真接线
（Req: F210——501 占位清零）。

legacy 根路由（v2 兼容面，经 F141 适配层→v3 服务）：16 旧工具（含 marks，Req: F190）＋
cred_for_sid/gate_deny/task_nudge/task_alarm＋GET /view、/health；响应形状对
tests/fixtures/v3_contract_golden.json 抽样锚（board 键集/doctor 键/
messages dict 形状）；错误＝v2 平面 {"error": msg}（error_response）。

并发模型：ThreadingHTTPServer（daemon_threads）——写事务经 compose §4
单一全局写锁（RLock 包 uow）串行无 interleaving 半态；读走 storage 独立
读者连接，不被后台 gate 长 verify 阻塞（断言10）。worker 调用即开工
（dispatched/verify_failed/reopened→running，v2 同款）；X-Agora-Sid 换号
自愈（worker 改绑/root 归属）。GET /v3/tools＝MCP tools/list 单源生成
（21＋sleep＝22 件，壳 v3 模式拉取；Req: F190 marks）；service.json 增 api_version=3/
storage_version=3（旧字段保留）。

边界：不做 v2/v3 差分执行器（T13b）；不接真实 OpenCode（T17）；board
单任务明细 classification＝压缩三态（queued/stalled/ok，无 v2 全判读面）。
"""
import dataclasses
import hashlib
import html
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agorad.adapter import (LEGACY_ROUTES, adapt_request, board_default,
                            board_full, check_mail, error_response,
                            event_dicts, marks, task_row_detail,
                            detail_classification)
from agorad.contracts import (API_VERSION, CATALOG, ContractError,
                              LEGACY_TO_V3, TASK_CREATE_GROUPS,
                              TASK_CREATE_TOP, http_status, make_error,
                              validate_params, validate_task_create)
from agorad.adapter import doctor as doctor_view
from agorad.domain import ACTIVE_TASK_STATES, Event, FROZEN_TASK_STATES
from agorad.gatedelivery import dirty_face_warning  # ag-9a680b 派发前脏仓预警
from agorad.authsvc import ROOT_SID, AuthService  # F268 sid 形态校验/钉死位单源
from agorad.healthsvc import KIND_STALLED
from agorad.messaging import parse_noop  # Req: F174 前缀判定

_VERSION = "1.0.0"  # Req: F223 对齐 pyproject 单源（main._VERSION；import 会环——main 装配引本模块）
_SERVICE_JSON = ".agora/service.json"
_PULL_STATES = ACTIVE_TASK_STATES  # v2 cred 拉取面在飞口径（Req: F290 单源引用）
_ACTIVE = ACTIVE_TASK_STATES  # Req: F290 单源引用（在飞六态）
_FROZEN = FROZEN_TASK_STATES  # Req: F295 冻结三态单源引用（nudge 终态闸）

# Req: F176 /gate_deny 字段校验面（v2 httpd 同构双件）：类型/长度上限/控制符
# 压平（F49 同款口径——DEL/C1/Unicode 行界显式 \uXXXX 转义，恰一行不可伪造；
# 含孤立代理段 D800–DFFF：不压平则 utf-8 落账编码失败丢行——C 册 round1 实锤）
_GATE_DENY_CAPS = (("sid", 128), ("tool", 64), ("target", 512), ("reason", 256))
_GATE_DENY_CTRL = str.maketrans({c: "\\u%04x" % c
                                 for c in (*range(0x20), *range(0x7f, 0xa0),
                                           0x2028, 0x2029,
                                           *range(0xd800, 0xe000))})
_GATE_DENY_WINDOW_S = 30.0  # 服务端节流窗（内存态——gt-a18ef6：追加禁 O(调用数) 无界）
_GATE_DENY_LOCK = threading.Lock()  # ThreadingHTTPServer 并发下节流内存态互斥
_LEGACY_HIT_LOCK = threading.Lock()  # ⑧ 观察窗路由计数内存态互斥（同款并发面）

_TASK_TOOLS = frozenset(("task_dispatch", "task_cancel", "task_update",
                         "task_wait", "task_reverify", "task_deliver"))

# Req: F219 wiki_write 前缀守卫拒因（词法快径＋resolve 后落点同判双位复用）
_WIKI_PREFIX_DENY = ("wiki/ 前缀拒写（path 以 wiki 根为基，"
                     "勿带 wiki/ 前缀，带前缀会双层嵌套）")


def _schema_props(fields, field_over=None):
    """字段规格→JSON Schema properties（Req: F272 desc/静态约束单源出
    schema——minimum/maximum/pattern/obj 仅提示，服务层校验保持终审）。"""
    props = {}
    for f, fs in fields.items():
        p = dict(field_over.get(f, {})) if field_over else {}
        if fs.get("desc") and "description" not in p:
            p["description"] = fs["desc"]  # Req: F219 参数口径进 MCP schema
        p.setdefault("type", ["string", "null"] if fs.get("nullable")
                     else fs["type"])
        if fs.get("enum") and "enum" not in p:
            p["enum"] = list(fs["enum"])
        for k in ("minimum", "maximum", "pattern"):
            if k in fs:
                p[k] = fs[k]
        if "obj" in fs:
            p.update(fs["obj"])
        props[f] = p
    return props


def _input_schema(spec, field_over=None):
    return {"type": "object",
            "properties": _schema_props(spec.request, field_over),
            "required": list(spec.required)}


def _nested_task_create_schema():
    """/v3/task_create 收 nested DTO（validate_task_create）——MCP 广告面
    同形（schema-一致调用可直达；扁平面归 legacy 路由/适配层）。
    Req: F272 顶层与三组同走 _schema_props 通道（desc/约束不再丢失）。"""
    groups = {g: {"type": "object", "properties": _schema_props(fields)}
              for g, fields in TASK_CREATE_GROUPS.items()}
    return {"type": "object",
            "properties": {**_schema_props(TASK_CREATE_TOP), **groups},
            "required": [f for f, fs in TASK_CREATE_TOP.items()
                         if fs["required"]]}


def v3_mcp_tools():
    """MCP tools/list 单源生成（断言4）：21 服务端工具＋sleep（22 件口径；
    ⑧ 旧名三件退役零广告——/v3 调旧名走 _face_v3 RETIRED 拒面）。
    schema/描述自 contracts ToolSpec 生成——描述单源＝ToolSpec.desc；
    task_create 为 nested DTO 形，与 /v3 受理面一致；Req: F190 marks。"""
    tools = []
    for name in sorted(CATALOG):
        spec = CATALOG[name]
        if name == "sleep":
            over = {"seconds": {"type": "integer", "minimum": 0,
                                "maximum": 120}}
            schema = _input_schema(spec, over)
        elif name == "task_create":
            schema = _nested_task_create_schema()
        else:
            schema = _input_schema(spec)
        tools.append({"name": name, "description": spec.desc,
                      "inputSchema": schema})
    return tools


class _V3Handler(BaseHTTPRequestHandler):
    stack = None  # make_server_v3 经子类属性注入

    def log_message(self, *a):  # 测试/常驻输出 pristine
        pass

    # ---- HTTP 谓词 ----

    def do_GET(self):
        name = self.path.strip("/").split("?")[0]
        if name == "v3/tools":  # 公开 schema（回环单用户模型，无密钥面）
            return self._json(200, {"tools": v3_mcp_tools()})
        if name not in ("view", "health"):
            return self._json(404, {"error": "not found"})
        try:
            sid, role = self._identify()
            tool = "board" if name == "view" else "doctor"  # 查询面同级
            if not self.stack.auth.may(role, tool):
                self._deny(sid, role, tool, None)
            if name == "view":
                return self._html(self._view_html(sid))
            return self._json(200, {"ok": True,
                                    "enforce_on": self.stack.enforce_on(),
                                    "api_version": API_VERSION})
        except ContractError as e:
            status, payload = error_response(e, transport="http")
            return self._json(status, payload)
        except Exception as e:
            return self._json(500, {"error": str(e)})

    def do_POST(self):
        parts = [p for p in self.path.strip("/").split("?")[0].split("/") if p]
        try:
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body 须为 JSON 对象")
        except (ValueError, OSError):
            return self._json(400, {"error": "坏 JSON/长度"})
        try:
            if parts and parts[0] == "v3":
                return self._face_v3("/".join(parts[1:]), body)
            if len(parts) == 1:
                return self._face_legacy(parts[0], body)
            return self._json(404, {"error": "not found"})
        except Exception as e:  # 兜底：带因 500，不让连接静默断（v2 同款）
            return self._json(500, {"error": str(e)})

    # ---- /v3 面 ----

    def _face_v3(self, name, body):
        stack = self.stack
        try:
            if not name:
                raise ContractError("invalid_argument", "缺工具名")
            sid, role = self._identify()
            if name in LEGACY_TO_V3:  # Req: ⑧ 旧名 /v3 面退役（MCP/tools-list
                canon = LEGACY_TO_V3[name]  # 同撤；legacy HTTP 裸路径照常——
                return self._json(400, {"error": {  # LEGACY_TO_V3 零改动）
                    "code": "unknown_action",
                    "message": f"{name!r} 已退役，正名 {canon}",
                    "details": {"retired": name, "canonical": canon},
                    "retryable": False}})
            if name not in CATALOG or name == "sleep":
                raise ContractError(
                    "invalid_argument",
                    f"{name!r} 非 /v3 服务端工具（sleep 为壳层本地工具）")
            params = (validate_task_create(body) if name == "task_create"
                      else validate_params(name, body))
            result = self._dispatch(name, sid, role, params)
            # Req: F145 timer 观测投影挂 /v3 正名面（legacy 兼容面形状钉死
            # ——v2 无 timer，差分/金锚面零扰动）
            if name == "board" and "task" in params:
                result["timers"] = stack.timers.projection(params["task"])
                result["approvals"] = stack.approvals.projection(
                    params["task"])  # Req: F266 读模型投影（同位同风格）
            elif name == "doctor":
                result["timers_overdue"] = stack.timers.overdue_rows()
                hits = self._legacy_hits_snapshot()  # ⑧ 观察窗投影（/v3 专挂）
                if hits:  # 有计数才投影（条件键，adapter.doctor 同模式）
                    result["legacy_route_hits"] = hits
            return self._json(200, result)
        except ContractError as e:
            return self._json(http_status(e.code), {"error": e.to_dict()})
        except FileNotFoundError as e:
            return self._json(404, {"error": make_error("not_found", str(e))})
        except OSError as e:  # v2 同档：读面 OSError→400（非 500）
            return self._json(400, {"error": make_error("invalid_argument",
                                                        str(e))})
        except Exception as e:
            return self._json(500, {"error": make_error("internal", str(e))})

    # ---- legacy 面（v2 兼容） ----

    def _face_legacy(self, name, body):
        stack = self.stack
        if name == "cred_for_sid":  # 插件拉取面先于鉴权（缓存未命中才拉）
            return self._cred_for_sid(body)
        if name == "gate_deny":  # Req: F176 shim 拒绝审计上报面（信息面无鉴权）
            return self._gate_deny(body)
        if name == "approval_check":  # Req: F225 插件门查询面（同位：无鉴权）
            return self._approval_check(body)
        if name == "approval_execute":  # ag-1488c5 代执行写回面（同位：无鉴权）
            return self._approval_execute(body)
        if name not in LEGACY_ROUTES and name not in (
                "task_nudge", "task_alarm", "root_rotate", "cred_revoke"):
            return self._json(404, {"error": "not found"})
        try:
            sid, role = self._identify()
            self._count_legacy_hit(name, role)  # ⑧ 观察窗埋点（响应零扰动）
            if name == "task_nudge":
                return self._json(200, self._task_nudge(sid, role, body))
            if name == "task_alarm":
                return self._json(200, self._task_alarm(sid, role, body))
            if name == "root_rotate":
                return self._json(200, self._root_rotate(sid, role))
            if name == "cred_revoke":
                return self._json(200, self._cred_revoke(sid, role, body))
            v3name, params = adapt_request(name, body, role)
            return self._json(200, self._dispatch(v3name, sid, role, params))
        except ContractError as e:
            status, payload = error_response(e, transport="http")
            return self._json(status, payload)
        except FileNotFoundError as e:
            return self._json(404, {"error": str(e)})
        except (ValueError, OSError) as e:  # v2 同档：参数/读面错 400
            return self._json(400, {"error": str(e)})
        except Exception as e:
            return self._json(500, {"error": str(e)})

    def _count_legacy_hit(self, name, role):
        """Req: ⑧ HTTP 观察窗——legacy 路由命中计数（stack 内存态，重启清零
        重计）＋lifecycle_log 结构化行（角色匿名形态，sid 不落盘）；文件 I/O
        在锁外（_gate_deny 同款），响应路径零扰动。"""
        with _LEGACY_HIT_LOCK:
            hits = getattr(self.stack, "_legacy_route_hits", None)
            if hits is None:
                hits = self.stack._legacy_route_hits = {}
            hits[name] = hits.get(name, 0) + 1
        lifecycle_log(self.stack.home, f"legacy_hit route={name} role={role}")

    def _legacy_hits_snapshot(self):
        with _LEGACY_HIT_LOCK:  # 快照防投影途中并发突变
            hits = getattr(self.stack, "_legacy_route_hits", None)
            return dict(hits) if hits else None

    # ---- 公共芯（两面共用的工具分派） ----

    def _identify(self):
        self.stack.auth.reload()  # 跨写者对账（dispatch 签牌/终态撤牌后先刷缓存）
        ident = self.stack.auth.identify(
            self.headers.get("X-Agora-Token", ""))
        if ident is None:
            raise ContractError("unauthorized", "无牌或牌无效")
        sid, role = ident
        return self._bind_caller(sid, role), role

    def _bind_caller(self, sid, role):
        """X-Agora-Sid（MCP 壳透传调用者真实会话 sid）：worker 换号自愈
        改绑；root 牌仅取 caller 作本笔归属身份（v3 无 main_sid 活绑定面）；
        无头直连不动绑定（v2 同款三分支）。"""
        caller = self.headers.get("X-Agora-Sid", "")
        if not caller:
            return sid
        if role == "root":
            return caller
        if role == "worker":
            return self.stack.auth.bind_worker(sid, caller)
        return sid

    def _dispatch(self, name, sid, role, params):
        stack = self.stack
        entry = _TOOL_HANDLERS.get(name)
        if entry is None:  # 两面入口各自预筛（v3 面＝CATALOG−{sleep}、legacy
            # 面＝LEGACY_ROUTES＋adapt_request），此处防御兜底
            raise ContractError("invalid_argument", f"未知工具: {name}")
        pre_row, handler = entry
        row, tid = None, None
        if not pre_row:  # 公共前置：取行→愈合→鉴权→活性→worker 调用即开工
            tid = params.get("task")
            if tid is not None:
                row = stack.storage.get_task(tid)
                if row is None:
                    raise ContractError("not_found", f"task {tid} 不存在",
                                        {"task": tid})
            if name in _TASK_TOOLS:  # Req: F260 换号愈合公共前置（六任务工具）
                row = self._heal_dispatcher(sid, role, row)
            if not stack.auth.may(role, name, task_exists=row is not None):
                self._deny(sid, role, name, tid)
            stack.health.touch(sid)
            if (row is not None and row.worker_sid == sid
                    and row.state in ("dispatched", "verify_failed",
                                      "reopened")):
                # actor 缺省 "agorad"（v3 transition 口径；调用者 sid 已在
                # message_posted/cred_pull 审计行留痕）
                stack.tasks.transition(tid, "running")
                row = stack.storage.get_task(tid)  # worker 调用即开工（v2 同款）
        return handler(self, sid, role, params, row, tid)

    # ---- 工具处理器（路由表 _TOOL_HANDLERS 的分派目标；签名统一
    # (sid, role, params, row, tid)，行为逐字平移自原 if/elif 分发链） ----

    def _do_task_create(self, sid, role, params, row, tid):
        # pre_row 特例：建任务先于公共前置（服务层自鉴权，不取行不触活性）
        return {"task": self.stack.tasks.create(sid, role, params)}

    def _do_task_dispatch(self, sid, role, params, row, tid):
        stack = self.stack
        # 公共响应不带 worker 牌：凭据只经文件指针/拉取面（F43/F85）
        # ag-9a680b 派发前只读脏仓预警：spawn 前 porcelain 非空即随响应
        # 附警行——warn-only 绝不拦派发（终局拦截归交付门 local_target_dirty）
        warn = ""
        try:
            records = stack.gitx.status_records(row.project_dir)
            if records:
                warn = dirty_face_warning(records)
        except Exception:
            pass  # 探针病零影响派发（warn-only 契约）
        stack.tasks.dispatch(tid, sid, role)
        r = {"task": tid}
        if warn:
            r["warning"] = warn
        return r

    def _do_task_update(self, sid, role, params, row, tid):
        self.stack.tasks.update_verify(tid, sid, role, params["verify_cmd"],
                                       timeout=params.get("timeout"))
        return {"ok": True}

    def _do_task_cancel(self, sid, role, params, row, tid):
        # Req: F212 (F28) 忙碌闸接线：force 经 contracts 声明直透服务面
        # （busy 拒＋force 强杀口径——v2 同源）
        return self.stack.tasks.cancel(tid, sid, role,
                                       force=bool(params.get("force")))

    def _do_task_deliver(self, sid, role, params, row, tid):
        r = self.stack.tasks.deliver(tid, sid, role, params["outcome"],
                                     params["commit"],
                                     base=params.get("base"),
                                     reason=params.get("reason") or "")
        if r.get("requeued"):
            self.stack.enqueue(tid)
        return r

    def _do_task_reverify(self, sid, role, params, row, tid):
        r = self.stack.tasks.reverify(tid, sid, role)
        if r.get("requeued"):
            self.stack.enqueue(tid)
        return r

    def _do_task_wait(self, sid, role, params, row, tid):
        return self.stack.tasks.wait(tid, sid, role,
                                     params.get("wait_on") or "")

    # Req: F145 真接线（替换 T13a 占位）
    def _do_timer_create(self, sid, role, params, row, tid):
        return self.stack.timers.create(sid, role, params)

    def _do_timer_cancel(self, sid, role, params, row, tid):
        return self.stack.timers.cancel(sid, role, params["timer_id"])

    # Req: F210 真接线（替换占位）
    def _do_approval_request(self, sid, role, params, row, tid):
        return self.stack.approvals.request(sid, role, params)

    def _do_approval_reply(self, sid, role, params, row, tid):
        return self.stack.approvals.reply(
            sid, role, params["approval_id"], params["decision"],
            params.get("reason"))

    def _do_message_post(self, sid, role, params, row, tid):
        return self._message_post(sid, role, params, row)

    def _do_message_pull(self, sid, role, params, row, tid):
        return check_mail(self.stack.messaging.pull(sid))

    def _do_board(self, sid, role, params, row, tid):
        stack = self.stack
        tasks_map = {t.id: t for t in stack.storage.tasks_all()}
        if "task" in params:
            return self._board_detail(params["task"], row, tasks_map)
        if params.get("view") == "full":
            return board_full(_with_lane(stack, tasks_map),
                              stack.storage.events_all())
        return board_default(tasks_map, sid)

    # Req: F190 轻量 marks 面（鉴权同 board；无参数）
    def _do_marks(self, sid, role, params, row, tid):
        tasks_map = {t.id: t for t in self.stack.storage.tasks_all()}
        return marks(tasks_map)

    def _do_doctor(self, sid, role, params, row, tid):
        stack = self.stack
        tasks_map = {t.id: t for t in stack.storage.tasks_all()}
        return doctor_view(
            tasks_map, now_ms=stack.clock(),
            env_activity=stack.env_activity,
            on_disk=lambda d: Path(d).is_dir(),
            models=stack.models(),
            verify_hygiene=stack.verify_hygiene,  # Req: F287 恒空修复（两面如实 findings）
            verify_profiles=stack.verify_profiles or None,
            home=stack.home,
            view_lag=(stack.ledger_view.lag()  # Req: F215 陈旧度注入
                      if stack.ledger_view is not None else None))

    # Req: F275 staff 板读面（roles=_STAFF）
    def _do_staff_board(self, sid, role, params, row, tid):
        return self.stack.staff_board.board(params.get("repo"),
                                            params.get("tag"))

    def _do_repo_board(self, sid, role, params, row, tid):
        stack = self.stack
        repo = (stack.peer.partition(sid) if role == "worker"
                else params.get("repo"))
        # Req: F173：tag 过滤透传（值域 contracts ToolSpec enum 已校验）
        return stack.peer.board(stack.storage.tasks_all(), repo,
                                params.get("tag"))

    def _do_wiki_read(self, sid, role, params, row, tid):
        p, _ = self._wiki_rel(params["path"])
        text = p.read_text(
            encoding="utf-8", errors="replace")  # 坏字节降级不 500
        # Req: F180 hash＝页文本 sha256（与 CAS 校验同口径）
        return {"text": text,
                "hash": hashlib.sha256(
                    text.encode("utf-8")).hexdigest()}

    def _do_wiki_write(self, sid, role, params, row, tid):
        # Req: F219 前缀守卫：调用方带 wiki/ 前缀即双层嵌套落
        # wiki/wiki/…，机械拒之。词法快径（先于 resolve 与任何落盘）
        # ＋resolve 后落点同判（./wiki、x/../wiki 归一化绕过形——
        # 与下方 tasks 守卫按落点判同法）
        if params["path"] == "wiki" or params["path"].startswith("wiki/"):
            raise ContractError("forbidden", _WIKI_PREFIX_DENY)
        p, inner = self._wiki_rel(params["path"])
        if inner.parts and inner.parts[0] == "wiki":
            raise ContractError("forbidden", _WIKI_PREFIX_DENY)
        if inner.parts and inner.parts[0] == "tasks":
            # 独占守卫按 resolve 后落点判（词法 parts 可被 x/../tasks 绕过）
            raise ContractError("forbidden",
                                "wiki/tasks/ 前缀拒写（服务独占）")
        # Req: F264 worker 写面收窄：按 resolve 后落点首段判（与上守卫
        # 同法，防 x/../orch 绕过），仅交接命名空间 handoff/ 放行
        if role == "worker" and (
                not inner.parts or inner.parts[0] != "handoff"):
            raise ContractError("forbidden", "worker 仅可写 handoff/")
        p.parent.mkdir(parents=True, exist_ok=True)
        # Req: F180 全 wiki 写（含缺省覆写）统一走 compose §4 全局写锁：
        # 锁内 append 的读-写窗不得吞掉锁外盲覆写（round1 终闸 OCR/B 册
        # 同拍 finding）；RLock 单笔输出与旧行为一致（A5 锚）
        mode, eh = params.get("mode", "overwrite"), params.get(
            "expected_hash")
        with self.stack.write_lock:
            if mode == "overwrite" and eh is None:
                p.write_text(params["text"], encoding="utf-8")
            else:
                cur = (p.read_text(encoding="utf-8", errors="replace")
                       if p.exists() else "")  # 缺页＝空文本（CAS 可建页）
                if eh is not None:
                    actual = hashlib.sha256(
                        cur.encode("utf-8")).hexdigest()
                    if eh != actual:
                        raise ContractError(
                            "conflict",
                            f"expected_hash 不匹配: 当前 {actual}",
                            {"hash": actual})
                if mode == "append":
                    # shortcut: 坏字节页 append 以 U+FFFD 重写原文，需字节级追加时再升级
                    if params["text"]:  # 空文本＝零追加：不补 \n 不重写（hash 不轮换）
                        if cur and not cur.endswith("\n"):
                            cur += "\n"  # 原文无尾换行先补 \n
                        p.write_text(cur + params["text"],
                                     encoding="utf-8")
                else:
                    p.write_text(params["text"], encoding="utf-8")
        return {"ok": True}

    def _do_enforce(self, sid, role, params, row, tid):
        return {"enforce_on": self.stack.set_enforce(params["on"], actor=sid)}

    def _heal_dispatcher(self, sid, role, row):
        """Req: F260 F21 换号愈合判定（原 _message_post 内联上提共用）：
        root 调用方非本任务链边 ⇒ bind_dispatcher（登记 dispatcher 已死才
        改绑，守卫全在 authsvc：活号/oc 不可达/已占 sid/终态行/daemon 行
        一律不动），返回（可能改绑后的）任务行。非 root 牌零动作。"""
        if (role == "root" and row is not None
                and not self._is_chain_dispatcher(sid, row)):
            self.stack.auth.bind_dispatcher(role, sid, row)
            return self.stack.storage.get_task(row.id)
        return row

    def _is_chain_dispatcher(self, sid, row):
        """Req: F167 v2 Router.is_dispatcher 同口径：sid==登记
        dispatcher_sid，或现持牌血统含旧 dispatcher_sid（F16 dispatcher
        换号链边连续）。"""
        d = row.dispatcher_sid
        return (sid == d
                or (bool(d) and self.stack.auth.same_lineage(sid, d)))

    def _group_peer(self, sid, row):
        """Req: F258 同组持牌判定：sid 持同组他任务的 worker 牌或登记
        dispatcher 牌（_is_chain_dispatcher 同口径，含血统）；目标任务缺
        group 恒 False（A4：行为与现行一致）。"""
        g = row.group
        if not g:
            return False
        return any(
            t.id != row.id and t.group == g
            and (t.worker_sid == sid or self._is_chain_dispatcher(sid, t))
            for t in self.stack.storage.tasks_all())

    def _message_post(self, sid, role, params, row):
        stack = self.stack
        kind, body = params["kind"], params["body"]
        if params.get("repo") and kind != "staff_note":  # Req: F275 repo 字段
            raise ContractError(
                "invalid_argument", "repo 仅 kind=staff_note 消费",
                {"field": "repo"})
        if kind == "peer":  # F22 写面：无任务目标，作者＝调用者任务
            if role != "worker":
                raise ContractError("forbidden", "peer 留言仅 worker 牌可写")
            # Req: F173：回执形 {"id", "collision"}（撞车提醒不拒写）
            return {"message": stack.peer.post(sid, body)}
        if kind == "staff_note":  # Req: F275 staff 板写面：无任务目标，
            # 分区由显式 repo 参数给定（dispatcher 无单一作者任务可推导）
            if role == "worker":
                raise ContractError("forbidden",
                                    "staff_note 仅 staff（root/dispatcher）")
            repo = params.get("repo")
            if not repo:
                raise ContractError("invalid_argument", "staff_note 必带 repo",
                                    {"field": "repo"})
            return {"message": stack.staff_board.post(sid, repo, str(body))}
        tid = params.get("task")
        if tid is None:
            raise ContractError("invalid_argument", "缺字段: 'task'")
        if kind == "coord":  # Req: F275 dispatcher 横向协调：任务寻址→对方
            # dispatcher 直投（WAKE）。链边闸 F167 不适用——coord 本身即跨链
            # 通道；不做换号愈合（root 对他任务 coord 不得改绑其 dispatcher）
            if role == "worker":
                raise ContractError("forbidden",
                                    "coord 仅 staff（root/dispatcher）可发")
            to = row.dispatcher_sid
            if not to:
                raise ContractError("conflict",
                                    f"任务 {tid} 无收件人（未派发）")
            msg = stack.messaging.post(sid, to, tid, kind, str(body))
            return {"message": msg.id}
        if kind == "done":  # F7 入口：六拒同步应答，受理绿才落库并入门
            if row is None or row.worker_sid != sid:
                raise ContractError("invalid_argument",
                                    f"{sid}->{tid}: done 仅任务 worker")
            r = stack.gate.accept_done(tid, sid, str(body).strip())
            if r != "accepted":
                # ag-d03e0e done 拒收可见化：拒回＝同步报错（与「done 仅任务
                # worker」同档 invalid_argument/400——MCP 调用失败＋拒因原文），
                # 不再 200 result 成功形状；拒因落消息面由 gateverify._deny 持久化。
                raise ContractError("invalid_argument", str(r))
            stack.messaging.post(sid, row.dispatcher_sid, tid, "done",
                                 str(body))
            stack.enqueue(tid)  # 门体后台串行
            return {"result": "accepted"}
        row = self._heal_dispatcher(sid, role, row)  # F21 换号愈合（F260 判定上提共用）
        if (row.worker_sid != sid
                and not self._is_chain_dispatcher(sid, row)):
            # Req: F258 任务组跨链通知面：同组（双方均非空且相等）持牌成员
            # 跨链仅 note|question 放行，收件＝目标任务链边对侧（worker 牌来
            # 帖→该任务 dispatcher_sid；dispatcher 牌来帖→该任务 worker_sid；
            # worker 未派发照旧 conflict）。F174 no-op 归档与 F175 verify
            # 预检不在此路（kind 集外/申报不构成目标任务 no-op）；done/peer
            # 分流在前、answer/verify 落本拒——组内放宽零外溢（A3/A4）。
            if (kind not in ("note", "question")
                    or not self._group_peer(sid, row)):
                # Req: F167 链边授权（v2 Router._resolve NotChainEdge 恢复）：
                # 非 done/peer kind 限任务链边——worker 牌限本任务（up 边严格
                # 相等）、dispatcher 牌限归属链（含血统）；跨链 400 零落库零注入
                raise ContractError("invalid_argument", f"{sid}->{tid}: 非链边")
            to = (row.dispatcher_sid if role == "worker"
                  else row.worker_sid)
            if not to:
                raise ContractError("conflict",
                                    f"任务 {tid} 无收件人（worker 未派发）")
            msg = stack.messaging.post(sid, to, tid, kind, str(body))
            return {"message": msg.id}
        to = (row.dispatcher_sid if not self._is_chain_dispatcher(sid, row)
              else row.worker_sid)
        if not to:
            raise ContractError("conflict",
                                f"任务 {tid} 无收件人（worker 未派发）")
        # Req: F174 no-op 申报自动归档（worker 上行 question）：首行 no-op:
        # 前缀＋零提交（gate 既有 done 零提交锚判定）→ 申报原文落库不注入
        # （留案供翻案，pull 可补拉）＋程序化 cancel（reason=noop_confirmed:
        # 附首行摘要——级联/凭据作废/回收/通知走 cancel 既有全链，result
        # 通知实时达派发方；服务内部动作不经角色闸）；不满足照常规投递零变化。
        if kind == "question" and to == row.dispatcher_sid:
            hit, first = parse_noop(body)
            if (hit and row.deliverable == "out_of_band"
                    and row.worker_sid == sid):
                # Req: F306 只读任务 no-op 守卫：零提交是交付常态，申报不构成
                # 取消事实（账本 14 张 out_of_band 10 张被误归档实证）——不
                # 自动 cancel、不落 noop_confirmed；question 照常规投递派发方
                # ＋process 指引回 worker（改 post(kind=done, body=交付物引用)
                # 走 _close_out_of_band 收口）
                stack.messaging.post("agorad", sid, tid, "process",
                                     "只读任务（零提交是常态）不走 no-op 申报"
                                     "——请改 post(kind=done, body=交付物引用"
                                     "（结论、路径或链接）) 收口")
            elif hit and stack.gate.zero_commit(tid):
                # TOCTOU 收窄（评审 B 册）：zero_commit git 探针期间并发写者
                # （重派改绑/他方 cancel）可能已动行——破坏性动作前按新鲜行
                # 复验绑定与状态；失效即弃归档照常规投递
                fresh = stack.storage.get_task(tid)
                if (fresh.worker_sid == sid
                        and fresh.state not in ("merged", "closed",
                                                "cancelled")):
                    with stack.repo.uow():
                        msg, _ = stack.messaging.record(
                            ts_ms=stack.clock(), from_sid=sid, to_sid=to,
                            task_id=tid, kind="question", body=str(body))
                    # Req: F212 (F28) no-op 归档改走 stop_after_failed 同款
                    # 内部程序化 seam（v2 httpd._noop_archive 同构）：自动归档
                    # 是零提交服务动作，忙碌闸/角色闸语义均不适用——worker
                    # 申报时定义上 busy（updated>idle），公开 cancel 会误拒
                    # F174 归档；EV_CANCELLED 审计行显式补齐（公开 cancel
                    # 自带形，两代同构）
                    n = stack.tasks._cancel_one(
                        tid, sid, f"noop_confirmed:{first[:120]}")
                    with stack.repo.uow():
                        stack.storage.append_event(Event(
                            seq=0, ts_ms=stack.clock(), actor=sid,
                            event="cancelled", task=tid,
                            detail={"note": f"noop_confirmed cancelled={n}"}))
                    return {"message": msg.id, "auto_cancelled": True,
                            "reason": "noop_confirmed"}
        if kind == "verify" and to == row.dispatcher_sid:  # Req: F175 提案机械预检
            rejected = self._verify_precheck(sid, row, str(body))
            if rejected is not None:
                return rejected
        msg = stack.messaging.post(sid, to, tid, kind, str(body))
        return {"message": msg.id}

    def _verify_precheck(self, sid, row, body):
        """Req: F175 提案机械预检（F99 闸前移，两代同构——v2 落 httpd._post）：
        worker 上行 verify 提案在投递前过 F99 单一规则谓词（V3Stack 装配注入
        ——serverv3 禁 core import）——blocking 报因即①服务合成 verify_reject
        下行投 worker（from=agorad 服务标识非 dispatcher sid）②审计
        verify_precheck_reject③提案不投递 dispatcher④响应附 precheck_rejected
        回执（加键不破形状）。GLOBAL_STATE 仅告警不拒（F99 登记闸同口径）。"""
        stack = self.stack
        fn = stack.verify_hygiene
        if fn is None:
            return None
        reasons = [f for f in fn(body, row.project_dir) if f["blocking"]]
        if not reasons:
            return None
        note = "; ".join(f"{f['code']}: {f['fragment']}"
                         for f in reasons)[:200]
        text = ("verify 提案机械预检未过（F99 卫生闸前移）——提案未送达派发方：\n"
                + "\n".join(f"· {f['code']}: {f['fragment']} —— {f['hint']}"
                            for f in reasons)
                + "\n修正后重报")
        with stack.repo.uow():
            stack.storage.append_event(Event(
                seq=0, ts_ms=stack.clock(), actor=sid,
                event="verify_precheck_reject", task=row.id,
                detail={"note": note}))
        msg = stack.messaging.post("agorad", row.worker_sid, row.id,
                                   "verify_reject", text)
        return {"message": msg.id, "precheck_rejected": True,
                "reasons": reasons}

    def _board_detail(self, tid, row, tasks_map):
        """单任务明细（Req: F144＝v2 report.detail 全形状）：全字段行
        （adapter.task_row_detail）＋事件链＋done 正文＋v2 三态判读
        classification（终态 None/queued/stale_candidate/busy_round/fresh）
        ＋F116 lane 投影注入（内存态，v2 行内投影同款）。"""
        stack = self.stack
        lane = getattr(stack.gate, "lane_projection", lambda tid: None)
        proj = lane(tid)
        if proj is not None:  # F116 lane 投影（内存态，v2 行内投影同款）
            row = dataclasses.replace(
                row, gate=dataclasses.replace(row.gate, gate_resource=proj))
        done = [m for m in stack.storage.messages_all()
                if m.task_id == tid and m.kind == "done"]
        act = stack.env_activity(tid)
        out = {"task": task_row_detail(row),
               "events": event_dicts(
                   stack.storage.events_for_task(tid)),
               "done_body": (done[-1].body.decode("utf-8", "replace")
                             if done else None),
               "classification": detail_classification(
                   row, tasks_map, time.time(), act)}
        if act > 0.0:  # env 回收/缺失 walk 空→省略（v2 同口径）
            out["env_active_seconds_ago"] = int(time.time() - act)
        pub = getattr(stack.gitx, "publication", None)
        if pub is not None and row.state in ("merged", "closed"):
            try:  # 观测面尽力而为：refs 病/缺支省略字段不 500
                out["publication"] = pub(row.project_dir, row.target_branch)
            except Exception:
                pass
        return out

    # ---- legacy 内部面 ----

    def _task_nudge(self, sid, role, body):
        """F73 手动提示：root 任意任务；任务派发方限己任务链。"""
        tid = body.get("task")
        if not isinstance(tid, str):
            raise ContractError("invalid_argument", "缺字段: 'task'")
        row = self.stack.storage.get_task(tid)
        if row is None:
            raise ContractError("not_found", f"task {tid} 不存在")
        if role != "root" and row.dispatcher_sid != sid:
            raise ContractError("forbidden",
                                f"{sid}->{tid}: prompt 仅 root/任务派发方")
        if not row.worker_sid:
            return {"nudged": False, "reason": "no_worker"}
        if row.state in _FROZEN:  # Req: F295 终态闸（_task_alarm 同口径）
            return {"nudged": False, "reason": "not_active"}
        text = body.get("body")
        if text is None:
            text = ""
        if not isinstance(text, str):
            raise ContractError("invalid_argument", "prompt body 须为字符串")
        text = text.strip()
        if len(text) > 2000:
            raise ContractError("invalid_argument",
                                "prompt body 长度须≤2000 字符")
        ok = self.stack.health.nudge_worker(tid, text=text or None)
        self._audit(sid, "worker_nudge", tid,
                    f"mode={'custom' if text else 'default'} "
                    f"chars={len(text)} delivered={str(ok).lower()}")
        return {"nudged": True} if ok else {"nudged": False,
                                            "reason": "inject_failed"}

    def _task_alarm(self, sid, role, body):
        """F77 root-only 手动拍僵：直调 escalate＋nudge 两原语。"""
        tid = body.get("task")
        if not isinstance(tid, str):
            raise ContractError("invalid_argument", "缺字段: 'task'")
        row = self.stack.storage.get_task(tid)
        if row is None:
            raise ContractError("not_found", f"task {tid} 不存在")
        if role != "root":
            raise ContractError("forbidden", f"{sid}->{tid}: alarm 仅 root")
        if not row.worker_sid:
            return {"alarmed": False, "reason": "no_worker"}
        if row.state not in _ACTIVE:
            return {"alarmed": False, "reason": "not_active"}
        self.stack.health.escalate(KIND_STALLED, tid)
        ok = self.stack.health.nudge_worker(tid)
        self._audit(sid, "task_alarm", tid,
                    f"manual=1 delivered={str(ok).lower()}")
        return ({"alarmed": True} if ok
                else {"alarmed": False, "reason": "inject_failed"})

    def _root_rotate(self, sid, role):
        """F268 root 牌轮换（root-only）：rotate_root 旧牌即废、新牌只落
        root.token 文件（不进响应体）；root_rotated 事件行在 authsvc 落
        （Req: F295 actor＝操作者会话 sid，无头仍 "root"）。"""
        if role != "root":
            self._deny(sid, role, "root_rotate", None)
        self.stack.auth.rotate_root(actor=sid)
        return {"rotated": True}

    def _cred_revoke(self, sid, role, body):
        """F268 按 sid 吊销会话牌（root-only）：幂等（无牌 sid 回 False）；
        吊销与空撤均落 cred_revoked 审计行。sid 形态校验同 _check_name。"""
        if role != "root":
            self._deny(sid, role, "cred_revoke", None)
        target = body.get("sid")
        if not isinstance(target, str) or not target:
            raise ContractError("invalid_argument", "缺字段: 'sid'")
        AuthService._check_name(target)
        if target == ROOT_SID:  # daemon 身份钉死位（issue 同口径）——root 牌
            raise ContractError(  # 走 /root_rotate，吊销即根通道自锁
                "invalid_argument", "root 为 daemon 身份钉死位，轮换走"
                "/root_rotate", {"sid": target})
        ok = self.stack.auth.revoke_session(target)
        self._audit(sid, "cred_revoked", None,
                    f"sid={target} revoked={str(ok).lower()}")
        return {"revoked": ok}

    def _cred_for_sid(self, body):
        """F25 推改拉面（v2 httpd 平移）：sid＝在飞任务 worker 且牌活→
        {tid, env_dir, token}；携有效 root 牌改走签发/拉取面（每窗口独立
        派发牌，幂等回旧牌不重签防铸牌膨胀）；否则 404。回环单用户信任
        模型（v2 F27 等价性注释同口径）。Req: F428/R1：dsh/pi 原生形态
        env_dir 回宿主 env 目录（worker 会话 cwd 同源字串，shim 写闸
        比对域；ex-F184/F191 的 /work/task-env 容器挂载位随 docker 面
        退役）。"""
        stack = self.stack
        stack.auth.reload()  # 拉取面前先对账（本请求无 identify 先行）
        root = stack.auth.identify(self.headers.get("X-Agora-Token", ""))
        if root is not None and root[1] == "root":
            return self._cred_issue(root[0], str(body.get("sid") or ""))
        asker = str(body.get("sid") or "")
        hit = self._worker_hit(asker)
        tok = stack.auth.token_for(asker) if hit else None
        self._audit(asker or "?", "cred_pull", hit[0] if tok else None, None)
        if not tok:
            return self._json(404, {"error": "no cred for sid"})
        env_dir = hit[1].env_dir  # Req: F428/R1 原生形态回宿主 env_dir
        # （worker 会话 cwd 与回流 envDir 同源字串，shim 写闸比对域）
        return self._json(200, {"tid": hit[0], "env_dir": env_dir,
                                "token": tok})

    def _cred_issue(self, root_sid, asker):
        stack = self.stack
        if not asker:
            return self._json(404, {"error": "no cred for sid"})
        tok = stack.auth.token_for(asker)
        found = stack.auth.identify(tok) if tok else None
        if found is not None and (found[1] != "root" or asker == "root"):
            hit = self._worker_hit(asker)  # worker 在飞行随带 tid/env_dir
            self._audit(root_sid, "cred_pull", hit[0] if hit else None, None)
            ident = stack.auth.identify(tok)  # revoke 竞窗防 None
            if ident is None:
                return self._json(404, {"error": "no cred for sid"})
            env_dir = (hit[1].env_dir if hit else None)  # Req: F428/R1
            return self._json(200, {"tid": hit[0] if hit else None,
                                    "env_dir": env_dir,
                                    "token": tok, "role": ident[1]})
        new_tok, _ = stack.auth.issue(asker, "dispatcher")
        self._audit(root_sid, "cred_issue", None, f"dispatcher:{asker}")
        return self._json(200, {"token": new_tok, "role": "dispatcher"})

    def _worker_hit(self, asker):
        return next(((t.id, t) for t in self.stack.storage.tasks_all()
                     if t.worker_sid == asker and t.state in _PULL_STATES
                     and t.env_dir), None)

    def _gate_deny(self, body):
        """Req: F176 shim 拒绝审计上报面（v2 httpd 平移）：字段校验（类型/上限/
        控制符压平）→ event=gate_deny 审计行（标注 shim 上报源）；同 (sid,tool,
        reason) 30s 窗内丢弃（内存态节流挂 stack——ThreadingHTTPServer 加锁；
        gt-a18ef6 教训：追加禁 O(调用数) 无界）。回环单用户信任模型
        （/cred_for_sid 同口径）。"""
        flat = {}
        for k, cap in _GATE_DENY_CAPS:
            v = body.get(k, "")
            if not isinstance(v, str):
                return self._json(400, {"error": f"{k} 须为字符串"})
            flat[k] = v.translate(_GATE_DENY_CTRL)[:cap]
        ts = body.get("ts", 0)
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            return self._json(400, {"error": "ts 须为数字"})
        key = (flat["sid"], flat["tool"], flat["reason"])
        throttled = False
        with _GATE_DENY_LOCK:  # 审计与应答 I/O 在锁外（uow 自串行；stalled reader 不得占全局锁）
            seen = getattr(self.stack, "_gate_deny_seen", None)
            if seen is None:
                seen = self.stack._gate_deny_seen = {}
            now = time.time()
            if key in seen and now - seen[key] < _GATE_DENY_WINDOW_S:
                throttled = True
            else:
                seen[key] = now
                for k in [k for k, t in seen.items()  # 出账：只留窗内活跃键（有界）
                          if now - t >= _GATE_DENY_WINDOW_S]:
                    del seen[k]
        if throttled:
            return self._json(200, {"ok": True, "throttled": True})
        self._audit(flat["sid"] or "?", "gate_deny", None,
                    f"shim tool={flat['tool']} target={flat['target']} "
                    f"reason={flat['reason']} ts={ts}")
        return self._json(200, {"ok": True})

    def _approval_check(self, body):
        """Req: F225 危险工具门第二腿的服务查询面（legacy 根路由，/cred_for_sid、
        /gate_deny 同位：插件判定路径无可靠牌，回环单用户信任模型）。只读——
        shape 校验后径委 approvals.check（状态＋hash match 权威回放，幂等）。
        门只保「批的才执行」，不保「批了必执行」（漂移窗口为安全向残差）。"""
        aid = body.get("approval")
        task = body.get("task")
        spec = body.get("spec")
        if (not isinstance(aid, str) or not aid
                or not isinstance(task, str) or not task):
            return self._json(400, {"error": "approval/task 须为非空字符串"})
        if not isinstance(spec, dict):
            return self._json(400, {"error": "spec 须为对象 {tool,input}"})
        try:
            return self._json(200, self.stack.approvals.check(aid, task, spec))
        except ContractError as e:
            status, payload = error_response(e, transport="http")
            return self._json(status, payload)

    def _approval_execute(self, body):
        """ag-1488c5 代执行写回面（approval_check 同位：legacy 根路由无鉴权
        回环信任模型）：批准方（dispatcher/root/主会话）携引用代执行危险动作
        时插件 fire-and-forget 上报——服务侧 pending→executed 闭环＋outcome
        消息回流登记方（与 approval-ask 通知派发方通道对称）。task 可缺
        （主会话无凭据绑定——服务侧以 approval 行自绑）；在案则校验绑定。"""
        aid = body.get("approval")
        task = body.get("task")
        sid = body.get("sid")
        spec = body.get("spec")
        if (not isinstance(aid, str) or not aid
                or not isinstance(sid, str) or not sid or not sid.isprintable()
                or len(sid) > 200):
            return self._json(400, {"error": "approval/sid 须为非空可打印字符串"})
        if task is not None and (not isinstance(task, str) or not task):
            return self._json(400, {"error": "task 须为非空字符串或缺席"})
        if not isinstance(spec, dict):
            return self._json(400, {"error": "spec 须为对象 {tool,input}"})
        try:
            return self._json(200, self.stack.approvals.execute(
                sid, aid, task, spec))
        except ContractError as e:
            status, payload = error_response(e, transport="http")
            return self._json(status, payload)

    def _audit(self, actor, event, task, note):
        try:
            with self.stack.repo.uow():
                self.stack.repo.append_event(Event(
                    seq=0, ts_ms=self.stack.clock(), actor=actor,
                    event=event, task=task,
                    detail={"note": note} if note else None))
        except Exception:
            pass  # 审计尽力而为（F54 口径）

    def _deny(self, sid, role, tool, tid):
        """越权 403（两面共用；审计行同形）。"""
        with self.stack.repo.uow():
            self.stack.repo.append_event(Event(
                seq=0, ts_ms=self.stack.clock(), actor=sid,
                event="auth_denied", task=tid,
                detail={"tool": tool, "note": f"role={role}"}))
        raise ContractError("forbidden", f"{tool} 拒绝（role={role}）")

    def _wiki_rel(self, rel):
        """规范化后的 (绝对落点, wiki 内相对路径)：越根（含绝对路径覆盖/
        符号链接逃逸）→ ContractError invalid_argument（两面同档 400，不落
        500）；write 面不要求已存在（新建页合法，v2 同款）。"""
        root = (Path(self.stack.home) / "wiki").resolve()
        p = (root / rel).resolve()
        try:
            inner = p.relative_to(root)
        except ValueError:
            raise ContractError("invalid_argument",
                                f"越出 wiki 根: {rel}") from None
        return p, inner

    def _view_html(self, sid):
        """GET /view 最小页（v2 view_html 同构，数据经 adapter）。"""
        esc = lambda v: html.escape(str(v))
        tasks_map = {t.id: t for t in self.stack.storage.tasks_all()}
        board = board_default(tasks_map, sid)
        parts = ["<html><body><h1>agora board</h1>"]
        for name, tids in board["buckets"].items():
            parts.append(f"<h2>{esc(name)} {len(tids)}</h2><ul>")
            parts.extend(f"<li>{esc(i)}</li>" for i in tids)
            parts.append("</ul>")
        parts.append("<h2>链</h2><ul>")
        for tid in board["forest"]:
            t = tasks_map.get(tid)
            parts.append(f"<li>{esc(tid)}: {esc(t.state if t else '?')} "
                         f"{esc(t.dispatcher_sid if t else '')}→"
                         f"{esc(t.worker_sid if t else '')} "
                         f"{esc(t.title if t else '')}</li>")
        parts.append("</ul></body></html>")
        return "".join(parts)

    # ---- 应答 ----

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, text):
        body = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# ---- v3 路由表（声明化②，ag-74050d）：动作名→(pre_row, 处理器) 单点表——
# 分发循环只认本表，键集恰＝CATALOG−{sleep}（sleep 壳层本地，_face_v3 显式
# 排除）；闭合断言 tests/test_v3_api_closure.py。pre_row＝建任务先于公共
# 前置（行提取/愈合/鉴权/活性/开工迁移），唯一特例。
_TOOL_HANDLERS = {
    "task_create": (True, _V3Handler._do_task_create),
    "task_dispatch": (False, _V3Handler._do_task_dispatch),
    "task_update": (False, _V3Handler._do_task_update),
    "task_cancel": (False, _V3Handler._do_task_cancel),
    "task_deliver": (False, _V3Handler._do_task_deliver),
    "task_reverify": (False, _V3Handler._do_task_reverify),
    "task_wait": (False, _V3Handler._do_task_wait),
    "timer_create": (False, _V3Handler._do_timer_create),
    "timer_cancel": (False, _V3Handler._do_timer_cancel),
    "approval_request": (False, _V3Handler._do_approval_request),
    "approval_reply": (False, _V3Handler._do_approval_reply),
    "message_post": (False, _V3Handler._do_message_post),
    "message_pull": (False, _V3Handler._do_message_pull),
    "board": (False, _V3Handler._do_board),
    "marks": (False, _V3Handler._do_marks),
    "doctor": (False, _V3Handler._do_doctor),
    "staff_board": (False, _V3Handler._do_staff_board),
    "repo_board": (False, _V3Handler._do_repo_board),
    "wiki_read": (False, _V3Handler._do_wiki_read),
    "wiki_write": (False, _V3Handler._do_wiki_write),
    "enforce": (False, _V3Handler._do_enforce),
}


def _with_lane(stack, tasks_map):
    """Req: F144 full_view 行内 F116 lane 投影注入（白名单键集不变——
    gate_resource 本就在白名单，v3 此前无源）。"""
    lane = getattr(stack.gate, "lane_projection", lambda tid: None)
    out = {}
    for tid, t in tasks_map.items():
        proj = lane(tid)
        out[tid] = (dataclasses.replace(
            t, gate=dataclasses.replace(t.gate, gate_resource=proj))
            if proj is not None else t)
    return out


def _write_service_json(stack, port):
    path = Path(stack.home) / ".agora" / "service.json"
    data = json.dumps({
        "pid": os.getpid(), "port": port, "started": time.time(),
        "version": _VERSION, "oc_version": stack.oc_version(),
        "api_version": API_VERSION,  # 断言5：旧字段保留＋双版本
        "storage_version": 3,
        "backend": stack.backend},  # Req: F158 部署面后端投影（sqlite|git）
        ensure_ascii=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(data + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def make_server_v3(stack, port=0):
    """ThreadingHTTPServer（读不阻塞；写经 compose §4 全局写锁串行）＋
    service.json（api_version=3/storage_version=3＋v2 旧字段保留）。"""
    class Handler(_V3Handler):
        pass
    Handler.stack = stack
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    _write_service_json(stack, server.server_address[1])
    return server


def lifecycle_log(home, event):
    """agorad 生命周期只追加记录（ag-2c7555）：append-only 永不截断；
    OSError 静默（盘满/权限不拦启动/关停）；SIGKILL 无 dead 行属预期。"""
    ts = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    try:
        path = Path(home) / ".agora" / "lifecycle.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{ts} | pid={os.getpid()} | {event}\n")
    except OSError: pass


def serve_forever_v3(stack, port=0, health_interval=300, timer_interval=30):
    """进程主循环（装配起点；测试直用 make_server_v3 自驱）。"""
    stack.start()  # 幂等：root bootstrap/清扫恢复/done 重排＋gate 线程
    server = make_server_v3(stack, port)
    stack.start_health_thread(health_interval)
    stack.start_timer_thread(timer_interval)  # Req: F145 timer 级扫描
    print(f"agorad-v3 ready port={server.server_address[1]} api=3",
          flush=True)
    try:
        lifecycle_log(stack.home, f"port={server.server_address[1]} | started")
        server.serve_forever()
        lifecycle_log(stack.home, "dead reason=exit")  # 正常返回（信号路径由 main 信号处理器记因，防双写）
    finally:
        server.server_close()
        stack.close()
    return 0
