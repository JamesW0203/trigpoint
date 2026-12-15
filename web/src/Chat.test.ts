import { describe, expect, it } from "vitest";
import { ago, applyEvent, duration, itemsOf, restore, toolArg, toolLabel, workSummary, type Segment } from "./Chat";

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

describe("kept chats", () => {
  const saved = (commit: string, turns: Partial<import("./api").SavedTurn>[]) => ({
    id: "c1",
    title: "入口在哪？",
    commit,
    turns: turns.map((t) => ({ question: "q", focus: [], events: [], aborted: false, agent: "pi", model: "m", commit: "", started: 100, ended: 104, ...t })),
  });

  it("shows a kept turn as it was drawn, and one answered on other code says so", () => {
    const [turn, old] = restore(
      saved("abc1234", [
        { commit: "abc1234", events: [{ type: "tool", name: "tp_grep", input: { pattern: "x" } }, { type: "text_delta", delta: "在 main" }] },
        { commit: "0ld0000" },
      ]),
    );
    expect(turn.segments).toEqual([{ kind: "tool", name: "tp_grep", input: { pattern: "x" } }, { kind: "text", text: "在 main" }]);
    expect(turn.running).toBe(false);
    expect(turn.ended! - turn.started).toBe(4000);
    expect(turn.staleFrom).toBeUndefined();
    expect(old.staleFrom).toBe("0ld0000");
  });

  it("shows an answer that never ended as stopped, and nothing stale outside git", () => {
    const [turn] = restore(saved("", [{ aborted: false, ended: null, commit: "" }])); // never closed
    expect(turn.stopped).toBe(true);
    expect(turn.ended).toBe(turn.started);
    expect(turn.staleFrom).toBeUndefined();
  });

  it("says when a chat was last asked in", () => {
    const now = 1_800_000_000_000;
    expect(ago(now / 1000 - 10, now)).toBe("刚刚");
    expect(ago(now / 1000 - 300, now)).toBe("5 分钟前");
    expect(ago(now / 1000 - 3 * 3600, now)).toBe("3 小时前");
    expect(ago(now / 1000 - 3 * 86400, now)).toBe("3 天前");
    expect(ago(now / 1000 - 30 * 86400, now)).toMatch(/^\d+ 月 \d+ 日$/);
  });
});

describe("connector calls in the work log", () => {
  it("names a connector's tool by server and tool, with its first argument", () => {
    expect(toolLabel("mcp__tracker__create_ticket")).toBe("tracker · create_ticket");
    expect(toolArg("mcp__tracker__create_ticket", { key: "PAY-2", fields: { a: 1 } })).toBe("PAY-2");
    expect(toolArg("mcp__tracker__list", {})).toBe("");
    expect(toolArg("tp_read_file", { path: "a.py", start_line: 1, end_line: 9 })).toBe("a.py:1-9");
  });

  it("counts connector calls apart from code it read", () => {
    const sum = workSummary(["tp_grep", "mcp__tracker__read_ticket", "tool_search"]);
    expect(sum).toMatch(/1/);
    expect(sum).toMatch(/2/);
    expect(workSummary(["mcp__tracker__create_ticket"])).not.toMatch(/代码|code/);
  });
});
