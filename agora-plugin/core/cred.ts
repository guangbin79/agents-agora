/**
 * cred 凭据管家（Req: F399 v4 面）：会话牌缓存＋v4 凭据解析，供 hook 判定链核验。
 * 牌随任务生死——cancel/重派即废（缓存清理由 inject 侧 T3 对齐）。
 * v4 双态 boot 解析（v3 的拉取/换牌客户端已删，无回环拉取面）：
 * ①bootstrap/<pid>/<sid>/s<digest>/credential.json 在→零 bearer session.bind
 * （expected_binding_version=0，operation_id=bind-pointer-<s目录>，与服务端
 * bind_pointer 派生逐字一致；state_conflict 指针保留可重试）；
 * ②指针已无而同目录 credential.token 在→服务端已绑，直读 token 跳过 bind。
 * bootstrap 皆无→root.json 恰五键读 root 牌（主会话；零 v3 root.token 回退）。
 * F298 缓存 TTL／peekCredentialRole／F43 旧文本注入面（inject.ts）保留。
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { agoraHome } from "./hook.ts";
import { v4Call } from "./lift.ts";

export type AgoraRole = "root" | "dispatcher" | "worker";
export type Cred = { token: string; sid: string; role: AgoraRole; tid?: string; envDir?: string; cachedAt?: number };

const cache = new Map<string, Cred>(); // sid → cred

// Req: F298 缓存生命周期：条目超龄惰性逐出（留在 Map 供合并续 envDir/tid
// 与防 role 翻转判定），下次判定走既有解析路径自愈；fail-closed 窗 ≤1h。
const CACHE_TTL_MS = 3_600_000;

export function cacheCredential(cred: Cred): void {
  const prev = cache.get(cred.sid);
  // F298 重注入/首派凭据指针文本不带 env:/tid——逐出后 prev 若空，worker 写闸
  // 因缺 envDir 恒拒且不触发重拉：undefined 沿既有条目续。Req: F399 防 role
  // 翻转面收紧：换 role（v4 root.json 回退覆写旧 dispatcher 条目等）不继承旧
  // envDir/tid——旧 envDir 嫁接会让 root 牌吃 worker env 放行分支。
  const sameRole = cred.role === prev?.role;
  cache.set(cred.sid, { ...cred,
    tid: sameRole ? (cred.tid ?? prev?.tid) : cred.tid,
    envDir: sameRole ? (cred.envDir ?? prev?.envDir) : cred.envDir,
    cachedAt: Date.now(),
  });
}

export function getCredential(sid: string): Cred | undefined {
  const c = cache.get(sid);
  if (c?.cachedAt !== undefined && Date.now() - c.cachedAt >= CACHE_TTL_MS) {
    return undefined; // 惰性逐出：条目留在 Map，不删
  }
  return c;
}

/** Req: F300 只读原始角色查询：直读缓存 Map，不受 1 小时惰性逐出影响——
 * question 闸在缓存过期边界判角色用（getCredential 对过期条目回 undefined，
 * worker 的原生提问会被放行一次）。无缓存条目回 undefined。 */
export function peekCredentialRole(sid: string): AgoraRole | undefined {
  return cache.get(sid)?.role;
}

// 解析节流：每 sid 每窗至多一跑（未命中也计窗，保护 bind 端点与盘扫）；
// 按 sid 而非进程级——同宿主多 worker 会话共享插件进程，进程级窗口会让
// 别家首拉被误堵一窗。Req: F399 唯一败因判据＝unknown（root/worker 命中
// 即入缓存，窗内二次调用走缓存面），无 v3 的分判据回放面。
const PULL_INTERVAL_MS = 30_000;
const pullSeen = new Map<string, number>(); // sid->上次解析时刻
const inFlight = new Map<string, Promise<PullResult>>(); // sid->在途解析（ag-6099ba 单飞）

/** 测试注入口：清节流窗。 */
export function resetCredPull(): void {
  pullSeen.clear();
  inFlight.clear();
  heartbeatSeen.clear();
}

/** 解析判据三分支（Req: F399）：worker＝bootstrap 双态命中；root＝root.json
 * 回退命中（主会话常态）；unknown＝两路皆缺/bind 被拒/文件坏形（安全向）。 */
export type PullReason = "root" | "worker" | "unknown";
export type PullResult = { reason: PullReason; cred: Cred | null };

// 附牌生产唯一入口在 index.ts：tool.execute.before 直接写 ev.input._meta.agora（v4 形）。

/** home 相对路径白名单（插件侧 _safe_rel 镜像）：非空 str、禁绝对路径/..段/空段/反斜杠。 */
function safeRel(p: unknown): p is string {
  return typeof p === "string" && p.length > 0 && !p.startsWith("/")
    && !p.includes("\\") && !p.split("/").some((seg) => seg === "" || seg === "." || seg === "..");
}

/** 插件侧指针校验（约 30 行重实现——TS 无法 import agorad.access.
 * credential_files_v4；与 _validated_pointer 同闸：恰五键/version=1/
 * 非空 principal/session/token_file 逐字＝指针同目录 credential.token/
 * 未过期）。通过返回 principal_id（导出规则源），拒绝返回 null。 */
function validatePointer(json: string, pointerFile: string): { principal_id: string; session_id: string } | null {
  let d: any;
  try {
    d = JSON.parse(json);
  } catch {
    return null;
  }
  if (d === null || typeof d !== "object" || Array.isArray(d)) return null;
  if (new Set(Object.keys(d)).size !== 5
      || !["version", "principal_id", "session_id", "token_file", "expires_at_ms"]
        .every((k) => k in d)) return null;
  if (d.version !== 1) return null;
  if (typeof d.principal_id !== "string" || !d.principal_id) return null;
  if (typeof d.session_id !== "string" || !d.session_id) return null;
  if (typeof d.expires_at_ms !== "number" || d.expires_at_ms <= Date.now()) return null;
  if (!safeRel(d.token_file)) return null;
  const expected = join(dirname(pointerFile), "credential.token");
  if (d.token_file !== expected) return null; // token_file 逐字白名单（F321 两形均合法）
  return { principal_id: d.principal_id, session_id: d.session_id };
}

/** bootstrap 定位（插件自导路径规则）：$AGORA_HOME/bootstrap/<pid>/<sid>/s<摘要>/
 * 下找本 session 的凭据对；多 s 目录时按 mtime 取最新（readdir 序不保证——
 * 恒取服务端最近一次签发）。返回目录与 home 相对指针路径（指针可能已消费
 * 缺席——principal_id 落目录名段）。 */
function locateBootstrap(sid: string): {
  pidSeg: string; sDir: string; pointerRel: string; tokenRel: string;
} | null {
  const root = join(agoraHome(), "bootstrap");
  let pids: string[];
  try {
    pids = readdirSync(root);
  } catch {
    return null;
  }
  for (const pid of pids) {
    const sessDir = join(root, pid, sid);
    let dirs: string[];
    try {
      dirs = readdirSync(sessDir).filter((d) => d.startsWith("s")
        && statSync(join(sessDir, d)).isDirectory());
    } catch {
      continue; // 他 principal 段无此 session：继续扫
    }
    if (dirs.length === 0) continue;
    try {
      // readdir 顺序不保证：mtime 新者优先（重派残留旧目录不反复选中）。
      // B 册 R1：filter 与 sort 之间目录可被服务端 _cleanup_dir 并发删除——
      // stat 逃逸即裸 ENOENT 拒工具调用，整段入闸收窄。
      dirs.sort((a, b) => statSync(join(sessDir, b)).mtimeMs - statSync(join(sessDir, a)).mtimeMs);
    } catch {
      return null; // 扫描窗内被删＝解析败，节流窗后重扫
    }
    const sDir = dirs[0];
    return {
      pidSeg: pid, sDir,
      pointerRel: `bootstrap/${pid}/${sid}/${sDir}/credential.json`,
      tokenRel: `bootstrap/${pid}/${sid}/${sDir}/credential.token`,
    };
  }
  return null;
}

/** root.json 恰五键 descriptor＋home 相对 token_file 读牌（零 v3 root.token
 * 回退）；缺失/坏形/越白名单一律 null（调用方按无牌走安全向）。零 token
 * 外泄——返回值仅供内存缓存/附牌，调用方禁日志。 */
export function readRootCredential(): { principal_id: string; token: string } | null {
  try {
    const d = JSON.parse(readFileSync(join(agoraHome(), ".agora", "root.json"), "utf8"));
    if (d === null || typeof d !== "object" || Array.isArray(d)) return null;
    if (new Set(Object.keys(d)).size !== 5
        || !["version", "principal_id", "session_id", "role", "token_file"]
          .every((k) => k in d)) return null;
    if (d.version !== 1 || d.role !== "root" || d.session_id !== null) return null;
    if (typeof d.principal_id !== "string" || !d.principal_id) return null;
    if (!safeRel(d.token_file)) return null;
    const token = readFileSync(join(agoraHome(), d.token_file), "utf8").trim();
    return token ? { principal_id: d.principal_id, token } : null;
  } catch {
    return null;
  }
}

/** worker tid 导出规则：principal_id 剥 pr-worker- 前缀（非前缀形原样）。 */
function tidOf(pid: string): string {
  return pid.startsWith("pr-worker-") ? pid.slice("pr-worker-".length) : pid;
}

/** v4 双态 boot 解析（Req: F399）：bootstrap ①bind／②直读；皆无→root.json。
 * bind 复用同一 operation_id（bind-pointer-<s目录>，与服务端 bind_pointer
 * 逐字一致）；state_conflict（指针保留）回 unknown 待窗后重试。cred 入缓存
 * 即返回 worker 判据。port null（lift 败态）①态不可行，②态/ root 面照常。 */
async function resolveInner(sid: string, cwd: string, port: number | null): Promise<PullResult> {
  const loc = locateBootstrap(sid);
  if (loc !== null) {
    let pointer: string | null = null;
    try {
      pointer = readFileSync(join(agoraHome(), loc.pointerRel), "utf8");
    } catch {
      pointer = null; // ②态常态：派发效果链已消费指针
    }
    let pid: string | null = null;
    if (pointer !== null) {
      const v = validatePointer(pointer, loc.pointerRel);
      if (v === null) return { reason: "unknown", cred: null }; // 伪/坏形/过期：拒读安全向
      if (v.session_id !== sid) return { reason: "unknown", cred: null }; // 归属不符
      pid = v.principal_id;
      // ①态：指针在（派发 bind 效果未跑/等待）→零 bearer 自证绑定
      if (port === null) return { reason: "unknown", cred: null };
      const r = await v4Call(port, "session", "bind", {
        principal_id: pid,
        session_id: sid,
        expected_binding_version: 0,
        pointer_file: loc.pointerRel,
      }, { operationId: `bind-pointer-${loc.sDir}` }); // 与服务端 bind_pointer 派生逐字一致
      if (r === null || r.ok === false) return { reason: "unknown", cred: null }; // state_conflict＝指针保留可重试；余错同安全向
    } else {
      pid = loc.pidSeg; // ②态：principal_id 取目录段
    }
    let token = "";
    try {
      token = readFileSync(join(agoraHome(), loc.tokenRel), "utf8").trim();
    } catch {
      token = "";
    }
    if (!token) return { reason: "unknown", cred: null };
    // ②态服务端核对（评审环 C 册 critical 收口——goal 的「直接读 token」被证伪：
    // bootstrap 目录布局是被辖方可写面，指针缺席不能自证）。持读得 token 调
    // heartbeat 验 (principal, session) 活绑定——伪牌 401→unknown fail-closed；
    // lift 败态（port null）同 unknown，禁静默铸牌。
    if (port === null) return { reason: "unknown", cred: null };
    // worker 形闸（复审 F3）：bootstrap 目录段须为 pr-worker- 派生形——root 牌
    // 不钉 session，heartbeat 验「牌有效」不验「牌属本会话」，root 形目录段＋
    // root 牌的伪造布局在此闸折断。
    if (!pid.startsWith("pr-worker-")) return { reason: "unknown", cred: null };
    const hb = await v4Call(port, "session", "heartbeat", {}, { token, sid });
    if (hb === null || hb.ok === false) return { reason: "unknown", cred: null };
    // 验属（复审 F3）：服务端认证主体须与目录段一致——root 牌（principal=
    // pr-root-bootstrap）或他 principal 的牌在此折断。
    if (hb.result.principal_id !== pid) return { reason: "unknown", cred: null };
    const cred: Cred = { token, sid, role: "worker", tid: tidOf(pid), envDir: cwd };
    cacheCredential(cred);
    return { reason: "worker", cred };
  }
  // 主会话回退：root.json 恰五键（零 v3 root.token 回退）；root 牌入缓存附牌。
  // Req: F406 容器 worker 环境闸：容器只读挂 AGORA_HOME 可达生产 root.json
  // （提权洞——root 牌即 dangerGate 全放行，DSH_APPROVAL_POLICY=never 下插件
  // 这道门是唯一护栏），AGORA_WORKER=1 时禁回退、容器 worker 只认 bootstrap
  // 双态；宿主会话不设此变量，行为不变。
  if (process.env.AGORA_WORKER === "1") return { reason: "unknown", cred: null };
  // 防降级覆盖（F298 防 role 翻转 v4 镜像）：缓存已有 worker 牌（inject 旧文本
  // 形等）→root.json 回退不得把它覆写成 root。
  if (peekCredentialRole(sid) === "worker") return { reason: "unknown", cred: null };
  const rc = readRootCredential();
  if (rc !== null) {
    // root.json 同为被辖方可写面（评审环 C 册 warning 收口）：持读得 token 服务端
    // 核对（root heartbeat 免 sid 头）后才铸 role=root 入缓存；败态 unknown。
    if (port === null) return { reason: "unknown", cred: null };
    const hb = await v4Call(port, "session", "heartbeat", {}, { token: rc.token });
    if (hb === null || hb.ok === false) return { reason: "unknown", cred: null };
    const cred: Cred = { token: rc.token, sid, role: "root", tid: rc.principal_id };
    cacheCredential(cred);
    return { reason: "root", cred };
  }
  return { reason: "unknown", cred: null };
}

/** 缓存未命中解析自愈（Req: F399）：命中即填缓存并返回；其余按判据枚举返回
 * cred=null＝走默认拒文案。单飞（ag-6099ba）＋30s 节流窗（窗内零盘扫——
 * 命中判据随缓存生效，窗内重复调用走缓存面不落此处）。 */
export async function resolveCredential(sid: string, cwd: string, port: number | null): Promise<PullResult> {
  const flight = inFlight.get(sid);
  if (flight) return flight;
  const now = Date.now();
  if (now - (pullSeen.get(sid) ?? 0) < PULL_INTERVAL_MS) {
    return { reason: "unknown", cred: null }; // 窗内零盘扫：安全向（命中已入缓存不至此）
  }
  for (const [k, ts] of pullSeen) { // 出账：只留窗内活跃 sid，防常驻进程无界增长
    if (now - ts >= PULL_INTERVAL_MS) {
      pullSeen.delete(k);
    }
  }
  pullSeen.set(sid, now);
  const p = resolveInner(sid, cwd, port).catch((): PullResult => {
    // 盘扫/解析链任何未预期异常＝unknown 安全向（B 册 R1：禁裸 ENOENT 逃逸
    // 成 tool.execute.before 拒绝——fail-closed 不泄漏本机路径）。
    return { reason: "unknown", cred: null };
  });
  inFlight.set(sid, p);
  try {
    return await p;
  } finally {
    inFlight.delete(sid);
  }
}

// ---- heartbeat（Req: F399）：附牌点 fire-and-forget；客户端 ~5s 节流，
// 服务端 5000ms 合并窗恒为频率权威；worker 牌才发（root session=None 发了必 401）。

const HEARTBEAT_INTERVAL_MS = 5_000;
const heartbeatSeen = new Map<string, number>(); // sid->上次发送时刻

/** 心跳 fire-and-forget：POST /api/v4/session/heartbeat（Bearer＋X-Agora-Session-Id，
 * 空 params，读操作零 operation_id）；一切败态静默吞（v4Call 内层全败态归
 * null）——绝不影响判定链。 */
export function heartbeatOnce(port: number, cred: Cred): void {
  if (cred.role !== "worker" || !cred.token) return;
  const now = Date.now();
  if (now - (heartbeatSeen.get(cred.sid) ?? 0) < HEARTBEAT_INTERVAL_MS) return;
  for (const [k, ts] of heartbeatSeen) { // 出账：只留窗内活跃 sid（同 pullSeen/audit 出账口径）
    if (now - ts >= HEARTBEAT_INTERVAL_MS) heartbeatSeen.delete(k);
  }
  heartbeatSeen.set(cred.sid, now);
  void v4Call(port, "session", "heartbeat", {}, { token: cred.token, sid: cred.sid });
}
