import { describe, expect, it } from "vitest";
import { Drafts } from "./drafts";

describe("editor drafts", () => {
  it("keeps an edit until it is saved and the new index arrives", () => {
    const d = new Drafts();
    expect(d.shown("f", "old")).toBe("old");
    d.edit("f", "new", "old");
    expect(d.shown("f", "old")).toBe("new");
    expect(d.shown("f", null)).toBeNull(); // no code drawn (zoomed out): nothing
    d.saved("f", 20);
    expect(d.arrived("f", 10)).toBe(false); // code from the old index: still the edit
    expect(d.shown("f", "old")).toBe("new");
    expect(d.arrived("f", 20)).toBe(true);
    expect(d.isLanding("f")).toBe(false);
    expect(d.shown("f", "old")).toBe("old");
  });

  it("ends saving even when the block's lines did not change (blank lines added after it)", () => {
    const d = new Drafts();
    d.edit("f", "def f():\n    pass\n", "def f():\n    pass");
    d.saved("f", 5);
    expect(d.arrived("f", 5)).toBe(true);
    expect(d.shown("f", "def f():\n    pass")).toBe("def f():\n    pass");
  });

  it("an edit whose code changed elsewhere is stale until it is saved or discarded", () => {
    const d = new Drafts();
    d.edit("f", "mine", "v1");
    d.edit("f", "mine2", "v1");
    expect(d.stale("f", "v1")).toBe(false);
    expect(d.stale("f", "v2")).toBe(true); // reloaded with someone else's change under the edit
    expect(d.shown("f", "v2")).toBe("mine2"); // the edit stays, the card warns
    d.saved("f", 9); // overwritten on purpose: landing, no longer stale
    expect(d.stale("f", "v2")).toBe(false);
    d.edit("g", "x", "a");
    d.discard("g");
    expect(d.shown("g", "b")).toBe("b");
    expect(d.stale("g", "b")).toBe(false);
  });

  it("an edit undone back to the code is no edit; clear drops everything", () => {
    const d = new Drafts();
    d.edit("f", "x", "a");
    d.edit("f", "a", "a");
    expect(d.shown("f", "b")).toBe("b");
    d.edit("g", "y", "a");
    d.saved("g", 1);
    d.clear();
    expect(d.shown("g", "a")).toBe("a");
    expect(d.isLanding("g")).toBe(false);
  });
});
