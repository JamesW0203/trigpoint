import { describe, expect, it } from "vitest";
import { defaultEffort, effortsFor } from "./AgentPicker";
import type { AgentCatalogReply } from "./api";

const reply: AgentCatalogReply = {
  backend: "codex",
  ready: true,
  detail: "",
  chosen: { model: null, effort: null },
  catalog: {
    models: [
      { id: "fast", label: "Fast", efforts: ["low", "medium"], default_effort: "low" },
      { id: "plain", label: "Plain" },
    ],
    efforts: ["minimal", "low", "medium", "high"],
    default_effort: "",
  },
};

describe("agent picker", () => {
  it("offers the efforts the model takes, else the agent's", () => {
    expect(effortsFor(reply, "fast")).toEqual(["low", "medium"]);
    expect(effortsFor(reply, "plain")).toEqual(["minimal", "low", "medium", "high"]);
    expect(effortsFor(reply, "typed-in")).toEqual(["minimal", "low", "medium", "high"]);
    expect(effortsFor(null, "fast")).toEqual([]);
  });
  it("names the default effort when it knows it", () => {
    expect(defaultEffort(reply, "fast")).toBe("low");
    expect(defaultEffort(reply, "plain")).toBe("");
    expect(defaultEffort({ ...reply, catalog: { ...reply.catalog, default_effort: "medium" } }, "plain")).toBe("medium");
  });
});
