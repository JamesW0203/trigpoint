import { describe, expect, it } from "vitest";
import { clampWidth, dragWidth, resized } from "./Dock";

const range = { initial: 420, min: 320, share: 0.45 };

describe("a panel's width", () => {
  it("stays between its minimum and its share of the window", () => {
    expect(clampWidth(100, range, 2000)).toBe(320);
    expect(clampWidth(600, range, 2000)).toBe(600);
    expect(clampWidth(1200, range, 2000)).toBe(900);
  });

  it("keeps its minimum on a window too narrow for its share", () => {
    expect(clampWidth(500, range, 600)).toBe(320);
  });
});

describe("resizing", () => {
  it("stores nothing when the panel is already at the limit, so a wider saved width survives", () => {
    expect(resized(320, 280, range, 2000)).toBeNull();
    expect(resized(320, 400, range, 600)).toBeNull();
  });

  it("stores the clamped width otherwise", () => {
    expect(resized(420, 500, range, 2000)).toBe(500);
    expect(resized(420, 5000, range, 2000)).toBe(900);
  });
});

describe("dragging the edge", () => {
  it("grows the left panel to the right and the right panel to the left", () => {
    expect(dragWidth("left", 264, 40)).toBe(304);
    expect(dragWidth("left", 264, -40)).toBe(224);
    expect(dragWidth("right", 420, -40)).toBe(460);
    expect(dragWidth("right", 420, 40)).toBe(380);
  });
});
