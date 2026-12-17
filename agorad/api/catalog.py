"""agorad.api.catalog — API v4 动作目录（Req: F313）。

frozen ActionSpec＋去重注册；document 携 api_version=4、单调 catalog_version、
内容 SHA-256 与 resource.action 排序动作表。render_identity_markdown
（Req: F324）＝身份面文档渲染器（仅 credential/session/system），
render_task_markdown（Req: F332）＝task 面渲染器（仅 task），
render_message_markdown（Req: F337）＝mailbox 面渲染器（仅 message），
render_workflow_markdown（Req: F343）＝workflow 面渲染器（仅 workflow），
render_response_review_completion_markdown（Req: F359）＝review 全吸收＋
task 完成/交付 6 动作白名单渲染器，
render_timer_approval_collab_markdown（Req: F365）＝timer/approval 资源
全吸收渲染器（恰 timer4＋approval7），render_plan_read_model_markdown
（Req: F370）＝plan 资源全吸收渲染器（恰 plan6），
render_operations_markdown（Req: F378）＝运维面渲染器（wiki/repo/
artifact/event/ledger 资源全吸收＋system 动作级黑名单 deny status——
恰 16 动作，system.status 留身份面）：
动作表/参数/schema/roles/scope/versioned＋ERROR_HTTP/ERROR_MCP 节由
catalog_document 单源生成；版本/hash 按资源子集重导（分流文档在全目录
下逐字节稳定；task 资源动作级黑名单防新增动作吸入旧文档）。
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
_PLAN_RESOURCES = ("plan",)  # F370 文档分流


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


def _subset_document(doc, resources, allow=None, deny=None):
    """资源子集投影（Req: F332 文档分流）：动作表按资源过滤——
    allow/deny＝{resource: frozenset(action)} 动作级白/黑名单（Req:
    F359，资源不在表内＝全吸收），version/hash 按子集重导（注册即 +1，
    子集内单调）——同一子集在全目录下逐字节稳定。"""
    actions = [a for a in doc.get("actions", [])
               if a.get("resource") in resources
               and (allow is None or a.get("resource") not in allow
                    or a.get("action") in allow[a.get("resource")])
               and (deny is None or a.get("resource") not in deny
                    or a.get("action") not in deny[a.get("resource")])]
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
    doc = _subset_document(catalog_document, _IDENTITY_RESOURCES,
                           allow={"system": frozenset(("status",))})
    # Req: F378 system 资源动作级白名单：set_enforce 归 operations 面，
    # 身份面恒仅 system.status（叠加后逐字节稳定）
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


_TASK_STATES = """- 状态机：todo→dispatched→running→done→verify_failed/reopened/blocked→merged→closed，cancelled 终态无出边；task.start 仅派任 worker，自 dispatched/verify_failed/reopened 起步（running 同目标幂等零副作用），其余起始态 409 state_conflict；服务端在派任 worker 首笔任务写时自动完成 dispatched→running，显式 start 保留幂等。
- task.cancel：root/owner；worker 忙须 force=true 破闸；done 且验证门内置 cancel_state=queued（排队直构不迁移状态）；merged/closed 恒拒（409）；已 cancelled 重复取消幂等 200 不增版。
- 可见性（owner 语义）：root 全量；dispatcher own＋parent/after 后代闭包；worker assignee=self 或直接 owner；越权 403，任务/版本缺席 404。
- 嵌套创建（worker）：正例恰 goal＋execution.parent_task_id＋verify.cmd——model/project_dir/harness/group/delivery 与 verify.review_cmd/verify_base_exempt 自父任务继承，显式覆盖一律 403；staff（root/dispatcher）可用 goal/title/execution/verify/delivery/group 全键。
- task.update 乐观锁：expected_version 漂移 409 version_conflict；worker 仅 todo 态 title/goal（verify 整键等权限面恒 403）；终态与恒不可变字段（id/owner/created_at_ms 等）拒改。
- after：至多 1 前驱；前驱缺失 404 not_found；自身直指或沿链成环 409 state_conflict；仅作依赖/可见闭包语义，非森林边。
- history/diff 只读快照面：无需 operation_id、零版本写入；history＝真实版本族（cursor/limit 1..50 分页＋next_page_token），diff＝两快照 canonical JSON unified diff；响应一律递归脱敏（零 token 明文）。
- task.dispatch（Req: F382）：公共派发路由（基类叠加表注册，entry=workflow 不入 task8 builder 表）——root 或任务 owner principal 可派发（权威闸＝DispatchWorkflow.start 服务层，transport 不复制 owner 判断，roles 三角色仅为投影）；expected_version/operation_id 必填（乐观 CAS：dispatched 在飞续跑＝post-assign 版本等值）；同 operation_id 重放返回同 run（零重复 assignment/run），同键异载荷 409 idempotency_conflict；todo/blocked 派发、其余起始态 409 state_conflict、Unrecoverable 收口 blocked 均归服务层状态机；响应恰 {"task","run"} 无 outcome 键。"""

# Req: F359——P2B task6 动作级黑名单：task 面文档恰保留 task8＋dispatch
# （Req: F382；负向 probe 仍归 task 面），task6 不被吸入旧 v4-task.md
_P2B_TASK_ACTIONS = frozenset(("complete", "deliver", "escalate", "nudge",
                               "reverify", "wait"))


def render_task_markdown(catalog_document: dict) -> str:
    """task 面文档渲染器（Req: F332/F382）：仅 task 资源＋P2B task6 动作
    黑名单（Req: F359——恰 task8＋dispatch 叠加 9 动作）；版本头、动作表
    与错误映射节由 catalog_document 单源生成；「信封」「task 状态与
    after」为静态规范段。输入形同 catalog_document()，输出可 diff。"""
    doc = _subset_document(catalog_document, _TASK_RESOURCES,
                           deny={"task": _P2B_TASK_ACTIONS})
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


_P2B_SEMANTICS = """- response 触发与 outbox 恢复：message.create 落账（Mailbox operation/UoW 已结束）后由宿主以稳定 operation_id=response-<message_id> 驱动 ResponseWorkflow——本面 message.create 响应形状不变；peer/staff 及不可处理 kind skipped 零 run 零 operation；唤醒 RecoverableEffectError（目标 session 不 alive，outbox pending 可重试，run waiting）与 UnrecoverableEffectError（永久失败，response_fail 收口 run failed）吞为成功——inbox 已提交是成功真源，outbox/run 状态经 workflow.get/list 观察；同 message.create operation 重放经 mailbox 探针＋response 去重零重复 outbox。
- review.run 三执行模式：verify_only（稳定 operation_id review-not-required_<task_id>、expected_version 服务内派生——传输仍必传 int）；opencode/command（真实评审 checkout，协议 rc∈{0,1} findings 为准——blocker/high→failed 否则 passed；rc≥2 恒 error；true/空输出/坏 JSON/错 head/base/超时均 error 不变绿；执行恒在 operation/UoW 外）；同组合幂等重放，新 HEAD/base/policy 创建新 run 并令旧 review superseded（历史全保留）。
- review.attestation：仅 root 或任务 owner dispatcher（worker/非 owner 拒），须完整 head/base/findings/reviewer/evidence 五键——机器任务真实人工恢复，受理 review_policy.mode∈{opencode,command,attestation}，verify_only（含缺省）409。
- findings/evidence 与 secret 卫生：findings 每项含 severity/code/message/path/line/rule_id（blocker/high 阻断）；evidence 携 command/rc/session_id/error 证据；评审执行环境与任何响应、journal blob 零 token 明文、零摘要键、零 secret。
- task.complete result 判别联合：{kind: "commit", sha: 完整 40hex}（managed/external 交付，accept 前校验 current_head 与 env_base）或 {kind: "out_of_band", reference: 非空 str, summary?: str}（仅 verify_only）；accept 后 completion_result 持久不可变——同 result 重入恢复，异 result 409。
- 六 delivery actions 权限（服务为权威，transport 不复制 owner 判断）：complete＝root/assignee worker；deliver/reverify/wait/nudge/escalate＝root/任务 owner dispatcher；除 nudge/escalate 外 expected_version 必填 int（乐观 CAS）；wait_on 可选 null（清除登记）；deliver 的 base/reason 可选（non_ff 须携带 base 40hex）。
- stale review/handoff：交付前当前 head/base 的 passed 证明被外部新组合 run superseded→409 state_conflict fail-closed 零外发（attest pinned 后重入恢复）；deliver 的 commit 与在案 handoff 不符→409 state_conflict 零状态改写（stale 确认拒绝）；complete result 与持久 completion_result 不符→409。"""


def render_response_review_completion_markdown(catalog_document: dict) -> str:
    """response/review/completion 出口面渲染器（Req: F359）：review 资源
    全吸收（负向 probe 面）＋task 资源恰 complete/deliver/reverify/wait/
    nudge/escalate 六动作（动作级白名单——task8 不混入）；版本/hash 按
    子集重导（分流文档在全目录下逐字节稳定）。输入形同
    catalog_document()，输出可 diff。"""
    doc = _subset_document(catalog_document, ("review", "task"),
                           allow={"task": _P2B_TASK_ACTIONS})
    lines = [
        "# Agora API v4 response/review/completion 出口面（生成文档）",
        "",
        "> 由 `agorad.api.catalog.render_response_review_completion_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「response/review/交付出口语义」为静态规范段（非目录生成）。",
        "",
    ]
    lines += _version_section(doc) + [""] + _ENVELOPE + [""]
    lines += _action_table(doc) + [""] + _error_section()
    lines += ["", "## response/review/交付出口语义（静态规范）", ""] + \
        _P2B_SEMANTICS.splitlines()
    return "\n".join(lines) + "\n"


_TIMER_APPROVAL_SEMANTICS = """- timer 状态机（Req: F361/F362）：pending→firing→fired，pending→cancelled；firing/fired/cancelled 终态不可取消（409 state_conflict），cancelled 重复取消幂等 200 零写；due_at_ms 仅首算一次（after_ms/due_at_ms 恰传其一，±30 天窗、after_ms ≤30 天），per-task pending 上限 16；firing 边只定义不执行（TimerWorkflow 由门内流程驱动，不入本目录）。
- timer.list 分页：page_token＝三段 "<due_at_ms>:<id>:<sampled_at_ms>" 字符串 token（keyset 仍比较 (due,id) 二元；token 在手 overdue 谓词用采样钟——跨页一致不漏项，其余过滤恒 live）；limit 1..50（缺省 20）；overdue 为派生过滤（state∈pending/firing 且 due_at_ms<=now，不改 state）。
- approval 状态机（Req: F363/F364）：pending→resolving→approved/rejected/expired/orphaned/cancelled（七终态无出边）；approved→executed；rejected/expired 附 principal 级 sibling 连带（rejected_sibling/expired_sibling——同 requester 其余 pending 冻结成员集级联，首批 ≤32 同 UoW）；resolving 崩溃经 resume/requeue 恢复（内部系统面，不入本目录）。
- approval 权限（owner/requester 判断归服务层，transport 只透传 actor）：create/cancel/get/list/check＝root/task owner dispatcher/worker assignee 或直接 own 三角色；reply/execute＝root/任务 owner dispatcher（worker 永拒）；execute requester 恒拒（即使 root/owner）。create 无 expected_version；reply/cancel/execute 必填 int expected_version（乐观 CAS）；reply 必填 decision∈approve|reject。
- sibling/orphan：reject/expiry 的 principal 级 sibling 级联各兄弟独立消息（首行各自 approval id）；task 终态后遗留 pending 经 sweep 归 orphaned——均由门内 ApprovalWorkflow 驱动，不入本目录。
- peer collision（advisory 非闸）：peer claim 落账后同 mutate 只读扫描同仓他人 claim 同 path（作者 task 非终态且 assignee 未变）——命中仅在 message.create 返回值附 outcome.collision={with_task_id,path,author_env,untrusted:true}，绝不拒写不回滚；author_env＝作者 task 最新 succeeded dispatch run 的 build_env effect 记录 env 指针（untrusted——只读参考、勿写、勿依赖存续、合并门终裁）；同 operation 重放恒返首 collision 不随后续认领/作者终态漂移。peer/staff 保留策略（30 天窗＋每 (repo,channel) 最新 200 条，message 面墓碑）不受本面影响。
- approval.check scoped 语义（Req: F365）：HTTP/MCP 面强制 authenticate actor（未认证 401 unauthenticated）——提供 actor 时复用 get/list 可见性（root 全量/dispatcher 闭包/worker task scope 或 requester），foreign 与缺席同形 404 not_found（不形成已认证无 scope 的裸探针面）；内部调用（无 actor）保持原语义。mutation=False 无 operation_id；比较＝normalize 双面同规＋canonical JSON 精确匹配，失配只回键名级 diff——响应零 spec 值零 secret。"""


def render_timer_approval_collab_markdown(catalog_document: dict) -> str:
    """timer/approval 协作面渲染器（Req: F365）：timer/approval 资源全
    吸收（恰 timer4＋approval7——负向 probe 面同 review 全吸收口径）；
    版本/hash 按子集重导（分流文档在全目录下逐字节稳定）。输入形同
    catalog_document()，输出可 diff。"""
    doc = _subset_document(catalog_document, ("timer", "approval"))
    lines = [
        "# Agora API v4 timer/approval 协作面（生成文档）",
        "",
        "> 由 `agorad.api.catalog.render_timer_approval_collab_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「timer/approval 协作语义」为静态规范段（非目录生成）。",
        "",
    ]
    lines += _version_section(doc) + [""] + _ENVELOPE + [""]
    lines += _action_table(doc) + [""] + _error_section()
    lines += ["", "## timer/approval 协作语义（静态规范）", ""] + \
        _TIMER_APPROVAL_SEMANTICS.splitlines()
    return "\n".join(lines) + "\n"
_PLAN_SEMANTICS = """- plan 状态机（Req: F366/F367）：存储态仅 draft/archived——create/update 写 draft、archive 写 archived（archived_at_ms 落值）；读态派生（零映射 draft、非空真子集 partially_applied、全覆盖 applied，archived 短路）——archived 终态 update/apply 恒 409 state_conflict，重复 archive 幂等 200 零写零版本。
- plan 权限与 schema（owner 判断归服务层，transport 只透传 actor）：create/update/apply/archive＝root/owner dispatcher（worker/foreign dispatcher 403）；get/list＝三角色 scope（root 全量/dispatcher 仅 own/worker 恒 result=null/空页——不漏存在性）；create 无 expected_version；update/apply/archive 必填 int expected_version（乐观 CAS，漂移 409 version_conflict）；apply only 可选 array（缺省全量 scope）；plan.list page_token＝末 plan id（pl-<16hex> 字符串 token，limit 1..50）。
- apply 原子性（Req: F368）：单一 plan_apply UoW 同事务落 PlanApplication＋全部缺失 task（create_in_uow）＋after 边——任一失败全回滚零残留，重试全量恰一次；content identity＝(plan_id,plan_version,normalize sorted scope,content_hash)，同 identity 新 operation 零新任务返 already_applied=true，重叠 scope 复用既有 label 只建缺失；apply 不写 plan 不 bump。
- 闭包与确定性（Req: F368）：每 task 至多一个合并 after 前驱（relations.after ∪ execution.after 同源 union，合并入度>1 拒）；scope strict after 闭包（缺祖先拒，无已 apply 豁免）；创建顺序＝确定性 Kahn（ready 按 label 排序）；per-label create_operation_id＝"<operation_id>:<label>"（':' 两侧皆非法——(op,label) 单射，非幂等本体）。
- 重放与版本（Req: F367/F368）：公开写全走 OperationService（幂等 canonical＋版本 CAS＋UoW 内复核，漂移回滚零账）；update 重放先于 archived 拒/无变化短路——归档后同 op 重放仍返首结果；逻辑无变化零 operation 零写；archive 幂等返当前资源。
- read-model（Req: F369）：task.list 统一形状恒 {items,next_page_token,summary?}——board 附 summary 且分页前对全过滤集计算，消除 result.result 双层；过滤 state/owner/repo/updated_since→排序 sort（id|updated_at_ms|state|owner_principal_id，可前缀 - 降序，恒 (sort_key,id) 稳定）→keyset 分页（page_token opaque "<sort_key>:<id>" 字符串）；五 view 共用一管线，fields 只裁 items 不裁 summary。
- worker collab（Req: F369）：仅 worker＋view=summary＋显式 repo 生效——成员闸先行（repo 不在自己 assignee 任务 project_dir 集内空页，禁枚举他仓）；扩域仅同仓他人 in-flight（dispatched/running/verify_failed/reopened）；peer 行恰 id/title/state/project_dir/worker_env 五键（不受 fields 裁剪、不含 goal/messages/events/verify 细节）；worker_env 派生自 succeeded dispatch run build_env 记录（untrusted 不验存在不作权威，记录缺席/非 str→None）。
- 查询 purity（Req: F369）：本面读动作（plan.get/list/task.list/task.get/history/diff）零写零 operation；Briefing/Doctor 纯组合只投影既有查询（Briefing＝task.list/plan.list/message.list/system.status 四源；Doctor＝classification/age_rank←task.list(diagnostic) 逐页收拢＋timers_overdue←timer.list(overdue=true)＋system）——零持久 board/briefing 状态、零 heartbeat/cursor/auto-start。"""


def render_plan_read_model_markdown(catalog_document: dict) -> str:
    """plan/read-model 面渲染器（Req: F370）：仅 plan 资源全吸收（恰
    plan6——负向 probe 面同 timer/approval 全吸收口径）；版本/hash 按
    子集重导（分流文档在全目录下逐字节稳定）。输入形同
    catalog_document()，输出可 diff。"""
    doc = _subset_document(catalog_document, _PLAN_RESOURCES)
    lines = [
        "# Agora API v4 plan/read-model 面（生成文档）",
        "",
        "> 由 `agorad.api.catalog.render_plan_read_model_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「plan/read-model 语义」为静态规范段（非目录生成）。",
        "",
    ]
    lines += _version_section(doc) + [""] + _ENVELOPE + [""]
    lines += _action_table(doc) + [""] + _error_section()
    lines += ["", "## plan/read-model 语义（静态规范）", ""] + \
        _PLAN_SEMANTICS.splitlines()
    return "\n".join(lines) + "\n"


# Req: F378 文档分流：system 资源动作级黑名单——status 留身份面，ops 恰
# 16 动作（wiki4＋repo3＋artifact2＋event2＋ledger4＋set_enforce）
_OPERATIONS_RESOURCES = ("wiki", "repo", "artifact", "event", "ledger",
                         "system")

_OPERATIONS_SEMANTICS = """- wiki 版本化 CAS（Req: F371）：write 必填 mode=create|replace|append（未知 mode invalid_argument，handler 同服务面分发）＋required int expected_version（bool 拒；create 仅零版本 ev=0，replace/append 用当前版本，tombstone 版本即重建路径）；delete＝下一版本 tombstone（content=""、hash 空串摘要）不物理抹史；content_sha256 服务端算；同 op 重放首结果；get 缺席/已删 not_found，list 排 tombstone id 升序 keyset（token=末 id wp-16hex）prefix 归一化过滤 limit 1..50；读全角色无 scope。
- wiki 权限（守卫先于状态判定——Req: F378 加固不泄漏 absent/deleted）：保护段 tasks/knowledge/system 全角色禁写删（含 root，仅服务内部 write_service_owned 可入且无 service delete）；worker 写删仅 handoff/ 内；root/dispatcher 公共段；wiki/tasks 是可重建导出物永非任务真源。
- repo（Req: F372）：get/list 为服务内部读——服务无 actor/role 参数，transport 仅鉴权后直调不在传输面造 scope；get 缺记录 null 不抛 not_found；list＝registry ∪ 任务 project_dir 并集每行恰 path/dormant/active_tasks 三键，(path,id) 升序 keyset（token=末行 path）；set_dormant root-only＋required int expected_version（CAS 漂移 409），同值/缺记录 set false 零写零 bump 仅审计；休眠位精确 canonical 路径匹配，worktree 不继承主仓。
- artifact（Req: F373）：仅收格式校验 art-16hex（路径/目录名一律 invalid_argument）；get 可带 tail_bytes（int 0..1MiB bool 拒，缺省 65536）读 output.log 尾部，0＝仅 metadata；metadata/tail 双层脱敏（键删除＋值级 scrub）；未知 id/foreign/scope 外/meta 损形同形 null（不漏存在性）；list 过滤先于分页 (task_id,relative_run_dir) 升序 keyset，anomalies 独立不混 items 不阻断；除 meta.json/output.log 零文件读取，meta.json 超 1MiB 读前体积闸零读记账（Req: F378 加固——get/list 同闸 tail 不受影响）。
- event（Req: F375）：list 只读 scope 单源复用 task 可见性（task_id=None 事件非 root 不可见），task/actor/kind 过滤→sequence keyset（cursor 非负 int）limit 1..50；report mutation=True 仅 operation_id 无 expected_version——actor 恒取认证 principal 防伪，kind 限机器词表 gate_deny|auth_denied|plugin_error（限流 60/min per principal+kind，拒 unavailable），携 task_id 须在 scope；业务事件 record_internal 不入目录（服务内部通道）。
- ledger（Req: F376）：get 全角色只读缓存快照（backend/schema_version/head/view_lag，view_lag 非 dict→None 禁伪造 0）；export/switch/rollback root-only mutation=True 仅 operation_id——绑定 expected_head（40 位小写 hex）不借用 expected_version：漂移 409 version_conflict；export dest=<out>/<operation_id> 已在走清单锚恢复不重备；switch 互换前 fresh 探锚、互换后审计落新账＋重锚 rollback 清单，自指 new_home（resolve==home）invalid_argument 零 manifest/零 FS/零 operation（Req: F378 加固）；filesystem 先于审计的崩窗经 manifest 证据采纳不盲重执行；rollback 只能回退已完成的 switch。
- system.set_enforce（Req: F377）：root-only、on 严格 bool、required int expected_version（CAS 漂移 409；同值含缺记录 set false 零写零 bump 仅审计；异值 v+1 且 enforce.version==config_version 同计数器）；system.status（完整 P3 16 键形状）留身份面不入本文档；doctor 只纯组合诊断读面零持久状态。"""


def render_operations_markdown(catalog_document: dict) -> str:
    """运维面渲染器（Req: F378）：wiki/repo/artifact/event/ledger 资源全
    吸收＋system 资源恰 set_enforce（动作级黑名单 deny status——身份面
    保持 system.status，子集恰 16 动作）；版本/hash 按子集重导（分流文
    档在全目录下逐字节稳定）。输入形同 catalog_document()，输出可 diff。"""
    doc = _subset_document(catalog_document, _OPERATIONS_RESOURCES,
                           deny={"system": frozenset(("status",))})
    lines = [
        "# Agora API v4 运维面（生成文档）",
        "",
        "> 由 `agorad.api.catalog.render_operations_markdown(catalog_document)` 生成：版本、动作表（roles/scope/versioned/必填参数/schema）与错误映射节为目录单源投影，勿手改；「信封」与「P3 运维边界语义」为静态规范段（非目录生成）。",
        "",
    ]
    lines += _version_section(doc) + [""] + _ENVELOPE + [""]
    lines += _action_table(doc) + [""] + _error_section()
    lines += ["", "## P3 运维边界语义（静态规范）", ""] + \
        _OPERATIONS_SEMANTICS.splitlines()
    return "\n".join(lines) + "\n"
