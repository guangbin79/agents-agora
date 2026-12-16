/**
 * 拒绝审计异步上报（Req: F176→F399 v4 面）：shim 把判定链的拒绝事件
 * fire-and-forget 上报 agorad POST /api/v4/event/report（kind=gate_deny，
 * MACHINE_KINDS 机器面）——插件侧拒绝事件归中央事件账本（opencode 接线层为
 * 第一件；pi/dsh 后续 shim 同源复用本模块）。
 * 契约：节流同 (sid,tool,reason) 键 30s 窗至多一条、首次必发；operation_id
 * 由节流键＋窗派生（同键同窗稳定＝服务端幂等键；无冒号白字符集）；actor 恒
 * 取服务端认证主体（凭据即身份——载荷零 actor 字段，客户端伪造无效）；
 * fetch 失败/不可达一律静默吞——禁在判定路径 await、不得改变拒因文案与任何
 * 既有判定语义；无凭据（认证主体不可判）零上报；端口由接线层经 lift 既有
 * 机制探得传入，lift 败态零上报。
 */
import { createHash } from "node:crypto";
import { fold } from "./hook.ts";
import { v4Call } from "./lift.ts";
import type { Cred } from "./cred.ts";

export interface DenyReport {
  sid: string;
  tool: string;
  target: string;
  reason: string;
}

const WINDOW_MS = 30_000;
const CAPS = { sid: 128, tool: 64, target: 512, reason: 256 };
const seen = new Map<string, number>(); // "sid\x00tool\x00reason" → 上次上报时刻

/** 测试注入口：清节流窗。 */
export function resetAudit(): void {
  seen.clear();
}

/** F49 同款控制符压平（恰一行不可伪造）。覆盖面与服务端 _check_text 的
 * isprintable() 闸对齐（B 册 R2＋复审 F2）：C0/C1/DEL、Cf 格式字符族
 * （00AD/061C/180E/200B-200F/202A-202E/2060-2064/2066-206F/FEFF/FFF9-FFFB）、
 * Zl/Zp（2028/2029）、Zs 非 ASCII（00A0/1680/2000-200A/202F/205F/3000——NBSP
 * 渲染近似空格不可见）、代理对（/u 旗下整对原子转义）、PUA（E000-F8FF）、
 * 标签字符（E0020-E007F）、私用面 15/16（F0000-10FFFF）。残余缺口＝未赋值
 * Cn（无法枚举）——服务端拒收即该条上报丢失，与 v3 一次性语义同口径。 */
function flatten(s: string): string {
  return s.replace(
    /[\x00-\x1f\x7f-\x9f\u00a0\u00ad\u061c\u1680\u180e\u2000-\u200a\u200b-\u200f\u2028\u2029\u202a-\u202e\u202f\u205f\u2060-\u2064\u2066-\u206f\u3000\ud800-\udfff\ue000-\uf8ff\ufeff\ufff9-\ufffb\u{e0020}-\u{e007f}\u{f0000}-\u{10ffff}]/gu,
    (c) => "\\u" + c.codePointAt(0)!.toString(16).padStart(c.codePointAt(0)! > 0xffff ? 6 : 4, "0"),
  );
}

/** 压平后按字段上限截断（按码元切——压平已消除孤代理，UTF-16 slice 安全）。 */
function cap(s: string, n: number): string {
  return flatten(s).slice(0, n);
}

/** 拒绝上报（fire-and-forget，Req: F399 v4 event.report）：窗内同键静默跳过；
 * port null（lift 败态）或无凭据（认证主体不可判）零网络零占窗——lift/凭据
 * 恢复后首次拒绝照常首发；一切败态（拒连/超时/非 2xx/坏信封）吞掉。 */
export function reportDeny(port: number | null, cred: Cred | null | undefined, ev: DenyReport): void {
  if (port === null || !cred?.token) return;
  // 节流键与服务端同口径（压平＋截断后取键）——raw 键会因控制符/>256 尾部分裂
  // 占窗（服务端照丢＝客户端白发）；reason 可嵌模型可控 target 路径（wrongDoorHint）。
  const sid = cap(ev.sid, CAPS.sid);
  const tool = cap(ev.tool, CAPS.tool);
  const reason = cap(ev.reason, CAPS.reason);
  const key = `${sid}\x00${tool}\x00${reason}`;
  const now = Date.now();
  const last = seen.get(key);
  if (last !== undefined && now - last < WINDOW_MS) return;
  for (const [k, ts] of seen) { // 出账：只留窗内活跃键，防常驻进程无界增长
    if (now - ts >= WINDOW_MS) seen.delete(k);
  }
  seen.set(key, now);
  // target 折叠口径与 index 拒绝日志一致：fold()（空目标不折叠——resolve("")＝cwd 假路径）。
  // 空 target（bash 类 deny 无 filePath/path，B 册 R2-a）整体缺键——服务端
  // _check_text 拒空串 metadata 值，缺键＝合法缺席，禁占位伪造。
  const target = ev.target ? fold(ev.target) : "";
  // operation_id 由节流键＋窗派生（同键同窗稳定＝服务端幂等键；hex 无冒号）。
  const win = Math.floor(now / WINDOW_MS);
  const digest = createHash("sha256").update(`${key}\x00${win}`).digest("hex").slice(0, 16);
  void v4Call(port, "event", "report", {
    kind: "gate_deny",
    body: reason,
    metadata: {
      sid, tool, reason,
      ...(target ? { target: cap(target, CAPS.target) } : {}),
    },
    // 零 actor 字段：actor 恒服务端认证主体（MACHINE_KINDS 防伪闸，客户端传入即拒）
  }, {
    token: cred.token,
    sid: cred.sid,
    operationId: `gate-deny-${digest}`,
  }); // 一次性语义（与 v3 同口径）：发送败态静默吞；载荷经压平已服务端安全
  //（残余未赋值 Cn 缺口见 flatten 注），禁撤窗重试（复审 F2：churn 面）
}
