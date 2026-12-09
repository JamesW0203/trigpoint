import { describe, expect, it } from "vitest";
import { applyEvent, duration, itemsOf, type Segment } from "./Chat";

const run = (...events: Parameters<typeof applyEvent>[1][]) => events.reduce<Segment[]>(applyEvent, []);

describe("the conversation", () => {
  it("joins text deltas and drops a status once something happens", () => {
    const segs = run(
      { type: "status", text: "retrying" },
      { type: "text_delta", delta: "a" },
      { type: "text_delta", delta: "b" },
    );
    expect(segs).toEqual([{ kind: "text", text: "ab" }]);
  });

  it("puts tool calls in a row into one work log entry", () => {
    const segs = run(
      { type: "tool", name: "tp_grep", input: { pattern: "x" } },
      { type: "text_delta", delta: "\n" },
      { type: "tool", name: "tp_read_file", input: { path: "a.py" } },
      { type: "text_delta", delta: "answer" },
      { type: "tool", name: "tp_get_symbol", input: { qualname: "a.b" } },
      { type: "done" },
    );
    const items = itemsOf(segs);
    expect(items.map((i) => i.kind)).toEqual(["work", "text", "work"]);
    expect(items[0].kind === "work" && items[0].tools.map((s) => s.name)).toEqual(["tp_grep", "tp_read_file"]);
  });

  it("says how long a turn took", () => {
    expect(duration(4200)).toBe("4 秒");
    expect(duration(65000)).toBe("1 分 5 秒");
  });
});
