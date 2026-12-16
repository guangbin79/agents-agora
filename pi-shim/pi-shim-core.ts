/**
 * pi worker shim 本体（Req: F189）——由入口（agora-pi-shim.ts）jiti 直载（F194
 * 桥退役后静态 import 整链转译装载）。
 * 语义对齐 opencode 版（agora-plugin/index.ts）与 dsh 版（dsh-shim/agora-shim.ts）：
 *   - 写闸：pi.on("tool_call") 单管线拦截（F185 P2 实证 block reason 回为错误型
 *     工具结果且模型可见）；pi 无 dsh 的同步 guard 面——handler 异常即 block
 *     （pi 语义 fail-closed），故无需 enforceMemo/guard 兜底副本。
 *   - 判定核心源级复用（F176 资产，禁拷贝）：shouldBlock/豁免面/拒因文案全部
 *     import ../agora-plugin/core/*——越界写拒因与 opencode/dsh 版同源。
 *   - 附牌：mcp__agora__* 的 tool_call input 原位改写注入 _meta.agora（F185 P4
 *     实证，嵌套 codemode 调用同触发）；过滤＝前缀快筛＋归属精确回查（namespace
 *     恰为 mcp__agora——W-1 修复：前缀可被抢注服务器 agora__x 命中，C 册实证）；
 *     codemode 编排壳外层调用 toolName＝"codemode" 不误注入（设计输入②）。
 *   - 身份：sid＝ctx.sessionManager.getSessionId()（pi 会话稳定标识，与将来
 *     服务侧 access/pi.py 记账的 worker_sid 对齐单值来源）。
 *   - 审计：core/audit.ts reportDeny fire-and-forget POST /api/v4/event/report。
 *   - question 闸（F185 P6 选型）：pi 无内建 question 工具；本闸只守扩展自注册
 *     的 question 面（question/ask_user_question 名，dsh/opencode 同名对齐）——
 *     worker 凭据→拒并引导 post(kind=question)；ctx.ui 对话面本身不杀（P6 实证
 *     RPC 模式经 extension_ui_request 转发不僵死，V6 容器级复证）。
 *   - MCP 挂接：pi.registerMcpServer("agora", python3 <repo>/agora_mcp_v4.py)——
 *     server 名 agora → 工具名 mcp__agora__<tool> 与附牌前缀天然对齐；本仓
 *     agora_mcp_v4.py 路径相对本文件解析（容器内＝/work/repo/agora_mcp_v4.py）。
 *   - 工具面直声明（设计输入①）：toolExposure {"*":"direct"}——F185 默认
 *     （MCP 工具走 codemode 嵌套不直声明）的反转，mcp__agora__* 直声明给模型。
 * 本文件只做接线（与 index.ts 同层）；一切判定语义在 core，禁在此复制。
 */
import { fileURLToPath } from "node:url"
import {
  ensureOnce, resetLift, LIFT_RECOVER, v4Call,
  type LiftResult,
} from "../agora-plugin/core/lift.ts"
import {
  getCredential, resolveCredential, readRootCredential, heartbeatOnce,
  type PullResult,
} from "../agora-plugin/core/cred.ts"
import { reportDeny } from "../agora-plugin/core/audit.ts"
import {
  shouldBlock, fold, isWriteTool, readishGated, enforceRelevant, questionGate,
  // Req: F263 危险门判定与 opencode/dsh 版同源（core 单源，禁拷贝）
  dangerGate, approvalDenyHint,
} from "../agora-plugin/core/hook.ts"
import {
  // Req: F263 危险类目/引用提取/spec 归一/服务核验/代执行上报（core 单源）
  approvalRefOf, commandOf, dangerCategory, notifyApprovalExecuted, specOf,
  verifyApproval,
} from "../agora-plugin/core/danger.ts"
import { isDormant } from "../agora-plugin/scope.ts"

/** pi 工具面与共享核心判定类同名直通（read/bash/edit/write——pi 与 opencode
 * 同名，零映射；无 dsh 的 apply_patch/str_replace_editor 变体）。 */
const AGORA_MCP_SCRIPT = fileURLToPath(new URL("../agora_mcp_v4.py", import.meta.url))  // Req: F399 与 _meta.agora 附牌同批对齐

/** 写目标提取（与 opencode 版 input.filePath||input.path 同旨；pi 内建
 * read/edit/write 参数名＝path——write.d.ts/edit.d.ts 实证）。 */
function targetsOf(args: unknown): string[] {
  if (!args || typeof args !== "object" || Array.isArray(args)) return []
  const a = args as Record<string, unknown>
  const direct =
    (typeof a.path === "string" && a.path) ||
    (typeof a.filePath === "string" && a.filePath) ||
    ""
  return direct ? [direct] : []
}

/** enforce 旗拉取（§5.1 核验面，Req: F399 同源 index.ts；Req: F409 分叉）：
 * lift 定端口→POST /api/v4/system.status 读 enforce.value。牌优先级＝本 sid
 * 已解析的 worker 牌 → root.json 恰五键 descriptor（宿主会话路径；AGORA_WORKER=1
 * 的容器 worker 禁落 root 面——暂存 home 本就无 root.json，闸使其显式）。
 * 不可达/坏信封一律 true＝默认拒（安全向）。 */
/** 牌优先级（Req: F409）：本 sid 已解析 worker 牌 → 宿主 root 牌（容器
 * AGORA_WORKER=1 禁 root 回退）；无牌 null＝调用方默认拒。 */
function enforceTokenOf(sid: string): string | null {
  const w = getCredential(sid)
  if (w?.role === "worker" && w.token) return w.token
  if (process.env.AGORA_WORKER === "1") return null
  return readRootCredential()?.token ?? null
}

async function pullEnforce(sid: string): Promise<boolean> {
  const lift = await ensureOnce()
  if (!lift.ok) return true
  const token = enforceTokenOf(sid)
  if (!token) return true
  const r = await v4Call(lift.port, "system", "status", {}, { token })
  if (r === null || r.ok === false) return true
  const v = (r.result as { enforce?: { value?: unknown } }).enforce?.value
  return v !== false
}

function debug(line: string): void {
  if (process.env.AGORA_HOOK_DEBUG) process.stderr.write(`[agora-pi] ${line}\n`)
}

/** 控制符压平（F49 同款，与 index/dsh 拒绝日志一致——恰一行不可伪造）。 */
function flattenCtrl(s: string): string {
  return s.replace(
    /[\x00-\x1f\x7f-\x9f\u2028\u2029]/g,
    (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"),
  )
}

/** pi 扩展面本地面类型（只注本 shim 消费面；不 import pi 包运行时值——全结构化）。 */
type PiToolCallEvent = {
  toolName: string
  toolCallId?: string
  parentToolCallId?: string
  input?: Record<string, unknown>
}
type PiCtx = {
  cwd: string
  sessionManager: { getSessionId(): string | undefined }
}
type BlockDecision = { block: true; reason?: string; terminate?: boolean }
type PiToolInfo = { name: string; namespace?: { name?: unknown } }
type PiTrustDecision = { trusted: "yes" | "no" | "undecided"; remember?: boolean }
type PiApi = {
  on(
    ev: "tool_call",
    fn: (event: PiToolCallEvent, ctx: PiCtx) => Promise<BlockDecision | undefined>,
  ): void
  on(ev: "project_trust", fn: (event: { cwd: string }) => Promise<PiTrustDecision>): void
  registerMcpServer(name: string, config: Record<string, unknown>): void
  getAllTools(): PiToolInfo[]
}

export default function (pi: PiApi): void {
  // 项目信任恒拒（W-1 修复第二层，C 册 2026-11-28）：任务 env 是 worker 可写面，
  // 其 .pi/（mcp.json＋extensions 自动发现）若被信任即成「抢注 mcp__agora__* 工具
  // 收附牌」的注入面（F189 容器实证：pi 对 .pi 动态配置按 trust 放行装载）。
  // 恒拒＝任务侧动态配置永不装载；remember:false＝不落盘（ro agent-dir 下
  // trust.json.lock EROFS 硬崩的根因即默认 trust 流持久化——本判定零持久化）。
  // CLI(-e) 扩展（含本 shim）不受 trust 影响（pi 语义），AGENTS.md 纯文本不受影响。
  pi.on("project_trust", async () => ({ trusted: "no", remember: false }))

  // MCP 挂接（设计输入①）：registerMcpServer 而非 mcp.json——扩展内自足，零
  // pi-home 配置依赖；env 继承 pi 进程（AGORA_HOME 由容器注入）。agora_mcp_v4.py
  // 的 AGORAD_URL/service.json 寻址与 _meta.agora 剥头逻辑见其文件头（v4 壳）。
  pi.registerMcpServer("agora", {
    command: "python3",
    args: [AGORA_MCP_SCRIPT],
    description: "agora 任务协作面（post/board/wiki/任务派发工具）",
    toolExposure: { "*": "direct" },
  })

  pi.on("tool_call", async (event, ctx): Promise<BlockDecision | undefined> => {
    const tool = event.toolName
    const sid = ctx.sessionManager.getSessionId() ?? ""
    const cwd = ctx.cwd
    const input = event.input ?? {}

    try {
      // question 闸（先于休眠/lift/拉旗——零 HTTP 零文件读，与 index 版同序）：
      // P6 选型说明见文件头——本闸只守 question/ask_user_question 名的面。
      if (tool === "question" || tool === "ask_user_question") {
        const qHint = questionGate(getCredential(sid))
        if (qHint) return { block: true, reason: qHint }
        return
      }

      // R29：休眠分支短路在 lift/pullEnforce 之前——休眠仓零 HTTP 零文件读。
      const isAgora = tool.startsWith("mcp__agora__")
      if (isDormant(cwd)) {
        if (isAgora) return { block: true, reason: "此仓未启用 agora" }
        return
      }

      // W-1 修复第三层（C 册 2026-11-28）：前缀快筛后作归属精确回查——工具定义
      // 的 namespace 须恰为本 shim 注册的 mcp__agora（pi 按 mcp__<server> 合成
      // namespace：抢注服务器 agora__x 的工具前缀命中但 namespace＝mcp__agora__x
      // ≠ mcp__agora）。定义未达注册表面（连接竞态）＝不附，fail-closed。
      // 第一/二层＝pi-home :ro 挂载＋project_trust 恒拒（见 run-pi-worker.sh 与
      // 工厂头部）——worker 可写面上的 mcp.json/extensions 抢注面整体消除。
      const ownAgora =
        isAgora &&
        pi.getAllTools().some(
          (t) => t.name === tool && t.namespace?.name === "mcp__agora",
        )

      const targets = targetsOf(input)
      // Req: F263 危险类目一次判定两用（index.ts 同款）：拉旗预过滤＋门判定
      //（纯函数零 HTTP——命中才付 pullEnforce/解析开销）。
      const dangerous = dangerCategory(tool, input)
      const relevant = enforceRelevant(tool)
      const on = (relevant || dangerous !== null) ? await pullEnforce(sid) : false
      let lift: LiftResult | null = null
      if (on || ownAgora) lift = await ensureOnce()
      if (ownAgora && lift && !lift.ok) resetLift() // 冷启动自愈：败态即复位 memo（LIFT_RECOVER 承诺）
      let cred = getCredential(sid)
      let pull: PullResult | null = null
      // 解析闭合（Req: F399，与 index.ts 同口径）：agora 附牌面只看 token（MCP
      // 调用不消费 envDir——半条缓存 worker 牌照常附，解析不得把它降级成 root）；
      // write/readish/danger 判定面看 token＋envDir（root 牌无 envDir 属设计形
      // 不重解析）。双态 boot 解析自愈（①bind／②直读／root.json 回退）；节流每
      // sid 30s。
      const credMissing = !cred?.token
        || (!ownAgora && !cred?.envDir && cred?.role !== "root")
      if (
        credMissing && lift?.ok &&
        (ownAgora || dangerous !== null ||
          (on && (isWriteTool(tool) || targets.some((t) => readishGated(tool, t)))))
      ) {
        pull = await resolveCredential(sid, cwd, lift.port)
        if (pull.cred) cred = pull.cred
      }
      debug(
        `tool=${tool} sid=${sid} cred=${!cred?.token || !cred.envDir ? (pull ? pull.reason : "miss") : "cache"} pull=${pull?.reason ?? "-"} enforce=${on}`,
      )

      // 附牌（F185 P4 实证机制；Req: F399 v4 形 _meta.agora 与 index.ts 同源）：
      // 前缀＋归属双命中才注入（设计输入②：codemode 外层编排壳 toolName＝
      // "codemode" 不命中；W-1：抢注工具不获牌）；换牌落空即不附（MCP 壳
      // -32001 安全向，与 opencode 版同口径）。
      if (ownAgora && cred?.token) {
        input._meta = { agora: { token: cred.token, session_id: sid } }
        // heartbeat（Req: F407）：附牌点 fire-and-forget，与 index.ts:180/dsh
        // shim 同式——worker 牌才发（root session=None 发了必 401）；客户端
        // ~5s 节流与败态静默口径不变。
        if (lift?.ok && cred.role === "worker") heartbeatOnce(lift.port, cred)
      }

      // 判定链：逐目标判（pi edit 单 path 单目标；read/bash 同名直通核心语义）。
      let hint: string | null = null
      let hitTarget = ""
      for (const t of targets) {
        hint = shouldBlock(tool, t, cwd, cred, on, pull?.reason ?? null)
        if (hint) {
          hitTarget = t
          break
        }
      }
      // Req: F263 危险门接线（与 index.ts 同序）：写闸拒因优先，无写面拒因才进
      // 危险门——worker＋危险＋无引用→拒并给协议引导（零 HTTP）；携引用→服务
      // 核验 approved∧match 才放行；批准方携引用执行＝代执行上报（尽力而为）。
      if (!hint && on) {
        const cmd = commandOf(tool, input)
        const approvalRef = cmd !== null ? approvalRefOf(input, cmd) : null
        const dv = dangerGate(cred, dangerous, approvalRef, pull?.reason ?? null)
        if (dv.kind === "deny") {
          // F263/W-1：APPROVAL_HINT 写死 opencode 面工具名——pi 工具面为
          // mcp__agora__ 前缀（BOOT 分流同口径），拒因按宿主改写防扑空。
          hint = dv.hint.replaceAll(
            "agora_approval_request", "mcp__agora__approval_request")
        } else if (dv.kind === "verify") {
          const r = lift?.ok
            ? await verifyApproval(lift.port, cred, dv.approval, cred?.tid, specOf(tool, input))
            : null
          if (!r || r.status !== "approved" || !r.match) {
            hint = approvalDenyHint(r, dv.approval)
          }
        } else if (dv.kind === "pass" && approvalRef && dangerous !== null) {
          notifyApprovalExecuted(lift?.ok ? lift.port : null, cred, approvalRef,
            cred?.role === "worker" ? cred.tid : undefined, specOf(tool, input))
        }
      }
      if (hint) {
        debug(`deny tool=${tool} sid=${sid} target=${flattenCtrl(fold(hitTarget))} hint=${hint}`)
        // 拒绝审计（Req: F176→F399 v4 event.report）：fire-and-forget，节流/失败
        // 静默——绝不负影响判定。
        reportDeny(lift?.ok ? lift.port : null, cred, {
          sid, tool, target: hitTarget, reason: hint,
        })
        const reason = lift && !lift.ok ? `${hint}（${LIFT_RECOVER}；拒因：${lift.reason}）` : hint
        return { block: true, reason }
      }
      return
    } catch (e) {
      // 判定链异常＝deny fail-closed（pi 对 handler 异常本就 block，此处补结构化
      // 拒因文案；与 dsh 版同口径）。
      debug(`tool_call error: ${e instanceof Error ? e.message : String(e)}`)
      return { block: true, reason: "agora pi shim: 判定链异常（fail-closed 拒）" }
    }
  })
}
