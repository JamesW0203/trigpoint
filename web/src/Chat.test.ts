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

describe("flow cards", () => {
  it("puts a flow the agent showed in place, between the work log and the answer", () => {
    const flow = {
      title: "结账",
      steps: [
        { id: "shop.api.checkout", note: "a", name: "checkout", kind: "function", file: "shop/api.py", line: 5 },
        { id: "shop.payments.gateway.charge", note: "b", name: "charge", kind: "function", file: "shop/payments/gateway.py", line: 7 },
      ],
      hops: [{ kind: "call" as const, tier: "resolved" as const }],
    };
    const items = itemsOf(
      run({ type: "tool", name: "tp_get_symbol", input: { qualname: "a.b" } }, { type: "flow", ...flow }, { type: "text_delta", delta: "answer" }, { type: "done" }),
    );
    expect(items.map((i) => i.kind)).toEqual(["work", "flow", "text"]);
    expect(items[1]).toEqual({ kind: "flow", flow });
  });
});
