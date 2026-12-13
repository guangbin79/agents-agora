"""agorad.api.catalog — API v4 动作目录（Req: F313）。

frozen ActionSpec＋去重注册；document 携 api_version=4、单调 catalog_version、
内容 SHA-256 与 resource.action 排序动作表。render_identity_markdown
（Req: F324）＝身份面文档渲染器（仅 credential/session/system），
render_task_markdown（Req: F332）＝task 面渲染器（仅 task），
render_message_markdown（Req: F337）＝mailbox 面渲染器（仅 message），
render_workflow_markdown（Req: F343）＝workflow 面渲染器（仅 workflow）：
动作表/参数/schema/roles/scope/versioned＋ERROR_HTTP/ERROR_MCP 节由
catalog_document 单源生成；版本/hash 按资源子集重导（分流文档在全目录
下逐字节稳定）。
"""
import hashlib
import json
from dataclasses import dataclass, field

from agorad.api.errors import ERROR_HTTP, ERROR_MCP, ApiError

API_VERSION = 4
_IDENTITY_RESOURCES = ("credential", "session", "system")  # F332 文档分流
_TASK_RESOURCES = ("task",)
_MESSAGE_RESOURCES = ("message",)  # F337 文档分流
_WORKFLOW_RESOURCES = ("workflow",)  # F343 文档分流


@dataclass(frozen=True)
class ActionSpec:
    """动作登记：dict 默认经 default_factory 防实例共享。"""

    resource: str
    action: str
    entry: str
    mutation: bool
    telemetry: bool = False
    roles: tuple = ()
    scope: str = "global"
    request_schema: dict = field(default_factory=dict)
    response_schema: dict = field(default_factory=dict)
    versioned: bool = False
    errors: tuple = ()


class ApiCatalog:
    """进程内动作注册表：重复 resource/action 拒绝（conflict）。"""

    def __init__(self):
        self._actions = {}
        self._version = 0

    def register(self, spec: ActionSpec) -> None:
        key = (spec.resource, spec.action)
        if key in self._actions:
            raise ApiError(code="conflict",
                           message=f"动作已注册: {spec.resource}.{spec.action}")
        self._actions[key] = spec
        self._version += 1

    def catalog_document(self) -> dict:
        actions = [self._project(spec)
                   for _, spec in sorted(self._actions.items())]
        return {"api_version": API_VERSION, "catalog_version": self._version,
                "content_hash": _hash_actions(actions), "actions": actions}

    @staticmethod
    def _project(spec: ActionSpec) -> dict:
        return {"resource": spec.resource, "action": spec.action,
                "entry": spec.entry, "mutation": spec.mutation,
                "telemetry": spec.telemetry, "roles": list(spec.roles),
                "scope": spec.scope, "request_schema": spec.request_schema,
                "response_schema": spec.response_schema,
                "versioned": spec.versioned, "errors": list(spec.errors)}


def _hash_actions(actions):
    return hashlib.sha256(json.dumps(
        actions, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode("utf-8")).hexdigest()


def _subset_document(doc, resources):
    """资源子集投影（Req: F332 文档分流）：动作表按资源过滤，version/hash
    按子集重导（注册即 +1，子集内单调）——同一子集在全目录下逐字节稳定。"""
    actions = [a for a in doc.get("actions", [])
               if a.get("resource") in resources]
    return {"api_version": doc.get("api_version", API_VERSION),
            "catalog_version": len(actions),
            "content_hash": _hash_actions(actions), "actions": actions}


def _type_str(v):
    t = v.get("type", "string")
    return t if isinstance(t, str) else "|".join(t)


def _version_section(doc):
    return [
        "## 版本",
        "",
        f"- api_version: {doc['api_version']}"
        f"；catalog_version: {doc['catalog_version']}"
        "（每次注册 +1，单调）",
        f"- content_hash: {doc['content_hash']}",
    ]


_ENVELOPE = [
    "## 信封（静态规范）",
    "",
    '- 请求 `{"request_id": str, "operation_id": str?, "params": object}`：request_id 必填且任何后续成功/失败信封 meta 原样回显（解析成功后永不丢失）；mutation=True 动作必带 operation_id。',
    '- 成功 `{"ok": true, "result", "meta": {"request_id", "replayed"}}`；失败 `{"ok": false, "error": {"code", "message", "details"}, "meta": {...}}`——code 取自下方错误映射表。',
]


def _action_table(catalog_document):
    lines = [
        "## 动作表",
        "",
        "| 动作 | roles | scope | entry | mutation | telemetry | versioned | 必填参数 | 参数 schema |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for a in catalog_document.get("actions", []):
        schema = a.get("request_schema") or {}
        required = list(schema.get("required", ()))
        props = schema.get("properties", {})
        req = "；".join(f"{k}:{_type_str(props[k])}（必填）" for k in required)
        opt = "；".join(f"{k}:{_type_str(v)}（可选）" for k, v in props.items()
                        if k not in required)
        schema = "；".join(x for x in (req, opt) if x) or "（无参数）"
        lines.append(
            f"| {a['resource']}.{a['action']} | {', '.join(a['roles'])} "
            f"| {a['scope']} | {a['entry']} | {a['mutation']}"
            f"（{'operation_id 必填' if a['mutation'] else '可省'}） "
            f"| {a['telemetry']} | {a['versioned']} | "
            f"{', '.join(required) or '（无）'} | {schema} |")
    return lines


def _error_section():
    lines = [
        "## 错误映射（ERROR_HTTP / ERROR_MCP 单源；timeout/unavailable 不入"
        " ERROR_MCP——MCP 壳按传输层故障统一映射 -32000，HTTP 侧 408/503）",
        "",
        "| code | http | mcp |",
        "| --- | --- | --- |",
    ]
    lines += [f"| {code} | {status} | {ERROR_MCP.get(code, '-32000（MCP 壳）')} |"
              for code, status in ERROR_HTTP.items()]
    return lines


def render_identity_markdown(catalog_document: dict) -> str:
    """身份面文档渲染器（Req: F324/F332）：仅 credential/session/system
    资源（子集投影）；版本头、动作表与 ERROR_HTTP/MCP 节由 catalog_document
    单源生成；「信封」与「pointer/token 生命周期」为静态规范段（不谎称
    目录生成）。输入形同 catalog_document()，输出可 diff。"""
    doc = _subset_document(catalog_document, _IDENTITY_RESOURCES)
    lines = [
        "# Agora API v4 身份面（生成文档）",
        "",
        "> 由 `agorad.api.catalog.render_identity_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「pointer/token 生命周期」为静态规范段（非目录生成）。",
        "",
    ]
    lines += _version_section(doc) + [""] + _ENVELOPE + [""]
    lines += _action_table(doc) + [""] + _error_section()
    lines += [
        "",
        "## pointer/token 生命周期（静态规范）",
        "",
        "- 签发（credential.issue/内部 create_worker_identity）在 home 的 `s<token_sha256[:16]>` 摘要目录写 `credential.json`（pointer）与 `credential.token`（token 明文，0600）；pointer 一次性消费。",
        "- session.bind 持 pointer 先做摘要对账（无 live credential 或摘要不符一律 state_conflict 且指针保留，可重试），提交后 consume（删指针、token 文件保留）；重放零文件读；换绑经探活闸（目标 session 须 alive、旧号须不 alive），同事务删旧 credential（旧 token 即刻失效）；消费失败不回滚（pointer_consumed=False，重放安全）。",
        "- revoke/rotate_root 撤销 credential 并清理 secret 目录；rotate 只换签发者本人，其他 root 不受影响。token 明文只存在于 token 文件：任何 HTTP/MCP 响应与 journal blob 零 token 明文、零摘要键。",
    ]
    return "\n".join(lines) + "\n"


_TASK_STATES = """- 状态机：todo→dispatched→running→done→verify_failed/reopened/blocked→merged→closed，cancelled 终态无出边；task.start 仅派任 worker，自 dispatched/verify_failed/reopened 起步（running 同目标幂等零副作用），其余起始态 409 state_conflict。
- task.cancel：root/owner；worker 忙须 force=true 破闸；done 且验证门内置 cancel_state=queued（排队直构不迁移状态）；merged/closed 恒拒（409）；已 cancelled 重复取消幂等 200 不增版。
- 可见性（owner 语义）：root 全量；dispatcher own＋parent/after 后代闭包；worker assignee=self 或直接 owner；越权 403，任务/版本缺席 404。
- 嵌套创建（worker）：正例恰 goal＋execution.parent_task_id＋verify.cmd——model/project_dir/harness/group/delivery 与 verify.review_cmd/verify_base_exempt 自父任务继承，显式覆盖一律 403；staff（root/dispatcher）可用 goal/title/execution/verify/delivery/group 全键。
- task.update 乐观锁：expected_version 漂移 409 version_conflict；worker 仅 todo 态 title/goal（verify 整键等权限面恒 403）；终态与恒不可变字段（id/owner/created_at_ms 等）拒改。
- after：至多 1 前驱；前驱缺失 404 not_found；自身直指或沿链成环 409 state_conflict；仅作依赖/可见闭包语义，非森林边。
- history/diff 只读快照面：无需 operation_id、零版本写入；history＝真实版本族（cursor/limit 1..50 分页＋next_page_token），diff＝两快照 canonical JSON unified diff；响应一律递归脱敏（零 token 明文）。
- dispatch 不入 HTTP/MCP 面：task 派发仅服务层 assign_for_dispatch（本目录无 task.dispatch 路由，start 前置由门内流程完成）。"""


def render_task_markdown(catalog_document: dict) -> str:
    """task 面文档渲染器（Req: F332）：仅 task 资源（子集投影）；版本头、
    动作表与错误映射节由 catalog_document 单源生成；「信封」「task 状态
    与 after」为静态规范段。输入形同 catalog_document()，输出可 diff。"""
    doc = _subset_document(catalog_document, _TASK_RESOURCES)
    lines = [
        "# Agora API v4 task 面（生成文档）",
        "",
        "> 由 `agorad.api.catalog.render_task_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「task 状态与 after」为静态规范段（非目录生成）。",
        "",
    ]
    lines += _version_section(doc) + [""] + _ENVELOPE + [""]
    lines += _action_table(doc) + [""] + _error_section()
    lines += ["", "## task 状态与 after（静态规范）", ""] + \
        _TASK_STATES.splitlines()
    return "\n".join(lines) + "\n"


_MESSAGE_SEMANTICS = """- 通道 ACL（create 写面）：task＝链边 owner/assignee 互发＋root 任意任务＋同 group 跨链仅 note/question；direct＝root/dispatcher 互发（携 task_id 须绑 task.owner）；peer＝worker 同仓广播（repo 由在任 assignee 任务推导，同仓共享读）；staff＝root/dispatcher 显式 repo 广播；system channel 与系统 kind 用户一律 403 unauthorized（伪造拒绝）。
- 通道×kind：task＝note/question/answer；direct＝note/question/answer/coord；peer/staff＝note。body 上限 task/direct 2000、peer/staff 500；tag 限 claim/fail/fact。
- 读面 scope（get/list）：root 全量；dispatcher 任务 own＋parent/after 后代闭包＋direct to/from self＋staff；worker 任务 assignee/直接 own＋direct to/from self＋同仓 peer；scope 外不返回——message.get 缺席或 foreign 一律 HTTP 200＋ok=true、result=null（不是 404，不漏存在性）。
- pull/ack 游标：pull＝个人 inbox 只读投影（task/direct/system to=self 且 sequence>last_ack_sequence 升序，limit 1..50，peer/staff 不入，零写零 operation）；cursor 按 principal 键而非 session——换 session/rebind/进程重启游标保持；ack＝单调游标 CAS（expected_cursor_version 漂移 409 version_conflict、未来号/跳号空洞 400 invalid_argument、同 operation 重放幂等）；响应丢失重拉一致（duplicate_possible）。
- 保留策略：仅 peer/staff 过期——created_at_ms<now-30 天或每 (repo, channel) 超最新 200 条淘汰，以 expired_at_ms 墓碑写独立对象族（原文零改写，task/direct/system 永不过期）；维护仅服务层不入 HTTP/MCP 面，get/list 过期过滤在 application 层，二次维护零新增墓碑。"""


def render_message_markdown(catalog_document: dict) -> str:
    """mailbox 面文档渲染器（Req: F337）：仅 message 资源（子集投影）；
    版本头、动作表与错误映射节由 catalog_document 单源生成；「信封」
    「message 通道与游标语义」为静态规范段（通道 ACL/pull-ack 游标/
    保留策略/get 缺席 foreign→ok=true result=null）。输入形同
    catalog_document()，输出可 diff。"""
    doc = _subset_document(catalog_document, _MESSAGE_RESOURCES)
    lines = [
        "# Agora API v4 mailbox 面（生成文档）",
        "",
        "> 由 `agorad.api.catalog.render_message_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「message 通道与游标语义」为静态规范段（非目录生成）。",
        "",
    ]
    lines += _version_section(doc) + [""] + _ENVELOPE + [""]
    lines += _action_table(doc) + [""] + _error_section()
    lines += ["", "## message 通道与游标语义（静态规范）", ""] + \
        _MESSAGE_SEMANTICS.splitlines()
    return "\n".join(lines) + "\n"


_WORKFLOW_SEMANTICS = """- run 字段（store 最新版本快照，get/list 直读十字段全量）：id（wr-<hex>）、name（六工作流词汇 dispatch/response/completion/recovery/approval/timer）、workflow_version（创建时钉版）、version（store 全版本族号）、state（六态）、step、attempt、task_id、created_at_ms、updated_at_ms；run 记录无 token/credential 字段。
- run 状态机：pending→running、running↔waiting、running/waiting→succeeded/failed/cancelled；终态（succeeded/failed/cancelled）无出边，非法迁移 state_conflict（写入面不入本目录，由门内 workflow 服务层驱动）。
- 钉版规则：new_run 钉当时 active (name, version) 持久化 workflow_version；resume/step 恒按 pinned workflow_version 取 factory（不取最新版）——旧 run 恒旧版 factory，新版发布与重启不漂移；retirement_safe 仅当该 (name, workflow_version) 全 run 终态（无 run vacuous true）。
- effect/outbox 边界：Effect（action/params/due_at_ms/audit/outbox）与 EffectPlan 不入 run 记录，仅随 plan/operation result 存续——get/list 永不返回 plan/effect_result；execute 由宿主幂等执行（崩溃重试重调），finish 独立 UoW 推进 run（state/step/attempt+1/version+1）；效果逐 effect 独立 operation 记账（execute 前 replay 探针，已完成零重执行）。
- 失败状态：RecoverableEffectError——run 保持 waiting、finish 不落，同键重试只执行未完成效果；UnrecoverableEffectError——dispatch_fail/recovery_fail operation 一次收口 run failed（终态），dispatch 收口另经合法迁移 task dispatched→blocked；error 只入 operation payload，不入 run 记录。
- scope（run 可见性＝task 可见性，owner 语义）：root 全量；dispatcher own＋parent/after 后代闭包；worker task assignee=self 或直接 own；task 缺席 fail-closed 不可见。scope 外不返回——get 缺席/foreign 一律 HTTP 200＋ok=true、result=null（不是 404，不漏存在性），list 空集。
- 分页与只读面：list limit 1..50（缺省 20），page_token＝本页末 run id（keyset），next_page_token＝仍有余页时本页末 run id、否则 None，items 按 run id 升序、每 run 仅最新版本一条；mutation=False、无需 operation_id、零版本写入零 operation；派发/恢复/取消等写面不入 HTTP/MCP 目录（DispatchWorkflow/RecoveryWorkflow 由门内流程驱动）。"""


def render_workflow_markdown(catalog_document: dict) -> str:
    """workflow 面文档渲染器（Req: F343）：仅 workflow 资源（子集投影）；
    版本头、动作表与错误映射节由 catalog_document 单源生成；「信封」
    「workflow run 可观测语义」为静态规范段。输入形同 catalog_document()，
    输出可 diff。"""
    doc = _subset_document(catalog_document, _WORKFLOW_RESOURCES)
    lines = [
        "# Agora API v4 workflow 面（生成文档）",
        "",
        "> 由 `agorad.api.catalog.render_workflow_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「workflow run 可观测语义」为静态规范段（非目录生成）。",
        "",
    ]
    lines += _version_section(doc) + [""] + _ENVELOPE + [""]
    lines += _action_table(doc) + [""] + _error_section()
    lines += ["", "## workflow run 可观测语义（静态规范）", ""] + \
        _WORKFLOW_SEMANTICS.splitlines()
    return "\n".join(lines) + "\n"
