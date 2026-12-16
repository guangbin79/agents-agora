/**
 * Req: F399 — 拒绝审计 v4 event.report 红测（原 F176 v3 /gate_deny 迁移）。
 * 三锚：载荷形状（POST /api/v4/event/report，params={kind:"gate_deny",
 * body, metadata}——fold 折叠＋F49 同款控制符压平＋字段上限；actor 恒取
 * 服务端认证主体——客户端零 actor 字段，伪造无效）；30s 节流窗（同键
 * 首条必发、窗内零网络；operation_id 由节流键＋窗派生，同窗稳定）；
 * fetch 失败/不可达静默不抛；无凭据零上报。
 */
import { beforeEach, describe, expect, test } from "bun:test";
import { mkdtempSync, realpathSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { reportDeny, resetAudit } from "./audit.ts";
import { serveStub } from "../tests/httpstub.ts";
import type { Cred } from "./cred.ts";

const flush = () => new Promise((r) => setTimeout(r, 20));
const worker: Cred = { token: "tok-audit", sid: "ses-audit", role: "worker" };

describe("audit v4 event.report（Req: F399）", () => {
  beforeEach(() => resetAudit());

  test("载荷形状：POST /api/v4/event/report 携 Bearer＋kind=gate_deny＋body/metadata；零 actor 字段（伪造无效）", async () => {
    // Req: F399
    const seen: Array<Record<string, any>> = [];
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        return req.json().then((body) => {
          seen.push({ headers: Object.fromEntries(req.headers), url: req.url, body });
          return Response.json({ ok: true, result: {} });
        });
      },
    });
    try {
      const dir = mkdtempSync(join(tmpdir(), "audit-f399-"));
      const file = join(dir, "a.md");
      writeFileSync(file, "x");
      reportDeny(srv.port, worker, {
        sid: "s".repeat(200), tool: "edit",
        target: file, reason: "被拦：演示\n拒因\ud800",
        // 客户端伪造 actor：载荷构造必须无视（actor 恒服务端认证主体）
        actor: "pr-forged",
      } as any);
      await flush();
      expect(seen.length).toBe(1);
      const p = seen[0];
      expect(p.url).toContain("/api/v4/event/report");
      expect(p.headers["authorization"]).toBe("Bearer tok-audit");
      expect(p.headers["x-agora-session-id"]).toBe("ses-audit");
      expect(p.body.operation_id).toMatch(/^gate-deny-[0-9a-f]+$/); // 节流键＋窗派生，无冒号
      const params = p.body.params;
      expect(params.kind).toBe("gate_deny"); // MACHINE_KINDS 机器面
      expect(typeof params.body).toBe("string");
      expect(params.actor).toBeUndefined(); // 请求零 actor 字段——伪造无效
      expect(Object.keys(params).sort()).toEqual(["body", "kind", "metadata"]);
      const meta = params.metadata;
      expect(meta.sid).toBe("s".repeat(128)); // 字段上限
      expect(meta.tool).toBe("edit");
      expect(meta.target).toBe(realpathSync(file)); // fold 折叠（存在路径＝realpath 本尊）
      expect(meta.reason).toBe("被拦：演示\\u000a拒因\\ud800"); // F49 同款压平＋孤立代理压平
    } finally {
      srv.stop();
    }
  });

  test("B 册 R2 面空 target 缺键（bash 类 deny 无路径——服务端 _check_text 拒空串）＋Cf 格式字符压平", async () => {
    // Req: F399
    const seen: Array<Record<string, any>> = [];
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        return req.json().then((body) => {
          seen.push(body);
          return Response.json({ ok: true, result: {} });
        });
      },
    });
    try {
      reportDeny(srv.port, worker, { sid: "s-bash", tool: "bash", target: "", reason: "零宽\u200b面" });
      await flush();
      expect(seen).toHaveLength(1);
      const meta = seen[0].params.metadata;
      expect("target" in meta).toBe(false); // 空 target 整体缺键（禁占位伪造）
      expect(meta.reason).toBe("零宽\\u200b面"); // Cf 压平（服务端 isprintable 闸对齐）
    } finally {
      srv.stop();
    }
  });

  test("B 册 R2 发送败态撤窗：同键窗内可重试（首次必发契约不因败态永久丢事件）", async () => {
    // Req: F399
    const n: string[] = [];
    let mode = 500;
    const srv = await serveStub({
      port: 0,
      fetch() {
        n.push(mode === 500 ? "fail" : "ok");
        return mode === 500 ? new Response("{}", { status: 500 }) : Response.json({ ok: true, result: {} });
      },
    });
    try {
      const ev = { sid: "s-retry", tool: "edit", target: "/x.md", reason: "r" };
      reportDeny(srv.port, worker, ev); // 500：撤窗
      await flush();
      expect(n).toEqual(["fail"]);
      mode = 200;
      reportDeny(srv.port, worker, ev); // 撤窗后重发（成功入窗）
      await flush();
      expect(n).toEqual(["fail", "ok"]);
      reportDeny(srv.port, worker, ev); // 成功后窗内节流
      await flush();
      expect(n).toEqual(["fail", "ok"]);
    } finally {
      srv.stop();
    }
  });

  test("operation_id 同键同窗稳定（服务端幂等键）；跨窗换窗号", async () => {
    // Req: F399
    const ops: string[] = [];
    const srv = await serveStub({
      port: 0,
      fetch(req) {
        return req.json().then((b) => {
          ops.push((b as any).operation_id);
          return Response.json({ ok: true });
        });
      },
    });
    try {
      reportDeny(srv.port, worker, { sid: "s-t", tool: "edit", target: "/x.md", reason: "r1" });
      await flush();
      expect(ops).toHaveLength(1); // 节流窗内零第二条
      resetAudit();
      const realNow = Date.now;
      // 窗内重置后重发同键：operation_id 必同（同键同窗派生稳定）
      reportDeny(srv.port, worker, { sid: "s-t", tool: "edit", target: "/x.md", reason: "r1" });
      await flush();
      expect(ops).toHaveLength(2);
      expect(ops[1]).toBe(ops[0]);
      // 异 reason→异键→异 operation_id
      reportDeny(srv.port, worker, { sid: "s-t", tool: "edit", target: "/x.md", reason: "r2" });
      await flush();
      expect(ops[2]).not.toBe(ops[0]);
      Date.now = realNow;
    } finally {
      srv.stop();
    }
  });

  test("30s 节流窗：同 (sid,tool,reason) 键首条必发、窗内第二条零网络；异 reason/异 sid 不受累", async () => {
    // Req: F399（F176 语义保留）
    const n: string[] = [];
    const srv = await serveStub({
      port: 0,
      fetch() {
        n.push("hit");
        return Response.json({ ok: true });
      },
    });
    try {
      const ev = { sid: "s-t", tool: "edit", target: "/x.md", reason: "r1" };
      reportDeny(srv.port, worker, ev);
      reportDeny(srv.port, worker, ev); // 同键窗内→零网络
      await flush();
      expect(n.length).toBe(1);
      reportDeny(srv.port, worker, { ...ev, reason: "r2" }); // 异 reason→首发
      reportDeny(srv.port, worker, { ...ev, sid: "s-t2" }); // 异 sid→首发
      await flush();
      expect(n.length).toBe(3);
    } finally {
      srv.stop();
    }
  });

  test("无凭据零上报；fetch 失败/不可达静默不抛（禁阻塞判定链）", async () => {
    // Req: F399
    const n: string[] = [];
    const srv = await serveStub({
      port: 0,
      fetch() {
        n.push("hit");
        return Response.json({ ok: true });
      },
    });
    try {
      reportDeny(srv.port, null, { sid: "s-x", tool: "edit", target: "/x", reason: "r" }); // 无凭据零网络
      await flush();
      expect(n).toHaveLength(0);
      expect(() =>
        reportDeny(1, worker, { sid: "s-x", tool: "edit", target: "/x", reason: "r" }), // 端口 1 必拒＝不可达形态
      ).not.toThrow();
      const srv2 = await serveStub({ port: 0, fetch: () => new Response("{}", { status: 500 }) });
      try {
        expect(() =>
          reportDeny(srv2.port, worker, { sid: "s-x", tool: "edit", target: "/x", reason: "r2" }),
        ).not.toThrow(); // 非 2xx 一律静默吞
        await flush(); // 无未处理拒绝
      } finally {
        srv2.stop();
      }
    } finally {
      srv.stop();
    }
  });
});
