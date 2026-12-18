/**
 * Req: F423 建单模型两档回填红测——normalizeModelOptions 两档归一
 * （null/undefined/非对象/两档全空→null；trim；单档缺失仅存档）＋
 * resolveModelFill 全分支（worker 恒 false；execution 缺失创建并填；
 * harness 显式非 opencode false；model 缺省/"default"/"complex"/全名四态）。
 */
import { describe, expect, test } from "bun:test";

import { normalizeModelOptions, resolveModelFill } from "./model.ts";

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
