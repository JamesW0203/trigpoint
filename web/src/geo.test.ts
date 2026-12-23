import { describe, expect, it } from "vitest";
import type { ModuleNode, Overview, SymbolRow } from "./api";
import { blocksAtLevel, centerOnBlock, chatLanding, codeCenter } from "./mapNavigation";
import { landingIn } from "./links";
import { appId, buildGeo, DEFAULT_VIEW, entryMinPx, flowMarks, fitZoom, HYST, MIN_PX, isItem, levelEdges, levelFor, MAX_LEVEL, MAX_ZOOM, scalePosition, shownAs, TOP } from "./geo";

const mod = (id: string, file: string, group: string | null, loc: number): ModuleNode => ({
  id, label: id.split(".").pop()!, group, file, loc, doc: "", main: [], classes: 0, functions: 0,
  call_sites: { resolved: 0, ambiguous: 0, unresolved: 0, external: 0 }, coverage: null, parse_error: "", lang: "python",
});
const sym = (id: string, module: string, line: number, end: number, parent: string | null = null, kind = "function"): SymbolRow => ({
  id, label: id.split(".").pop()!, kind, module, parent, line, end_line: end, loc: end - line + 1, signature: "",
});

function overview(): Overview {
  return {
    groups: [
      { id: "pkg:app", label: "app", full: "app", parent: null },
      { id: "pkg:app/api", label: "api", full: "app/api", parent: "pkg:app" },
      { id: "pkg:tests", label: "tests", full: "tests", parent: null },
    ],
    nodes: [
      mod("app.models", "app/models.py", "pkg:app", 120),
      mod("app.api.views", "app/api/views.py", "pkg:app/api", 60),
      mod("app", "app/__init__.py", "pkg:app", 1),
      mod("tests.test_models", "tests/test_models.py", "pkg:tests", 30),
    ],
    edges: [],
    symbols: [
      sym("app.models.Order", "app.models", 1, 80, null, "class"),
      sym("app.models.Order.total", "app.models", 10, 20, "app.models.Order", "method"),
      sym("app.models.helper", "app.models", 90, 120),
      sym("app.api.views.index", "app.api.views", 5, 30),
      sym("app.api.views.detail", "app.api.views", 32, 60),
      sym("tests.test_models.test_total", "tests.test_models", 1, 30),
    ],
    symbol_edges: [],
    summary: {} as Overview["summary"],
  };
}

describe("Chat navigation", () => {
  const data = overview();
  const geo = buildGeo(data, () => true);
  const target = (id: string, line?: number) => chatLanding({ ids: [id], code: true, line }, geo, data.symbols);

  it("finds a method on its class, a flow step, a file line and a top-level script", () => {
    expect(target("app.models.Order.total")).toEqual({ block: "app.models.Order", line: 10 });
    expect(target("app.models.Order.total", 14)).toEqual({ block: "app.models.Order", line: 14 });
    expect(target("app.models", 100)).toEqual({ block: "app.models.helper", line: 100 });
    expect(target("app")).toEqual({ block: "app" + TOP, line: 1 });
  });

  it("keeps overview, search and multi-step requests on their existing fit path", () => {
    expect(target("app.models")).toBeNull();
    expect(target("pkg:app")).toBeNull();
    expect(chatLanding({ ids: ["app.models.helper"] }, geo, data.symbols)).toBeNull();
    expect(chatLanding({ ids: ["app.models.Order", "app.models.helper"], code: true }, geo, data.symbols)).toBeNull();
  });

  it("keeps the same readable scale and centers a deep line after in-card scrolling", () => {
    const small = codeCenter([0, 0, 380, 100], 1, 3, 1, 1200);
    const large = codeCenter([300, 400, 780, 3000], 51, 2050, 1900, 480);
    expect(small.zoom).toBeCloseTo(1.1);
    expect(large.zoom).toBe(small.zoom);
    expect(small.x).toBe(190);
    expect(240 + (300 - large.x) * large.zoom).toBeCloseTo(40);
    const line = landingIn(1849, 3000, 2000);
    expect(line.scrollTop).toBeGreaterThan(0);
    expect(large.y).toBe(400 + line.y);
  });
});

function topLevelFiles(): Overview {
  const nodes = ["app", "lib", "sdk"].map((name) => mod(name, `${name}.py`, null, 30));
  return { ...overview(), nodes, groups: [], symbols: [], edges: [], symbol_edges: [] };
}

const resolvedEdge = (source: string, target: string, inferred = 0): Overview["edges"][number] => ({
  id: `${source}->${target}`, source, target, tier: "resolved", imports: 0, inherits: 0,
  calls: { resolved: 1, ambiguous: 0, inferred },
});

describe("buildGeo", () => {
  const geo = buildGeo(overview(), () => true);

  it("puts the switch points in order and within reach", () => {
    for (let l = 2; l <= MAX_LEVEL; l++) {
      expect(geo.K[l]).toBeGreaterThan(0);
      expect(geo.K[l]).toBeLessThanOrEqual(MAX_ZOOM);
      if (l > 2) expect(geo.K[l]).toBeGreaterThan(geo.K[l - 1] / HYST);
    }
  });

  it("keeps blocks in source order and children inside their parent", () => {
    const f = geo.nodes.get("app.api.views")!;
    expect(f.children).toEqual(["app.api.views.index", "app.api.views.detail"]);
    for (const n of geo.nodes.values()) {
      if (!n.parent) continue;
      const p = geo.abs.get(n.parent)!;
      const r = geo.abs.get(n.id)!;
      expect(r[0]).toBeGreaterThanOrEqual(p[0]);
      expect(r[1]).toBeGreaterThanOrEqual(p[1]);
      expect(r[0] + r[2]).toBeLessThanOrEqual(p[0] + p[2] + 0.5);
      expect(r[1] + r[3]).toBeLessThanOrEqual(p[1] + p[3] + 0.5);
    }
  });

  it("makes every solid block big enough to read where its level starts", () => {
    const k1 = fitZoom(geo.roots.map((id) => geo.abs.get(id)!));
    for (const n of geo.nodes.values()) {
      const at: [number, number][] = [];
      if (n.kind === "block") at.push([3, geo.K[3]]);
      if (n.kind === "file") at.push([2, geo.K[2]]);
      if (n.rank === 1) at.push([1, k1]);
      for (const [r, k] of at) {
        // the directory level's fit moves a little as the small entries grow
        const slack = r === 1 ? 0.95 : 1;
        const [mw, mh] = r === 1 ? entryMinPx(geo.nodes, n) : MIN_PX[r];
        expect(n.w * k).toBeGreaterThanOrEqual(mw * slack - 0.5);
        expect(n.h * k).toBeGreaterThanOrEqual(mh * slack - 0.5);
      }
    }
  });

  it("grows a tiny top entry next to big ones so it reads at the directory level", () => {
    const ov = overview();
    // three big top folders, each a file of many long functions, and a one-line top-level file
    for (const d of ["a", "b", "c"]) {
      ov.groups.push({ id: `pkg:${d}`, label: d, full: d, parent: null });
      ov.nodes.push(mod(`${d}.big`, `${d}/big.py`, `pkg:${d}`, 4000));
      for (let i = 0; i < 40; i++) ov.symbols.push(sym(`${d}.big.f${i}`, `${d}.big`, i * 100 + 1, i * 100 + 100));
    }
    ov.nodes.push(mod("setup", "setup.py", null, 1));
    const g = buildGeo(ov, () => true);
    const k1 = fitZoom(g.roots.map((id) => g.abs.get(id)!));
    const tiny = g.nodes.get("setup")!;
    expect(tiny.rank).toBe(1);
    const [mw, mh] = entryMinPx(g.nodes, tiny);
    expect(tiny.w * k1).toBeGreaterThanOrEqual(mw * 0.95);
    expect(tiny.h * k1).toBeGreaterThanOrEqual(mh * 0.95);
  });

  it("widens a narrow card for the minimum at most to a wide card's width", () => {
    const cls = geo.nodes.get("app.models.Order")!;
    const fn = geo.nodes.get("app.api.views.index")!;
    expect(fn.w).toBeGreaterThan(380);
    expect(fn.w).toBeLessThanOrEqual(cls.w);
    expect(fn.w).toBeLessThanOrEqual(780);
  });

  it("sizes blocks by their lines of code", () => {
    const big = geo.nodes.get("app.models.Order")!;
    const small = geo.nodes.get("app.api.views.index")!;
    expect(big.h).toBeGreaterThan(small.h);
  });

  it("gives a file without classes or functions one block for its top-level code", () => {
    expect(geo.nodes.get("app" + TOP)?.kind).toBe("block");
    expect(appId("app" + TOP)).toBe("app");
    expect(geo.nodes.get("app.models")!.children.some((c) => c.endsWith(TOP))).toBe(false);
  });

  it("draws a method on its class's block, and finds what stands for a node at each level", () => {
    expect(geo.blockOf("app.models.Order.total")).toBe("app.models.Order");
    expect(shownAs(geo, "app.api.views.index", 1)).toBe("pkg:app");
    expect(shownAs(geo, "app.api.views.index", 2)).toBe("app.api.views");
    expect(shownAs(geo, "app.api.views.index", 3)).toBe("app.api.views.index");
    expect(isItem(geo.nodes.get("pkg:app/api")!, 1)).toBe(false); // a nested directory is inside its top block
  });

  it("lays out calls as a flow: in a file, and between the repo's top entries", () => {
    const ov = overview();
    // detail calls index, though index comes first in the file; tests call the app
    ov.symbol_edges = [{ id: "c", source: "app.api.views.detail", target: "app.api.views.index", tiers: { resolved: 2 } }];
    ov.edges = [{
      id: "t", source: "tests.test_models", target: "app.models", tier: "resolved", imports: 1, inherits: 0,
      calls: { resolved: 3, ambiguous: 0, inferred: 0 },
    }];
    const g = buildGeo(ov, () => true);
    const x = (id: string) => g.abs.get(id)![0];
    expect(x("app.api.views.detail")).toBeLessThan(x("app.api.views.index"));
    expect(g.nodes.get("app.api.views")!.children).toEqual(["app.api.views.index", "app.api.views.detail"]); // still source order
    expect(x("pkg:tests") + g.nodes.get("pkg:tests")!.w).toBeLessThan(x("pkg:app"));
    // candidates and AI picks never move blocks: the map changes only when the code does
    ov.symbol_edges[0].tiers = { ambiguous: 2, inferred: 1 };
    const same = buildGeo(ov, () => true).nodes.get("app.api.views.detail")!;
    const before = geo.nodes.get("app.api.views.detail")!;
    expect([same.x, same.y]).toEqual([before.x, before.y]);
  });

  it("keeps source order when a reverse call chain costs over 30% more room", () => {
    const graph = topLevelFiles();
    graph.nodes = [mod("app", "app.py", null, 50)];
    graph.symbols = Array.from({ length: 10 }, (_, index) => sym(`app.fn${index}`, "app", index * 5 + 1, index * 5 + 5));
    const sourceOrder = buildGeo(graph, () => true);
    graph.symbol_edges = graph.symbols.slice(1).map((caller, index) => ({
      id: caller.id, source: caller.id, target: graph.symbols[index].id, tiers: { resolved: 1 },
    }));
    expect(buildGeo(graph, () => true).abs).toEqual(sourceOrder.abs);
  });

  it.each([{ view: DEFAULT_VIEW }, { view: [1400, 900] as [number, number] }])("draws a small top entry no bigger than what it shows (pane $view)", ({ view }) => {
    const ov = overview();
    ov.groups.push({ id: "pkg:big", label: "big", full: "big", parent: null });
    for (let f = 0; f < 40; f++) {
      ov.nodes.push(mod(`big.f${f}`, `big/f${f}.py`, "pkg:big", 2000));
      for (let i = 0; i < 20; i++) ov.symbols.push(sym(`big.f${f}.s${i}`, `big.f${f}`, i * 100 + 1, i * 100 + 100));
    }
    ov.groups.push({ id: "pkg:proto", label: "proto", full: "proto", parent: null });
    ov.nodes.push(mod("proto.server", "proto/server.py", "pkg:proto", 200));
    ov.nodes.push(mod("conf", "conf.py", null, 30));
    const g = buildGeo(ov, () => true, view);
    const zoom = fitZoom(g.roots.map((id) => g.abs.get(id)!), view);
    for (const id of ["pkg:proto", "conf"]) {
      const n = g.nodes.get(id)!;
      const [mw, mh] = entryMinPx(g.nodes, n);
      // one row of list: well under the most a floor can be
      expect(mh).toBeLessThan(MIN_PX[1][1] * 0.8);
      expect(n.w * zoom).toBeGreaterThanOrEqual(mw * 0.95);
      expect(n.h * zoom).toBeGreaterThanOrEqual(mh * 0.95);
      expect(n.h * zoom).toBeLessThanOrEqual(mh * 1.05);
    }
  });

  it("sizes a top folder's floor for the rows it lists first: its biggest files", () => {
    const ov = overview();
    ov.groups.push({ id: "pkg:z", label: "z", full: "z", parent: null });
    for (const f of ["a", "b", "c", "d"]) ov.nodes.push(mod(`z.${f}`, `z/${f}.py`, "pkg:z", 10));
    ov.nodes.push(mod("z.long", "z/zz_long_module.py", "pkg:z", 900));
    ov.nodes.find((n) => n.id === "z.long")!.label = "zz_long_module.py";
    const g = buildGeo(ov, () => true);
    // the biggest file is listed first, so the floor makes room for its long name
    expect(entryMinPx(g.nodes, g.nodes.get("pkg:z")!)[0]).toBeGreaterThanOrEqual("zz_long_module.py  900 lines".length * 6.6);
  });

  it("keeps a cycle in place when an AI pick changes the order of aggregated file edges", () => {
    const graph = topLevelFiles();
    const cycle = [resolvedEdge("lib", "sdk"), resolvedEdge("sdk", "lib")];
    graph.edges = [resolvedEdge("app", "lib"), resolvedEdge("app", "sdk"), ...cycle];
    const before = buildGeo(graph, () => true);
    graph.edges = [resolvedEdge("app", "sdk", 1), resolvedEdge("app", "lib"), ...cycle];
    const after = buildGeo(graph, () => true);
    expect(after.abs).toEqual(before.abs);
    expect(after.K).toEqual(before.K);
  });

  it("keeps three linked top-level files readable at the initial fit, in flow order", () => {
    const graph = topLevelFiles();
    graph.edges = [resolvedEdge("sdk", "lib"), resolvedEdge("lib", "app")];
    const map = buildGeo(graph, () => true);
    const rectangles = ["sdk", "lib", "app"].map((id) => map.abs.get(id)!);
    const zoom = fitZoom(rectangles);
    rectangles.forEach(([left, top, width, height], index) => {
      const [mw, mh] = entryMinPx(map.nodes, map.nodes.get(["sdk", "lib", "app"][index])!);
      expect(width * zoom).toBeGreaterThanOrEqual(mw - 0.5);
      expect(height * zoom).toBeGreaterThanOrEqual(mh - 0.5);
      if (!index) return;
      const [prevLeft, prevTop, prevWidth, prevHeight] = rectangles[index - 1];
      expect(left >= prevLeft + prevWidth || top >= prevTop + prevHeight).toBe(true);
    });
  });

  it.each([{ targets: ["core"] }, { targets: ["core", "db"] }])("keeps both callers left of $targets after sizing a small entry", ({ targets }) => {
    const graph = topLevelFiles();
    const callers = ["api", "cli"];
    graph.nodes = [...callers, ...targets].map((id) => mod(id, `${id}.py`, null, id === "api" ? 1 : 30));
    graph.edges = callers.flatMap((caller) => targets.map((target) => resolvedEdge(caller, target)));
    const map = buildGeo(graph, () => true);
    for (const edge of graph.edges) {
      const [left, , width] = map.abs.get(edge.source)!;
      expect(left + width).toBeLessThan(map.abs.get(edge.target)![0]);
    }
  });

  it.each([false, true])("keeps a large folder prominent beside a small file (linked: %s)", (linked) => {
    const graph = topLevelFiles();
    graph.groups = [{ id: "pkg:src", label: "src", full: "src", parent: null }];
    graph.nodes = Array.from({ length: 25 }, (_, index) => mod(`src.f${index}`, `src/f${index}.py`, "pkg:src", 30));
    graph.nodes.push(mod("setup", "setup.py", null, 1));
    if (linked) graph.edges = [resolvedEdge("src.f0", "setup")];
    const map = buildGeo(graph, () => true);
    const folder = map.abs.get("pkg:src")!;
    const file = map.abs.get("setup")!;
    const zoom = fitZoom([folder, file]);
    expect(folder[2]).toBeGreaterThan(2 * file[2]);
    const [mw, mh] = entryMinPx(map.nodes, map.nodes.get("setup")!);
    expect(file[2] * zoom).toBeGreaterThanOrEqual(mw - 0.5);
    expect(file[3] * zoom).toBeGreaterThanOrEqual(mh - 0.5);
    if (linked) expect(folder[0] + folder[2]).toBeLessThan(file[0]);
  });

  it("does not insert an unrelated file between a caller and its callee when wrapping", () => {
    const graph = topLevelFiles();
    graph.edges = [resolvedEdge("lib", "app")];
    const map = buildGeo(graph, () => true);
    const [left, top, width] = map.abs.get("lib")!;
    const [targetLeft, targetTop] = map.abs.get("app")!;
    expect(targetLeft).toBeGreaterThan(left + width);
    expect(targetTop).toBe(top);
  });

  it.each([11, 15, 16])("fits %i linked files, keeping separate columns when possible", (count) => {
    const graph = topLevelFiles();
    graph.nodes = Array.from({ length: count }, (_, index) => mod(`file${index}`, `file${index}.py`, null, 30));
    graph.edges = graph.nodes.slice(1).map((node) => resolvedEdge("file0", node.id));
    const map = buildGeo(graph, () => true);
    const rectangles = map.roots.map((id) => map.abs.get(id)!);
    expect(rectangles).toHaveLength(count);
    const zoom = fitZoom(rectangles);
    rectangles.forEach(([left, top, width, height], index) => {
      if (count <= 15) {
        const [mw, mh] = entryMinPx(map.nodes, map.nodes.get(map.roots[index])!);
        expect(width * zoom).toBeGreaterThanOrEqual(mw - 0.5);
        expect(height * zoom).toBeGreaterThanOrEqual(mh - 0.5);
        expect(width).toBeLessThan(4 * map.abs.get(map.roots[index] + TOP)![2]);
      }
      if (count !== 15 && index > 0) {
        expect(left).toBeGreaterThan(rectangles[0][0] + rectangles[0][2]);
      }
      expect((left + width) * zoom).toBeLessThanOrEqual(800);
      expect((top + height) * zoom).toBeLessThanOrEqual(700);
      for (const [otherLeft, otherTop, otherWidth, otherHeight] of rectangles.slice(index + 1)) {
        expect(left + width <= otherLeft || otherLeft + otherWidth <= left || top + height <= otherTop || otherTop + otherHeight <= top).toBe(true);
      }
    });
  });

  it("splits the flow's columns when keeping them would push entries below their floor", () => {
    const graph = topLevelFiles();
    // five callers of three files each: ten columns, twice what the pane holds side by side
    const callers = Array.from({ length: 5 }, (_, index) => `hub${index}`);
    graph.edges = callers.flatMap((caller, index) => [0, 1, 2].map((leaf) => resolvedEdge(caller, `leaf${index}${leaf}`)));
    graph.nodes = [...callers, ...graph.edges.map((edge) => edge.target)].map((id) => mod(id, `${id}.py`, null, 30));
    const map = buildGeo(graph, () => true);
    const zoom = fitZoom(map.roots.map((id) => map.abs.get(id)!));
    for (const id of map.roots) {
      const [, , width, height] = map.abs.get(id)!;
      const [minWidth, minHeight] = entryMinPx(map.nodes, map.nodes.get(id)!);
      expect(width * zoom).toBeGreaterThanOrEqual(minWidth - 0.5);
      expect(height * zoom).toBeGreaterThanOrEqual(minHeight - 0.5);
    }
  });

  it("keeps a large folder prominent among more files than the pane has room for", () => {
    const graph = topLevelFiles();
    graph.groups = [{ id: "pkg:src", label: "src", full: "src", parent: null }];
    graph.nodes = [
      ...Array.from({ length: 25 }, (_, index) => mod(`src.f${index}`, `src/f${index}.py`, "pkg:src", 300)),
      ...Array.from({ length: 26 }, (_, index) => mod(`file${index}`, `file${index}.py`, null, 30)),
    ];
    const map = buildGeo(graph, () => true);
    expect(map.abs.get("pkg:src")![2]).toBeGreaterThan(2 * map.abs.get("file0")![2]);
  });

  it("drops hidden files and the directories they leave empty", () => {
    const g = buildGeo(overview(), (m) => !m.file.startsWith("tests/"));
    expect(g.nodes.has("pkg:tests")).toBe(false);
    expect(g.nodes.has("tests.test_models.test_total")).toBe(false);
    expect(g.nodes.has("pkg:app")).toBe(true);
  });

  it("reaches every level when all files sit at the top of the repo", () => {
    const flat = overview();
    flat.groups = [];
    flat.nodes = flat.nodes.map((n) => ({ ...n, group: null }));
    const g = buildGeo(flat, () => true);
    for (let l = 2; l <= MAX_LEVEL; l++) expect(g.K[l]).toBeLessThanOrEqual(MAX_ZOOM);
    expect(levelFor(g.K, MAX_ZOOM, 1)).toBe(MAX_LEVEL);
  });
});

describe("levelFor", () => {
  const K = [0, 0, 0.1, 0.3, 0.6];
  it("switches at the marks going in", () => {
    expect(levelFor(K, 0.05, 1)).toBe(1);
    expect(levelFor(K, 0.1, 1)).toBe(2);
    expect(levelFor(K, 0.7, 1)).toBe(4);
  });
  it("goes back up only once clearly below a mark", () => {
    expect(levelFor(K, 0.1 * (HYST + 0.05), 2)).toBe(2);
    expect(levelFor(K, 0.1 * (HYST - 0.05), 2)).toBe(1);
  });
});

describe("levelEdges", () => {
  const ov = overview();
  ov.groups.push({ id: "pkg:lib", label: "lib", full: "lib", parent: null });
  ov.nodes.push(mod("lib.util", "lib/util.py", "pkg:lib", 40));
  ov.symbols.push(sym("lib.util.fmt", "lib.util", 1, 40));
  const fileEdge = (source: string, target: string, tier: "resolved" | "ambiguous" | "inferred", calls: Partial<Record<string, number>>) => ({
    id: `${source}->${target}`, source, target, tier, imports: 0, inherits: 0,
    calls: { resolved: 0, ambiguous: 0, inferred: 0, ...calls },
  });
  ov.edges = [
    fileEdge("app.api.views", "app.models", "resolved", { resolved: 2 }),
    fileEdge("app.api.views", "lib.util", "inferred", { inferred: 1, ambiguous: 1 }),
    fileEdge("app.models", "lib.util", "ambiguous", { ambiguous: 3 }),
  ];
  ov.symbol_edges = [
    { id: "a", source: "app.api.views.index", target: "app.models.Order", tiers: { resolved: 1 } },
    { id: "b", source: "app.api.views.detail", target: "lib.util.fmt", tiers: { inferred: 1, ambiguous: 2 } },
  ];
  const geo = buildGeo(ov, () => true);
  const all = (id: string) => geo.nodes.has(id);
  const pairs = (es: ReturnType<typeof levelEdges>) => Object.fromEntries(es.map((e) => [`${e.source}>${e.target}`, e.tier]));

  it("folds file links onto directories at the directory level, dropping links inside one", () => {
    expect(pairs(levelEdges(geo, ov, 1, all, true, true))).toEqual({ "pkg:app>pkg:lib": "inferred" }); // the strongest of the links it folds
  });

  it("keeps file links at the file level, and the toggles drop candidate and AI tiers", () => {
    expect(pairs(levelEdges(geo, ov, 2, all, true, true))).toEqual({
      "app.api.views>app.models": "resolved", "app.api.views>lib.util": "inferred", "app.models>lib.util": "ambiguous",
    });
    // AI hidden: its pick falls back to the candidates it chose among, which are hidden too
    expect(pairs(levelEdges(geo, ov, 2, all, false, false))).toEqual({ "app.api.views>app.models": "resolved" });
    expect(pairs(levelEdges(geo, ov, 2, all, true, false))["app.api.views>lib.util"]).toBe("ambiguous");
  });

  it("draws calls between blocks at the function level, each tier counted", () => {
    const es = levelEdges(geo, ov, 3, all, true, true);
    expect(pairs(es)).toEqual({ "app.api.views.index>app.models.Order": "resolved", "app.api.views.detail>lib.util.fmt": "inferred" });
    expect(es.find((e) => e.source === "app.api.views.detail")!.weight).toBe(3);
    expect(pairs(levelEdges(geo, ov, 3, all, true, false))["app.api.views.detail>lib.util.fmt"]).toBe("ambiguous");
    expect(levelEdges(geo, ov, 3, (id) => id !== "lib.util.fmt", true, true)).toHaveLength(1);
  });

  it("draws calls from a file's top-level code on its block, and folds that block back onto the file", () => {
    const o = overview();
    o.symbol_edges = [{ id: "t", source: "app" + TOP, target: "app.models.helper", tiers: { resolved: 1 } }];
    const g = buildGeo(o, () => true);
    expect(pairs(levelEdges(g, o, 3, (id) => g.nodes.has(id), true, true))).toEqual({ [`app${TOP}>app.models.helper`]: "resolved" });
    expect(shownAs(g, "app" + TOP, 2)).toBe("app");
  });
});

describe("going to a level", () => {
  const geo = buildGeo(overview(), () => true);

  it("gives every level an equal part of the scale, and never leaves the scale", () => {
    for (let level = 2; level <= MAX_LEVEL; level++) expect(scalePosition(geo.K, geo.K[level])).toBeCloseTo((level - 1) / MAX_LEVEL);
    const middle = Math.sqrt(geo.K[2] * geo.K[3]);
    expect(scalePosition(geo.K, middle)).toBeCloseTo(1.5 / MAX_LEVEL);
    expect(scalePosition(geo.K, geo.K[2] / 1000)).toBe(0);
    expect(scalePosition(geo.K, MAX_ZOOM)).toBe(1);
  });

  it("picks the selection's blocks at that level, whether they are inside it or it is inside them", () => {
    expect(blocksAtLevel(geo, 2).sort()).toEqual(["app", "app.api.views", "app.models", "tests.test_models"]);
    expect(blocksAtLevel(geo, 2, ["pkg:app/api"])).toEqual(["app.api.views"]);
    expect(blocksAtLevel(geo, 4, ["app.models"]).sort()).toEqual(["app.models.Order", "app.models.helper"]);
    expect(blocksAtLevel(geo, 2, ["app.models.helper"])).toEqual(["app.models"]);
    expect(blocksAtLevel(geo, 3, [])).toEqual([]);
  });

  it("stays where it is on a block, and goes to the nearest block from an empty spot", () => {
    const blocks = [[0, 0, 100, 40], [300, 0, 100, 4000], [900, 0, 5000, 40]] as const;
    const view = { width: 200, height: 100 };
    const land = (x: number, y: number) => centerOnBlock([...blocks], { x, y }, view);
    expect(land(350, 2000)).toEqual({ x: 350, y: 2000 });
    expect(land(120, 60)).toEqual({ x: 50, y: 20 });
    // bigger than the view: its top, or its left end, just inside the edge
    expect(land(290, 3000)).toEqual({ x: 350, y: 45 });
    expect(land(880, 500)).toEqual({ x: 990, y: 20 });
    expect(centerOnBlock([], { x: 7, y: 8 }, view)).toEqual({ x: 7, y: 8 });
  });
});

describe("a flow's step numbers on the map", () => {
  // methods are drawn on their class; the test file is hidden
  const drawn: Record<string, string> = { "a.f": "a.f", "a.C.m": "a.C", "a.C": "a.C", "b.g": "b.g" };
  const drawnAs = (id: string) => drawn[id];
  const flow = ["t.test_f", "a.f", "a.C.m", "b.g", "a.f"];
  it("number every step's block while only steps are selected", () => {
    expect([...flowMarks(flow, flow, drawnAs)]).toEqual([["a.f", [2, 5]], ["a.C", [3]], ["b.g", [4]]]);
    expect(flowMarks(flow, ["a.C"], drawnAs).get("a.C")).toEqual([3]); // the class, clicked on the map
  });
  it("go away once something else is selected, or nothing is", () => {
    expect(flowMarks(flow, ["a.f", "x.other"], (id) => drawn[id] ?? (id === "x.other" ? "x.other" : undefined)).size).toBe(0);
    expect(flowMarks(flow, [], drawnAs).size).toBe(0);
  });
  it("stay when a selected step is not drawn (a hidden test file)", () => {
    expect(flowMarks(flow, ["t.test_f", "a.f"], drawnAs).get("a.f")).toEqual([2, 5]);
  });
});
