import { describe, expect, it } from "vitest";
import { canScroll, scrolls, takesWheel, type ScrollBox } from "./scroll";

const box = (o: Partial<ScrollBox> = {}): ScrollBox => ({
  scrollTop: 0, scrollLeft: 0, clientHeight: 100, clientWidth: 100, scrollHeight: 300, scrollWidth: 100, x: true, y: true, ...o,
});

describe("canScroll", () => {
  it("takes the wheel while the box can move that way", () => {
    expect(canScroll(box(), 0, 10)).toBe(true);
    expect(canScroll(box({ scrollTop: 100 }), 0, -10)).toBe(true);
  });
  it("lets it go at either end", () => {
    expect(canScroll(box(), 0, -10)).toBe(false); // at the top, scrolling up
    expect(canScroll(box({ scrollTop: 200 }), 0, 10)).toBe(false); // at the bottom
    expect(canScroll(box({ scrollTop: 199.5 }), 0, 10)).toBe(false); // sub-pixel rounding
  });
  it("lets it go on an axis that does not scroll", () => {
    // a one-line name that scrolls sideways: its scrollbar makes it taller inside than it shows
    const name = box({ clientHeight: 26, scrollHeight: 34, scrollWidth: 300, y: false });
    expect(canScroll(name, 0, 10)).toBe(false);
    expect(canScroll(name, 10, 0)).toBe(true);
    expect(canScroll(box({ scrollWidth: 300 }), -10, 0)).toBe(false);
  });
  it("reads overflow", () => {
    expect(["auto", "scroll", "hidden", "visible"].map(scrolls)).toEqual([true, true, false, false]);
  });
});

describe("takesWheel", () => {
  it("never on a card that is not selected: the map pans", () => {
    expect(takesWheel(false, box(), 0, 10)).toBe(false);
    expect(takesWheel(false, box({ scrollTop: 100 }), 0, -10)).toBe(false);
  });
  it("on a selected card while it can scroll, then the map again", () => {
    expect(takesWheel(true, box(), 0, 10)).toBe(true);
    expect(takesWheel(true, box({ scrollTop: 200 }), 0, 10)).toBe(false);
  });
});
