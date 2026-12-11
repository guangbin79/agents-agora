/**
 * F159 两形读牌红测——readRootToken：v2 install 纯文本 / v3 authsvc JSON
 * {token}（agora CLI/board_tui 同形）；坏形（非对象 JSON/缺 token 键/空串）
 * 一律 null 安全向；缺文件 null。
 * Req: F298 — 会话牌缓存生命周期：cachedAt 惰性逐出＋合并续 envDir/tid＋
 * 防 role 翻转（worker＋404 不换牌）。
 */
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { cacheCredential, getCredential, peekCredentialRole, pullCredential, readRootToken, resetCredPull } from "./cred.ts";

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

const tokPath = () => join(home, ".agora", "root.token");

describe("readRootToken 两形读牌（F159）", () => {
  test("v2 纯文本：trim 后原样返回", () => {
    writeFileSync(tokPath(), "tok-plain\n");
    expect(readRootToken()).toBe("tok-plain");
  });

  test("v3 JSON {token}：取 token 键", () => {
    writeFileSync(tokPath(), '{"token":"tok-json"}\n');
    expect(readRootToken()).toBe("tok-json");
  });

  test("坏形回落 null：非对象 JSON/缺 token 键/token 非串/空文件", () => {
    for (const bad of ['{"token"', '{"no_token":1}', '{"token":42}',
                       '{"token":""}', ""]) {
      writeFileSync(tokPath(), bad);
      expect(readRootToken()).toBeNull();
    }
    rmSync(tokPath(), { force: true });
    expect(readRootToken()).toBeNull(); // 缺文件同安全向
  });
});

const HOUR = 3_600_000;

describe("会话牌缓存生命周期（F298）", () => {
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

  test("i: 防 role 翻转——旧条目 worker＋404 不换牌；dispatcher 照常两跳", async () => {
    writeFileSync(tokPath(), '{"token":"root-t"}\n');
    const realFetch = global.fetch;
    let calls = 0;
    global.fetch = (async () => {
      calls++;
      return new Response("{}", { status: 404 });
    }) as typeof fetch;
    try {
      cacheCredential({ token: "tw", sid: "ses-flip", role: "worker",
                        tid: "ag-t", envDir: "/e" });
      const r1 = await pullCredential("ses-flip", 1); // Req: F298 i
      expect(r1.reason).toBe("not_worker");
      expect(r1.cred).toBeNull(); // 不发起换牌
      expect(calls).toBe(1);
      cacheCredential({ token: "td", sid: "ses-disp-ok", role: "dispatcher" });
      const r2 = await pullCredential("ses-disp-ok", 1);
      expect(calls).toBe(3); // 照常：404 拉取＋换牌两跳
      expect(r2.cred).toBeNull();
    } finally {
      global.fetch = realFetch;
      resetCredPull();
    }
  });
});

describe("会话牌缓存生命周期（F300 question 闸 fail-closed）", () => {
  test("d: 过期边界——getCredential 逐出回 undefined，原始角色查询仍回 worker", () => {
    resetCredPull();
    const realNow = Date.now;
    cacheCredential({ token: "tw", sid: "ses-peek", role: "worker",
                      tid: "ag-t", envDir: "/e" });
    Date.now = () => realNow() + HOUR + 1; // 缓存条目拨到 1 小时前
    expect(getCredential("ses-peek")).toBeUndefined(); // Req: F300 d
    expect(peekCredentialRole("ses-peek")).toBe("worker"); // 直读 Map 不受逐出影响
    expect(peekCredentialRole("ses-absent")).toBeUndefined();
    Date.now = realNow;
  });

  test("e: index.ts question 分支用原始角色查询判角色（非 getCredential 直判）", () => {
    const src = readFileSync(join(import.meta.dir, "..", "index.ts"), "utf8");
    const at = src.indexOf('event.tool === "question"');
    expect(at).toBeGreaterThan(0);
    const end = src.indexOf("return;", at) + "return;".length;
    const branch = src.slice(at, end); // question 三分支之一整块
    expect(branch).toContain("peekCredentialRole(event.sessionID)"); // Req: F300 e
    expect(branch).toMatch(/const qCred = qRole === "worker"/);
  });
});
