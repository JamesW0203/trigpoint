import { describe, expect, it } from "vitest";
import type { CodeLink } from "./api";
import { CARD_HEAD, LINE } from "./geo";
import { highlight } from "./highlight";
import { CODE_PAD, findName, landingIn, placeLinks } from "./links";

const target = (id: string, line = 1) => ({ id, name: id.split(".").pop()!, kind: "function", file: "a.py", line, ai: false });
const link = (line: number, col: number, name: string, ...ids: string[]): CodeLink => ({
  line, col, name, tier: ids.length > 1 ? "ambiguous" : "resolved", targets: ids.map((i) => target(i)),
});

describe("findName", () => {
  it("finds whole words only, nearest the column", () => {
    expect(findName("save(saved, save)", "save", 12)).toBe(12);
    expect(findName("save(saved, save)", "save", 0)).toBe(0);
    expect(findName("resave()", "save", 2)).toBe(-1);
    expect(findName("a.$get()", "$get", -1)).toBe(2);
  });
});

describe("placeLinks", () => {
  const lines = ["def checkout(items):", "    order = Order(items)", "    return charge(charge(order))"];
  it("marks calls and the definition's own name at their offsets", () => {
    const links = [link(2, 12, "Order", "m.Order"), link(3, 11, "charge", "g.charge"), link(3, 18, "charge", "g.charge"), link(9, 0, "far", "x.far")];
    const { marks, spots } = placeLinks(lines, 1, links, [{ id: "api.checkout", label: "checkout", line: 1 }]);
    const text = lines.join("\n");
    const at = [...marks.keys()].sort((a, b) => a - b).map((o) => text.slice(o, o + 8));
    expect(at).toEqual(["checkout", "Order(it", "charge(c", "charge(o"]);
    expect(spots).toHaveLength(4); // the call on line 9 is outside the block
    expect(spots[marks.get(4)!.index]).toEqual({ kind: "def", id: "api.checkout", name: "checkout" });
    // highlight() turns exactly those names into links
    const html = highlight(text, "python", marks);
    expect(html.match(/data-link=/g)).toHaveLength(4);
    expect(html).toContain('data-link="1" title="');
  });
  it("counts lines from the block's first line", () => {
    const { marks } = placeLinks(["    x = f()"], 40, [link(40, 8, "f", "m.f")], []);
    expect([...marks.keys()]).toEqual([8]);
  });
});

describe("landingIn", () => {
  it("keeps a visible line in place and scrolls a far one to a third of the card", () => {
    expect(landingIn(2, 400, 100)).toEqual({ scrollTop: 0, y: CARD_HEAD + CODE_PAD + 2 * LINE });
    const far = landingIn(60, 400, 100);
    expect(far.scrollTop).toBeGreaterThan(0);
    expect(far.y).toBeCloseTo(CARD_HEAD + (400 - CARD_HEAD) / 3);
    // never past the end of the code
    expect(landingIn(99, 400, 100).scrollTop).toBe(CODE_PAD + 100 * LINE + 10 - (400 - CARD_HEAD));
  });
});

describe("AI links", () => {
  it("skip a string key without a column, and are marked", () => {
    expect(findName(`{"save": save}`, "save", -1)).toBe(9);
    const l: CodeLink = { line: 1, col: -1, name: "save", tier: "inferred", targets: [target("m.save")] };
    const { marks } = placeLinks([`{"save": save}`], 1, [l], []);
    expect(marks.get(9)?.ai).toBe(true);
    expect(highlight(`{"save": save}`, "typescript", marks)).toContain("tk-link tk-ai");
  });
});
