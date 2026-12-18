/**
 * Req: F423 建单模型两档回填红测——normalizeModelOptions 两档归一
 * （null/undefined/非对象/两档全空→null；trim；单档缺失仅存档）＋
 * resolveModelFill 全分支（worker 恒 false；execution 缺失创建并填；
 * harness 显式非 opencode false；model 缺省/"default"/"complex"/全名四态）。
 */
import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { normalizeModelOptions, readConfigModelOptions, resolveModelFill } from "./model.ts";

describe("normalizeModelOptions 两档归一（F423）", () => {
  test("null/undefined/非对象→null", () => {
    for (const bad of [null, undefined, "p/m", 42, true, [], () => {}]) {
      expect(normalizeModelOptions(bad)).toBeNull();
    }
  });

  test("两档全空→null（缺键/空白串/空串同义）", () => {
    expect(normalizeModelOptions({})).toBeNull();
    expect(normalizeModelOptions({ default: "", complex: "  " })).toBeNull();
    expect(normalizeModelOptions({ default: 42 })).toBeNull(); // 非串档值视同缺失
  });

  test("字符串 trim", () => {
    expect(normalizeModelOptions({ default: " a/b\n", complex: "\tc/d " }))
      .toEqual({ default: "a/b", complex: "c/d" });
  });

  test("default 缺档→仅 complex 档（不做 default→complex 回退）", () => {
    expect(normalizeModelOptions({ complex: "p/big" })).toEqual({ complex: "p/big" });
  });

  test("complex 缺档→仅 default 档", () => {
    expect(normalizeModelOptions({ default: "p/flash" })).toEqual({ default: "p/flash" });
  });
});

describe("resolveModelFill 全分支（F423）", () => {
  const opts = { default: "prov/flash", complex: "prov/big" };

  test("role worker 恒 false（全名/两档在位也不动）", () => {
    const inp = { execution: { model: "complex" } };
    expect(resolveModelFill(inp, "worker", opts)).toBe(false);
    expect(inp).toEqual({ execution: { model: "complex" } });
  });

  test("opts null→false", () => {
    const inp = { execution: {} };
    expect(resolveModelFill(inp, "dispatcher", null)).toBe(false);
    expect(inp).toEqual({ execution: {} });
  });

  test("input.execution 缺失→创建 {model:…} 并填 default 档", () => {
    const inp: Record<string, unknown> = { goal: "x" };
    expect(resolveModelFill(inp, "dispatcher", opts)).toBe(true);
    expect(inp).toEqual({ goal: "x", execution: { model: "prov/flash" } });
  });

  test("harness 显式非 opencode（dsh/pi）→false 不动", () => {
    for (const h of ["dsh", "pi"]) {
      const inp = { execution: { harness: h } };
      expect(resolveModelFill(inp, "dispatcher", opts)).toBe(false);
      expect(inp).toEqual({ execution: { harness: h } });
    }
  });

  test("harness opencode 显式在位→照常按 model 缺省填", () => {
    const inp = { execution: { harness: "opencode" } };
    expect(resolveModelFill(inp, "root", opts)).toBe(true);
    expect(inp.execution).toEqual({ harness: "opencode", model: "prov/flash" });
  });

  test("model 缺省→填 default 档；execution 既有字段保留", () => {
    const inp = { execution: { after: "ag-1", req_id: "F1" } };
    expect(resolveModelFill(inp, "dispatcher", opts)).toBe(true);
    expect(inp.execution).toEqual({ after: "ag-1", req_id: "F1", model: "prov/flash" });
  });

  test("default 缺档×model 缺省→不填不动（仅 complex options 不回退）", () => {
    const inp = { execution: {} };
    expect(resolveModelFill(inp, "dispatcher", { complex: "prov/big" })).toBe(false);
    expect(inp).toEqual({ execution: {} });
  });

  test('model "default"→换 default 档；档缺失不动', () => {
    const inp = { execution: { model: "default" } };
    expect(resolveModelFill(inp, "dispatcher", opts)).toBe(true);
    expect(inp.execution).toEqual({ model: "prov/flash" });
    const miss = { execution: { model: "default" } };
    expect(resolveModelFill(miss, "dispatcher", { complex: "prov/big" })).toBe(false);
    expect(miss.execution).toEqual({ model: "default" });
  });

  test('model "complex"→换 complex 档；档缺失不动', () => {
    const inp = { execution: { model: "complex" } };
    expect(resolveModelFill(inp, "dispatcher", opts)).toBe(true);
    expect(inp.execution).toEqual({ model: "prov/big" });
    const miss = { execution: { model: "complex" } };
    expect(resolveModelFill(miss, "dispatcher", { default: "prov/flash" })).toBe(false);
    expect(miss.execution).toEqual({ model: "complex" });
  });

  test("全名→透传 false（值不变）", () => {
    const inp = { execution: { model: "zai-coding-plan/glm-5.3-flash" } };
    expect(resolveModelFill(inp, "dispatcher", opts)).toBe(false);
    expect(inp.execution).toEqual({ model: "zai-coding-plan/glm-5.3-flash" });
  });
});

describe("readConfigModelOptions 自读面（Req: F425）", () => {
  const OWN = join(import.meta.dir, ".."); // model.ts import.meta.url 上溯两级同款
  const cfg = (model: unknown) =>
    JSON.stringify({ plugins: [{ package: "/opt" + OWN, options: { model } }] });
  // 注入式 fixture：按路径后缀映射内容，未命中抛 ENOENT（生产 readFileSync 缺文件同态）
  const fx = (files: Record<string, string>) => (p: string): string => {
    const hit = Object.entries(files).find(([k]) => p.endsWith(k));
    if (!hit) throw new Error("ENOENT");
    return hit[1];
  };

  test("无配置/空 plugins/无匹配 entry→null", () => {
    expect(readConfigModelOptions(fx({}), "/p")).toBeNull();
    expect(readConfigModelOptions(fx({
      ".opencode/opencode.json": JSON.stringify({ plugins: [{ package: "/x/other" }] }),
    }), "/p")).toBeNull();
  });

  test("项目级 package 后缀匹配自身目录→取 options.model", () => {
    expect(readConfigModelOptions(fx({
      ".opencode/opencode.json": cfg({ default: "p/a", complex: "p/b" }),
    }), "/p")).toEqual({ default: "p/a", complex: "p/b" });
  });

  test("项目级覆盖全局级（全局生效＝项目缺席同款路径）", () => {
    expect(readConfigModelOptions(fx({
      ".config/opencode/opencode.json": cfg({ default: "g/g" }),
      ".opencode/opencode.json": cfg({ default: "p/p" }),
    }), "/p")).toEqual({ default: "p/p" });
  });

  test("项目 .jsonc 先于 .json；全局 .json 先于 .jsonc（首个可解析者生效）", () => {
    expect(readConfigModelOptions(fx({
      ".opencode/opencode.jsonc": cfg({ default: "c/1" }),
      ".opencode/opencode.json": cfg({ default: "j/2" }),
    }), "/p")).toEqual({ default: "c/1" });
    expect(readConfigModelOptions(fx({
      ".config/opencode/opencode.json": cfg({ default: "g/1" }),
      ".config/opencode/opencode.jsonc": cfg({ default: "g/2" }),
    }), "/p")).toEqual({ default: "g/1" });
  });

  test("jsonc 注释剥离可解析；坏 JSON 跳过该文件不抛", () => {
    expect(readConfigModelOptions(fx({
      ".opencode/opencode.jsonc": "// 行注释\n" + cfg({ default: "c/3" }),
    }), "/p")).toEqual({ default: "c/3" });
    expect(readConfigModelOptions(fx({
      ".opencode/opencode.jsonc": "{bad{{",
      ".opencode/opencode.json": cfg({ default: "p/fall" }),
    }), "/p")).toEqual({ default: "p/fall" });
    expect(readConfigModelOptions(fx({
      ".opencode/opencode.jsonc": "{bad{{",
      ".config/opencode/opencode.json": cfg({ default: "g/fall" }),
    }), "/p")).toEqual({ default: "g/fall" });
  });

  test("jsonc 值内 // 不误伤（URL baseURL 同款）；注释与值共存", () => {
    const withUrl = JSON.stringify({
      mcp: { x: { command: "https://api.example.com/v4" /* 值内 // */ } },
      plugins: [{ package: "/opt" + OWN, options: { model: { default: "c/url" } } }],
    }) + "\n// 尾行注释";
    expect(readConfigModelOptions(fx({ ".opencode/opencode.jsonc": withUrl }), "/p"))
      .toEqual({ default: "c/url" });
  });

  test("层内多 entry 首个匹配生效；options.model 非对象→该层无档继续下一层", () => {
    const two = JSON.stringify({ plugins: [
      { package: "/opt" + OWN, options: { model: { default: "first/1" } } },
      { package: "/o" + OWN, options: { model: { default: "second/2" } } },
    ] });
    expect(readConfigModelOptions(fx({ ".opencode/opencode.json": two }), "/p"))
      .toEqual({ default: "first/1" });
    expect(readConfigModelOptions(fx({
      ".opencode/opencode.json": cfg("p/m"), // 字符串坏形
      ".config/opencode/opencode.json": cfg({ default: "g/back" }),
    }), "/p")).toEqual({ default: "g/back" });
  });

  test("接线：ctx.options 优先于自读（index.ts agora_task_create 分支同式）", () => {
    const src = readFileSync(join(import.meta.dir, "..", "index.ts"), "utf8");
    expect(src).toContain("ctxModelOpts ?? normalizeModelOptions(readConfigModelOptions(undefined, cwd))");
    const file = readConfigModelOptions(fx({
      ".opencode/opencode.json": cfg({ default: "file/m" }),
    }), "/p");
    expect(normalizeModelOptions({ default: "ctx/m" }) ?? normalizeModelOptions(file))
      .toEqual({ default: "ctx/m" });
    expect(normalizeModelOptions(undefined) ?? normalizeModelOptions(file))
      .toEqual({ default: "file/m" });
  });
});
