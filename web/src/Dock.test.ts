import { describe, expect, it } from "vitest";
import { clampWidth } from "./Dock";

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
