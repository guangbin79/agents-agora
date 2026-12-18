"""agorad.client_v4 — v4 纯 stdlib 客户端与读模型组合（Req: F381）。

零 agorad import（含 agorad.main）：home 指针链本地几行复刻
（AGORA_HOME env > ~/.agora-home 首行 > ~/.agents-agora-plaza），
main.resolve_home 漂移由夹具钉住。discover 读真 F380 工件（service.json
恰七键且 backend=="v4"／root.json 恰五键 descriptor，零 v3 root.token
回退，token 取 home 相对 token_file）；call 发 canonical envelope
{request_id,operation_id,params}（op 缺省回退 request_id），恒 Bearer、
session_id 非 None 才发 X-Agora-Session-Id，HTTPError 解析为失败信封
（ClientV4Error 保留 code/message/details/meta.request_id，异常文本零
token；body 非对象信封/错误体读断降级占位 http-<status>——Req: F397）；
all_pages 仅字符串 page token（重复 raise／None 终止；message.list int
token 在 len(rest)>limit 时多页，禁进 all_pages——L1 立据更正）；
board 恰一次 task.list(view=board)
原样返回；briefing/doctor 镜像 application/read_model.py 的
Briefing.compose/Doctor.compose 键集与 (-age_seconds,id) 排序，classification
/age 直取 server 行，零 owner/busy/classification/state-transition 逻辑。
"""
import http.client
import json
import os
import secrets
import urllib.error
import urllib.request
from pathlib import Path

__all__ = ["ClientV4", "ClientV4Error", "discover"]

# F380 工件形状闸：service.json 恰七键、root.json 恰五键（serverv4 单源）
_SERVICE_KEYS = {"backend", "api_version", "url", "port", "pid", "version",
                 "started_at_ms"}
_ROOT_KEYS = {"version", "principal_id", "session_id", "role", "token_file"}


class ClientV4Error(Exception):
    """v4 失败信封投影＋连接面收口（status=None/code="unreachable"）：
    code/message/details/request_id 保留——异常文本恒 message（token 只在
    Authorization 头，永不入异常文本）。"""

    def __init__(self, status, code, message, details, request_id):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.request_id = request_id


def _resolve_home(home):
    """显式覆写 > AGORA_HOME env > ~/.agora-home 首行 > 缺省
    ~/.agents-agora-plaza（main.resolve_home 本地几行复刻，零 agorad
    import——漂移由指针链夹具钉住）。"""
    if home is not None:
        return os.fspath(home)
    env = os.environ.get("AGORA_HOME")
    if env:
        return env
    pointer = Path.home() / ".agora-home"
    try:
        first = pointer.read_text(encoding="utf-8").split("\n", 1)[0].strip()
    except (OSError, ValueError):  # 缺文件/坏字节＝无指针
        first = None
    return first or str(Path.home() / ".agents-agora-plaza")


def _gated_json(path, keys, what):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"{what} 缺失（v4 服务未启动或 home 指错）: {path}"
                         ) from None
    except (OSError, ValueError) as e:
        raise ValueError(f"{what} 不可读或坏 JSON: {path}（{e}）") from None
    if not isinstance(raw, dict) or set(raw) != keys:
        raise ValueError(f"{what} 形状非法（v3 形状或损坏——v4 须恰 "
                         f"{len(keys)} 键 {sorted(keys)}）: {path}")
    return raw


def _safe_rel(path):
    """home 相对路径闸（F321 _safe_rel 本地复刻）：非空 str、禁绝对路径
    /..段/空段/反斜杠——client 侧无白名单推导面，取同款禁用段硬闸。"""
    if (not isinstance(path, str) or not path
            or os.path.isabs(path) or "\\" in path):
        raise ValueError(f"路径须为 home 相对（禁绝对/反斜杠）: {path!r}")
    if any(p in ("", ".", "..") for p in path.split("/")):
        raise ValueError(f"路径段含禁用段（禁 .、..、空段）: {path!r}")
    return path


def discover(home=None):
    """读真 F380 工件：service.json 恰七键且 backend=="v4"（v3 形状即抛并
    点名文件）；root.json 恰五键 descriptor，token 取 home 相对
    root["token_file"]（无 .agora/ 前缀假设；F321 同款禁用段闸），零 v3
    root.token 回退。返回 {base_url,token,session_id}。"""
    root_dir = Path(_resolve_home(home))
    service_path = root_dir / ".agora" / "service.json"
    service = _gated_json(service_path, _SERVICE_KEYS, "service.json")
    if service["backend"] != "v4":
        raise ValueError(f'service.json backend 非 "v4"（v3 服务禁连）: '
                         f"{service_path}")
    descriptor = _gated_json(root_dir / ".agora" / "root.json", _ROOT_KEYS,
                             "root.json")
    try:  # 值语义闸：绝对/..段可把任意本地文件内容变外发凭据（评审环 C1）
        token_file = _safe_rel(descriptor["token_file"])
    except ValueError as e:
        raise ValueError(f"root.json token_file 非法（{e}）: "
                         f"{root_dir / '.agora' / 'root.json'}") from None
    token_path = root_dir / token_file
    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError as e:
        raise ValueError(f"credential token 文件不可读: {token_path}"
                         f"（root.json token_file={token_file!r}；{e}）"
                         ) from None
    # strip 后空/残内嵌换行 fail-closed：换行使 Bearer 头病态、token 整串
    # 入 http.client 异常文本（评审环 R1 C2＋R2 C1；token_urlsafe 无空白
    # 零语义漂移）
    if not token or "\n" in token or "\r" in token:
        raise ValueError(f"credential token 文件空白病（空/内嵌换行）: "
                         f"{token_path}")
    url = service["url"]
    if not isinstance(url, str) or not url:
        raise ValueError(f"service.json url 非法: {service_path}")
    return {"base_url": url, "token": token,
            "session_id": descriptor["session_id"]}


class ClientV4:
    """v4 客户端（discover 结果持有者）：call/all_pages/board/briefing/
    doctor——纯投影组合，零业务逻辑。"""

    def __init__(self, base_url, token, session_id=None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.session_id = session_id

    def call(self, resource, action, params=None, *, operation_id=None,
             request_id=None, token=None, session_id=None):
        """canonical envelope {request_id,operation_id,params}（op 缺省回退
        request_id——mutation 必带）；urlopen timeout=30；恒 Bearer，
        session_id 非 None 才发 X-Agora-Session-Id；返回完整 result/meta
        信封；HTTPError 解析 body 为失败信封抛 ClientV4Error（body 非对象
        信封/错误体读断降级占位 http-<status>——HTTP 状态已知不入
        unreachable，Req: F397）；其余 OSError＋HTTPException（URLError
        /超时/成功路径读断含 IncompleteRead）收口 code="unreachable"。"""
        rid = request_id or "rq-" + secrets.token_hex(8)
        body = json.dumps({"request_id": rid,
                           "operation_id": operation_id or rid,
                           "params": {} if params is None else params}
                          ).encode("utf-8")
        headers = {"Content-Type": "application/json",
                   "Authorization": "Bearer "
                                    + (token if token is not None
                                       else self.token)}
        sid = session_id if session_id is not None else self.session_id
        if sid is not None:
            headers["X-Agora-Session-Id"] = sid
        req = urllib.request.Request(
            f"{self.base_url}/api/v4/{resource}/{action}", data=body,
            headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:  # 失败信封投影；body 非对象信封（代理 HTML/JSON 数组标量
                raw = json.loads(e.read().decode("utf-8"))  # /error 非字典）
                if not isinstance(raw, dict):  # 一律降级占位（评审环 A-F1）
                    raw = {}
                err, meta = raw.get("error"), raw.get("meta")
                if not isinstance(err, dict):
                    err = {}
                if not isinstance(meta, dict):
                    meta = {}
            except (ValueError, OSError, http.client.HTTPException):
                # 错误体读断（IncompleteRead）同口径降级占位（Req: F397
                # M1）——HTTP 状态已知，不归 unreachable
                err, meta = {}, {}
            raise ClientV4Error(
                status=e.code, code=err.get("code") or f"http-{e.code}",
                message=err.get("message") or str(e.reason),
                details=err.get("details"),
                request_id=meta.get("request_id")) from None
        except (OSError, http.client.HTTPException) as e:  # 连接面＋读断
            raise ClientV4Error(  #（HTTPError 已先行捕获；评审环 B-F1/R2-F1）
                status=None, code="unreachable", message=str(e),
                details=None, request_id=None) from None

    def all_pages(self, resource, action, params=None):
        """逐页收拢 items（keyset 分页）：仅字符串 page token——重复即
        raise（环守卫）、非 str 即 raise（message.list int token 在
        len(rest)>limit 时返回多页 int sequence token，禁 all_pages）、
        next_page_token is None 止。"""
        items, seen, token = [], set(), None
        query = dict(params or {})
        while True:
            if token is not None:
                query["page_token"] = token
            page = self.call(resource, action, query)["result"]
            items.extend(page["items"])
            token = page.get("next_page_token")
            if token is None:
                return items
            if not isinstance(token, str):
                raise ValueError(  # noqa: TRY004 ——分页协议违规，非类型参数错
                    f"{resource}.{action} next_page_token 非 str"
                    f"（int token 多页面动作（如 message.list），禁"
                    f" all_pages）: {token!r}")
            if token in seen:
                raise ValueError(f"{resource}.{action} 重复 page_token"
                                 f"（分页环）: {token!r}")
            seen.add(token)

    def board(self):
        """恰一次 task.list(view=board)，原样返回
        {items,next_page_token,summary}——禁合并页、禁重算 summary。"""
        return self.call("task", "list", {"view": "board"})["result"]

    def briefing(self):
        """镜像 read_model.Briefing.compose 键集：tasks 逐页收齐（禁静默
        截断，Req: F440——首屏不是对等，在飞/处置不算首页账；doctor 同
        款），plans/messages/system 直取首屏，零其余客户端加工。"""
        return {"tasks": {"items": self.all_pages("task", "list",
                                                  {"limit": 50}),
                          "next_page_token": None},
                "plans": self.call("plan", "list", {})["result"],
                "messages": self.call("message", "list", {})["result"],
                "system": self.call("system", "status", {})["result"]}

    def doctor(self):
        """镜像 read_model.Doctor.compose 键集与 (-age_seconds,id) 排序：
        diagnostic task list＋overdue timer list 经 all_pages 收齐（禁静默
        截断），classification/age 直取 server 行。"""
        items = self.all_pages("task", "list", {"view": "diagnostic"})
        ranked = sorted(items, key=lambda i: (-i["age_seconds"], i["id"]))
        return {"classification": {i["id"]: i["classification"]
                                   for i in items},
                "age_rank": [[i["id"], i["age_seconds"]] for i in ranked],
                "timers_overdue": self.all_pages("timer", "list",
                                                 {"overdue": True}),
                "system": self.call("system", "status", {})["result"]}
