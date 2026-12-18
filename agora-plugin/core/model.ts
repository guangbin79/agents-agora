/**
 * Req: F423 建单模型两档回填——daemon 零改动，判定核心 harness 无关（core/ 惯例）。
 * opencode.json 本插件 entry 的 options.model 两档（default/complex）由安装面写入；
 * 主会话建单不传 model＝default 档、传 "default"/"complex"＝换对应档全名、全名透传。
 * execute.before 改 ev.input 直达 MCP 服务端（附牌同款实证通道），agorad 只见全名。
 * Req: F425 options 自读面——ctx.options 缺席时自读配置文件（readConfigModelOptions）。
 */
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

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
 * Req: F425 options 自读面——v2.6.3 未透传 ctx.options（探针实测 options 未达），
 * setup 缺席时自读配置：项目级 {cwd}/.opencode/ 下 .jsonc→.json、全局级
 * XDG_CONFIG_HOME‖~/.config 的 opencode/ 下 .json→.jsonc（与 AGORA_HOME 无关），
 * 项目覆盖全局。plugins 数组 dict 项 str(package) 以本插件部署目录（import.meta.url 上溯，
 * 禁硬编码）结尾即匹配，层内首匹配生效；options.model 非对象→本层无档继续
 * 下一层；坏 JSON→跳文件不抛（全异常→null→零行为差）。readFile/cwd 注入保
 * 纯函数可测（生产 readFileSync 包装缺省）。
 */
export function readConfigModelOptions(
  readFile: (path: string) => string = (p) => readFileSync(p, "utf8"),
  cwd: string = process.cwd(),
): ModelTiers | null {
  // <部署>/core/model.ts 经两次 dirname→部署目录 plugins/agora（install.sh 的 package 值同款无尾斜杠；Req: F426 发现目录装载，无 symlink 体操）
  const own = dirname(dirname(fileURLToPath(import.meta.url)));
  // Req: F425 评审轮：opencode 按 XDG_CONFIG_HOME 解析全局配置（HOME 不够，e2e 实证）
  const base = process.env.XDG_CONFIG_HOME || join(homedir(), ".config");
  const paths = [
    join(cwd, ".opencode", "opencode.jsonc"),
    join(cwd, ".opencode", "opencode.json"),
    join(base, "opencode", "opencode.json"),
    join(base, "opencode", "opencode.jsonc"),
  ];
  for (const path of paths) {
    let cfg: unknown;
    try {
      const text = readFile(path);
      try {
        cfg = JSON.parse(text);
      } catch {
        cfg = JSON.parse(stripJsonc(text)); // jsonc 注释剥离重试（串感知，值内 // 不误伤）
      }
    } catch {
      continue;
    }
    const plugins = (cfg as Record<string, unknown> | null)?.["plugins"];
    if (!Array.isArray(plugins)) continue;
    const hit = plugins.find((e) =>
      e !== null && typeof e === "object" && !Array.isArray(e) &&
      typeof (e as Record<string, unknown>)["package"] === "string" &&
      ((e as Record<string, unknown>)["package"] as string).endsWith(own));
    if (hit === undefined) continue;
    const opts = (hit as Record<string, unknown>)["options"];
    const tiers = normalizeModelOptions(
      opts !== null && typeof opts === "object" && !Array.isArray(opts)
        ? (opts as Record<string, unknown>)["model"] : undefined);
    if (tiers) return tiers; // 首匹配坏形→本层无档，落下一层
  }
  return null;
}

/** jsonc 注释剥离（串感知：串段原样拷贝含转义，行/块注释仅在串外剥）。 */
function stripJsonc(s: string): string {
  let out = "", i = 0;
  while (i < s.length) {
    const ch = s[i];
    if (ch === '"') {
      out += ch;
      for (i++; i < s.length; i++) {
        out += s[i];
        if (s[i] === "\\") { out += s[i + 1] ?? ""; i++; continue; }
        if (s[i] === '"') break;
      }
      i++;
      continue;
    }
    if (ch === "/" && s[i + 1] === "/") { // 行注释：剥至行界（\n 留给结构）
      while (i < s.length && s[i] !== "\n") i++;
      continue;
    }
    if (ch === "/" && s[i + 1] === "*") { // 块注释：剥至 */
      i += 2;
      while (i < s.length && !(s[i] === "*" && s[i + 1] === "/")) i++;
      i += 2;
      continue;
    }
    out += ch;
    i++;
  }
  return out;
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
