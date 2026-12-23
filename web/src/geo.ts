/**
 * One map, laid out once, bottom-up (prototype 4's rules).
 *
 * Blocks (classes and functions) get their size from their code: height follows lines of code.
 * The repo's top entries and the blocks of each file that call each other are laid out as a flow,
 * callers left of what they call (see flow.ts), with the rest packed around them; a file keeps its
 * other blocks in source order, in newspaper columns. Directories pack their children by size.
 * Every level of the map is this same geometry seen from further away: zooming only changes how
 * much detail is drawn inside each box, never where a box is.
 */
import type { ModuleNode, Overview, SymbolRow, Tier } from "./api";
import { flowColumns, flowGroups, type Link } from "./flow";

export type Kind = "root" | "dir" | "file" | "block";

export interface GeoNode {
  id: string;
  kind: Kind;
  label: string;
  /** the containing node; null for children of the repo */
  parent: string | null;
  children: string[];
  /** position relative to the parent, and size, in world units */
  x: number;
  y: number;
  w: number;
  h: number;
  /** level at which this node is drawn as a solid block (lower levels draw it as a frame) */
  rank: number;
  loc: number;
  mod?: ModuleNode;
  sym?: SymbolRow;
  /** for directories: the directory's path */
  full?: string;
  /** for a file without classes or functions: the block standing for its top-level code */
  file?: string;
}

export interface Geo {
  nodes: Map<string, GeoNode>;
  /** top-level ids, in drawing order */
  roots: string[];
  /** absolute (world) rectangles */
  abs: Map<string, [number, number, number, number]>;
  /** zoom at which each level starts; index 1 is the farthest level */
  K: number[];
  /** the block that draws a symbol (methods are drawn on their class) */
  blockOf: (symbolId: string) => string | null;
}

/** The levels, far to near. A level shows the blocks of its rank and frames everything above. */
export const LEVELS: { name: [string, string]; sub: [string, string] }[] = [
  { name: ["目录", "Folders"], sub: ["顶层目录和它们之间的依赖", "Top folders and how they depend"] },
  { name: ["文件", "Files"], sub: ["文件之间谁调谁", "Which file calls which"] },
  { name: ["函数", "Functions"], sub: ["文件拆成类和函数", "Files split into classes and functions"] },
  { name: ["代码", "Code"], sub: ["每个函数的真实代码", "The real code of each function"] },
];
export const MAX_LEVEL = LEVELS.length;
/** the closest zoom of the map */
export const MAX_ZOOM = 2.5;
/** a level starts when its typical block is this many pixels across */
const ITEM_PX = [0, 0, 120, 110, 0];
/** The smallest a solid block may be on screen, in pixels, at the zoom where its level starts
 * (index: rank): room for its name and the line under it. The width is a floor for every block of
 * that rank, not only short ones; a card is widened at most to a wide card's width. A top entry's
 * floor is what it shows (see `entryMinPx`), and rank 1 here is the most that can be. */
export const MIN_PX: [number, number][] = [[0, 0], [210, 124], [190, 110], [170, 68]];
/** the map pane, in pixels, when nothing has measured the real one (tests) */
export const DEFAULT_VIEW: [number, number] = [800, 700];
/** The map pane the directory level is fitted into, as the map does when it opens (fitBounds with
 * 4% padding each side). */
interface Pane {
  width: number;
  height: number;
  /** the zoom that fits a box this big */
  zoom: (width: number, height: number) => number;
}
const paneOf = ([w, h]: [number, number]): Pane => {
  const width = w * 0.92, height = h * 0.92;
  return { width, height, zoom: (bw, bh) => Math.min(width / bw, height / bh) };
};
/** The zoom that fits these rectangles into the map pane, as the map does when it opens. */
export function fitZoom(rs: [number, number, number, number][], view: [number, number] = DEFAULT_VIEW) {
  if (!rs.length) return 1;
  const x = Math.min(...rs.map((r) => r[0])), y = Math.min(...rs.map((r) => r[1]));
  const w = Math.max(...rs.map((r) => r[0] + r[2])) - x, h = Math.max(...rs.map((r) => r[1] + r[3])) - y;
  return paneOf(view).zoom(w, h);
}

/* What a top entry shows at the directory level (MapView's Item): a 34px head with its name, a
 * line of counts, then a list of what it holds, 12px text on 17.4px lines. Widths are estimated
 * from character counts (English, the wider of the two languages). */
const ENTRY_HEAD = 34;
const ENTRY_ROW = 17.4;
/** rows of the list a top entry has room for at least; a longer list scrolls */
const ENTRY_ROWS = 3;
const ENTRY_MIN_WIDTH = 120;
const textPx = (chars: number, perChar: number) => chars * perChar + 22; // 10px padding and the border each side
const locChars = (loc: number) => (loc < 1000 ? String(loc).length : 4); // "212", "3.7k"

/** The smallest a top entry may be on screen at the directory level, in pixels: its name, its counts
 * and its first rows, and never more than MIN_PX[1]. */
export function entryMinPx(nodes: Map<string, GeoNode>, entry: GeoNode): [number, number] {
  const isFile = entry.kind === "file";
  // what it lists, in the list's order: a file its blocks in source order, a directory the files
  // under it, biggest first
  const listed: GeoNode[] = [];
  const collect = (id: string) => {
    for (const c of nodes.get(id)!.children) {
      const n = nodes.get(c)!;
      if (isFile ? n.kind === "block" : n.kind === "file") listed.push(n);
      else if (n.kind !== "block") collect(c);
    }
  };
  collect(entry.id);
  if (!isFile) listed.sort((a, b) => b.loc - a.loc);
  const shown = listed.slice(0, ENTRY_ROWS).map((n) =>
    isFile ? `xx ${n.label}` : `${n.label}  ${"0".repeat(locChars(n.loc))} lines`);
  const loc = "0".repeat(locChars(entry.loc));
  const m = entry.mod;
  const meta = isFile
    ? `${loc} lines · ${m?.classes ? `${m.classes} classes · ` : ""}${m?.functions ?? 0} functions`
    : `${listed.length} items · ${loc} lines`;
  // a file's docstring takes a line above the list (a longer one scrolls)
  const docRows = m?.doc ? 1 : 0;
  const width = Math.max(
    ENTRY_MIN_WIDTH,
    textPx(entry.label.length, isFile ? 8 : 7.6) + (isFile ? 30 : 0), // a file's name is monospace, with a language tag
    textPx(meta.length, 6.6),
    ...shown.map((r) => textPx(r.length, isFile ? 7 : 6.6)),
  );
  const height = ENTRY_HEAD + 6 + ENTRY_ROW * (1 + docRows) + 6 + shown.length * ENTRY_ROW + 6 + 2;
  return [Math.min(Math.ceil(width), MIN_PX[1][0]), Math.min(Math.ceil(height), MIN_PX[1][1])];
}
/** the code level starts where 13px code is readable */
export const CODE_K = 0.6;
/** go back up a level only once clearly below its switch point */
export const HYST = 0.85;

/** suffix of the block that stands for a file's top-level code (a file with no classes or functions) */
export const TOP = "#<top>";
/** The id the rest of the app knows for a map id: the file for its top-level-code block. */
export const appId = (id: string) => (id.endsWith(TOP) ? id.slice(0, -TOP.length) : id);

export const LINE = 18;
export const CARD_HEAD = 34;
const CARD_PAD = 12;

interface Style {
  pad: number;
  head: number;
  gap: number;
}
/** container chrome in world units: headers are sized so names read at the level that frames them */
export const STYLE: Record<"file" | "dir" | "top" | "root", Style> = {
  file: { pad: 24, head: 64, gap: 40 },
  dir: { pad: 60, head: 180, gap: 110 },
  top: { pad: 120, head: 300, gap: 160 },
  root: { pad: 0, head: 0, gap: 600 },
};

const effLines = (n: number) => (n <= 80 ? n : 80 + Math.pow(n - 80, 0.75));

export function cardSize(loc: number, wide: boolean): [number, number] {
  const lines = Math.max(3, loc);
  return [wide ? 780 : 380, Math.round(CARD_HEAD + CARD_PAD + LINE * effLines(lines))];
}

export function styleOf(n: GeoNode): Style {
  if (n.kind === "file") return STYLE.file;
  if (n.kind === "root") return STYLE.root;
  return n.parent === null ? STYLE.top : STYLE.dir;
}

/* ------------------------------------------------------------------------- */
/* packing                                                                    */
/* ------------------------------------------------------------------------- */

type Packed = { pos: [number, number][]; Wc: number; Hm: number };

/** Source order, top to bottom, then the next column; the column count that gives a pleasant shape. */
function newspaper(sizes: [number, number][], st: Style): Packed {
  const total = sizes.reduce((a, s) => a + s[1] + st.gap, 0);
  let best: (Packed & { score: number }) | null = null;
  for (let ncol = 1; ncol <= Math.min(sizes.length, 8); ncol++) {
    const target = total / ncol;
    const pos: [number, number][] = [];
    let x = 0, y = 0, colW = 0, Hm = 0;
    for (const s of sizes) {
      if (y > 0 && y + s[1] > target * 1.08) {
        x += colW + st.gap;
        y = 0;
        colW = 0;
      }
      pos.push([x, y]);
      y += s[1] + st.gap;
      colW = Math.max(colW, s[0]);
      Hm = Math.max(Hm, y - st.gap);
    }
    const Wc = x + colW;
    const score = Math.abs(Math.log((Wc + 2 * st.pad) / (Hm + st.head + st.pad)) - Math.log(1.25));
    if (!best || score < best.score) best = { score, pos, Wc, Hm };
  }
  return best!;
}

/** Bottom-left skyline packing, biggest first; with few blocks, the width that wastes least ground. */
function skyline(sizes: [number, number][], labels: string[], st: Style, aspect: number, maxW?: number): Packed {
  const items = sizes.map((s, i) => ({ i, w: s[0], h: s[1] }));
  const order = items.slice().sort((a, b) => b.h - a.h || b.w - a.w || (labels[a.i] < labels[b.i] ? -1 : 1));
  const area = items.reduce((a, it) => a + (it.w + st.gap) * (it.h + st.gap), 0);
  const wmax = Math.max(...items.map((i) => i.w));
  if (!maxW && items.length > 1 && items.length <= 80) {
    let best: (Packed & { sc: number }) | null = null;
    for (const f of [0.7, 0.85, 1, 1.15, 1.3, 1.5, 1.75]) {
      const r = skyline(sizes, labels, st, aspect, Math.max(wmax, Math.sqrt(area * aspect) * f));
      const fill = area / ((r.Wc + st.gap) * (r.Hm + st.gap));
      const sc = Math.abs(Math.log(r.Wc / r.Hm / aspect)) * 0.8 + (1 - fill);
      if (!best || sc < best.sc) best = { ...r, sc };
    }
    return best!;
  }
  const lim = Math.max(wmax, maxW || Math.sqrt(area * aspect) * 1.02);
  let sky = [{ x: 0, y: 0, w: lim + st.gap }];
  const pos: [number, number][] = new Array(items.length);
  let Wc = 0, Hm = 0;
  for (const it of order) {
    const need = it.w + st.gap;
    let by = Infinity, bx = 0, found = false;
    for (let i = 0; i < sky.length; i++) {
      const x = sky[i].x;
      if (x + it.w > lim + 0.5) break;
      let y = 0, j = i, cover = 0;
      while (cover < need && j < sky.length) {
        y = Math.max(y, sky[j].y);
        cover = sky[j].x + sky[j].w - x;
        j++;
      }
      if (y < by - 0.5) {
        by = y;
        bx = x;
        found = true;
      }
    }
    if (!found) {
      bx = 0;
      by = Math.max(...sky.map((s) => s.y));
    }
    pos[it.i] = [bx, by];
    Wc = Math.max(Wc, bx + it.w);
    Hm = Math.max(Hm, by + it.h);
    // raise the skyline under the new block
    const x0 = bx, x1 = bx + need, top = by + it.h + st.gap;
    const ns: { x: number; y: number; w: number }[] = [];
    for (const s of sky) {
      const a = s.x, b = s.x + s.w;
      if (b <= x0 || a >= x1) {
        ns.push(s);
        continue;
      }
      if (a < x0) ns.push({ x: a, y: s.y, w: x0 - a });
      if (b > x1) ns.push({ x: x1, y: s.y, w: b - x1 });
    }
    ns.push({ x: x0, y: top, w: need });
    ns.sort((p, q) => p.x - q.x);
    sky = [];
    for (const s of ns) {
      const l = sky[sky.length - 1];
      if (l && Math.abs(l.y - s.y) < 0.5) l.w += s.w;
      else sky.push(s);
    }
  }
  return { pos, Wc, Hm };
}

/** the space between two columns of a flow, in gaps: room for the arrows */
const FLOW_COLUMN_GAP = 2.2;
/** In a file, a flow may take this much more room than the blocks in source order. Past it the
 * file keeps source order: boxes nest, so room a flow wastes is multiplied at every level above it. */
const FLOW_ROOM = 1.3;

/** Pack whole pieces: in order, in newspaper columns, or by size (skyline). */
function pack(sizes: [number, number][], labels: string[], st: Style, packer: "newspaper" | "skyline", aspect: number): Packed {
  return packer === "newspaper" ? newspaper(sizes, st) : skyline(sizes, labels, st, aspect);
}

/**
 * The children of one box: the groups that call each other as flows (see flow.ts), packed with the
 * children linked to nothing, unless the flows would waste too much room.
 */
function arrange(
  sizes: [number, number][], labels: string[], links: Link[], st: Style, packer: "newspaper" | "skyline", aspect: number,
): Packed {
  if (!links.length) return pack(sizes, labels, st, packer, aspect);
  const { groups, alone } = flowGroups(sizes, links, st.gap, st.gap * FLOW_COLUMN_GAP, aspect);
  const pieces = [
    ...groups.map((g) => ({ first: g.members[0], w: g.w, h: g.h, group: g })),
    ...alone.map((i) => ({ first: i, w: sizes[i][0], h: sizes[i][1], group: null })),
  ].sort((a, b) => a.first - b.first);
  const r = pack(pieces.map((p) => [p.w, p.h]), pieces.map((p) => labels[p.first]), st, packer, aspect);
  // compared by the room each takes in the box's shape: a long thin flow costs its length squared
  const fit = (p: Packed) => Math.max((p.Wc * p.Wc) / aspect, p.Hm * p.Hm * aspect);
  if (packer === "newspaper") {
    const tight = newspaper(sizes, st);
    if (fit(r) > fit(tight) * FLOW_ROOM) return tight;
  }
  const pos: [number, number][] = new Array(sizes.length);
  pieces.forEach((p, k) => {
    const [x, y] = r.pos[k];
    if (p.group) p.group.members.forEach((m, j) => (pos[m] = [x + p.group!.pos[j][0], y + p.group!.pos[j][1]]));
    else pos[p.first] = [x, y];
  });
  return { pos, Wc: r.Wc, Hm: r.Hm };
}

const ROOT_GAP_PX = 10;

function wrapRootColumns(columns: number[][], sizes: [number, number][], zoom: number, pane: Pane): Packed {
  const gap = ROOT_GAP_PX / zoom;
  const pos: [number, number][] = new Array(sizes.length);
  let left = 0, top = 0, right = 0, bottom = 0;
  for (const column of columns) {
    const width = Math.max(...column.map((index) => sizes[index][0]));
    if (left > 0 && (left + width) * zoom > pane.width) {
      left = 0;
      top = bottom + gap;
    }
    let next = top;
    for (const index of column) {
      pos[index] = [left, next];
      next += sizes[index][1] + gap;
    }
    right = Math.max(right, left + width);
    bottom = Math.max(bottom, next - gap);
    left += width + gap;
  }
  return { pos, Wc: right, Hm: bottom };
}

/** The top entries' flow columns for `wrapRootColumns`, each cut to the rows the pane holds. If that
 * makes more columns than fit side by side, every entry becomes its own column and wraps alone. */
function rootColumnsForWrapping(count: number, links: Link[], columnsFit: number, rowsFit: number): number[][] {
  const columns: number[][] = [];
  for (const column of flowColumns(count, links)) {
    for (let start = 0; start < column.length; start += rowsFit) columns.push(column.slice(start, start + rowsFit));
  }
  return columns.length <= columnsFit ? columns : columns.flat().map((index) => [index]);
}

/** The largest zoom, to 0.1%, at which `fits` holds, given that it holds at `low`. */
function largestZoom(low: number, high: number, fits: (zoom: number) => boolean): number {
  while (high - low > low * 0.001) {
    const middle = (low + high) / 2;
    if (fits(middle)) low = middle;
    else high = middle;
  }
  return low;
}

/** Place the repo's top entries, each at least its floor (`mins`, in pixels) at the zoom that fits
 * them all into the pane. */
function placeRoots(entries: GeoNode[], mins: [number, number][], links: Link[], pane: Pane) {
  if (!entries.length) return;
  const labels = entries.map((entry) => entry.label);
  const sizesAt = (zoom: number) => entries.map((entry, i): [number, number] =>
    [Math.max(entry.w, mins[i][0] / zoom), Math.max(entry.h, mins[i][1] / zoom)]);
  const packRoots = (sizes: [number, number][], gap = STYLE.root.gap) =>
    arrange(sizes, labels, links, { ...STYLE.root, gap }, "skyline", 1.4);
  const zoomOf = (layout: Packed) => pane.zoom(layout.Wc, layout.Hm);
  const place = (sizes: [number, number][], layout: Packed) => entries.forEach((entry, index) => {
    [entry.w, entry.h] = sizes[index];
    [entry.x, entry.y] = layout.pos[index];
  });

  const codeSizes = entries.map((entry): [number, number] => [entry.w, entry.h]);
  const codeLayout = packRoots(codeSizes);
  const codeZoom = zoomOf(codeLayout);
  const belowFloor = codeSizes.some(([width, height], i) => width * codeZoom < mins[i][0] || height * codeZoom < mins[i][1]);
  if (!belowFloor) return place(codeSizes, codeLayout);

  // how many entries the pane holds side by side and one above another, each at the largest floor
  const columnsFit = Math.floor((pane.width + ROOT_GAP_PX) / (Math.max(...mins.map((m) => m[0])) + ROOT_GAP_PX));
  const rowsFit = Math.floor((pane.height + ROOT_GAP_PX) / (Math.max(...mins.map((m) => m[1])) + ROOT_GAP_PX));
  if (entries.length > columnsFit * rowsFit) {
    // too many to all reach their floor: grow the small ones, and once more if that zoomed out a little
    const grownSizes = sizesAt(codeZoom);
    const grownLayout = packRoots(grownSizes);
    const grownZoom = zoomOf(grownLayout);
    const growAgain = grownZoom < codeZoom * 0.97 && grownZoom > codeZoom * 0.85;
    if (!growAgain) return place(grownSizes, grownLayout);
    const regrownSizes = sizesAt(grownZoom);
    return place(regrownSizes, packRoots(regrownSizes));
  }

  // room for all: the closest zoom at which they still fit, every entry at its floor or bigger
  const packedAt = (zoom: number) => packRoots(sizesAt(zoom), Math.min(STYLE.root.gap, ROOT_GAP_PX / zoom));
  const columns = rootColumnsForWrapping(entries.length, links, columnsFit, rowsFit);
  const wrappedAt = (zoom: number) => wrapRootColumns(columns, sizesAt(zoom), zoom, pane);
  const farthest = Math.min(...entries.map((entry, i) => Math.min(mins[i][0] / entry.w, mins[i][1] / entry.h)));
  const closest = Math.min(...entries.map((entry) => pane.zoom(entry.w, entry.h)));
  const layoutAt = zoomOf(packedAt(farthest)) >= farthest ? packedAt : wrappedAt;
  const zoom = largestZoom(farthest, closest, (candidate) => zoomOf(layoutAt(candidate)) >= candidate);
  place(sizesAt(zoom), layoutAt(zoom));
}

/* ------------------------------------------------------------------------- */
/* building the map                                                           */
/* ------------------------------------------------------------------------- */

/** `view`: the map pane in pixels; only the directory level's fit depends on it. */
export function buildGeo(ov: Overview, keepModule: (m: ModuleNode) => boolean, view: [number, number] = DEFAULT_VIEW): Geo {
  const nodes = new Map<string, GeoNode>();
  const mk = (n: Omit<GeoNode, "x" | "y" | "w" | "h" | "children" | "rank">) => {
    const g: GeoNode = { ...n, children: [], x: 0, y: 0, w: 0, h: 0, rank: 0 };
    nodes.set(g.id, g);
    return g;
  };
  const groupById = new Map(ov.groups.map((g) => [g.id, g]));
  const mods = ov.nodes.filter(keepModule);
  // directories that hold a kept file, with all their ancestors
  const used = new Set<string>();
  for (const m of mods) for (let g = m.group; g && !used.has(g); g = groupById.get(g)?.parent ?? null) used.add(g);
  for (const g of ov.groups) {
    if (!used.has(g.id)) continue;
    mk({ id: g.id, kind: "dir", label: g.label, parent: g.parent && used.has(g.parent) ? g.parent : null, loc: 0, full: g.full });
  }
  for (const m of mods) mk({ id: m.id, kind: "file", label: m.label, parent: m.group, loc: m.loc, mod: m });
  // blocks: the top-level classes and functions of each kept file
  const symParent = new Map<string, string | null>();
  for (const s of ov.symbols) {
    symParent.set(s.id, s.parent);
    if (s.parent === null && nodes.get(s.module)?.kind === "file") {
      mk({ id: s.id, kind: "block", label: s.label, parent: s.module, loc: Math.max(1, s.end_line - s.line + 1), sym: s });
    }
  }
  // a file with no classes or functions is one block of top-level code
  const hasBlocks = new Set(ov.symbols.filter((s) => s.parent === null).map((s) => s.module));
  for (const m of mods) {
    if (!hasBlocks.has(m.id)) mk({ id: `${m.id}#<top>`, kind: "block", label: m.label, parent: m.id, loc: Math.max(1, m.loc), file: m.file });
  }
  const roots: string[] = [];
  for (const n of nodes.values()) {
    if (n.parent === null) roots.push(n.id);
    else nodes.get(n.parent)!.children.push(n.id);
  }
  // blocks stay in source order (they were added by line); the rest by name
  for (const n of nodes.values()) if (n.kind !== "file") n.children.sort((a, b) => (nodes.get(a)!.label < nodes.get(b)!.label ? -1 : 1));
  roots.sort((a, b) => (nodes.get(a)!.label < nodes.get(b)!.label ? -1 : 1));

  // ranks: 1 top-level entries, 2 files, 3 blocks (and 4: the code inside them)
  for (const n of nodes.values()) n.rank = n.kind === "block" ? 3 : n.kind === "file" ? 2 : n.parent === null ? 1 : 1.5;
  for (const id of roots) {
    const n = nodes.get(id)!;
    if (n.kind === "file") n.rank = 1; // a file at the top is its own entry at the farthest level
  }

  const blockOf = (sid: string): string | null => {
    if (nodes.has(sid)) return sid;
    let s: string | null | undefined = sid;
    for (let i = 0; s && i < 50; i++) {
      if (nodes.has(s)) return s;
      s = symParent.get(s);
    }
    return null;
  };

  // The links that place children as flows: what static analysis proved (resolved calls, imports,
  // inheritance), never candidates or AI picks, so the map moves only when the code does. Between
  // the top entries of the repo (the files under each, folded onto it), and between the blocks of
  // each file.
  const linkWeight = new Map<string, Map<string, { a: string; b: string; weight: number }>>(); // per box ("" for the repo)
  const addLink = (box: string, a: string, b: string, weight: number) => {
    if (a === b || weight <= 0) return;
    const m = linkWeight.get(box) ?? new Map();
    const key = `${a}\n${b}`;
    const l = m.get(key) ?? { a, b, weight: 0 };
    l.weight += weight;
    m.set(key, l);
    linkWeight.set(box, m);
  };
  const topOf = (id: string) => {
    let x = id;
    while (nodes.get(x)!.parent) x = nodes.get(x)!.parent!;
    return x;
  };
  for (const e of ov.edges) {
    if (nodes.has(e.source) && nodes.has(e.target)) addLink("", topOf(e.source), topOf(e.target), e.imports + e.inherits + e.calls.resolved);
  }
  for (const e of ov.symbol_edges) {
    const a = blockOf(e.source), b = blockOf(e.target);
    const file = a && nodes.get(a)!.parent;
    if (a && b && file && file === nodes.get(b)!.parent) addLink(file, a, b, e.tiers.resolved ?? 0);
  }
  const linksOf = (box: string, kids: string[]): Link[] => {
    const at = new Map(kids.map((k, i) => [k, i]));
    return [...(linkWeight.get(box)?.values() ?? [])].map((l) => ({ from: at.get(l.a)!, to: at.get(l.b)!, weight: l.weight }));
  };

  // Lay out once at the code's own sizes, which fixes the switch points; then again with each
  // solid block at least big enough, at the zoom where its level starts, to show its name and
  // the line under it. The switch points stay those of the first layout, so the minimums do not
  // feed back into them.
  const layout = (min: (n: GeoNode) => [number, number]) => {
    const build = (id: string) => {
      const n = nodes.get(id)!;
      const [mw, mh] = min(n);
      if (n.kind === "block") {
        const wide = (n.sym?.kind === "class" || n.sym?.kind === "object") && n.loc > 30;
        const [w, h] = cardSize(n.loc, wide || n.loc > 120);
        // a narrow card is widened to the minimum, but never past a wide card: in a repo of long
        // functions the minimum can be several card widths, and the code level would be mostly blank
        n.w = Math.max(w, Math.min(mw, cardSize(1, true)[0]));
        n.h = Math.max(h, mh);
        return;
      }
      for (const c of n.children) build(c);
      const st = styleOf(n);
      const kids = n.children.map((c) => nodes.get(c)!);
      if (!kids.length) {
        n.w = Math.max(240 + st.pad * 2, mw);
        n.h = Math.max(st.head + st.pad + 40, mh);
        return;
      }
      const sizes = kids.map((k) => [k.w, k.h] as [number, number]);
      // a directory packs its children by size: flows between folders of very different sizes leave
      // most of the folder empty, and that grows every folder above it
      const r = n.kind === "file"
        ? arrange(sizes, kids.map((k) => k.label), linksOf(id, n.children), st, "newspaper", 1.25)
        : skyline(sizes, kids.map((k) => k.label), st, 1.3);
      kids.forEach((k, i) => {
        k.x = st.pad + r.pos[i][0];
        k.y = st.head + r.pos[i][1];
      });
      const nameW = n.label.length * st.head * 0.3 + st.pad * 2;
      n.w = Math.max(r.Wc + 2 * st.pad, nameW, mw);
      n.h = Math.max(r.Hm + st.head + st.pad, mh);
      n.loc = n.kind === "file" ? n.loc : kids.reduce((a, k) => a + k.loc, 0);
    };
    for (const id of roots) build(id);
  };
  const none = (): [number, number] => [0, 0];
  layout(none);

  // switch points: the zoom at which the typical block of the next level is big enough to read
  // by kind, not rank: a repo whose files all sit at the top still has a file and a function level
  const med = (rank: number) => {
    const kind: Kind = rank === 2 ? "file" : "block";
    const a: number[] = [];
    for (const n of nodes.values()) if (n.kind === kind) a.push(Math.sqrt(n.w * n.h));
    a.sort((p, q) => p - q);
    return a.length ? a[a.length >> 1] : 1;
  };
  const K = [0, 0, ITEM_PX[2] / med(2), ITEM_PX[3] / med(3), CODE_K];
  for (let l = 3; l <= MAX_LEVEL; l++) K[l] = Math.max(K[l], K[l - 1] * 1.9);
  // every level must be reachable: the code level at the latest a little before the closest zoom
  for (let l = MAX_LEVEL; l >= 2; l--) K[l] = Math.min(K[l], (l === MAX_LEVEL ? MAX_ZOOM * 0.8 : K[l + 1] / 1.5));

  /** the smallest world size of a node: its level's minimum in pixels, at the zoom the level starts */
  layout((node) => {
    if (node.kind === "block") return [MIN_PX[3][0] / K[3], MIN_PX[3][1] / K[3]];
    if (node.kind === "file") return [MIN_PX[2][0] / K[2], MIN_PX[2][1] / K[2]];
    return [0, 0];
  });
  const entries = roots.map((id) => nodes.get(id)!);
  placeRoots(entries, entries.map((entry) => entryMinPx(nodes, entry)), linksOf("", roots), paneOf(view));

  const abs = new Map<string, [number, number, number, number]>();
  const walk = (id: string, offsetX: number, offsetY: number) => {
    const node = nodes.get(id)!;
    const left = offsetX + node.x, top = offsetY + node.y;
    abs.set(id, [left, top, node.w, node.h]);
    for (const child of node.children) walk(child, left, top);
  };
  for (const id of roots) walk(id, 0, 0);

  return { nodes, roots, abs, K, blockOf };
}

/** The level for a zoom, moving from the current level with hysteresis. */
export function levelFor(K: number[], k: number, current: number): number {
  let l = current;
  while (l < MAX_LEVEL && k >= K[l + 1]) l++;
  while (l > 1 && k < K[l] * HYST) l--;
  return l;
}

/** Where a zoom sits on the scale, from 0 to 1: every level takes an equal part of it, and inside
 * its part the position follows the logarithm of the zoom. */
export function scalePosition(K: number[], zoom: number): number {
  const marks = [K[2] / 4, ...K.slice(2, MAX_LEVEL + 1), MAX_ZOOM]; // where each level starts, and the end
  let part = 0;
  while (part < MAX_LEVEL - 1 && zoom >= marks[part + 1]) part++;
  const within = Math.log(zoom / marks[part]) / Math.log(marks[part + 1] / marks[part]);
  return (part + Math.max(0, Math.min(1, within))) / MAX_LEVEL;
}

/** Which rank is drawn as solid blocks at a level (the code level draws the blocks' code). */
export const itemRank = (level: number) => Math.min(level, 3);

/** The node that stands for `id` at a level: itself, or its nearest ancestor drawn as a block. */
export function shownAs(geo: Geo, id: string, level: number): string | null {
  const ir = itemRank(level);
  let best: string | null = null;
  for (let x: string | null = id; x; x = geo.nodes.get(x)?.parent ?? null) {
    const n = geo.nodes.get(x);
    if (!n) return null;
    if (isItem(n, ir)) best = x;
  }
  return best;
}

/** At rank r, a node is a solid block when it is of that rank, or a shallower leaf-like entry
 * (a top-level file at the directory level), and no ancestor is already a block. */
export function isItem(n: GeoNode, ir: number) {
  if (n.kind === "block") return ir >= 3;
  if (n.kind === "file") return ir === 2 || (ir === 1 && n.rank === 1);
  return ir === 1 && n.rank === 1;
}

export interface LevelEdge {
  id: string;
  source: string;
  target: string;
  /** the strongest tier among the calls it stands for */
  tier: Tier;
  weight: number;
}
const TIER_ORDER: Tier[] = ["resolved", "inferred", "ambiguous"];

/**
 * The links between the blocks drawn at a level. At the directory and file levels, file-to-file
 * links fold onto whatever stands for each end; at the function and code levels, calls between
 * blocks. `drawn` says which ids are on the map; the toggles drop candidate and AI tiers.
 */
export function levelEdges(
  geo: Geo, ov: Overview, level: number, drawn: (id: string) => boolean, showAmbiguous: boolean, showInferred: boolean,
): LevelEdge[] {
  const agg = new Map<string, { source: string; target: string; tiers: Partial<Record<Tier, number>> }>();
  const add = (a: string | null, b: string | null, tier: Tier, n: number) => {
    if (!a || !b || a === b || !drawn(a) || !drawn(b)) return;
    const key = `${a}->${b}`;
    const e = agg.get(key) ?? { source: a, target: b, tiers: {} };
    e.tiers[tier] = (e.tiers[tier] ?? 0) + n;
    agg.set(key, e);
  };
  const keep = (t: Tier) => (showAmbiguous || t !== "ambiguous") && (showInferred || t !== "inferred");
  if (level <= 2) {
    for (const e of ov.edges) {
      // with AI edges hidden, a pair the AI picked among candidates falls back to its static tier
      const tier: Tier = e.tier === "inferred" && !showInferred && e.calls.ambiguous ? "ambiguous" : e.tier;
      if (!keep(tier)) continue;
      const n = e.imports + e.inherits + e.calls.resolved + e.calls.ambiguous + (e.calls.inferred ?? 0);
      add(shownAs(geo, e.source, level), shownAs(geo, e.target, level), tier, n);
    }
  } else {
    for (const e of ov.symbol_edges) {
      for (const [t, n] of Object.entries(e.tiers) as [Tier, number][]) if (keep(t)) add(e.source, e.target, t, n);
    }
  }
  return [...agg.entries()].map(([id, e]) => ({
    id,
    source: e.source,
    target: e.target,
    tier: TIER_ORDER.find((t) => e.tiers[t]) ?? "resolved",
    weight: Object.values(e.tiers).reduce((a, b) => a + (b ?? 0), 0),
  }));
}

/** A flow's step numbers by the block each step is drawn as at this level (a method on its class,
 * a function zoomed out on its file), or none unless every selected block that is drawn holds a
 * step. Ids not drawn (a hidden test file) neither get a number nor clear the others. */
export function flowMarks(flow: string[], selection: string[], drawnAs: (id: string) => string | undefined): Map<string, number[]> {
  const steps = new Map<string, number[]>();
  flow.forEach((id, i) => {
    const at = drawnAs(id);
    if (at) steps.set(at, [...(steps.get(at) ?? []), i + 1]);
  });
  const drawn = selection.map(drawnAs).filter((x): x is string => !!x);
  return drawn.length && drawn.every((id) => steps.has(id)) ? steps : new Map();
}
