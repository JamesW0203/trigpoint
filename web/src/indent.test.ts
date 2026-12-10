import { describe, expect, it } from "vitest";
import { enter, tab, unitOf, type Edit } from "./indent";

const apply = (v: string, e: Edit) => v.slice(0, e.from) + e.text + v.slice(e.to);

describe("code editor keys", () => {
  it("finds the indent unit", () => {
    expect(unitOf("def f():\n    pass")).toBe("    ");
    expect(unitOf("int f() {\n\treturn 1;\n}")).toBe("\t");
    expect(unitOf("function f() {\n  if (x) {\n    y();\n  }\n}")).toBe("  "); // JS/TS style
    expect(unitOf("    def m(self):\n        return 1")).toBe("    "); // a method: steps from its def
    expect(unitOf("x = 1")).toBe("    ");
    expect(unitOf("export const f = () => 1;", "typescript")).toBe("  "); // no step shown: the language's usual
  });

  it("Tab with no selection inserts a unit at the cursor", () => {
    const e = tab("ab", 1, 1, false, "    ");
    expect(apply("ab", e)).toBe("a    b");
    expect([e.selStart, e.selEnd]).toEqual([5, 5]);
  });

  it("⇧Tab with no selection outdents the line and keeps the cursor collapsed in its text", () => {
    const v = "def f():\n    return payload";
    const e = tab(v, v.length, v.length, true, "    ");
    expect(apply(v, e)).toBe("def f():\nreturn payload");
    expect(e.selStart).toBe(e.selEnd); // nothing selected: the next key does not eat the line
    expect(e.selStart).toBe(apply(v, e).length);
    // a cursor inside the indent goes to the line's start
    const e2 = tab(v, 11, 11, true, "    ");
    expect([e2.selStart, e2.selEnd]).toEqual([9, 9]);
  });

  it("Tab and ⇧Tab over a selection indent and outdent its whole lines and keep them selected", () => {
    const v = "a\nb\nc";
    const e = tab(v, 1, 3, false, "    "); // from inside line 1 into line 2
    expect(apply(v, e)).toBe("    a\n    b\nc");
    expect(apply(v, e).slice(e.selStart, e.selEnd)).toBe("    a\n    b");
    const w = apply(v, e);
    const back = tab(w, e.selStart, e.selEnd, true, "    ");
    expect(apply(w, back)).toBe(v);
    // a selection ending at the start of a line leaves that line alone
    expect(apply(v, tab(v, 0, 2, false, "\t"))).toBe("\ta\nb\nc");
  });

  it("⇧Tab at the very start of a block that opens with an empty line removes nothing", () => {
    const v = "\nx = 1";
    const e = tab(v, 0, 0, true, "    ");
    expect(e.from).toBeLessThanOrEqual(e.to);
    expect(apply(v, e)).toBe(v);
  });

  it("a two-space unit indents and outdents by two", () => {
    const v = "f() {\n    y();";
    const e = tab(v, v.length, v.length, true, "  ");
    expect(apply(v, e)).toBe("f() {\n  y();");
    expect(apply("a", tab("a", 0, 1, false, "  "))).toBe("  a");
  });

  it("Enter keeps the indent and adds one after an opening line", () => {
    const v = "    if x:";
    expect(apply(v, enter(v, v.length, v.length, "    "))).toBe("    if x:\n        ");
    const js = "  if (x) {";
    expect(apply(js, enter(js, js.length, js.length, "  "))).toBe("  if (x) {\n    ");
    const w = "    y = 1";
    const e = enter(w, w.length, w.length, "    ");
    expect(apply(w, e)).toBe("    y = 1\n    ");
    expect(e.selStart).toBe(apply(w, e).length);
  });
});
