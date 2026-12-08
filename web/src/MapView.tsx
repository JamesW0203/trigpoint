import { memo, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  NodeToolbar,
  Position,
  ReactFlow,
  SelectionMode,
  type Edge,
  type Node,
  type NodeChange,
  type NodeProps,
  useReactFlow,
  useStore,
  useStoreApi,
} from "@xyflow/react";
import { api, type AiNoteRow, type ModuleNode, type Overview, type SymbolRow, type Tier } from "./api";
import { appId, buildGeo, CARD_HEAD, isItem, itemRank, LEVELS, levelFor, LINE, MAX_LEVEL, MAX_ZOOM, shownAs, styleOf, TOP, type Geo, type GeoNode } from "./geo";

const TEST_PARTS = new Set(["tests", "test", "__tests__", "spec", "__mocks__", "conftest", "e2e"]);
/** Judge by file path, not id: a Python id drops directories that are not packages
 * (tests/test_apps/cliapp/app.py is `cliapp.app`), so the id alone misses most test trees. */
export const isTestModule = (file: string) =>
  file.split(/[./#]/).some((p) => TEST_PARTS.has(p) || p.startsWith("test_") || p.endsWith("_test"));

export const LANG_SHORT: Record<string, string> = { python: "py", typescript: "ts", javascript: "js", c: "c", cpp: "c++" };

/* ------------------------------------------------------------------------- */
/* colours                                                                    */
/* ------------------------------------------------------------------------- */

/** one hue per top-level entry: everything inside it shares it, so areas read like a map */
const AREA = ["#2f74e0", "#0f9e77", "#8b5cf6", "#e0592a", "#c48a00", "#d6336c", "#0e9fa0", "#5f7186"];
/** blocks are coloured by what they are, like a class diagram */
const KIND: Record<string, { name: string; icon: string; color: string }> = {
  class: { name: "类", icon: "C", color: "#d67e00" },
  object: { name: "对象", icon: "{}", color: "#007acc" },
  function: { name: "函数", icon: "ƒ", color: "#9b59c9" },
  method: { name: "方法", icon: "ƒ", color: "#9b59c9" },
  top: { name: "顶层代码", icon: "≡", color: "#6e6e6e" },
};
const kindOf = (g: GeoNode) => KIND[g.sym?.kind ?? "top"] ?? KIND.function;
const fmt = (v: number) => (v >= 10000 ? `${(v / 1000).toFixed(0)}k` : v >= 1000 ? `${(v / 1000).toFixed(1)}k` : String(v));

/* ------------------------------------------------------------------------- */
/* node renderers                                                             */
/* ------------------------------------------------------------------------- */

/** What every node of the map gets. Text that should read at a fixed size on screen sits in a
 * layer counter-scaled by the zoom (CSS variables --z and --inv on the map), so React doesn't
 * re-render thousands of nodes on every zoom frame. */
type MapData = {
  g: GeoNode;
  color: string;
  dim?: boolean;
  ai?: AiNoteRow;
  /** the next level's blocks inside this one, relative to it: zooming in fills these shapes */
  shadows?: [number, number, number, number][];
  /** members of a class block */
  members?: SymbolRow[];
  /** a block that was dragged away from its home */
  moved?: boolean;
} & Record<string, unknown>;
type MapNode = Node<MapData>;

const Handles = () => (
  <>
    <Handle type="target" position={Position.Left} />
    <Handle type="source" position={Position.Right} />
  </>
);

/** A screen-pixel layer the size of the node: text in here keeps its size at any zoom. */
function Screen({ children, className }: { children: React.ReactNode; className?: string }) {
  return <div className={`screen ${className ?? ""}`}>{children}</div>;
}

const Shadows = ({ rects, color }: { rects?: MapData["shadows"]; color: string }) =>
  rects?.length ? (
    <>
      {rects.map((r, i) => (
        <div key={i} className="shadow" style={{ left: r[0], top: r[1], width: r[2], height: r[3], borderColor: color }} />
      ))}
    </>
  ) : null;

/** A level above the current one: the same box you just saw, now a frame under a grey veil. */
const Frame = memo(function Frame({ data, selected }: NodeProps<MapNode>) {
  const { g, color, ai } = data;
  const st = styleOf(g);
  const nf = g.kind === "file" ? (g.mod?.classes ?? 0) + (g.mod?.functions ?? 0) : 0;
  const meta = g.kind === "file" ? `${fmt(g.loc)} 行${nf ? ` · ${nf} 个函数/类` : ""}` : `${fmt(g.loc)} 行`;
  return (
    <div
      className={`frame frame-${g.kind} ${g.parent ? "" : "frame-top"} ${selected ? "sel" : ""}`}
      style={{ "--c": color, "--head": `${st.head}px`, "--pad": `${st.pad}px` } as CSSProperties}
    >
      <div className="frame-head" title={[g.full ?? g.mod?.file, ai?.summary && `AI：${ai.summary}`].filter(Boolean).join("\n")}>
        <span className={`frame-name ${g.kind === "file" ? "mono" : ""}`}>
          {ai?.title ? <span className="grp-ai">{ai.title}</span> : g.label}
        </span>
        <span className="frame-meta">{ai?.title ? `${g.label} · ${meta}` : meta}</span>
      </div>
      <Handles />
    </div>
  );
});

/** The current level's directories and files: solid, coloured, diagram-style boxes. */
const Item = memo(function Item({ data, selected }: NodeProps<MapNode>) {
  const { g, color, ai, dim, moved } = data;
  const isFile = g.kind === "file";
  const m = g.mod;
  return (
    <div className={`item item-${g.kind} ${selected ? "sel" : ""} ${dim ? "dim" : ""} ${moved ? "moved" : ""}`} style={{ "--c": color } as CSSProperties}>
      <Shadows rects={data.shadows} color={color} />
      <Screen>
        <div className="item-head">
          {ai?.title ? (
            <span title="AI 起的名字">
              <i className="item-ai-name">{ai.title}</i> <small>{g.label}</small>
            </span>
          ) : (
            <span className={isFile ? "mono" : ""}>{g.label}</span>
          )}
          {isFile && m && <span className={`lang lang-${m.lang}`}>{LANG_SHORT[m.lang] ?? m.lang}</span>}
        </div>
        <div className="item-body">
          <div className="item-meta">
            {isFile && m
              ? `${fmt(m.loc)} 行 · ${m.classes ? `${m.classes} 类 · ` : ""}${m.functions} 函数`
              : `${g.children.length} 项 · ${fmt(g.loc)} 行`}
          </div>
          {(ai?.summary || m?.ai_summary) && <div className="item-ai">AI：{ai?.summary || m?.ai_summary}</div>}
          {!ai?.summary && m?.doc && <div className="item-doc">{m.doc}</div>}
          {m?.parse_error && <div className="error">解析失败：{m.parse_error}</div>}
          <ul className="item-list">
            {(data.list as string[] | undefined)?.map((x, i) => <li key={i}>{x}</li>)}
          </ul>
        </div>
      </Screen>
      <Handles />
    </div>
  );
});

/* ---- the code level ------------------------------------------------------- */

/** File texts for the code level, for the index the map was drawn from: a new index (files
 * changed, re-indexed) starts a new cache. A failed load is dropped from the cache, so the file
 * loads again the next time a block of it is drawn. */
let sources = { indexedAt: 0, files: new Map<string, Promise<string>>() };
function sourceOf(file: string, indexedAt: number) {
  if (sources.indexedAt !== indexedAt) sources = { indexedAt, files: new Map() };
  const cache = sources.files;
  let p = cache.get(file);
  if (!p) {
    p = api.source(file).then((r) => r.text);
    p.catch(() => cache.delete(file));
    cache.set(file, p);
  }
  return p;
}
function useFileText(file: string | undefined, indexedAt: number) {
  const [text, setText] = useState<string | null>(null);
  useEffect(() => {
    if (!file) return;
    let live = true;
    setText(null);
    sourceOf(file, indexedAt).then(
      (t) => live && setText(t),
      () => live && setText(null),
    );
    return () => {
      live = false;
    };
  }, [file, indexedAt]);
  return text;
}

// a small tokenizer with VS Code's token colours (no library needed)
const CTL = new Set("if else elif for while do return try catch except finally throw raise switch case break continue await yield import from export default as with pass in of goto".split(" "));
const KW = new Set("const let var function class new typeof instanceof interface type enum extends implements public private protected static readonly async def lambda this self super None True False null undefined true false void delete is not and or get set declare namespace abstract keyof struct int char unsigned long short double float bool auto template typename virtual override".split(" "));
const RE_PY = /(#[^\n]*)|("""[\s\S]*?"""|'''[\s\S]*?'''|[rbfu]?"(?:\\.|[^"\\\n])*"|[rbfu]?'(?:\\.|[^'\\\n])*')|(\b\d[\d_.]*\b)|([A-Za-z_]\w*)|(@\w+)/g;
const RE_C = /(\/\/[^\n]*|\/\*[\s\S]*?\*\/)|("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|(\b\d[\d_.]*\b)|([A-Za-z_$][\w$]*)|(@\w+|#\s*\w+)/g;
const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);
function highlight(text: string, lang: string) {
  const re = lang === "python" ? RE_PY : RE_C;
  re.lastIndex = 0;
  let out = "";
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text))) {
    out += esc(text.slice(last, m.index));
    last = re.lastIndex;
    const t = esc(m[0]);
    if (m[1]) out += `<span class="tk-com">${t}</span>`;
    else if (m[2]) out += `<span class="tk-str">${t}</span>`;
    else if (m[3]) out += `<span class="tk-num">${t}</span>`;
    else if (m[5]) out += `<span class="tk-meta">${t}</span>`;
    else {
      const w = m[4];
      const call = /^\s*\(/.test(text.slice(last, last + 40));
      const cls = CTL.has(w) ? "tk-ctl" : KW.has(w) ? "tk-kw" : call ? "tk-fn" : /^[A-Z]/.test(w) ? "tk-type" : "tk-var";
      out += `<span class="${cls}">${t}</span>`;
    }
  }
  return out + esc(text.slice(last));
}

/** The lines of a block's code, once its file has loaded; null while loading. */
function useBlockLines(data: MapData) {
  const text = useFileText(data.fileOf as string | undefined, data.indexedAt as number);
  const start = data.g.sym?.line ?? 1;
  const end = data.g.sym?.end_line ?? data.g.loc;
  return { start, end, lines: text === null ? null : text.split("\n").slice(start - 1, end) };
}

/** The function level: each class or function is a class-diagram box; under its name, its code
 * drawn small and faint like an editor's minimap, where the code level will show it. */
const Block = memo(function Block({ data, selected }: NodeProps<MapNode>) {
  const { g, dim, moved } = data;
  const k = kindOf(g);
  const s = g.sym;
  const { lines } = useBlockLines(data);
  const room = Math.floor((g.h - CARD_HEAD) / LINE);
  const html = useMemo(() => (lines ? highlight(lines.slice(0, room).join("\n"), (data.lang as string) ?? "") : ""), [lines, room, data.lang]);
  return (
    <div className={`block ${selected ? "sel" : ""} ${dim ? "dim" : ""} ${moved ? "moved" : ""}`} style={{ "--c": k.color } as CSSProperties}>
      {lines && <pre className="block-mini" dangerouslySetInnerHTML={{ __html: html }} />}
      <Screen>
        <div className="block-head">
          <b>{k.icon}</b>
          <span className="mono">{g.label}{s && s.kind !== "class" && s.kind !== "object" ? "()" : ""}</span>
          <small>{g.loc} 行</small>
        </div>
        <div className="block-body">
          {(s?.ai_summary || data.ai?.summary) && <div className="item-ai">AI：{data.ai?.summary || s?.ai_summary}</div>}
          {!!data.members?.length && (
            <ul className="item-list mono block-members">
              {data.members.map((m) => <li key={m.id}>ƒ {m.label}()</li>)}
            </ul>
          )}
        </div>
      </Screen>
      <Handles />
    </div>
  );
});

/** The code level: an editor-like card per block, its real code at the map's scale. */
const Code = memo(function Code({ data, selected }: NodeProps<MapNode>) {
  const { g, dim, moved } = data;
  const k = kindOf(g);
  const file = data.fileOf as string | undefined;
  const { start, end, lines } = useBlockLines(data);
  const room = Math.floor((g.h - CARD_HEAD - 12) / LINE);
  const shown = useMemo(() => lines?.slice(0, room), [lines, room]);
  const html = useMemo(() => (shown ? highlight(shown.join("\n"), (data.lang as string) ?? "") : ""), [shown, data.lang]);
  return (
    <div className={`code-card ${selected ? "sel" : ""} ${dim ? "dim" : ""} ${moved ? "moved" : ""}`} style={{ "--c": k.color } as CSSProperties}>
      <div className="code-tab">
        <b style={{ color: k.color }}>{k.icon}</b>
        <span className="mono">{g.label}</span>
        <small>{file} · 第 {start}–{end} 行</small>
      </div>
      <div className="code-body">
        <pre className="code-gut">{shown ? shown.map((_, i) => start + i).join("\n") : ""}</pre>
        {shown ? <pre className="code-text" dangerouslySetInnerHTML={{ __html: html }} /> : <pre className="code-text muted">加载代码…</pre>}
      </div>
      {lines && lines.length > room && <div className="code-more">… 还有 {lines.length - room} 行，选中后在右侧看全部</div>}
      <Handles />
    </div>
  );
});

const nodeTypes = { frame: Frame, item: Item, block: Block, code: Code };

/* ------------------------------------------------------------------------- */
/* edges                                                                      */
/* ------------------------------------------------------------------------- */

const TIER_COLOR: Record<Tier, string> = {
  resolved: "var(--edge-resolved)",
  ambiguous: "var(--edge-ambiguous)",
  inferred: "var(--edge-inferred)",
};
const TIER_ORDER: Tier[] = ["resolved", "inferred", "ambiguous"];

/** null: nothing selected. focus: a link of the selection; side: a box selection's link to the
 * rest of the map; off: unrelated to the selection. */
type EdgeMode = "focus" | "side" | "off" | null;

function edgeStyle(tier: Tier, weight: number, mode: EdgeMode) {
  const width = Math.min(1 + Math.log2(1 + weight) * 0.6, 4) + (mode === "focus" ? 0.8 : 0);
  // the map is in world units: keep lines the same width on screen at every zoom
  const px = (v: number) => `calc(${v}px * var(--inv))`;
  return {
    stroke: TIER_COLOR[tier],
    strokeWidth: px(width),
    strokeDasharray: tier === "ambiguous" ? `${px(6)} ${px(4)}` : tier === "inferred" ? `${px(2)} ${px(4)}` : undefined,
    opacity: mode === null ? 0.35 : mode === "focus" ? 1 : mode === "side" ? 0.4 : 0.06,
  };
}

/* ------------------------------------------------------------------------- */
/* the map                                                                    */
/* ------------------------------------------------------------------------- */

interface Props {
  overview: Overview | null;
  hideTests: boolean;
  showAmbiguous: boolean;
  showInferred: boolean;
  /** selected ids: one block, or a box selection */
  selection: string[];
  /** where the blocks the user dragged are remembered (one key per repo) */
  storeKey: string;
  /** AI notes that landed after the map was loaded: shown in place */
  aiNotes: Record<string, AiNoteRow>;
  /** fly to this id (a directory, file, class, function or method); seq repeats a request */
  flyTo: { id: string; seq: number } | null;
  onSelect: (ids: string[]) => void;
  /** ask the AI about these blocks (switches to the Q&A panel) */
  onAsk: (ids: string[]) => void;
}

/** How far the user dragged a block from its home. Stored as an offset, so it survives a re-index. */
type Offsets = Record<string, { dx: number; dy: number }>;

function loadOffsets(key: string): Offsets {
  try {
    return JSON.parse(localStorage.getItem(key) ?? "{}") ?? {};
  } catch {
    return {};
  }
}

function saveOffsets(key: string, o: Offsets) {
  try {
    if (Object.keys(o).length) localStorage.setItem(key, JSON.stringify(o));
    else localStorage.removeItem(key);
  } catch {
    /* storage unavailable: the arrangement lasts for this page only */
  }
}

const isFrame = (n: Node | undefined) => n?.type === "frame";

/** What "copy path" puts on the clipboard for a block. */
function pathOf(g: GeoNode): string {
  if (g.kind === "file" && g.mod) return g.mod.file;
  if (g.file) return g.file;
  if (g.kind === "dir" && g.full) return g.full;
  if (g.sym) return `${g.sym.module}:${g.sym.line}`;
  return g.id;
}

const typing = (t: EventTarget | null) =>
  t instanceof HTMLElement && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName));

interface Menu {
  x: number;
  y: number;
  ids: string[]; // empty: the menu of the empty canvas
}

const FADE_MS = 360;

export function MapView(props: Props) {
  const { overview, hideTests } = props;
  // the geometry depends on the code only (and on hiding tests), never on zoom, selection or AI notes
  const geo = useMemo(
    () => (overview ? buildGeo(overview, (m: ModuleNode) => !(hideTests && isTestModule(m.file))) : null),
    [overview, hideTests],
  );
  if (!geo || !overview) return null;
  if (!geo.roots.length) return <div className="map-empty muted">没有可显示的文件</div>;
  return <TheMap {...props} geo={geo} overview={overview} />;
}

function TheMap({
  geo, overview, showAmbiguous, showInferred, selection: appSelection, storeKey, aiNotes, flyTo, onSelect: appSelect, onAsk: appAsk,
}: Props & { geo: Geo; overview: Overview }) {
  const onSelect = useCallback((ids: string[]) => appSelect(ids.map(appId)), [appSelect]);
  const onAsk = useCallback((ids: string[]) => appAsk(ids.map(appId)), [appAsk]);
  const rf = useReactFlow();
  const store = useStoreApi();
  const wrap = useRef<HTMLDivElement>(null);
  const boxing = useRef(false);
  const selRef = useRef<string[]>([]);
  const [menu, setMenu] = useState<Menu | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [hover, setHover] = useState<string | null>(null);

  // ---- the level follows the zoom; text layers follow it through CSS variables ---------------
  const levelRef = useRef(1);
  const level = useStore(
    useCallback((s) => (levelRef.current = levelFor(geo.K, s.transform[2], levelRef.current)), [geo]),
  );
  useEffect(() => {
    const set = (z: number) => {
      wrap.current?.style.setProperty("--z", String(z));
      wrap.current?.style.setProperty("--inv", String(1 / z));
    };
    set(store.getState().transform[2]);
    return store.subscribe((s) => set(s.transform[2]));
  }, [store]);
  const [fading, setFading] = useState(false);
  const prevLevel = useRef(level);
  useEffect(() => {
    if (prevLevel.current === level) return;
    prevLevel.current = level;
    setFading(true);
    const t = setTimeout(() => setFading(false), FADE_MS);
    return () => clearTimeout(t);
  }, [level]);

  // ---- fit the whole map once, when it first appears ------------------------
  // (not when a search result was picked while the map loaded: then the map flies there)
  const fitted = useRef("");
  useEffect(() => {
    if (fitted.current === storeKey) return;
    fitted.current = storeKey;
    if (!flyTo) setTimeout(() => rf.fitView({ padding: 0.04 }), 30);
  }, [storeKey, rf]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- dragged blocks, remembered per repo ---------------------------------
  const [moved, setMoved] = useState<{ key: string; o: Offsets }>(() => ({ key: storeKey, o: loadOffsets(storeKey) }));
  if (moved.key !== storeKey) setMoved({ key: storeKey, o: loadOffsets(storeKey) });
  const offsets = moved.o;
  const setOffsets = useCallback(
    (o: Offsets, save = true) => {
      setMoved({ key: storeKey, o });
      if (save) saveOffsets(storeKey, o);
    },
    [storeKey],
  );

  // ---- colours, members and the files' languages (once per map) --------------
  const extra = useMemo(() => {
    const color = new Map<string, string>();
    geo.roots.forEach((id, i) => {
      const paint = (x: string) => {
        color.set(x, AREA[i % AREA.length]);
        geo.nodes.get(x)!.children.forEach(paint);
      };
      paint(id);
    });
    const members = new Map<string, SymbolRow[]>();
    for (const s of overview.symbols) {
      if (s.parent && geo.nodes.has(s.parent)) members.set(s.parent, [...(members.get(s.parent) ?? []), s]);
    }
    const lang = new Map(overview.nodes.map((m) => [m.id, m.lang]));
    const file = new Map(overview.nodes.map((m) => [m.id, m.file]));
    // AI notes the index already holds (names of directories, summaries of files and blocks)
    const ai = new Map<string, AiNoteRow>();
    for (const g of overview.groups) {
      if (g.ai_name || g.ai_summary) ai.set(g.id, { id: g.id, kind: "group", title: g.ai_name ?? "", summary: g.ai_summary ?? "", model: "" });
    }
    return { color, members, lang, file, ai };
  }, [geo, overview]);

  // ---- the nodes of this level (only when the level or the map changes) -------------------
  const laid = useMemo(() => {
    const ir = itemRank(level);
    const out: MapNode[] = [];
    const visit = (id: string) => {
      const g = geo.nodes.get(id)!;
      const item = isItem(g, ir);
      const color = extra.color.get(id)!;
      const ai = extra.ai.get(id);
      const base = {
        id,
        position: { x: g.x, y: g.y },
        parentId: g.parent ?? undefined,
        width: g.w,
        height: g.h,
        style: { width: g.w, height: g.h },
      };
      if (!item) {
        out.push({ ...base, type: "frame", data: { g, color, ai }, zIndex: -1 });
        g.children.forEach(visit);
        return;
      }
      const data: MapData = { g, color, ai };
      if (g.kind === "block") {
        data.indexedAt = overview.summary.indexed_at;
        data.members = extra.members.get(id);
        const mod = g.sym?.module ?? g.parent!;
        data.lang = extra.lang.get(mod);
        data.fileOf = extra.file.get(mod);
        out.push({ ...base, type: level >= 4 ? "code" : "block", data });
        return;
      }
      // the next level's blocks, faintly, where they will appear; and their names as a list
      const [ax, ay] = geo.abs.get(id)!;
      const next: GeoNode[] = [];
      // a file drawn as a block at the directory level: its next level is its own classes and functions
      const target = g.kind === "file" ? 3 : ir + 1;
      const collect = (x: string) => {
        for (const c of geo.nodes.get(x)!.children) {
          const n = geo.nodes.get(c)!;
          if (isItem(n, target)) next.push(n);
          else collect(c);
        }
      };
      collect(id);
      data.shadows = next.slice(0, 400).map((n) => {
        const r = geo.abs.get(n.id)!;
        return [r[0] - ax, r[1] - ay, r[2], r[3]];
      });
      data.list = next
        .slice()
        .sort((a, b) => (g.kind === "file" ? 0 : b.loc - a.loc))
        .slice(0, 40)
        .map((n) => (n.kind === "block" ? `${kindOf(n).icon} ${n.label}` : `${n.label}  ${fmt(n.loc)} 行`));
      out.push({ ...base, type: "item", data });
    };
    geo.roots.forEach(visit);
    return out;
  }, [geo, level, extra, overview]);

  const byId = useMemo(() => new Map(laid.map((n) => [n.id, n])), [laid]);
  // the app knows a file's top-level-code block as the file itself: where the map draws that
  // block (function and code levels) and not the file, the selected file is that block
  const selection = useMemo(
    () => appSelection.map((id) => (!byId.has(id) && byId.has(id + TOP) ? id + TOP : id)),
    [appSelection, byId],
  );
  selRef.current = selection;
  const items = useMemo(() => laid.filter((n) => !isFrame(n)), [laid]);

  // ---- edges of this level: calls between the blocks drawn here ---------------------------
  const allEdges = useMemo(() => {
    const agg = new Map<string, { source: string; target: string; tiers: Record<string, number> }>();
    const add = (a: string | null, b: string | null, tier: Tier, n: number) => {
      if (!a || !b || a === b || !byId.has(a) || !byId.has(b)) return;
      const key = `${a}->${b}`;
      const e = agg.get(key) ?? { source: a, target: b, tiers: {} };
      e.tiers[tier] = (e.tiers[tier] ?? 0) + n;
      agg.set(key, e);
    };
    const keepTier = (t: Tier) => (showAmbiguous || t !== "ambiguous") && (showInferred || t !== "inferred");
    if (level <= 2) {
      for (const e of overview.edges) {
        // with AI edges hidden, a pair the AI picked among candidates falls back to its static tier
        const tier: Tier = e.tier === "inferred" && !showInferred && e.calls.ambiguous ? "ambiguous" : e.tier;
        if (!keepTier(tier)) continue;
        const n = e.imports + e.inherits + e.calls.resolved + e.calls.ambiguous + (e.calls.inferred ?? 0);
        add(shownAs(geo, e.source, level), shownAs(geo, e.target, level), tier, n);
      }
    } else {
      for (const e of overview.symbol_edges) {
        for (const [t, n] of Object.entries(e.tiers) as [Tier, number][]) if (keepTier(t)) add(e.source, e.target, t, n);
      }
    }
    return [...agg.entries()].map(([id, e]): Edge => {
      const tier = TIER_ORDER.find((t) => e.tiers[t]) ?? "resolved";
      const weight = Object.values(e.tiers).reduce((a, b) => a + b, 0);
      return {
        id,
        source: e.source,
        target: e.target,
        data: { tier, weight },
        markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14, color: TIER_COLOR[tier] },
      };
    });
  }, [geo, overview, level, byId, showAmbiguous, showInferred]);

  // ---- what the selection covers, and how it links (cheap) ----------------
  const focus = useMemo(() => {
    const sel = new Set(selection.map((id) => (byId.has(id) ? id : geo.blockOf(id))).filter((x): x is string => !!x && byId.has(x)));
    if (sel.size === 0 || (sel.size === 1 && isFrame(byId.get([...sel][0])))) return null;
    const covered = new Set<string>();
    const add = (id: string) => {
      covered.add(id);
      for (const c of geo.nodes.get(id)?.children ?? []) if (byId.has(c)) add(c);
    };
    sel.forEach(add);
    const inner = new Set<string>();
    const outer = new Set<string>();
    const near = new Set(covered);
    for (const e of allEdges) {
      const a = covered.has(e.source);
      const b = covered.has(e.target);
      if (a && b) inner.add(e.id);
      else if (a || b) {
        outer.add(e.id);
        near.add(a ? e.target : e.source);
      }
    }
    return { multi: sel.size > 1, covered, near, inner, outer };
  }, [selection, byId, geo, allEdges]);

  const edges = useMemo(() => {
    // at the function and code levels a map of every call is a hairball: draw the calls of the
    // block under the pointer or of the selection only
    const busy = level >= 3;
    const out: Edge[] = [];
    for (const e of allEdges) {
      const { tier, weight } = e.data as { tier: Tier; weight: number };
      if (focus) {
        const mode = focus.inner.has(e.id) ? "focus" : focus.outer.has(e.id) ? (focus.multi ? "side" : "focus") : "off";
        if (busy && mode === "off") continue;
        out.push({ ...e, style: edgeStyle(tier, weight, mode) });
      } else if (!busy) out.push({ ...e, style: edgeStyle(tier, weight, null) });
      else if (hover && (e.source === hover || e.target === hover)) out.push({ ...e, style: edgeStyle(tier, weight, "focus") });
    }
    return out;
  }, [allEdges, focus, level, hover]);

  // ---- the nodes as drawn ------------------------------------------------------------------
  const styled = useMemo(() => {
    // a selected method is drawn on its class's block
    const sel = new Set(selection.map((id) => (byId.has(id) ? id : geo.blockOf(id))));
    return laid.map((n) => {
      const note = aiNotes[n.id];
      const dim = focus !== null && !isFrame(n) && !focus.near.has(n.id);
      const data = note || dim || offsets[n.id] ? { ...n.data, ai: note ?? n.data.ai, dim, moved: !!offsets[n.id] } : n.data;
      // a block moves only once it is selected: dragging an unselected block draws a selection box
      return { ...n, selected: sel.has(n.id), draggable: sel.has(n.id), data };
    });
  }, [laid, selection, aiNotes, focus, offsets, byId, geo]);

  const nodes = useMemo(
    () =>
      styled.map((n) => {
        const off = offsets[n.id];
        return off ? { ...n, position: { x: n.position.x + off.dx, y: n.position.y + off.dy } } : n;
      }),
    [styled, offsets],
  );

  // ---- moving around the one map ---------------------------------------------------------
  const absOf = useCallback(
    (id: string) => {
      const r = geo.abs.get(id);
      if (!r) return null;
      let dx = 0, dy = 0;
      for (let x: string | null = id; x; x = geo.nodes.get(x)?.parent ?? null) {
        const o = offsets[x];
        if (o) {
          dx += o.dx;
          dy += o.dy;
        }
      }
      return [r[0] + dx, r[1] + dy, r[2], r[3]] as const;
    },
    [geo, offsets],
  );
  /** Show these blocks, at least at `minLevel` (the zoom where that level starts). */
  const show = useCallback(
    (ids: string[], minLevel = 1) => {
      const rects = ids.map(absOf).filter((r): r is NonNullable<typeof r> => !!r);
      if (!rects.length) return;
      const x0 = Math.min(...rects.map((r) => r[0])), y0 = Math.min(...rects.map((r) => r[1]));
      const x1 = Math.max(...rects.map((r) => r[0] + r[2])), y1 = Math.max(...rects.map((r) => r[1] + r[3]));
      const el = wrap.current;
      const W = el?.clientWidth ?? 800, H = el?.clientHeight ?? 600;
      let zoom = Math.min(W / ((x1 - x0) * 1.25), H / ((y1 - y0) * 1.25), MAX_ZOOM);
      if (minLevel > 1) zoom = Math.max(zoom, Math.min(geo.K[minLevel] * 1.12, MAX_ZOOM));
      // a block taller than the window: show its top, where its name and first lines are
      const cy = y1 - y0 > (H * 0.9) / zoom ? y0 + (H * 0.45) / zoom : (y0 + y1) / 2;
      rf.setCenter((x0 + x1) / 2, cy, { zoom, duration: 400 });
    },
    [absOf, geo, rf],
  );
  const zoomToLevel = useCallback(
    (l: number) => {
      if (l === 1) return rf.fitView({ padding: 0.04, duration: 400 });
      const { transform } = store.getState();
      const el = wrap.current;
      const cx = ((el?.clientWidth ?? 800) / 2 - transform[0]) / transform[2];
      const cy = ((el?.clientHeight ?? 600) / 2 - transform[1]) / transform[2];
      rf.setCenter(cx, cy, { zoom: Math.min(geo.K[l] * 1.12, MAX_ZOOM), duration: 400 });
    },
    [rf, store, geo],
  );
  useEffect(() => {
    if (!flyTo) return;
    const target = geo.blockOf(flyTo.id) ?? (geo.nodes.has(flyTo.id) ? flyTo.id : null);
    if (!target) return;
    const g = geo.nodes.get(target)!;
    show([target], g.kind === "block" ? 3 : g.kind === "file" ? 2 : 1);
  }, [flyTo]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- actions on a selection ---------------------------------------------
  const present = useCallback((ids: string[]) => ids.filter((id) => byId.has(id)), [byId]);
  const flash = useCallback((text: string) => {
    setToast(text);
    setTimeout(() => setToast((t) => (t === text ? null : t)), 1800);
  }, []);
  const copyPaths = useCallback(
    (ids: string[]) => {
      const paths = [...new Set(ids.map((id) => geo.nodes.get(id)).filter((g): g is GeoNode => !!g).map(pathOf))];
      if (!paths.length) return;
      if (!navigator.clipboard) return flash("浏览器不允许写剪贴板"); // only on 127.0.0.1 / https
      navigator.clipboard.writeText(paths.join("\n")).then(
        () => flash(paths.length > 1 ? `已复制 ${paths.length} 条路径` : `已复制 ${paths[0]}`),
        () => flash("浏览器不允许写剪贴板"),
      );
    },
    [geo, flash],
  );
  const putBack = useCallback(
    (ids: string[] | null) => {
      if (!ids) return setOffsets({});
      const o = { ...offsets };
      for (const id of ids) delete o[id];
      setOffsets(o);
    },
    [offsets, setOffsets],
  );
  const anyMoved = (ids: string[]) => ids.some((id) => offsets[id]);
  const enter = useCallback(
    (id: string) => {
      const g = geo.nodes.get(id);
      if (g) show([id], Math.min(level + 1, MAX_LEVEL));
    },
    [geo, level, show],
  );

  // ---- selection and dragging come in as React Flow changes ----------------
  const onNodesChange = useCallback(
    (changes: NodeChange[]) => {
      const base = selRef.current;
      const sel = new Set(base);
      let selChanged = false;
      let next: Offsets | null = null;
      let dragging = false;
      for (const c of changes) {
        if (c.type === "select") {
          // a box takes blocks, not the frames around them
          if (c.selected && boxing.current && isFrame(byId.get(c.id))) continue;
          if (c.selected === sel.has(c.id)) continue;
          if (c.selected) sel.add(c.id);
          else sel.delete(c.id);
          selChanged = true;
        } else if (c.type === "position" && c.position) {
          const home = byId.get(c.id)?.position;
          if (!home) continue;
          next ??= { ...offsets };
          const dx = c.position.x - home.x;
          const dy = c.position.y - home.y;
          if (dx || dy) next[c.id] = { dx, dy };
          else delete next[c.id];
          dragging ||= !!c.dragging;
        }
      }
      if (selChanged) {
        const ids = [...base.filter((id) => sel.has(id)), ...[...sel].filter((id) => !base.includes(id))];
        selRef.current = ids;
        onSelect(ids);
      }
      if (next) setOffsets(next, !dragging);
    },
    [byId, offsets, setOffsets, onSelect],
  );

  useEffect(() => {
    if (!menu) return;
    const close = (e: PointerEvent) => {
      if (!(e.target instanceof Element && e.target.closest(".ctx-menu"))) setMenu(null);
    };
    window.addEventListener("pointerdown", close, true);
    return () => window.removeEventListener("pointerdown", close, true);
  }, [menu]);

  // ---- keyboard: Esc, ⇧1, ⇧2, ⌘A, ⌘C -------------------------------------------
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (typing(e.target)) return;
      const mod = e.metaKey || e.ctrlKey;
      if (e.key === "Escape") {
        setMenu(null);
        onSelect([]);
      } else if (e.shiftKey && e.code === "Digit1") {
        e.preventDefault();
        zoomToLevel(1);
      } else if (e.shiftKey && e.code === "Digit2" && selection.length) {
        e.preventDefault();
        show(selection.map((id) => geo.blockOf(id) ?? id));
      } else if (mod && e.key.toLowerCase() === "a") {
        e.preventDefault();
        onSelect(items.map((n) => n.id));
      } else if (mod && e.key.toLowerCase() === "c" && selection.length && !window.getSelection()?.toString()) {
        e.preventDefault();
        copyPaths(selection);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selection, items, onSelect, show, zoomToLevel, copyPaths, geo]);

  const selIds = present(selection);
  const multi = selIds.length > 1;

  return (
    <div ref={wrap} className={`tp-map lv-${level} ${fading ? "fading" : ""}`}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        onlyRenderVisibleElements
        onNodeClick={() => setMenu(null)}
        onNodeDoubleClick={(_, n) => enter(n.id)}
        onNodeMouseEnter={(_, n) => level >= 3 && !isFrame(n) && setHover(n.id)}
        onNodeMouseLeave={() => setHover(null)}
        onPaneClick={() => {
          setMenu(null);
          onSelect([]);
        }}
        onNodeContextMenu={(e, n) => {
          e.preventDefault();
          const ids = selection.includes(n.id) ? selIds : [n.id];
          if (!selection.includes(n.id)) onSelect(ids);
          setMenu({ x: e.clientX, y: e.clientY, ids });
        }}
        onPaneContextMenu={(e) => {
          e.preventDefault();
          setMenu({ x: e.clientX, y: e.clientY, ids: [] });
        }}
        onSelectionStart={() => {
          boxing.current = true;
          setMenu(null);
        }}
        onSelectionEnd={() => {
          boxing.current = false;
        }}
        onMoveStart={() => setMenu(null)}
        // Figma-style: two-finger swipe / mouse wheel pans, pinch or ⌘/Ctrl + wheel zooms (and
        // crossing a mark on the scale switches the whole map to the next level),
        // a left drag on empty canvas draws a selection box (so does a macOS three-finger drag),
        // Space + drag or the middle button pans
        panOnScroll
        panOnDrag={[1]}
        selectionOnDrag
        selectionMode={SelectionMode.Partial}
        zoomActivationKeyCode={["Meta", "Control"]}
        multiSelectionKeyCode="Shift"
        deleteKeyCode={null}
        zoomOnDoubleClick={false}
        nodesConnectable={false}
        minZoom={0.0005}
        maxZoom={MAX_ZOOM}
        proOptions={{ hideAttribution: true }}
      >
        <Background gap={24} size={1} color="var(--grid)" />
        <Controls showInteractive={false} />
        <MiniMap pannable zoomable nodeColor={(n) => (isFrame(n) ? "transparent" : "var(--minimap-node)")} />
        <NodeToolbar nodeId={selIds} isVisible={multi && !menu} position={Position.Top} className="sel-bar">
          <span className="sel-count" title="选区内部的连线加粗高亮；和选区外相连的连线变淡">
            {selIds.length} 个 · 内部 {focus?.inner.size ?? 0} 条连线 · 对外 {focus?.outer.size ?? 0} 条
          </span>
          <button onClick={() => onAsk(selIds)}>问 AI</button>
          <button onClick={() => show(selIds)} title="⇧2">缩放到选区</button>
          <button onClick={() => copyPaths(selIds)} title="⌘C">复制路径</button>
          {anyMoved(selIds) && <button onClick={() => putBack(selIds)}>放回原处</button>}
        </NodeToolbar>
      </ReactFlow>
      <Ladder K={geo.K} level={level} onPick={zoomToLevel} />
      {menu && (
        <div
          className="ctx-menu"
          ref={(el) => {
            if (!el) return;
            const r = el.getBoundingClientRect();
            el.style.left = `${Math.max(4, Math.min(menu.x, window.innerWidth - r.width - 4))}px`;
            el.style.top = `${Math.max(4, Math.min(menu.y, window.innerHeight - r.height - 4))}px`;
          }}
          style={{ left: menu.x, top: menu.y }}
          onContextMenu={(e) => e.preventDefault()}
        >
          {menu.ids.length ? (
            <>
              {menu.ids.length === 1 && level < MAX_LEVEL && !isFrame(byId.get(menu.ids[0])) && (
                <button onClick={() => { setMenu(null); enter(menu.ids[0]); }}>进入下一级<kbd>双击</kbd></button>
              )}
              <button onClick={() => { setMenu(null); onAsk(menu.ids); }}>
                {menu.ids.length > 1 ? `问 AI 这 ${menu.ids.length} 个` : "问 AI"}
              </button>
              <button onClick={() => { setMenu(null); show(menu.ids); }}>缩放到{menu.ids.length > 1 ? "选区" : "这里"}<kbd>⇧2</kbd></button>
              <button onClick={() => { setMenu(null); copyPaths(menu.ids); }}>复制路径<kbd>⌘C</kbd></button>
              {anyMoved(menu.ids) && <button onClick={() => { setMenu(null); putBack(menu.ids); }}>放回原处</button>}
            </>
          ) : (
            <>
              <button onClick={() => { setMenu(null); zoomToLevel(1); }}>看全图<kbd>⇧1</kbd></button>
              <button onClick={() => { setMenu(null); onSelect(items.map((n) => n.id)); }}>
                全选<kbd>⌘A</kbd>
              </button>
              {Object.keys(offsets).length > 0 && (
                <button onClick={() => { setMenu(null); putBack(null); }}>全部放回原处</button>
              )}
            </>
          )}
        </div>
      )}
      {toast && <div className="map-toast">{toast}</div>}
    </div>
  );
}

/** The scale: a log track from the whole map to the nearest zoom; its marks are where the whole
 * map switches level. Click a level to zoom there. */
function Ladder({ K, level, onPick }: { K: number[]; level: number; onPick: (l: number) => void }) {
  const zoom = useStore((s) => s.transform[2]);
  const lo = Math.log(Math.min(K[2] / 4, zoom));
  const hi = Math.log(MAX_ZOOM);
  const pos = (k: number) => Math.max(0, Math.min(1, (Math.log(k) - lo) / (hi - lo)));
  return (
    <div className="ladder" aria-label="比例尺和层级">
      <div className="track">
        {K.slice(2).map((k, i) => (
          <div key={i} className="tick" style={{ top: `${pos(k) * 100}%` }} />
        ))}
        <div className="knob" style={{ top: `${pos(zoom) * 100}%` }} />
      </div>
      <div className="lv">
        {LEVELS.map((x, i) => (
          <button key={i} type="button" className={level === i + 1 ? "on" : ""} title={x.sub} onClick={() => onPick(i + 1)}>
            <i>{i + 1}</i>
            {x.name}
            <small>{x.sub}</small>
          </button>
        ))}
      </div>
      <div className="cap">双指缩放，过刻度整张图换层级</div>
    </div>
  );
}
