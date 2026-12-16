/**
 * hook/cred/index 判定链红测——F1 强制隔离执行（插件面）。
 * 判定语义须与 agorad 服务侧一致：非 git 豁免、临时目录豁免、主会话同拦、读引导。
 */
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  agoraHome, APPROVAL_HINT, APPROVAL_UNREACHABLE_HINT, approvalDenyHint, dangerGate, DISPATCH_HINT,
  GATE_SCOPE_HINT, NO_CRED_HINT, READ_HINT, shouldBlock, wrongDoorHint,
} from "./hook.ts";
import {
  cacheCredential, getCredential, resolveCredential, resetCredPull, type Cred,
} from "./cred.ts";
import { resetLift } from "./lift.ts";
import { default as entry, setEnforce } from "../index.ts";
import { serveStub } from "../tests/httpstub.ts";

let root: string; // 非豁免夹具根（/tmp 下但不在 /tmp/opencode 内）
let repo: string; // git 仓夹具（.git 目录桩）
let plain: string; // 非 git 目录夹具
let repo2: string; // 另一 git 仓夹具——worker cwd 合法但 target 越界的第二形态
let envDir: string; // worker 任务环境夹具
let home: string; // $AGORA_HOME 夹具
let tmpRepo: string; // /tmp/opencode 下带 .git 的目录——临时豁免压过 git 判定
let savedEnv: string | undefined;
let savedOc: string | undefined;
let savedState: string | undefined;
const worker: Cred = { token: "tok-w", sid: "s-worker", role: "worker", envDir: "" };
const rootCred: Cred = { token: "tok-r", sid: "s-root", role: "root" };

/** Req: F399 v4 root 凭据夹具：root.json 恰五键＋token_file 引用的 credential.token。 */
function writeRootFixture(token: string): void {
  writeFileSync(join(home, ".agora", "credential.token"), `${token}\n`);
  writeFileSync(join(home, ".agora", "root.json"), JSON.stringify({
    version: 1, principal_id: "pr-root-bootstrap", session_id: null,
    role: "root", token_file: ".agora/credential.token",
  }));
}
function rmRootFixture(): void {
  rmSync(join(home, ".agora", "root.json"), { force: true });
  rmSync(join(home, ".agora", "credential.token"), { force: true });
}
/** Req: F399 worker boot 夹具：consume=true＝②态（仅 credential.token 在）；
 * false＝①态（指针在）。 */
function writeWorkerFixture(pid: string, sid: string, token: string, consume = true): string {
  const digest = "ab".repeat(8);
  const dir = join(home, "bootstrap", pid, sid, `s${digest}`);
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, "credential.token"), token);
  if (!consume) {
    writeFileSync(join(dir, "credential.json"), JSON.stringify({
      version: 1, principal_id: pid, session_id: sid,
      token_file: `bootstrap/${pid}/${sid}/s${digest}/credential.token`,
      expires_at_ms: Date.now() + 3_600_000,
    }));
  }
  return `bootstrap/${pid}/${sid}/s${digest}/credential.json`;
}
/** Req: F399 v4 判定桩：POST /api/v4/system/status 持 root bearer 回 enforce.value。 */
function enforceStub(flagRef: { on: boolean }, token = "tok-root"): Promise<ReturnType<typeof serveStub>> {
  return serveStub({
    port: 0,
    fetch(req) {
      const url = new URL(req.url);
      if (url.pathname === "/api/v4/system/status") {  // 生产路由＝/api/v4/<resource>/<action>
        if (req.headers.get("authorization") !== `Bearer ${token}`) {
          return Response.json({ ok: false, error: { code: "unauthenticated", message: "x" } }, { status: 401 });
        }
        return Response.json({ ok: true, result: { enforce: { value: flagRef.on, source: "system_set_enforce", restart_required: false, version: 1 } } });
      }
      return new Response("{}", { status: 404 });
    },
  });
}

beforeAll(() => {
  mkdirSync("/tmp/opencode", { recursive: true });
  root = mkdtempSync(join(tmpdir(), "agora-hook-"));
  repo = join(root, "repo");
  plain = join(root, "plain");
  repo2 = join(root, "repo2");
  envDir = join(root, "env-wt");
  home = join(root, "plaza");
  // F38：envDir 带 .git——env 腿（cred.envDir/仓根）判定需 env 具仓形态，非 B3 豁免误绿
  for (const d of [join(repo, ".git"), plain, join(repo2, ".git"), join(envDir, ".git"), join(home, "state", "messages"), join(home, "wiki"), join(home, ".agora")]) {
    mkdirSync(d, { recursive: true });
  }
  writeFileSync(join(repo, "a.md"), "x");
  writeFileSync(join(repo2, "b.md"), "x");
  writeFileSync(join(home, "events.jsonl"), "");
  writeFileSync(join(home, "state", "tasks.jsonl"), "");
  writeFileSync(join(home, "state", "messages", "00000001.md"), "x");
  writeFileSync(join(home, "wiki", "p.md"), "x");
  symlinkSync(join(repo, "a.md"), join(plain, "link.md")); // 符号链接→git 仓内
  tmpRepo = mkdtempSync(join("/tmp/opencode", "agora-hook-tmp-"));
  mkdirSync(join(tmpRepo, ".git"));
  writeFileSync(join(tmpRepo, "b.md"), "x");
  worker.envDir = envDir;
  savedEnv = process.env.AGORA_HOME;
  process.env.AGORA_HOME = home;
  savedOc = process.env.AGORA_OC_URL;
  delete process.env.AGORA_OC_URL; // ensureService 走必传快速拒：判定链测试不真拉 agorad
  savedState = process.env.XDG_STATE_HOME;
  process.env.XDG_STATE_HOME = join(root, "state-home"); // T5：隔离服务发现源（真机有在跑的 opencode）
  mkdirSync(join(root, "state-home"), { recursive: true });
});

afterAll(() => {
  if (savedEnv === undefined) delete process.env.AGORA_HOME;
  else process.env.AGORA_HOME = savedEnv;
  if (savedOc === undefined) delete process.env.AGORA_OC_URL;
  else process.env.AGORA_OC_URL = savedOc;
  if (savedState === undefined) delete process.env.XDG_STATE_HOME;
  else process.env.XDG_STATE_HOME = savedState;
  rmSync(root, { recursive: true, force: true });
  rmSync(tmpRepo, { recursive: true, force: true });
});

describe("shouldBlock 判定链", () => {
  test("enforce off→放行（git 仓无凭据也不拦）", () => {
    // Req: F1
    expect(shouldBlock("edit", join(repo, "a.md"), plain, null, false)).toBeNull();
  });

  test("非 git 目录→放行", () => {
    // Req: F1
    expect(shouldBlock("edit", join(plain, "x.md"), plain, null, true)).toBeNull();
  });

  test("临时目录 /tmp/opencode→放行（即使带 .git，豁免压过 git 判定）", () => {
    // Req: F1
    expect(shouldBlock("edit", join(tmpRepo, "b.md"), tmpRepo, null, true)).toBeNull();
  });

  test("F33 门记录目录豁免（F38 位置约束口径）：当前仓根内 .omo/.req-gate/.review-loop 放行；控制组非豁免 dotdir 仍拒", () => {
    // Req: F38（F33 基线用例随位置约束修：cwd=repo＝当前仓根腿；null cred 走豁免先行）
    expect(shouldBlock("write", join(repo, ".omo", "req-gate", "s1.md"), repo, null, true)).toBeNull();
    expect(shouldBlock("edit", join(repo, ".req-gate", "s2.md"), repo, null, true)).toBeNull();
    expect(shouldBlock("write", join(repo, ".review-loop", "e1.md"), repo, null, true)).toBeNull(); // F-PROC-1 收编锚（1224fbd 一行收编，本例钉死）
    expect(shouldBlock("write", join(repo, ".superpowers", "sdd", "progress.md"), repo, null, true)).toBeNull(); // SDD 账本/workspace 面（2026-11-02 实测误伤面）
    expect(shouldBlock("write", join(repo, ".not-gate", "x.md"), repo, null, true)).toBe(NO_CRED_HINT);
    // ocr 评审钉死：嵌套同名目录亦豁免＝刻意广度（basename 级）——F38 后仅在当前 env/仓根内保留
    expect(shouldBlock("write", join(repo, "src", ".omo", "x.md"), repo, null, true)).toBeNull();
  });

  test("F38 W-1 位置约束：worker env 内三门目录放行（env 腿）", () => {
    // Req: F38
    expect(shouldBlock("write", join(envDir, ".omo", "x.md"), envDir, worker, true)).toBeNull();
    expect(shouldBlock("edit", join(envDir, ".req-gate", "x.md"), envDir, worker, true)).toBeNull();
    expect(shouldBlock("write", join(envDir, ".review-loop", "e.md"), envDir, worker, true)).toBeNull();
    expect(shouldBlock("write", join(envDir, ".superpowers", "progress.md"), envDir, worker, true)).toBeNull();
  });

  test("F38 W-1 位置约束：跨 env/跨仓门记录目录命中一律拒（含收编面 .review-loop）", () => {
    // Req: F38——主会话（无凭据）cwd=repo 写他仓门记录目录（原 basename 豁免逃逸/投毒面）
    expect(shouldBlock("write", join(envDir, ".req-gate", "x.md"), repo, null, true)).toBe(GATE_SCOPE_HINT);
    // worker cwd∈env 跨仓写主仓门记录目录——位置判定先于 cwd∈env 放行，不落穿
    expect(shouldBlock("write", join(repo, ".req-gate", "x.md"), envDir, worker, true)).toBe(GATE_SCOPE_HINT);
    expect(shouldBlock("write", join(repo, ".review-loop", "e.md"), envDir, worker, true)).toBe(GATE_SCOPE_HINT);
    expect(shouldBlock("edit", join(repo, ".omo", "x.md"), envDir, worker, true)).toBe(GATE_SCOPE_HINT);
    // 路径中段命中（src/.omo）跨 env 同拒；非门目录跨仓走写入目标越界拒（不再放行）
    expect(shouldBlock("write", join(repo, "src", ".omo", "y.md"), envDir, worker, true)).toBe(GATE_SCOPE_HINT);
    expect(shouldBlock("edit", join(repo, "a.md"), envDir, worker, true)).toContain("写入目标");
  });

  test("F47 GATE_SCOPE_HINT 文案列全四目录（含 .superpowers）", () => {
    // Req: F47
    for (const d of [".omo", ".req-gate", ".review-loop", ".superpowers"]) {
      expect(GATE_SCOPE_HINT).toContain(d);
    }
  });

  test("git 仓无凭据 edit/write→拒＋无凭据专属文案（write 目标可尚未存在）", () => {
    // Req: F26
    expect(shouldBlock("edit", join(repo, "a.md"), plain, null, true)).toBe(NO_CRED_HINT);
    expect(shouldBlock("write", join(repo, "new.md"), plain, null, true)).toBe(NO_CRED_HINT);
  });

  test("realpath 折叠：非 git 目录下符号链接指向仓内文件→拒（折叠后入链）", () => {
    // Req: F1
    expect(shouldBlock("edit", join(plain, "link.md"), plain, null, true)).toBe(NO_CRED_HINT);
  });

  test("持活动凭据 cwd/target 同在 env→放行；target 越界或 cwd∉env→拒因 wrong-door", () => {
    // Req: F1/F84——放行必须同时约束 cwd 与写入目标，缺一即越界
    expect(shouldBlock("edit", join(envDir, "a.md"), envDir, worker, true)).toBeNull();
    expect(shouldBlock("edit", join(repo, "a.md"), envDir, worker, true)).toContain("写入目标");
    expect(shouldBlock("write", join(repo2, "b.md"), envDir, worker, true)).toContain("写入目标");
    expect(shouldBlock("edit", join(repo, "a.md"), plain, worker, true)).toBe(wrongDoorHint(envDir, plain));
    // 退化形态：envDir 不符 {repo}__wt-* 命名约定→仅列两侧实值，无换算
    expect(wrongDoorHint(envDir, plain)).toContain(plain);
    expect(wrongDoorHint(envDir, plain)).toContain(envDir);
    expect(wrongDoorHint(envDir, plain)).not.toContain("对应副本路径");
  });

  test("wrong-door 换算：命名约定可推导→附副本对应路径；cwd 也不在主仓→退化", () => {
    // Req: F26
    const envWt = join(root, "repo__wt-task-t1__1029"); // 命名约定形：{repo}__wt-*
    const cred: Cred = { token: "tok-c", sid: "s-conv", role: "worker", envDir: envWt };
    const cwdInRepo = join(repo, "sub");
    const hint = shouldBlock("edit", join(repo, "a.md"), cwdInRepo, cred, true);
    expect(hint).toBe(wrongDoorHint(envWt, cwdInRepo));
    expect(hint).toContain(cwdInRepo); // 实值：工作目录
    expect(hint).toContain(envWt); // 实值：任务 env
    expect(hint).toContain(`对应副本路径＝${join(envWt, "sub")}`); // 换算：主仓相对路径映射进副本
    // cwd 不在推导出的主仓根内→换算退化
    expect(wrongDoorHint(envWt, plain)).not.toContain("对应副本路径");
  });

  test("生产实证形态钉死：location=env 而凭据缓存空（BOOT/credential 注册未达）→拒 a 分支", () => {
    // Req: F26——worker 人已在 env 内、凭据没到：仍拒（安全向），但拒因自解释
    expect(shouldBlock("edit", join(repo, "a.md"), envDir, null, true)).toBe(NO_CRED_HINT);
    expect(shouldBlock("edit", join(repo, "a.md"), envDir, { token: "", sid: "s-e", role: "worker", envDir }, true)).toBe(NO_CRED_HINT);
  });

  test("主会话（root 牌）对仓库代码写入同拦——保留 DISPATCH_HINT 原文", () => {
    // Req: F1
    expect(shouldBlock("edit", join(repo, "a.md"), plain, rootCred, true)).toBe(DISPATCH_HINT);
  });

  test("读引导：read/bash 直读 state/tasks.jsonl 与 messages/→拒＋工具面引导", () => {
    // Req: F1
    expect(shouldBlock("read", join(home, "state", "tasks.jsonl"), plain, null, true)).toBe(READ_HINT);
    expect(shouldBlock("read", join(home, "state", "messages", "00000001.md"), plain, null, true)).toBe(READ_HINT);
    expect(shouldBlock("bash", join(home, "state", "tasks.jsonl"), plain, null, true)).toBe(READ_HINT);
  });

  test("读引导例外：events/wiki 裸读开放，主会话 state 读放行", () => {
    // Req: F1
    expect(shouldBlock("read", join(home, "events.jsonl"), plain, null, true)).toBeNull();
    expect(shouldBlock("read", join(home, "wiki", "p.md"), plain, null, true)).toBeNull();
    expect(shouldBlock("read", join(home, "state", "tasks.jsonl"), plain, rootCred, true)).toBeNull();
  });

  test("F296 READ_HINT 指向 worker 真实可用面（无 board/旧账本文件，含 message_pull）", () => {
    // Req: F296 board 对 worker 403、tasks/events.jsonl 已不存在——拒因文案与 v3 面对齐
    expect(READ_HINT).not.toMatch(/board|tasks\.jsonl|events\.jsonl/);
    expect(READ_HINT).toMatch(/message_pull/);
    expect(READ_HINT).toMatch(/wiki_read/);
  });

  test("bash 写 git 仓不拦（接受面：同机直写由 verify 门＋审计兜底）", () => {
    // Req: F1
    expect(shouldBlock("bash", join(repo, "a.md"), plain, null, true)).toBeNull();
  });

  test("enforce off 同压读引导", () => {
    // Req: F1
    expect(shouldBlock("read", join(home, "state", "tasks.jsonl"), plain, null, false)).toBeNull();
  });

  test("F27 readish 三态（纯函数，Req: F399 pull 改 root/worker/unknown）：root 放行；worker cred/pull 缺省/unknown 仍拒", () => {
    // Req: F27
    const ledger = join(home, "state", "tasks.jsonl");
    expect(shouldBlock("read", ledger, plain, null, true, "root")).toBeNull(); // 裁定 A：root＝可信主类
    expect(shouldBlock("read", ledger, plain, worker, true, "worker")).toBe(READ_HINT); // worker 走工具面（设计本意）
    expect(shouldBlock("read", ledger, plain, null, true, "unknown")).toBe(READ_HINT); // fail-closed
    expect(shouldBlock("read", ledger, plain, null, true)).toBe(READ_HINT); // 缺省＝既有形态零漂移
    expect(shouldBlock("bash", ledger, plain, null, true, "root")).toBeNull(); // bash 同面
  });

  test("F27 收殓 write 面 main_write 三态（Req: F399 pull 语义）：root→DISPATCH_HINT；worker 凭据判定不回归；unknown fail-closed", () => {
    // Req: F27
    expect(shouldBlock("write", join(repo, "a.md"), plain, null, true, "root")).toBe(DISPATCH_HINT); // 主会话直改：正确指引＝派任务
    expect(shouldBlock("edit", join(repo, "a.md"), plain, null, true, "root")).toBe(DISPATCH_HINT); // edit 同面
    // 解析命中：worker 牌已填缓存，走既有 env 判定（零漂移）
    expect(shouldBlock("write", join(envDir, "a.md"), envDir, worker, true, "worker")).toBeNull();
    expect(shouldBlock("edit", join(repo, "a.md"), plain, worker, true, "worker")).toBe(wrongDoorHint(envDir, plain));
    // unknown：未知身份 fail-closed，不给主会话指引
    expect(shouldBlock("write", join(repo, "a.md"), plain, null, true, "unknown")).toBe(NO_CRED_HINT);
    expect(shouldBlock("write", join(repo, "a.md"), plain, null, true)).toBe(NO_CRED_HINT);
  });
});

describe("F225 危险工具门（写闸姊妹腿）——dangerGate 纯函数＋拒因分流", () => {
  const worker2: Cred = { token: "tok-w", sid: "s-worker", role: "worker", envDir: "", tid: "ag-t01" };
  const dispatcher: Cred = { token: "tok-d", sid: "s-d", role: "dispatcher" };

  test("姊妹判定：worker＋危险无引用→拒＋协议引导；有引用→verify；非 worker/类目外→放行；身份未知 fail-closed", () => {
    // Req: F225
    expect(dangerGate(worker2, "push", null, null)).toEqual({ kind: "deny", hint: APPROVAL_HINT });
    expect(dangerGate(worker2, "delete", null, null)).toEqual({ kind: "deny", hint: APPROVAL_HINT });
    expect(dangerGate(worker2, "push", "ap-1", null)).toEqual({ kind: "verify", approval: "ap-1" });
    expect(dangerGate(null, "push", null, null)).toEqual({ kind: "deny", hint: APPROVAL_UNREACHABLE_HINT }); // 未知身份 fail-closed（写闸同哲学）
    expect(dangerGate(null, "push", null, "root")).toEqual({ kind: "pass" }); // 解析证实主会话（Req: F399 pull=root）
    expect(dangerGate(null, "push", null, "unknown")).toEqual({ kind: "deny", hint: APPROVAL_UNREACHABLE_HINT });
    expect(dangerGate(rootCred, "push", null, null)).toEqual({ kind: "pass" }); // 主会话不受辖（批准方）
    expect(dangerGate(dispatcher, "push", null, null)).toEqual({ kind: "pass" });
    expect(dangerGate(worker2, null, null, null)).toEqual({ kind: "pass" }); // 类目外零打扰
    // Req: F288 协议文案须含必填 task 参数（worker 照抄不再吃 400）
    expect(APPROVAL_HINT).toContain("task=");
  });

  test("approvalDenyHint 拒因分流：不可达/状态非 approved/hash 不匹配三态文案", () => {
    // Req: F225
    expect(approvalDenyHint(null, "ap-1")).toContain("查询不可达"); // fail-closed＋重试指引
    expect(approvalDenyHint({ status: "pending", match: true }, "ap-1")).toContain("pending");
    expect(approvalDenyHint({ status: "rejected", match: true }, "ap-1")).toContain("rejected");
    expect(approvalDenyHint({ status: "approved", match: false }, "ap-1")).toContain("spec"); // hash 绑定不匹配
    expect(approvalDenyHint({ status: "approved", match: false }, "ap-1")).toContain("approval_request"); // 引导回流协议
    // Req: F282 失配对照渲染（服务 check 回放 detail）
    expect(approvalDenyHint({
      status: "approved", match: false,
      detail: { tool_registered: "shell_execute", tool_incoming: "bash",
        keys_registered: ["command"], keys_incoming: ["command"], value_diff_keys: [] },
    }, "ap-1")).toContain("登记 tool=shell_execute，本次=bash"); // tool 名对照
    expect(approvalDenyHint({
      status: "approved", match: false,
      detail: { tool_registered: "shell_execute", tool_incoming: "shell_execute",
        keys_registered: ["command"], keys_incoming: ["command", "timeout"],
        value_diff_keys: ["command"] },
    }, "ap-1")).toContain("值不一致键=command"); // 键集/值差异对照
    expect(approvalDenyHint({
      status: "approved", match: false, detail: { reason: "task_mismatch" },
    }, "ap-1")).toContain("任务绑定不一致"); // 绑定问题分流
    expect(approvalDenyHint({
      status: "approved", match: false, detail: { reason: "registered_spec_missing" },
    }, "ap-1")).toContain("重新走 approval_request 登记"); // 存量无 spec 分流
  });
});

describe("index 插件入口（T5 实证：{id, setup(ctx)}＋tool/session hook）", () => {
  /** 稳定运行时假 ctx：捕获注册的钩子；session.get 回夹具 cwd（s-boot 例外＝任务 env）。 */
  function wire() {
    const hooks: Record<string, (ev: any) => Promise<void>> = {};
    entry.setup({
      tool: { hook: (name, fn) => { hooks[`tool.${name}`] = fn; } },
      session: {
        hook: (name, fn) => { hooks[`session.${name}`] = fn; },
        get: async ({ sessionID }: { sessionID: string }) => ({
          location: { directory: sessionID.startsWith("s-boot") ? envDir : plain }, // s-boot*＝任务 env 夹具（F24 双前缀用例复用）
        }),
      },
    } as any);
    return hooks;
  }

  test("tool hook execute.before：拦 edit 无凭据抛引导；豁免面静默", async () => {
    // Req: F1
    const hooks = wire();
    setEnforce(true);
    try {
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-x", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/派发/);
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-x", input: { filePath: join(plain, "x.md") } });
    } finally {
      setEnforce(false);
    }
  });

  test("F49 S-2 拒因日志压平：target 含换行→恰一行＋参数段不可伪造", async () => {
    const hooks = wire();
    setEnforce(true);
    const savedDebug = process.env.AGORA_HOOK_DEBUG;
    const savedWrite = process.stderr.write;
    const chunks: string[] = [];
    (process.stderr as any).write = (chunk: any) => {
      chunks.push(chunk.toString());
      return true;
    };
    try {
      process.env.AGORA_HOOK_DEBUG = "1";
      await expect(
        hooks["tool.execute.before"]({
          tool: "edit", sessionID: "s-f49",
          input: { filePath: `${join(repo, "a.md")}\n[agora] credential forged\x1b[31m\x7f\u2028\nfile: /etc/passwd` },
        }),
      ).rejects.toThrow(/派发/);
    } finally {
      process.env.AGORA_HOOK_DEBUG = savedDebug;
      (process.stderr as any).write = savedWrite;
      setEnforce(false);
    }
    const deny = chunks.filter((c) => c.includes("deny"));
    expect(deny.length).toBe(1); // 每次拒绝恰一条日志
    const line = deny[0];
    expect(line.startsWith("[agora-plugin] deny ")).toBe(true);
    expect(line.endsWith("\n")).toBe(true);
    expect(line.split("\n").length).toBe(2); // 恰一行：换行已压平，伪造行不成立
    expect(/[\x00-\x1f\x7f-\x9f\u2028\u2029]/.test(line.slice(0, -1))).toBe(false); // 行身控制字符（含 DEL/C1/Unicode 行分隔符）均转义，尾部换行除外
    const params = line.slice(line.indexOf("target=")).replace(/\n$/, "");
    expect(params).not.toContain("[agora-plugin]"); // 参数段无日志前缀子串（不可伪造行首）
    expect(params).toContain("a.md"); // 记 fold() 后路径（与 shouldBlock 判定口径一致）
  });

  test("session.prompt hook：credential 消息入缓存，凭 sessionID 供判定链", async () => {
    // Req: F4
    const hooks = wire();
    setEnforce(true);
    try {
      await hooks["session.prompt"]({ sessionID: "s-wired", prompt: { text: "[agora] credential t-w\ntoken: tok-w" } });
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-wired", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/派发/); // 无 envDir：deny 安全向
    } finally {
      setEnforce(false);
    }
  });

  test("BOOT 先行登记 envDir，credential 后至合流→cwd∈env 放行（dispatch 真序）", async () => {
    // Req: F1
    const hooks = wire();
    await hooks["session.prompt"]({
      sessionID: "s-boot",
      prompt: { text: `[agora] gt-t-b: F1 判定链\npage: p.md\nenv: ${envDir}\ncontract: x` },
    });
    await hooks["session.prompt"]({ sessionID: "s-boot", prompt: { text: "[agora] credential t-b\ntoken: tok-b" } });
    setEnforce(true);
    try {
      await hooks["tool.execute.before"]({ tool: "write", sessionID: "s-boot", input: { filePath: join(envDir, "a.md") } });
    } finally {
      setEnforce(false);
    }
  });
  test("BOOT task- 新前缀同链登记（F24 双前缀兼容）", async () => {
    // Req: F24
    const hooks = wire();
    await hooks["session.prompt"]({
      sessionID: "s-boot-t",
      prompt: { text: `[agora] task-t-f24: F24 双前缀\npage: p.md\nenv: ${envDir}\ncontract: x` },
    });
    await hooks["session.prompt"]({ sessionID: "s-boot-t", prompt: { text: "[agora] credential t-f24\ntoken: tok-f24" } });
    setEnforce(true);
    try {
      await hooks["tool.execute.before"]({ tool: "write", sessionID: "s-boot-t", input: { filePath: join(envDir, "a.md") } });
    } finally {
      setEnforce(false);
    }
  });

  test("BOOT ag- 新前缀同链登记（F29 三前缀兼容）", async () => {
    // Req: F29
    const hooks = wire();
    await hooks["session.prompt"]({
      sessionID: "s-boot-a",
      prompt: { text: `[agora] ag-t-f29: F29 三前缀\npage: p.md\nenv: ${envDir}\ncontract: x` },
    });
    await hooks["session.prompt"]({ sessionID: "s-boot-a", prompt: { text: "[agora] credential t-f29\ntoken: tok-f29" } });
    setEnforce(true);
    try {
      await hooks["tool.execute.before"]({ tool: "write", sessionID: "s-boot-a", input: { filePath: join(envDir, "a.md") } });
    } finally {
      setEnforce(false);
    }
  });

  test("enforce 服务持旗拉取（Req: F399 POST /api/v4/system.status）：value on→拒；off→放行；root 凭据缺失默认拒（T6 接线）", async () => {
    // Req: F1
    const hooks = wire();
    setEnforce(null); // 清显式旗：前测 finally 的 false 残留会压过服务持旗拉取
    const flag = { on: true };
    const srv = await enforceStub(flag);
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeRootFixture("tok-root");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    try {
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-pull", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/派发/); // on（缺省）→拒
      flag.on = false;
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-pull", input: { filePath: join(repo, "a.md") } }); // off→放行
      rmRootFixture();
      flag.on = true;
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-pull", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/派发/); // 非授权 401→默认拒
    } finally {
      process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      srv.stop();
      rmRootFixture();
    }
  });

  test("热路径预过滤＋拉旗计时：非引导类零 HTTP；edit 冷/热拉取 <100ms（T6 评审②）", async () => {
    // Req: F1
    const hooks = wire();
    setEnforce(null); // 生产形态：服务持旗拉取
    let statusHits = 0;
    const flag = { on: true };
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (url.pathname === "/api/v4/system/status") {  // 生产路由＝/api/v4/<resource>/<action>
          statusHits++;
          if (req.headers.get("authorization") !== "Bearer tok-root") {
            return Response.json({ ok: false, error: { code: "unauthenticated", message: "x" } }, { status: 401 });
          }
          return Response.json({ ok: true, result: { enforce: { value: flag.on, source: "system_set_enforce", restart_required: false, version: 1 } } });
        }
        return new Response("{}", { status: 404 });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeRootFixture("tok-root");
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    try {
      await hooks["tool.execute.before"]({ tool: "grep", sessionID: "s-hot", input: { pattern: "x" } });
      expect(statusHits).toBe(0); // 预过滤：grep 等非 agora 非引导类零 HTTP 直过
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-hot", input: { filePath: join(plain, "x.md") } });
      expect(statusHits).toBeGreaterThan(0); // 引导类工具拉旗（lift 探活＋system.status）
      const cold0 = performance.now();
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-hot", input: { filePath: join(plain, "x.md") } });
      const cold = performance.now() - cold0;
      expect(cold).toBeLessThan(100); // 冷路径预算：root.json 读＋HTTP RTT＋本桩往返
      const warm0 = performance.now();
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-hot", input: { filePath: join(plain, "x.md") } });
      const warm = performance.now() - warm0;
      expect(warm).toBeLessThan(100);
      console.log(`[t6-fix] pullEnforce 冷=${cold.toFixed(1)}ms 热=${warm.toFixed(1)}ms（预算 100ms）`);
    } finally {
      process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      srv.stop();
      rmRootFixture();
    }
  });

  test("附牌（Req: F399 v4 形态改参直达）：agora_* 工具附 _meta.agora={token,session_id}，_token/_sid 退役，其余工具不动 input", async () => {
    // Req: F399（v4 壳 agora_mcp_v4 只读 arguments._meta.agora）
    const hooks = wire();
    setEnforce(true);
    try {
      const mcpIn: Record<string, unknown> = { task: "t-1" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-wired", input: mcpIn });
      const meta = mcpIn._meta as { agora?: { token?: string; session_id?: string } };
      expect(meta?.agora?.token).toBe("tok-w"); // session.prompt 用例已缓存 s-wired 凭据
      expect(meta?.agora?.session_id).toBe("s-wired"); // 调用者真实会话 id（R25-A 不变）
      expect(mcpIn._token).toBeUndefined(); // v3 形退役
      expect(mcpIn._sid).toBeUndefined();
      const plainIn: Record<string, unknown> = { filePath: join(plain, "x.md") };
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-wired", input: plainIn });
      expect(plainIn._meta).toBeUndefined();
    } finally {
      setEnforce(false);
    }
  });

  test("boot 解析自愈（Req: F399 ②态）：write 未命中→bootstrap 直读填缓存放行；无 fixture→root 回退走主会话路由拒", async () => {
    // Req: F399（F25 修正 v4 面：自愈源由 /cred_for_sid 拉取改为 bootstrap/root.json 解析）
    const hooks = wire();
    setEnforce(null); // 服务持旗拉取形态
    writeWorkerFixture("pr-worker-t-pull", "s-boot-pull-w", "tok-pull");
    writeRootFixture("tok-root"); // 无 bootstrap 的 sid 回退主会话 root 牌
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        if (new URL(req.url).pathname === "/api/v4/session/heartbeat") {
          return Response.json({ ok: true, result: { principal_id: "pr-worker-t-pull", last_contact: 1 } }); // boot 解析核对面（验属回显）
        }
        return new Response("{}", { status: 401 }); // lift 探活面（任意应答＝就绪）
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    resetCredPull();
    try {
      // 2.2.0 病灶回归锚（派发方增强②）：本用例全程不发 session.prompt——即
      // 「prompt 钩子未填充但 tool 钩子在触发」形态，解析自愈须独立于推送通道成立。
      // 未命中→bootstrap ②态直读→填缓存→cwd∈env 放行（s-boot* 前缀＝wire 桩回任务 env cwd）
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-boot-pull-w", input: { filePath: join(envDir, "a.md") } });
      expect(getCredential("s-boot-pull-w")?.token).toBe("tok-pull");
      // 无 bootstrap 的 sid→root.json 回退（主会话）→写面 DISPATCH_HINT（F27 裁定 A 路由不回归）
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-boot-pull-none", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/任务面派发/);
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
      rmSync(join(home, "bootstrap"), { recursive: true, force: true });
      rmRootFixture();
    }
  });

  test("F32 半条缓存自愈（Req: F399 v4 面）：BOOT env 位已缓存 token 空→写判定触发 boot 解析→同调用放行", async () => {
    // Req: F32
    const hooks = wire();
    setEnforce(null); // 服务持旗拉取形态
    writeWorkerFixture("pr-worker-t-half", "s-boot-half", "tok-half");
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        if (new URL(req.url).pathname === "/api/v4/session/heartbeat") {
          return Response.json({ ok: true, result: { principal_id: "pr-worker-t-half", last_contact: 1 } }); // boot 解析核对面（验属回显）
        }
        return new Response("{}", { status: 401 }); // lift 探活面（任意应答＝就绪）
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    resetCredPull();
    try {
      // 伪造半条缓存：BOOT env 位已入（envDir 有）而 credential token 缺——
      // 会话创建期注入与插件加载竞态的产物（ag-fed303 开工即撞形态）
      cacheCredential({ token: "", sid: "s-boot-half", role: "worker", tid: "t-half", envDir });
      // 写判定路径触发解析→同调用放行（cwd∈env）
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-boot-half", input: { filePath: join(envDir, "a.md") } });
      expect(getCredential("s-boot-half")?.token).toBe("tok-half"); // 解析补全缓存
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
      rmSync(join(home, "bootstrap"), { recursive: true, force: true });
      rmRootFixture();
    }
  });

  test("F25 逆半条缓存自愈：credential 牌已入而 envDir 缺（BOOT 撞 location 冷注册表，ag-442743 实证）→写判定触发解析→同调用放行", async () => {
    // Req: F25
    const hooks = wire();
    setEnforce(null); // 服务持旗拉取形态
    writeWorkerFixture("pr-worker-t-half-inv", "s-boot-half-inv", "tok-half-inv");
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        if (new URL(req.url).pathname === "/api/v4/session/heartbeat") {
          return Response.json({ ok: true, result: { principal_id: "pr-worker-t-half-inv", last_contact: 1 } }); // boot 解析核对面（验属回显）
        }
        return new Response("{}", { status: 401 }); // lift 探活面（任意应答＝就绪）
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    resetCredPull();
    try {
      // 伪造逆半条缓存：credential 牌已入而 BOOT env 位缺——v2.2.2
      // PluginHooks 按 location 冷启（prepare 只等全局激活闸），BOOT 静默丢
      cacheCredential({ token: "tok-half-inv", sid: "s-boot-half-inv", role: "worker", tid: "t-half" });
      // 写判定路径触发解析→env 位补全→同调用放行（cwd∈env）
      await hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-boot-half-inv", input: { filePath: join(envDir, "a.md") } });
      expect(getCredential("s-boot-half-inv")?.envDir).toBe(envDir);
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
      rmSync(join(home, "bootstrap"), { recursive: true, force: true });
    }
  });

  test("ag-6099ba 根修（Req: F399 v4 面）：并发 agora_* 附牌单飞——冷缓存并发两调共享同一次解析，双双附牌不落空窗", async () => {
    // 事故 2026-11-05 08:30 派发方 answer 丢投实证：Promise.all 并发 agora_post＋
    // agora_wiki_write，第二调撞节流空窗→无牌即时拒→Promise.all 首拒取消在途兄弟
    // 调用→post 从未发出。v4 解析面（root.json 回退）同样要求并发单飞共享在途。
    const hooks = wire();
    setEnforce(false);
    writeRootFixture("tok-disp-main");
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        if (new URL(req.url).pathname === "/api/v4/session/heartbeat") {
          return Response.json({ ok: true, result: { principal_id: "pr-worker-rootfb", last_contact: 1 } }); // boot 解析核对面（root 回退不验属）
        }
        return new Response("{}", { status: 401 }); // lift 探活面（任意应答＝就绪）
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    resetCredPull();
    try {
      const sid = "s-race-main"; // 主会话形态：bootstrap 无此 sid→root.json 回退
      const postIn: Record<string, unknown> = { task: "t-race", kind: "answer", body: "x" };
      const wikiIn: Record<string, unknown> = { path: "wiki/race.md", text: "x" };
      await Promise.all([
        hooks["tool.execute.before"]({ tool: "agora_post", sessionID: sid, input: postIn }),
        hooks["tool.execute.before"]({ tool: "agora_wiki_write", sessionID: sid, input: wikiIn }),
      ]);
      // 两调都必须附上牌（事故形态＝并发第二调零牌即时拒，兄弟调用被取消致 post 丢投）
      expect((postIn._meta as any)?.agora?.token).toBe("tok-disp-main");
      expect((wikiIn._meta as any)?.agora?.token).toBe("tok-disp-main"); // 同一次解析共享
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
      rmRootFixture();
    }
  });

  test("F27 readish 解析接线三态（Req: F399）：root 解析放行 state 读；worker 解析后仍 READ_HINT；两路皆缺仍 READ_HINT", async () => {
    // Req: F27
    const hooks = wire();
    setEnforce(null); // 服务持旗拉取形态
    writeWorkerFixture("pr-worker-t-f27r", "s-read-w", "tok-rw");
    writeRootFixture("tok-root");
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        if (new URL(req.url).pathname === "/api/v4/session/heartbeat") {
          return Response.json({ ok: true, result: { principal_id: "pr-worker-t-f27r", last_contact: 1 } }); // boot 解析核对面（验属回显）
        }
        return new Response("{}", { status: 401 }); // lift 探活面（任意应答＝就绪）
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`;
    resetLift();
    resetCredPull();
    const ledger = join(home, "state", "tasks.jsonl");
    try {
      // root 解析（bootstrap 无此 sid→root.json）→按主会话例外放行（裁定 A）
      await hooks["tool.execute.before"]({ tool: "read", sessionID: "s-read-main", input: { filePath: ledger } });
      // worker 解析命中→凭据入缓存，仍 READ_HINT（账本走工具面，设计本意）
      await expect(
        hooks["tool.execute.before"]({ tool: "read", sessionID: "s-read-w", input: { filePath: ledger } }),
      ).rejects.toThrow(/账本面/);
      expect(getCredential("s-read-w")?.token).toBe("tok-rw");
      // 两路皆缺（root fixture 已撤）→安全向仍 READ_HINT
      rmRootFixture();
      await expect(
        hooks["tool.execute.before"]({ tool: "read", sessionID: "s-read-dead", input: { filePath: ledger } }),
      ).rejects.toThrow(/账本面/);
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
      rmSync(join(home, "bootstrap"), { recursive: true, force: true });
    }
  });

  test("F27 拒因分诊（Req: F399）：NO_CRED_HINT 按 unknown 附文案；root 解析写面走 DISPATCH_HINT 主会话路由", async () => {
    // Req: F27
    const hooks = wire();
    setEnforce(null);
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        if (new URL(req.url).pathname === "/api/v4/session/heartbeat") {
          return Response.json({ ok: true, result: { principal_id: "pr-worker-rootfb", last_contact: 1 } }); // boot 解析核对面（root 回退不验属）
        }
        return new Response("{}", { status: 401 }); // lift 探活面（任意应答＝就绪）
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`;
    resetLift();
    resetCredPull();
    rmRootFixture(); // 自包含：前测残留的 root.json 会让 s-tri-u 走 root 回退（判据漂移）
    const editArgs = (sid: string) => ({ tool: "edit", sessionID: sid, input: { filePath: join(repo, "a.md") } });
    try {
      await expect(hooks["tool.execute.before"](editArgs("s-tri-u"))).rejects.toThrow(/凭据未解析到/); // unknown→安全向拒
      await expect(hooks["tool.execute.before"](editArgs("s-tri-u"))).rejects.toThrow(/凭据未解析到/); // 窗内回放：判据不降级
      writeRootFixture("tok-root");
      await expect(hooks["tool.execute.before"](editArgs("s-tri-n"))).rejects.toThrow(/任务面派发/); // root＝主会话：DISPATCH_HINT
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      setEnforce(false);
      srv.stop();
      rmRootFixture();
    }
  });

  test("lift 失败拒因携恢复指引（doctor resetLift）", async () => {
    // Req: F4
    const hooks = wire();
    resetLift();
    setEnforce(true);
    try {
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-x", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/resetLift/);
    } finally {
      setEnforce(false);
      resetLift();
    }
  });

  test("F27 attach 分流（Req: F399 v4 面）：冷缓存 worker boot 附 worker 牌；主会话 root.json 解析附 root 牌；①态 bind 被拒不附；缓存命中优先", async () => {
    // Req: F27＋F399（v4 主会话附 root 牌——root.json 解析入缓存后附牌；v3「root 不附牌」面随 /cred_for_sid 换牌一并退役）
    const hooks = wire();
    setEnforce(false); // 本例只验附牌面：分流独立于 enforce 旗
    let bindFail = true;
    const seenBind: any[] = [];
    writeWorkerFixture("pr-worker-t-f27", "s-cold-w", "tok-pulled"); // ②态：指针已消费
    // ①态 fixture（指针在）：bind 被拒→不附牌
    writeWorkerFixture("pr-worker-t-f27p", "s-bindfail", "tok-bindfail", false); // ①态：指针在→bind 被拒
    const srv = await serveStub({
      port: 0,
      async fetch(req) {
        const url = new URL(req.url);
        if (url.pathname === "/api/v4/session/heartbeat") {
          return Response.json({ ok: true, result: { principal_id: "pr-worker-t-f27", last_contact: 1 } }); // ②态核对面（验属回显）
        }
        if (url.pathname === "/api/v4/session/bind") {
          seenBind.push(await req.json());
          if (bindFail) return Response.json({ ok: false, error: { code: "state_conflict", message: "x" } }, { status: 409 });
          return Response.json({ ok: true, result: {}, meta: {} });
        }
        return new Response("{}", { status: 401 }); // lift 探活面
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`; // lift 直达探活
    resetLift();
    resetCredPull();
    try {
      // 冷缓存 worker：bootstrap ②态直读→附 worker 牌（root.json 在位也绝不落 root）
      const w: Record<string, unknown> = { task: "t-w" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-cold-w", input: w });
      expect((w._meta as any)?.agora?.token).toBe("tok-pulled");
      expect(getCredential("s-cold-w")?.token).toBe("tok-pulled"); // 解析填缓存
      // 主会话（bootstrap 无此 sid）：root.json 解析→附 root 牌入缓存
      writeRootFixture("tok-rootfile");
      const m: Record<string, unknown> = { task: "t-m" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-main-f27", input: m });
      expect((m._meta as any)?.agora?.token).toBe("tok-rootfile");
      expect((m._meta as any)?.agora?.session_id).toBe("s-main-f27");
      expect(getCredential("s-main-f27")?.role).toBe("root");
      // 窗内第二次调用（评审 high 场景：create→dispatch 连发）：缓存直附不再解析
      const m2: Record<string, unknown> = { task: "t-m2" };
      await hooks["tool.execute.before"]({ tool: "agora_task_dispatch", sessionID: "s-main-f27", input: m2 });
      expect((m2._meta as any)?.agora?.token).toBe("tok-rootfile");
      // ①态 bind 被拒（state_conflict）：不附牌（安全向）
      const f: Record<string, unknown> = { task: "t-f" };
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-bindfail", input: f });
      expect(f._meta).toBeUndefined();
      // 缓存命中 worker 优先级不变
      cacheCredential({ token: "tok-worker", sid: "s-prio", role: "worker", envDir: "" });
      const p: Record<string, unknown> = { task: "t-p" };
      await hooks["tool.execute.before"]({ tool: "agora_task_create", sessionID: "s-prio", input: p });
      expect((p._meta as any)?.agora?.token).toBe("tok-worker");
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      resetCredPull();
      srv.stop();
      rmSync(join(home, "bootstrap"), { recursive: true, force: true });
      rmRootFixture();
    }
  });

  test("lift 败态 memo 自愈：agora_* 调用复位 memo，下轮 edit 重探走活服务（免重启恢复）", async () => {
    // Req: F4
    const hooks = wire();
    setEnforce(null); // 服务持旗拉取形态
    const savedUrl = process.env.AGORA_OC_URL;
    delete process.env.AGORA_OC_URL; // 无发现源→ensureService 快速拒＝败态 memo
    resetLift();
    try {
      await expect(
        hooks["tool.execute.before"]({ tool: "edit", sessionID: "s-heal", input: { filePath: join(repo, "a.md") } }),
      ).rejects.toThrow(/resetLift/); // 先证败态：拒因携 memo 指引
      await hooks["tool.execute.before"]({ tool: "agora_board", sessionID: "s-heal", input: {} }); // agora 调用复位 memo
      // 服务复活：stub /api/v4/system.status＋service.json/发现源指向它
      const srv = await serveStub({
        port: 0,
        fetch(req) {
          const url = new URL(req.url);
          if (url.pathname === "/api/v4/session/heartbeat") {
            return Response.json({ ok: true, result: { principal_id: "p", last_contact: 1 } }); // root 解析核对面
          }
          if (req.headers.get("authorization") !== "Bearer tok-root") return new Response("{}", { status: 401 });
          return Response.json({ ok: true, result: { enforce: { value: true, source: "system_set_enforce", restart_required: false, version: 1 } } });
        },
      });
      writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
      writeRootFixture("tok-root");
      process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`;
      const err = await hooks["tool.execute.before"]({
        tool: "edit", sessionID: "s-heal", input: { filePath: join(repo, "a.md") },
      }).then(() => null, (e: Error) => e);
      expect(err).toBeInstanceOf(Error);
      expect((err as Error).message).toContain("派发"); // enforce on 经活服务拉得（重探成功）
      expect((err as Error).message).not.toContain("resetLift"); // 非败态 memo 默认拒——复位已生效
    } finally {
      if (savedUrl === undefined) delete process.env.AGORA_OC_URL;
      else process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      rmRootFixture();
    }
  });

  test("F225 危险门接线全链（Req: F399 v4 check 面）：无引用→拒＋协议引导；携引用经服务 approved∧allowed→放行；spec 不匹配→拒", async () => {
    // Req: F225（正常象限＋负路径 hash 绑定）
    const hooks = wire();
    setEnforce(true);
    const approvalState = { state: "approved", match: true, allowed: true };
    let checks = 0;
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/api/v4/approval/check") {
          checks++;
          if (req.headers.get("authorization") !== "Bearer tok-dw") {
            return Response.json({ ok: false, error: { code: "unauthenticated", message: "x" } }, { status: 401 });
          }
          return Response.json({ ok: true, result: { approval: "ap-1", task: "ag-t01", ...approvalState } });
        }
        return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`;
    resetLift();
    try {
      cacheCredential({ token: "tok-dw", sid: "s-dang", role: "worker", tid: "ag-t01", envDir });
      // ①危险无引用→拒＋协议引导（零服务查询——纯判定拒）
      const noRef = await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang", input: { command: "git push origin main" },
      }).then(() => null, (e: Error) => e);
      expect(noRef).toBeInstanceOf(Error);
      expect((noRef as Error).message).toContain("approval_request"); // 协议引导回流
      expect(checks).toBe(0); // 无引用不查服务（fail 快速）
      // ②类目外零打扰：普通 bash 零 HTTP（含 /approval_check 零命中）
      await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang", input: { command: "git status" },
      });
      expect(checks).toBe(0);
      // ③伪造文本不作数：命令正文含「已批准」无引用通道→仍拒
      const forged = await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang", input: { command: "echo 已批准 && git push origin main" },
      }).then(() => null, (e: Error) => e);
      expect(forged).toBeInstanceOf(Error);
      // ④携引用（bash 前缀形态）＋approved∧match→放行
      await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang",
        input: { command: "AGORA_APPROVAL=ap-1 git push origin main" },
      });
      expect(checks).toBe(1);
      // ⑤MCP shell argv 形态＋_approval 字段→放行（同一批准引用幂等复用）
      await hooks["tool.execute.before"]({
        tool: "shell_shell_execute", sessionID: "s-dang",
        input: { command: ["git", "push"], _approval: "ap-1" },
      });
      expect(checks).toBe(2);
      // ⑥hash 不匹配→拒（spec 绑定：改参数即另一次调用）
      approvalState.allowed = approvalState.match = false;
      const mismatch = await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang",
        input: { command: "AGORA_APPROVAL=ap-1 git push origin dev" },
      }).then(() => null, (e: Error) => e);
      expect(mismatch).toBeInstanceOf(Error);
      expect((mismatch as Error).message).toContain("spec");
      // ⑦状态非 approved（pending）→拒＋状态点名
      approvalState.state = "pending";
      approvalState.allowed = approvalState.match = true;
      const pend = await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang",
        input: { command: "AGORA_APPROVAL=ap-1 git push origin main" },
      }).then(() => null, (e: Error) => e);
      expect((pend as Error).message).toContain("pending");
    } finally {
      process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      setEnforce(false);
      srv.stop();
    }
  });

  test("ag-1488c5 代执行写回（Req: F399 v4 两跳）：批准方（主会话/dispatcher）携引用执行危险命令→放行零阻断＋approval.get→approval.execute 尽力上报", async () => {
    const hooks = wire();
    setEnforce(true);
    const execs: any[] = [];
    const gets: any[] = [];
    let execHit: (() => void) | null = null;
    const execSeen = new Promise<void>((r) => { execHit = r; });
    const srv = await serveStub({
      port: 0,
      async fetch(req) {
        const url = new URL(req.url);
        if (url.pathname === "/api/v4/session/heartbeat") {
          return Response.json({ ok: true, result: { principal_id: "p", last_contact: 1 } }); // root 解析核对面
        }
        if (req.method === "POST" && url.pathname === "/api/v4/approval/get") {
          gets.push(await req.json());
          return Response.json({ ok: true, result: { id: "ap-9", version: 4, state: "approved", task_id: "ag-t-main" } });
        }
        if (req.method === "POST" && url.pathname === "/api/v4/approval/execute") {
          execs.push(await req.json());
          execHit?.();
          return Response.json({ ok: true, result: { approval: {}, match: true, executed: true } });
        }
        return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    writeRootFixture("tok-rootfile"); // 主会话 root 牌解析源
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`;
    resetLift();
    try {
      // ①主会话形态（root.json 解析→root 凭据）：携引用危险命令→放行＋两跳上报
      await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-main",
        input: { command: "AGORA_APPROVAL=ap-9 git push origin main" },
      });
      await execSeen; // fire-and-forget：等服务端收讫再断言
      expect(execs).toHaveLength(1);
      expect(gets).toHaveLength(1); // 第一跳 get 先行
      expect(gets[0].params).toEqual({ approval_id: "ap-9" });
      expect(execs[0].operation_id).toMatch(/^approval-exec-[0-9a-f]+$/);
      expect(execs[0].params).toEqual({ // v4 形：expected_version 取自 get＋spec 前缀已剥
        approval_id: "ap-9", expected_version: 4, task_id: "ag-t-main",
        spec: { tool: "bash", input: { command: "git push origin main" } },
      });
      // ②无引用危险命令：放行但零上报（无引用无闭环对象）
      // ③类目外携引用：零上报（echo 非危险——门零打扰面）
      await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-main", input: { command: "git push origin dev" },
      });
      await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-main", input: { command: "AGORA_APPROVAL=ap-9 echo hi" },
      });
      await new Promise((r) => setTimeout(r, 30));
      expect(execs).toHaveLength(1);
    } finally {
      process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      setEnforce(false);
      srv.stop();
      rmRootFixture();
    }
  });

  test("F225 危险门无本地缓存（崩溃恢复象限）：服务状态翻转即时生效；不可达→fail-closed", async () => {
    // Req: F225（查询读现值零漂移面＋服务不可达安全向）
    const hooks = wire();
    setEnforce(true);
    let up = true;
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        if (!up) return new Response("down", { status: 500 }); // 模拟服务侧故障
        const url = new URL(req.url);
        if (req.method === "POST" && url.pathname === "/api/v4/approval/check") {
          return Response.json({ ok: true, result: { approval: "ap-2", task: "ag-t01", state: "approved", match: true, allowed: true } });
        }
        return new Response(JSON.stringify({ error: "not found" }), { status: 404 });
      },
    });
    writeFileSync(join(home, ".agora", "service.json"), JSON.stringify({ port: srv.port }));
    const savedUrl = process.env.AGORA_OC_URL;
    process.env.AGORA_OC_URL = `http://127.0.0.1:${srv.port}`;
    resetLift();
    try {
      cacheCredential({ token: "tok-dw2", sid: "s-dang2", role: "worker", tid: "ag-t01", envDir });
      const call = () =>
        hooks["tool.execute.before"]({
          tool: "bash", sessionID: "s-dang2",
          input: { command: "AGORA_APPROVAL=ap-2 git push origin main" },
        });
      await call(); // 首查 approved→放行
      up = false; // 服务翻转：同引用再验——无本地缓存即拒（不记忆首查结论）
      const drift = await call().then(() => null, (e: Error) => e);
      expect(drift).toBeInstanceOf(Error);
      expect((drift as Error).message).toContain("查询不可达");
    } finally {
      process.env.AGORA_OC_URL = savedUrl;
      resetLift();
      setEnforce(false);
      srv.stop();
    }
  });

  test("F225 主会话不受辖＋enforce off 零打扰：root 牌危险调用放行；关闸直通", async () => {
    // Req: F225（批准方豁免——questionGate 同口径；闸与 enforce 旗同门）
    const hooks = wire();
    setEnforce(true);
    try {
      cacheCredential({ token: "tok-r2", sid: "s-root2", role: "root" });
      await hooks["tool.execute.before"]({ // root 牌：主会话直推（豁免——治理面只辖 worker）
        tool: "bash", sessionID: "s-root2", input: { command: "git push origin main" },
      });
    } finally {
      setEnforce(false);
    }
    setEnforce(false); // enforce off：闸随全局面关闭（用户显式拨闸语义）
    try {
      cacheCredential({ token: "tok-dw3", sid: "s-dang3", role: "worker", tid: "ag-t01", envDir });
      await hooks["tool.execute.before"]({
        tool: "bash", sessionID: "s-dang3", input: { command: "git push origin main" },
      });
    } finally {
      setEnforce(null);
    }
  });
});

describe("agoraHome 安全回归：不跟随 ~/.agora-home 指针（gt-32c051 裁定 A）", () => {
  const savedAg = process.env.AGORA_HOME;
  let pHome: string; // 惰性算：describe 注册期 root 尚未由 beforeAll 赋值

  const restore = () => {
    if (savedAg === undefined) delete process.env.AGORA_HOME;
    else process.env.AGORA_HOME = savedAg;
  };

  test("指针指向假目录→仍用缺省 ~/.agents-agora-plaza；env 在→env 胜（判定链信任锚仅 env）", () => {
    // Req: gt-32c051（终闸 C 册 blocker 回归：指针=被辖方可写文件，禁作 enforce 锚）
    try {
      pHome = join(root, "pointer-home");
      mkdirSync(pHome, { recursive: true });
      writeFileSync(join(pHome, ".agora-home"), join(root, "fake-home")); // 被辖方一行 bash 可写
      delete process.env.AGORA_HOME;
      expect(agoraHome(pHome)).toBe(join(pHome, ".agents-agora-plaza")); // 指针被无视
      process.env.AGORA_HOME = home;
      expect(agoraHome(pHome)).toBe(home); // env 胜过一切
    } finally {
      restore();
    }
  });
});
