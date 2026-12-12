import { describe, expect, it } from "vitest";
import { flowGroups, spaced, type Link } from "./flow";

const card: [number, number] = [100, 60];
const link = (from: number, to: number, weight = 1): Link => ({ from, to, weight });
const overlap = (a: [number, number], b: [number, number], sa: [number, number], sb: [number, number]) =>
  a[0] < b[0] + sb[0] && b[0] < a[0] + sa[0] && a[1] < b[1] + sb[1] && b[1] < a[1] + sa[1];

describe("flowGroups", () => {
  it("puts each caller left of what it calls, and leaves unlinked children alone", () => {
    const sizes = [card, card, card, card];
    const { groups, alone } = flowGroups(sizes, [link(0, 1), link(1, 2)], 10, 30, 1.3);
    expect(alone).toEqual([3]);
    expect(groups).toHaveLength(1);
    const g = groups[0];
    const x = (i: number) => g.pos[g.members.indexOf(i)][0];
    expect(x(0)).toBeLessThan(x(1));
    expect(x(1)).toBeLessThan(x(2));
  });

  it("moves an entry point next to the first thing it calls", () => {
    // 0 -> 1 -> 2 -> 3, and 4 calls only 3: 4 sits in the column just left of 3
    const sizes = [card, card, card, card, card];
    const g = flowGroups(sizes, [link(0, 1), link(1, 2), link(2, 3), link(4, 3)], 10, 30, 10).groups[0];
    const x = (i: number) => g.pos[g.members.indexOf(i)][0];
    expect(x(4)).toBe(x(2));
  });

  it("lays out a cycle without overlaps and with most calls going right", () => {
    const sizes = [card, card, card];
    const g = flowGroups(sizes, [link(0, 1), link(1, 2), link(2, 0)], 10, 30, 10).groups[0];
    const x = (i: number) => g.pos[g.members.indexOf(i)][0];
    expect(x(0)).toBeLessThan(x(1));
    expect(x(1)).toBeLessThan(x(2));
    for (let a = 0; a < 3; a++) for (let b = a + 1; b < 3; b++) expect(overlap(g.pos[a], g.pos[b], card, card)).toBe(false);
  });

  it.each(["forward", "reverse"])("lays out a 12,000-node chain in %s edge order without recursion", (order) => {
    const sizes = Array.from({ length: 12_000 }, () => card);
    const chain = sizes.slice(1).map((_, index) => link(index, index + 1));
    const { groups } = flowGroups(sizes, order === "forward" ? chain : chain.reverse(), 10, 30, 1.3);
    expect(groups).toHaveLength(1);
    const group = groups[0];
    expect(group.pos).toHaveLength(sizes.length);
    expect(group.pos.every(([left, top]) => left >= 0 && top >= 0 && left + card[0] <= group.w && top + card[1] <= group.h)).toBe(true);
    expect(group.w / group.h).toBeGreaterThan(1);
    expect(group.w / group.h).toBeLessThan(1.6);
  });

  it("lays out a fan-out wider than the JavaScript argument limit", () => {
    const sizes = Array.from({ length: 130_000 }, () => card);
    const links = sizes.slice(1).map((_, index) => link(0, index + 1));
    const group = flowGroups(sizes, links, 10, 30, 1.3).groups[0];
    expect(group.pos).toHaveLength(sizes.length);
    expect(group.pos.every(([left, top]) => left >= 0 && top >= 0 && left + card[0] <= group.w && top + card[1] <= group.h)).toBe(true);
  });

  it("keeps a long chain compact when each step also calls a shared helper", () => {
    const sizes = Array.from({ length: 600 }, () => card);
    const chain = sizes.slice(1).map((_, index) => link(index, index + 1));
    const shortcuts = sizes.slice(2).map((_, index) => link(index, sizes.length - 1));
    const layout = (edges: Link[]) => flowGroups(sizes, edges, 10, 30, 1.3).groups[0];
    expect(layout([...chain, ...shortcuts])).toEqual(layout(chain));
    const branch = sizes.length;
    const branched = flowGroups([...sizes, card], [...chain, ...shortcuts, link(0, branch), link(branch, 2)], 10, 30, 1.3).groups[0];
    expect(branched.pos[branch][0]).toBe(branched.pos[1][0]);
    expect(overlap(branched.pos[branch], branched.pos[1], card, card)).toBe(false);
  });

  it("orders a column so the lines do not cross", () => {
    // 0 and 1 call into the next column: 0 calls 2 and 3, 1 calls 2 only. In source order (2 above
    // 3) the lines 0->3 and 1->2 cross; with 3 above 2 nothing crosses.
    const sizes = [card, card, card, card];
    const g = flowGroups(sizes, [link(0, 3), link(0, 2), link(1, 2)], 10, 30, 10).groups[0];
    const y = (i: number) => g.pos[g.members.indexOf(i)][1];
    expect(y(0)).toBeLessThan(y(1));
    expect(y(3)).toBeLessThan(y(2));
  });

  it("keeps every child inside the group's size, without overlaps", () => {
    const sizes: [number, number][] = Array.from({ length: 30 }, (_, i) => [100 + (i % 3) * 50, 40 + (i % 5) * 30]);
    const links = Array.from({ length: 29 }, (_, i) => link(i % 7, i + 1));
    const g = flowGroups(sizes, links, 10, 30, 1.3).groups[0];
    g.members.forEach((m, j) => {
      expect(g.pos[j][0] + sizes[m][0]).toBeLessThanOrEqual(g.w + 0.5);
      expect(g.pos[j][1] + sizes[m][1]).toBeLessThanOrEqual(g.h + 0.5);
      for (let k = j + 1; k < g.members.length; k++) expect(overlap(g.pos[j], g.pos[k], sizes[m], sizes[g.members[k]])).toBe(false);
    });
  });

  it("wraps a chain much wider than its box into rows, and keeps a short one in one row", () => {
    const sizes = Array.from({ length: 12 }, () => card);
    const chain = Array.from({ length: 11 }, (_, i) => link(i, i + 1));
    const wide = flowGroups(sizes, chain, 10, 30, 100).groups[0];
    const square = flowGroups(sizes, chain, 10, 30, 1).groups[0];
    expect(wide.h).toBe(card[1]);
    expect(square.h).toBeGreaterThan(card[1]);
    expect(square.w).toBeLessThan(wide.w);
    const short = flowGroups([card, card, card, card], [link(0, 1), link(1, 2)], 10, 30, 1.3).groups[0];
    expect(short.h).toBe(card[1]);
  });
});

describe("spaced", () => {
  it("keeps the tops wanted when they leave room", () => {
    expect(spaced([0, 100, 300], [50, 50, 50], 10)).toEqual([0, 100, 300]);
  });
  it("spreads boxes that want the same place around it, in order", () => {
    const tops = spaced([100, 100], [50, 50], 10);
    expect(tops[1] - tops[0]).toBe(60);
    expect((tops[0] + tops[1]) / 2).toBe(100);
  });
});
