/**
 * Req: F399 — v4 凭据解析红测：root.json 恰五键读牌（零 v3 root.token
 * 回退）＋双态 boot 解析（①指针在→零 bearer bind；②指针已消费→直读
 * token 跳过 bind）＋ principal/task/envDir 导出规则。
 * Req: F298 — 会话牌缓存生命周期：cachedAt 惰性逐出＋合并续 envDir/tid。
 */
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  cacheCredential, getCredential, peekCredentialRole, readRootCredential,
  resetCredPull, resolveCredential,
} from "./cred.ts";
import { serveStub } from "../tests/httpstub.ts";

let root: string;
let home: string;
let saved: string | undefined;

beforeAll(() => {
  root = mkdtempSync(join(tmpdir(), "agora-cred-"));
  home = join(root, "plaza");
  mkdirSync(join(home, ".agora"), { recursive: true });
  saved = process.env.AGORA_HOME;
  process.env.AGORA_HOME = home;
});

afterAll(() => {
  if (saved === undefined) delete process.env.AGORA_HOME;
  else process.env.AGORA_HOME = saved;
  rmSync(root, { recursive: true, force: true });
});

/** 服务端真实落盘形（identity._write_secret 同构）：token 先、pointer 后。
 * consume=true＝派发效果链已消费指针（②态常态——仅 credential.token 在）。 */
function issueWorker(pid: string, sid: string, token: string, consume = false): string {
  const digest = Array.from(new TextEncoder().encode(token)).slice(0, 4)
    .map((b) => b.toString(16).padStart(2, "0")).join("").padEnd(16, "0").slice(0, 16);
  const dir = join(home, "bootstrap", pid, sid, `s${digest}`);
  mkdirSync(dir, { recursive: true });
  const tokenFile = join(dir, "credential.token");
  writeFileSync(tokenFile, token);
  if (!consume) {
    writeFileSync(join(dir, "credential.json"), JSON.stringify({
      version: 1, principal_id: pid, session_id: sid,
      token_file: `bootstrap/${pid}/${sid}/s${digest}/credential.token`,
      expires_at_ms: Date.now() + 3_600_000,
    }));
  }
  return `bootstrap/${pid}/${sid}/s${digest}/credential.json`;
}

  /** v4 判定桩：heartbeat 恒 ok（②态/root 回退的服务端核对面）；bind 可选失败注入。 */
  async function bootStub(opts: { failBind?: boolean; principal?: string } = {}) {
    const seen: any[] = [];
    const srv = await serveStub({
      port: 0,
      async fetch(req) {
        const url = new URL(req.url);
        const body = (await req.json().catch(() => ({}))) as Record<string, unknown>;
        if (url.pathname === "/api/v4/session/heartbeat") {
          return Response.json({ ok: true, result: { principal_id: opts.principal ?? "pr-worker-stub", last_contact: 1 } });
        }
        if (url.pathname === "/api/v4/session/bind") {
          seen.push(body);
          if (opts.failBind) return Response.json({ ok: false, error: { code: "state_conflict", message: "x" } }, { status: 409 });
          return Response.json({ ok: true, result: { principal_id: "pr", session_id: "s" }, meta: { replayed: false } });
        }
        return new Response("{}", { status: 404 });
      },
    });
    return { srv, seen };
  }


describe("readRootCredential 五键 root.json（F399，零 v3 root.token 回退）", () => {
  const rootJson = () => join(home, ".agora", "root.json");

  test("恰五键＋token_file home 相对→读得 principal_id＋token", () => {
    writeFileSync(join(home, ".agora", "credential.token"), "tok-root-v4\n");
    writeFileSync(rootJson(), JSON.stringify({
      version: 1, principal_id: "pr-root-bootstrap", session_id: null,
      role: "root", token_file: ".agora/credential.token",
    }));
    const rc = readRootCredential();
    expect(rc?.principal_id).toBe("pr-root-bootstrap");
    expect(rc?.token).toBe("tok-root-v4");
  });

  test("坏形回落 null：键位不符/version 错/session_id 非空/role 非 root/绝对路径 token_file", () => {
    writeFileSync(join(home, ".agora", "credential.token"), "tok-x\n");
    const good = { version: 1, principal_id: "pr-r", session_id: null, role: "root", token_file: ".agora/credential.token" };
    const bads = [
      { ...good, extra: 1 },
      { ...good, version: 2 },
      { ...good, session_id: "ses-x" },
      { ...good, role: "dispatcher" },
      { ...good, token_file: "/etc/passwd" },
      { ...good, token_file: "../escape/credential.token" },
      { ...good, principal_id: "" },
    ];
    for (const b of bads) {
      writeFileSync(rootJson(), JSON.stringify(b));
      expect(readRootCredential()).toBeNull();
    }
    writeFileSync(rootJson(), "{bad json");
    expect(readRootCredential()).toBeNull();
    rmSync(rootJson(), { force: true });
    expect(readRootCredential()).toBeNull(); // 缺文件安全向
  });

  test("零 v3 root.token 回退：root.json 缺而 root.token 在→仍 null", () => {
    rmSync(rootJson(), { force: true });
    writeFileSync(join(home, ".agora", "root.token"), '{"token":"tok-v3"}\n');
    expect(readRootCredential()).toBeNull(); // Req: F399 零 v3 回退
    rmSync(join(home, ".agora", "root.token"), { force: true });
  });
});

describe("resolveCredential 双态 boot（F399）", () => {
  test("②态常态：指针已消费→直读＋heartbeat 服务端核对（跳过 bind）；导出规则 principal/tid/envDir", async () => {
    resetCredPull();
    issueWorker("pr-worker-ag-boot1", "ses-boot1", "tok-boot1", true); // ②态：指针已消费
    const cwd = join(root, "env-wt");
    mkdirSync(cwd, { recursive: true });
    const { srv, seen } = await bootStub({ principal: "pr-worker-ag-boot1" });
    try {
      const r = await resolveCredential("ses-boot1", cwd, srv.port);
      expect(r.reason).toBe("worker"); // Req: F399 ②态
      expect(seen).toHaveLength(0); // 指针已无：跳过 bind
      const c = getCredential("ses-boot1");
      expect(c?.token).toBe("tok-boot1");
      expect(c?.role).toBe("worker");
      expect(c?.tid).toBe("ag-boot1"); // pr-worker- 前缀剥除
      expect(c?.envDir).toBe(cwd); // env dir＝会话 cwd
    } finally {
      srv.stop();
      resetCredPull();
    }
  });

  test("①态：指针在→零 bearer session.bind（expected_binding_version=0＋operation_id=bind-pointer-<s目录>）→读 token", async () => {
    resetCredPull();
    const pointerFile = issueWorker("pr-worker-ag-boot2", "ses-boot2", "tok-boot2");
    const sDir = pointerFile.split("/").at(-2) as string; // s<digest> 目录名
    const { srv, seen } = await bootStub({ principal: "pr-worker-ag-boot2" });
    try {
      const cwd = join(root, "env-wt2");
      mkdirSync(cwd, { recursive: true });
      const r = await resolveCredential("ses-boot2", cwd, srv.port);
      expect(r.reason).toBe("worker"); // Req: F399 ①态
      expect(seen).toHaveLength(1);
      expect(seen[0].operation_id).toBe(`bind-pointer-${sDir}`); // 与服务端 bind_pointer 逐字一致
      expect(seen[0].params).toEqual({
        principal_id: "pr-worker-ag-boot2",
        session_id: "ses-boot2",
        expected_binding_version: 0,
        pointer_file: pointerFile, // home 相对
      });
      expect(seen[0].params.pointer_file).not.toMatch(/^\/|\.\./); // home 相对白名单
      expect(getCredential("ses-boot2")?.token).toBe("tok-boot2");
    } finally {
      srv.stop();
      resetCredPull();
    }
  });

  test("①态 bind state_conflict（指针保留可重试）→unknown 不入缓存；重试复用同一 operation_id", async () => {
    resetCredPull();
    const pointerFile = issueWorker("pr-worker-ag-boot3", "ses-boot3", "tok-boot3");
    const sDir = pointerFile.split("/").at(-2) as string;
    const { srv, seen } = await bootStub({ failBind: true });
    try {
      const cwd = join(root, "env-wt3");
      mkdirSync(cwd, { recursive: true });
      const r1 = await resolveCredential("ses-boot3", cwd, srv.port);
      expect(r1.reason).toBe("unknown"); // Req: F399 指针保留可重试
      expect(getCredential("ses-boot3")).toBeUndefined();
      resetCredPull(); // 出节流窗
      // 重试复用同一 operation_id：重放幂等由服务端承担——第二桩仅证同键重发
      const { srv: srv2, seen: seen2 } = await bootStub({ principal: "pr-worker-ag-boot3" });
      try {
        const r2 = await resolveCredential("ses-boot3", cwd, srv2.port);
        expect(r2.reason).toBe("worker");
        expect(seen).toEqual([expect.objectContaining({ operation_id: `bind-pointer-${sDir}` })]);
        expect(seen2).toEqual([expect.objectContaining({ operation_id: `bind-pointer-${sDir}` })]); // 同一 operation_id
      } finally {
        srv2.stop();
      }
    } finally {
      srv.stop();
      resetCredPull();
    }
  });

  test("bootstrap 无此 session→root.json 回退（主会话 root 牌入缓存）；两者皆缺→unknown", async () => {
    resetCredPull();
    writeFileSync(join(home, ".agora", "credential.token"), "tok-main-root\n");
    writeFileSync(join(home, ".agora", "root.json"), JSON.stringify({
      version: 1, principal_id: "pr-root-bootstrap", session_id: null,
      role: "root", token_file: ".agora/credential.token",
    }));
    const cwd = join(root, "main-repo");
    mkdirSync(cwd, { recursive: true });
    const { srv } = await bootStub({ principal: "pr-root-bootstrap" }); // root 回退同样过服务端 heartbeat 核对（C 册收口）
    try {
      const r = await resolveCredential("ses-main-1", cwd, srv.port);
      expect(r.reason).toBe("root"); // Req: F399 主会话 root 牌
      expect(getCredential("ses-main-1")?.role).toBe("root");
      expect(getCredential("ses-main-1")?.token).toBe("tok-main-root");
      rmSync(join(home, ".agora", "root.json"), { force: true });
      rmSync(join(home, ".agora", "credential.token"), { force: true });
      const r2 = await resolveCredential("ses-main-2", cwd, srv.port);
      expect(r2).toEqual({ reason: "unknown", cred: null }); // 两路皆缺
    } finally {
      srv.stop();
      resetCredPull();
    }
  });

  test("另一 session 的 worker 不可复用已消费指针或绑定：glob 按 sessionID 段隔离", async () => {
    resetCredPull();
    issueWorker("pr-worker-ag-iso", "ses-iso-a", "tok-iso-a", true); // ②态
    const cwd = join(root, "env-iso");
    mkdirSync(cwd, { recursive: true });
    const { srv } = await bootStub({ principal: "pr-worker-ag-iso" });
    try {
      const a = await resolveCredential("ses-iso-a", cwd, srv.port);
      expect(a.reason).toBe("worker");
      const b = await resolveCredential("ses-iso-b", cwd, srv.port); // 另一 sid：目录不在
      expect(b.reason).not.toBe("worker"); // 不得拾他 session 的凭据
    } finally {
      srv.stop();
      resetCredPull();
    }
  });

  test("伪指针（token_file 越白名单/键位不符/过期）→拒读安全向 unknown", async () => {
    resetCredPull();
    const dir = join(home, "bootstrap", "pr-worker-ag-forge", "ses-forge", "sdeadbeefdeadbeef");
    mkdirSync(dir, { recursive: true });
    writeFileSync(join(dir, "credential.token"), "tok-forge");
    writeFileSync(join(dir, "credential.json"), JSON.stringify({
      version: 1, principal_id: "pr-worker-ag-forge", session_id: "ses-forge",
      token_file: "other/place/credential.token", // 越白名单
      expires_at_ms: Date.now() + 3_600_000,
    }));
    try {
      const r = await resolveCredential("ses-forge", join(root, "env-f"), null);
      expect(r.reason).toBe("unknown"); // 插件侧指针校验拒绝服务端白名单外所写
      expect(getCredential("ses-forge")).toBeUndefined();
    } finally {
      rmSync(join(home, "bootstrap"), { recursive: true, force: true });
      resetCredPull();
    }
  });
});

describe("heartbeat 形状与节流（F399）", () => {
  test("fire-and-forget POST /api/v4/session/heartbeat：Bearer＋X-Agora-Session-Id＋空 params；worker 才发", async () => {
    const seen: any[] = [];
    let release!: () => void;
    const gate = new Promise<void>((r) => { release = r; });
    const srv = await serveStub({
      port: 0,
      async fetch(req) {
        const url = new URL(req.url);
        if (url.pathname === "/api/v4/session/heartbeat") {
          seen.push({ headers: Object.fromEntries(req.headers), body: await req.json() });
          release();
        }
        return Response.json({ ok: true, result: { principal_id: "p", last_contact: 1 } });
      },
    });
    try {
      const { heartbeatOnce } = await import("./cred.ts");
      const w = { token: "tok-hb", sid: "ses-hb", role: "worker" as const };
      heartbeatOnce(srv.port, w);
      await gate;
      expect(seen).toHaveLength(1);
      expect(seen[0].headers["authorization"]).toBe("Bearer tok-hb");
      expect(seen[0].headers["x-agora-session-id"]).toBe("ses-hb");
      expect(seen[0].body.params).toEqual({}); // params 恒空
      expect(seen[0].body.operation_id).toBeUndefined(); // 读操作零 operation_id
      heartbeatOnce(srv.port, w); // 窗内第二发
      heartbeatOnce(srv.port, { token: "t", sid: "s2", role: "root" as const }); // root 不发
      await new Promise((r) => setTimeout(r, 30));
      expect(seen).toHaveLength(1); // 5s 节流＋root 零发
    } finally {
      srv.stop();
      resetCredPull();
    }
  });
});

const HOUR = 3_600_000;

describe("会话牌缓存生命周期（F298 保留面）", () => {
  test("e: cacheCredential 带 cachedAt；超 1 小时惰性逐出返回 undefined", () => {
    resetCredPull();
    const realNow = Date.now;
    cacheCredential({ token: "t1", sid: "ses-evict", role: "dispatcher" });
    expect(getCredential("ses-evict")?.cachedAt).toBeGreaterThan(0); // Req: F298 e
    Date.now = () => realNow() + HOUR + 1; // 拨过 1 小时
    expect(getCredential("ses-evict")).toBeUndefined(); // 逐出：fail-closed
    Date.now = realNow;
    expect(getCredential("ses-evict")?.token).toBe("t1"); // 条目留在 Map（惰性）
  });

  test("h: 逐出后续环境位：envDir/tid undefined 沿既有条目（含已逐出）合并", () => {
    const realNow = Date.now;
    cacheCredential({ token: "tw", sid: "ses-merge", role: "worker",
                      tid: "ag-t9", envDir: "/env9" });
    Date.now = () => realNow() + HOUR + 1; // 旧条目逐出
    cacheCredential({ token: "tw2", sid: "ses-merge", role: "worker" }); // 指针文本无 env:/tid
    Date.now = realNow;
    const c = getCredential("ses-merge");
    expect(c?.token).toBe("tw2");
    expect(c?.envDir).toBe("/env9"); // Req: F298 h
    expect(c?.tid).toBe("ag-t9");
  });

  test("worker 解析覆写半条缓存：token 缺 envDir 在→boot 补全（F32 形态 v4 面保留）", async () => {
    resetCredPull();
    issueWorker("pr-worker-ag-half", "ses-half", "tok-half", true); // ②态常态
    const cwd = join(root, "env-half");
    mkdirSync(cwd, { recursive: true });
    cacheCredential({ token: "", sid: "ses-half", role: "worker", tid: "ag-half", envDir: cwd });
    const { srv } = await bootStub({ principal: "pr-worker-ag-half" });
    try {
      const r = await resolveCredential("ses-half", cwd, srv.port);
      expect(r.reason).toBe("worker");
      expect(getCredential("ses-half")?.token).toBe("tok-half"); // 自愈补全
    } finally {
      srv.stop();
      resetCredPull();
    }
  });
});

describe("F300 question 闸 fail-closed（保留面）", () => {
  test("d: 过期边界——getCredential 逐出回 undefined，原始角色查询仍回 worker", () => {
    resetCredPull();
    const realNow = Date.now;
    cacheCredential({ token: "tw", sid: "ses-peek", role: "worker",
                      tid: "ag-t", envDir: "/e" });
    Date.now = () => realNow() + HOUR + 1;
    expect(getCredential("ses-peek")).toBeUndefined(); // Req: F300 d
    expect(peekCredentialRole("ses-peek")).toBe("worker");
    expect(peekCredentialRole("ses-absent")).toBeUndefined();
    Date.now = realNow;
  });

  test("e: index.ts question 分支用原始角色查询判角色（非 getCredential 直判）", () => {
    const src = readFileSync(join(import.meta.dir, "..", "index.ts"), "utf8");
    const at = src.indexOf('event.tool === "question"');
    expect(at).toBeGreaterThan(0);
    const end = src.indexOf("return;", at) + "return;".length;
    const branch = src.slice(at, end);
    expect(branch).toContain("peekCredentialRole(event.sessionID)"); // Req: F300 e
    expect(branch).toMatch(/const qCred = qRole === "worker"/);
  });
});
