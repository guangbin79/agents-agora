/**
 * Req: F423 建单模型两档回填——daemon 零改动，判定核心 harness 无关（core/ 惯例）。
 * opencode.json 本插件 entry 的 options.model 两档（default/complex）由安装面写入；
 * 主会话建单不传 model＝default 档、传 "default"/"complex"＝换对应档全名、全名透传。
 * execute.before 改 ev.input 直达 MCP 服务端（附牌同款实证通道），agorad 只见全名。
 */

export interface ModelTiers {
  default?: string;
  complex?: string;
}

/** 非对象/两档全空→null；档值 trim；单档缺失→仅存档（不做 default→complex 回退）。 */
export function normalizeModelOptions(raw: unknown): ModelTiers | null {
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) return null;
  const rec = raw as Record<string, unknown>;
  const tier = (v: unknown): string | undefined => {
    if (typeof v !== "string") return undefined;
    const s = v.trim();
    return s === "" ? undefined : s;
  };
  const out: ModelTiers = {};
  const d = tier(rec["default"]);
  const c = tier(rec["complex"]);
  if (d !== undefined) out.default = d;
  if (c !== undefined) out.complex = c;
  return d === undefined && c === undefined ? null : out;
}

/**
 * 就地回填 input.execution.model（true＝已改；不动恒 false）：
 * worker 恒 false；opts null false；execution 缺失→创建再按缺省档填；
 * harness 显式非 opencode（dsh/pi）false——容器 worker 模型语义不同面；
 * model 缺省→default 档（档缺失不填不动）；"default"/"complex"→换对应档
 * （档缺失不动）；全名透传 false。
 */
export function resolveModelFill(
  input: Record<string, unknown>,
  role: string | undefined,
  opts: ModelTiers | null,
): boolean {
  if (role === "worker" || !opts) return false;
  const rawExec = input["execution"];
  const hasExec = rawExec !== undefined && rawExec !== null;
  if (hasExec && (typeof rawExec !== "object" || Array.isArray(rawExec))) return false;
  const exec = (hasExec ? rawExec : {}) as Record<string, unknown>;
  const harness = exec["harness"];
  if (typeof harness === "string" && harness !== "opencode") return false;
  const model = exec["model"];
  let tier: string | undefined;
  if (model === undefined || model === null || model === "") {
    tier = opts.default; // model 缺省→default 档（default 缺失则 undefined＝不填不动）
  } else if (model === "default") {
    tier = opts.default;
  } else if (model === "complex") {
    tier = opts.complex;
  } // else 全名→透传：tier 保持 undefined
  if (tier === undefined) return false;
  exec["model"] = tier;
  if (!hasExec) input["execution"] = exec;
  return true;
}
