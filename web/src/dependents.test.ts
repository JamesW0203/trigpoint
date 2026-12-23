import { describe, expect, it } from "vitest";
import type { ModuleNode, Overview } from "./api";
import { mostUsedFiles } from "./dependents";

const file = (id: string) => ({ id, file: `${id}.py`, loc: 1 }) as ModuleNode;
const edge = (source: string, target: string, resolved: number, ambiguous = 0, imports = 0) =>
  ({ id: `${source}>${target}`, source, target, imports, inherits: 0, calls: { resolved, ambiguous, inferred: 0 } }) as Overview["edges"][number];

describe("mostUsedFiles", () => {
  const overview = {
    nodes: ["config", "store", "cli", "test_cli"].map(file),
    edges: [
      edge("cli", "config", 3), edge("store", "config", 0, 0, 1), edge("test_cli", "store", 1), edge("cli", "store", 2),
      edge("cli", "test_cli", 0, 4), // candidates only: not proven
      edge("config", "config", 5),
    ],
  } as Overview;
  const names = (keep: (f: ModuleNode) => boolean) => mostUsedFiles(overview, keep).map(({ file: f, users }) => [f.id, users]);

  it("counts the files that use each file, not the calls, and only proven links", () => {
    expect(names(() => true)).toEqual([["config", 2], ["store", 2]]);
  });
  it("leaves out hidden files, on both ends", () => {
    expect(names((f) => !f.id.startsWith("test_"))).toEqual([["config", 2], ["store", 1]]);
  });
});
