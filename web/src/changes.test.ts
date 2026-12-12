import { describe, expect, it } from "vitest";
import type { ComparisonInfo, ModuleNode, Overview, SymbolRow } from "./api";
import { ancestors, buildTree, combine, DELETED, linkTarget, mapChanges, mapIdsForPath, pathForMapId, treeChanges } from "./changes";
import { buildGeo, TOP } from "./geo";

const mod = (id: string, file: string, group: string | null, extra: Partial<ModuleNode> = {}): ModuleNode => ({
  id, label: file.split("/").pop()!, group, file, loc: 40, doc: "", main: [], classes: 0, functions: 0,
  call_sites: { resolved: 0, ambiguous: 0, unresolved: 0, external: 0 }, coverage: null, parse_error: "", lang: "python",
  ...extra,
});
const sym = (id: string, module: string, line: number, end: number, parent: string | null = null, kind = "function"): SymbolRow => ({
  id, label: id.split(".").pop()!, kind, module, parent, line, end_line: end, loc: end - line + 1, signature: "",
});

// "src" holds only "src/app", so the map draws them as one folder "src/app" (pkg:src/app)
function overview(comparison?: ComparisonInfo): Overview {
  return {
    groups: [
      { id: "pkg:src/app", label: "src/app", full: "src/app", parent: null },
      { id: "pkg:src/app/api", label: "api", full: "src/app/api", parent: "pkg:src/app" },
      { id: "pkg:lib", label: "lib", full: "lib", parent: null },
    ],
    nodes: [
      mod("app.models", "src/app/models.py", "pkg:src/app"),
      mod("app.api.views", "src/app/api/views.py", "pkg:src/app/api"),
      mod("app.script", "src/app/script.py", "pkg:src/app"),
      mod("lib.util", "lib/util.py", "pkg:lib"),
      mod(`${DELETED}lib/old.py`, "lib/old.py", "pkg:lib", { deleted: true }),
    ],
    edges: [],
    symbols: [
      sym("app.models.Order", "app.models", 1, 30, null, "class"),
      sym("app.models.Order.total", "app.models", 10, 20, "app.models.Order", "method"),
      sym("app.models.helper", "app.models", 32, 40),
      sym("app.api.views.index", "app.api.views", 1, 20),
      sym("app.api.views.fresh", "app.api.views", 22, 40),
      sym("lib.util.f", "lib.util", 1, 40),
    ],
    symbol_edges: [],
    summary: {} as Overview["summary"],
    comparison,
  };
}

const comparison: ComparisonInfo = {
  base: "main", head: "feature", merge_base: "abc",
  files: [
    { path: "src/app/models.py", status: "modified", old_path: null, added: 1, deleted: 1 },
    { path: "src/app/api/views.py", status: "modified", old_path: null, added: 19, deleted: 0 },
    { path: "src/app/script.py", status: "added", old_path: null, added: 40, deleted: 0 },
    { path: "lib/old.py", status: "deleted", old_path: null, added: 0, deleted: 40 },
    { path: "README.md", status: "modified", old_path: null, added: 1, deleted: 0 },
  ],
  symbols: { "app.models.Order.total": "modified", "app.api.views.fresh": "added" },
};

describe("combine", () => {
  it("is the shared status when every part changed the same way, else modified", () => {
    expect(combine([undefined, undefined])).toBeUndefined();
    expect(combine(["added", "added"])).toBe("added");
    expect(combine(["deleted"])).toBe("deleted");
    expect(combine(["added", undefined])).toBe("modified"); // a new file in an old folder
    expect(combine(["added", "deleted"])).toBe("modified");
  });
});

describe("the file tree", () => {
  it("puts folders first, each level by name", () => {
    const t = buildTree(["b.py", "src/z.py", "a.md", "src/app/x.py", "src/a.py"]);
    expect(t.children.map((c) => c.name)).toEqual(["src", "a.md", "b.py"]);
    expect(t.children[0].children.map((c) => c.path)).toEqual(["src/app", "src/a.py", "src/z.py"]);
  });

  it("colours folders by what is inside them", () => {
    const t = buildTree(["src/new/a.py", "src/new/b.py", "src/old.py", "gone/x.py", "keep.py"]);
    const s = treeChanges(t, new Map([["src/new/a.py", "added"], ["src/new/b.py", "added"], ["gone/x.py", "deleted"]]));
    expect(s.get("src/new")).toBe("added");
    expect(s.get("src")).toBe("modified");
    expect(s.get("gone")).toBe("deleted");
    expect(s.has("keep.py")).toBe(false);
  });

  it("knows the folders that lead to a path", () => {
    expect(ancestors("a/b/c.py")).toEqual(["a", "a/b"]);
    expect(ancestors("c.py")).toEqual([]);
  });
});

describe("the map's changes", () => {
  it("marks files, blocks, the classes of changed methods, deleted files and their folders", () => {
    const ov = overview(comparison);
    const s = mapChanges(buildGeo(ov, () => true), ov.comparison);
    expect(s.get("app.models")).toBe("modified");
    expect(s.get("app.models.Order")).toBe("modified"); // through Order.total
    expect(s.has("app.models.helper")).toBe(false);
    expect(s.get("app.api.views.fresh")).toBe("added");
    expect(s.get("app.script")).toBe("added");
    expect(s.get(`app.script${TOP}`)).toBe("added"); // no classes or functions: one block, the file's status
    expect(s.get(`${DELETED}lib/old.py`)).toBe("deleted");
    expect(s.get(`${DELETED}lib/old.py${TOP}`)).toBe("deleted");
    expect(s.get("pkg:lib")).toBe("modified"); // one deleted file next to an unchanged one
    expect(s.get("pkg:src/app")).toBe("modified");
    expect(s.has("lib.util")).toBe(false);
  });

  it("is empty without a comparison", () => {
    const ov = overview();
    expect(mapChanges(buildGeo(ov, () => true), undefined).size).toBe(0);
  });
});

describe("tree paths and map ids", () => {
  const ov = overview(comparison);
  it("finds the map's block for a file or folder", () => {
    expect(mapIdsForPath("src/app/models.py", false, ov)).toEqual(["app.models"]);
    expect(mapIdsForPath("lib/old.py", false, ov)).toEqual([`${DELETED}lib/old.py`]);
    expect(mapIdsForPath("lib", true, ov)).toEqual(["pkg:lib"]);
    expect(mapIdsForPath("src", true, ov)).toEqual(["pkg:src/app"]); // folded into its only subfolder
    expect(mapIdsForPath("README.md", false, ov)).toEqual([]); // not source: not on the map
    expect(mapIdsForPath("docs", true, ov)).toEqual([]);
  });

  it("finds the tree path of a folder, file, or class", () => {
    expect(pathForMapId("pkg:src/app/api", ov)).toEqual({ path: "src/app/api", dir: true });
    expect(pathForMapId("app.models", ov)).toEqual({ path: "src/app/models.py", dir: false });
    expect(pathForMapId("app.models.Order.total", ov)).toEqual({ path: "src/app/models.py", dir: false });
    expect(pathForMapId("nope", ov)).toBeNull();
  });
});

describe("links in answers", () => {
  const ov = overview();
  const known = new Set(["app.models", "app.models.Order.save", "src/ui/app.ts#App.render"]);
  it("lead to a symbol by its id, with or without ()", () => {
    expect(linkTarget("app.models.Order.save()", known, ov)).toEqual({ id: "app.models.Order.save" });
    expect(linkTarget("src/ui/app.ts#App.render", known, ov)).toEqual({ id: "src/ui/app.ts#App.render" });
  });
  it("lead to a file by its path, with ./ or a line", () => {
    expect(linkTarget("src/app/api/views.py", known, ov)).toEqual({ id: "app.api.views" });
    expect(linkTarget("./lib/util.py:12", known, ov)).toEqual({ id: "lib.util", line: 12 });
    expect(linkTarget("lib/util.py:12-30", known, ov)).toEqual({ id: "lib.util", line: 12 });
  });
  it("lead nowhere for what the map doesn't have", () => {
    expect(linkTarget("os.path.join", known, ov)).toBeNull();
    expect(linkTarget("npm test", known, ov)).toBeNull();
    expect(linkTarget("missing.py", known, ov)).toBeNull();
  });
});
