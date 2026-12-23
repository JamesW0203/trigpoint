import { createContext, memo, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import {
  Background,
  ControlButton,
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
  type Viewport,
  useReactFlow,
  useStore,
  useStoreApi,
} from "@xyflow/react";
import { api, type AiNoteRow, type CallerSite, type ChangeStatus, type LinkTarget, type ModuleNode, type Overview, type SourceFile, type SymbolRow, type Tier } from "./api";
import { mapChanges } from "./changes";
import { highlight } from "./highlight";
import { CODE_PAD, landingIn, placeLinks, type Def, type LinkSpot } from "./links";
import {
  CHAT_ZOOM, chatLanding, codeCenter, initialHistory, landingAtZoom, mapShortcut, moveEndAction, recordView, startMove, stepView,
  type Landing, type MapRequest, type MovePhase, type ViewHistory,
} from "./mapNavigation";
import { t, useLang } from "./i18n";
import { appId, buildGeo, flowMarks, CARD_HEAD, CODE_K, levelEdges, isItem, itemRank, LEVELS, levelFor, LINE, MAX_LEVEL, MAX_ZOOM, shownAs, styleOf, TOP, type Geo, type GeoNode } from "./geo";
import { useAutoHide, usePinned } from "./Dock";
import { CodeEditor, EditContext, EditStatus, useCodeEdit, type EditRequest } from "./CodeEditor";
import { Pin } from "./Icons";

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
const KIND: Record<string, { icon: string; color: string }> = {
  class: { icon: "C", color: "#d67e00" },
  object: { icon: "{}", color: "#007acc" },
  function: { icon: "ƒ", color: "#9b59c9" },
  method: { icon: "ƒ", color: "#9b59c9" },
  top: { icon: "≡", color: "#6e6e6e" },
};
const nLines = (n: number | string) => t(`${n} 行`, `${n} lines`);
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
  /** what the comparison did to it, when comparing: drawn as a coloured glow */
  change?: ChangeStatus;
  /** the steps of a flow from the Q&A that it holds: numbered badges */
  steps?: number[];
} & Record<string, unknown>;

/** The classes that make a changed node glow in its change's colour. */
const chg = (d: MapData) => (d.change ? ` chg chg-${d.change}` : "");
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

/** Part of a card that scrolls like a page in a browser when its content does not fit (the wheel
 * rule is the map's, see `TheMap`); a press on its scrollbar drags the scrollbar, not the card. */
function Scroll({ children, className }: { children: React.ReactNode; className?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const press = (e: MouseEvent) => {
      const r = el.getBoundingClientRect();
      const k = r.width / el.offsetWidth || 1; // the card may be scaled with the map
      if ((e.clientX - r.left) / k > el.clientWidth || (e.clientY - r.top) / k > el.clientHeight) e.stopPropagation();
    };
    el.addEventListener("mousedown", press);
    el.addEventListener("pointerdown", press);
    return () => {
      el.removeEventListener("mousedown", press);
      el.removeEventListener("pointerdown", press);
    };
  }, []);
  return (
    <div ref={ref} className={`scroll ${className ?? ""}`}>
      {children}
    </div>
  );
}

/** A flow's step numbers on a block, at the same size on screen at every zoom. */
const Steps = ({ steps }: { steps?: number[] }) =>
  steps?.length ? (
    <div className="steps" title={t(`流程第 ${steps.join("、")} 步`, `Flow step ${steps.join(", ")}`)}>
      {steps.map((n) => <b key={n}>{n}</b>)}
    </div>
  ) : null;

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
  useLang();
  const { g, color, ai } = data;
  const st = styleOf(g);
  const nf = g.kind === "file" ? (g.mod?.classes ?? 0) + (g.mod?.functions ?? 0) : 0;
  const meta = nLines(fmt(g.loc)) + (nf ? t(` · ${nf} 个函数/类`, ` · ${nf} functions/classes`) : "");
  return (
    <div
      className={`frame frame-${g.kind} ${g.parent ? "" : "frame-top"} ${selected ? "sel" : ""}${chg(data)}`}
      style={{ "--c": color, "--head": `${st.head}px`, "--pad": `${st.pad}px` } as CSSProperties}
    >
      <div className="frame-head" title={[g.full ?? g.mod?.file, ai?.summary && `AI${t("：", ": ")}${ai.summary}`].filter(Boolean).join("\n")}>
        <span className={`frame-name ${g.kind === "file" ? "mono" : ""}`}>
          {ai?.title ? <span className="grp-ai">{ai.title}</span> : g.label}
        </span>
        <span className="frame-meta">{ai?.title ? `${g.label} · ${meta}` : meta}</span>
      </div>
      <Steps steps={data.steps} />
      <Handles />
    </div>
  );
});

/** The current level's directories and files: solid, coloured, diagram-style boxes. */
const Item = memo(function Item({ data, selected }: NodeProps<MapNode>) {
  useLang();
  const { g, color, ai, dim, moved } = data;
  const isFile = g.kind === "file";
  const m = g.mod;
  return (
    <div className={`item item-${g.kind} ${selected ? "sel" : ""} ${dim ? "dim" : ""} ${moved ? "moved" : ""}${chg(data)}`} style={{ "--c": color } as CSSProperties}>
      <Shadows rects={data.shadows} color={color} />
      <Screen>
        <div className="item-head">
          <Scroll className="item-name">
            {ai?.title ? (
              <span title={t("AI 起的名字", "A name AI gave it")}>
                <i className="item-ai-name">{ai.title}</i> <small>{g.label}</small>
              </span>
            ) : (
              <span className={isFile ? "mono" : ""} title={m?.file ?? g.full ?? g.label}>{g.label}</span>
            )}
          </Scroll>
          {isFile && m && <span className={`lang lang-${m.lang}`}>{LANG_SHORT[m.lang] ?? m.lang}</span>}
        </div>
        <Scroll className="item-body">
          <div className="item-meta">
            {isFile && m?.deleted
              ? t(`已删除 · 原来 ${fmt(m.loc)} 行`, `Deleted · was ${fmt(m.loc)} lines`)
              : isFile && m
              ? t(
                  `${fmt(m.loc)} 行 · ${m.classes ? `${m.classes} 类 · ` : ""}${m.functions} 函数`,
                  `${fmt(m.loc)} lines · ${m.classes ? `${m.classes} classes · ` : ""}${m.functions} functions`,
                )
              : t(`${g.children.length} 项 · ${fmt(g.loc)} 行`, `${g.children.length} items · ${fmt(g.loc)} lines`)}
          </div>
          {(ai?.summary || m?.ai_summary) && <div className="item-ai">AI{t("：", ": ")}{ai?.summary || m?.ai_summary}</div>}
          {!ai?.summary && m?.doc && <div className="item-doc">{m.doc}</div>}
          {m?.parse_error && <div className="error">{t("解析失败：", "Parse failed: ")}{m.parse_error}</div>}
          <ul className="item-list">
            {(data.list as string[] | undefined)?.map((x, i) => <li key={i}>{x}</li>)}
          </ul>
        </Scroll>
      </Screen>
      <Steps steps={data.steps} />
      <Handles />
    </div>
  );
});

/* ---- the code level ------------------------------------------------------- */

/** File texts and their links for the code level, for the map they were drawn on: a new map
 * (re-indexed, or calls re-resolved) starts a new cache. A failed load is dropped from the cache, so the file
 * loads again the next time a block of it is drawn. */
let sources = { rev: 0, files: new Map<string, Promise<SourceFile>>() };
/** One per map loaded: the links in a file change without a re-index (the precise pass, AI notes). */
let mapRevs = 0;
function sourceOf(file: string, rev: number) {
  if (sources.rev !== rev) sources = { rev, files: new Map() };
  const cache = sources.files;
  let p = cache.get(file);
  if (!p) {
    p = api.source(file);
    p.catch(() => cache.delete(file));
    cache.set(file, p);
  }
  return p;
}
/** A file's text and the calls in it: null while loading, false when it could not be loaded. A new
 * map of the same file keeps what it had until the new one is in, so a card being edited is not torn
 * down (and its text box does not lose the cursor) when the map reloads after a save. `at`: the index
 * the shown text is from (it lags the map's while the new one loads). */
function useFile(file: string | undefined, rev: number, indexedAt: number) {
  const [got, setGot] = useState<{ src: SourceFile | null | false; at: number }>({ src: null, at: 0 });
  const shownFile = useRef(file);
  useEffect(() => {
    if (!file) return;
    let live = true;
    if (shownFile.current !== file) setGot({ src: null, at: 0 });
    shownFile.current = file;
    sourceOf(file, rev).then(
      (src) => live && setGot({ src, at: indexedAt }),
      () => live && setGot({ src: false, at: indexedAt }),
    );
    return () => {
      live = false;
    };
  }, [file, rev, indexedAt]);
  return got;
}

/** The lines of a block's code, once its file has loaded: null while loading, false on failure. */
function useBlockLines(data: MapData) {
  // zoomed so far out that a line of code is under 1.5px: draw no code (a locked level may get here)
  const legible = useStore((st) => st.transform[2] * LINE >= 1.5);
  const { src, at } = useFile(legible ? (data.fileOf as string | undefined) : undefined, data.rev as number, data.indexedAt as number);
  const start = data.g.sym?.line ?? 1;
  const end = data.g.sym?.end_line ?? data.g.loc;
  // a card loaded before zooming out draws no code either
  const lines = useMemo(
    () => (!legible ? null : src ? src.text.split("\n").slice(start - 1, end) : src),
    [legible, src, start, end],
  );
  return { start, end, lines, legible, links: src ? src.links : null, textAt: at };
}

/** The function level: each class or function is a class-diagram box; under its name, its code
 * drawn small and faint like an editor's minimap, where the code level will show it. */
const Block = memo(function Block({ data, selected }: NodeProps<MapNode>) {
  useLang();
  const { g, dim, moved } = data;
  const k = kindOf(g);
  const s = g.sym;
  const { lines } = useBlockLines(data);
  const room = Math.floor((g.h - CARD_HEAD) / LINE);
  const html = useMemo(() => (lines ? highlight(lines.slice(0, room).join("\n"), (data.lang as string) ?? "") : ""), [lines, room, data.lang]);
  return (
    <div className={`block ${selected ? "sel" : ""} ${dim ? "dim" : ""} ${moved ? "moved" : ""}${chg(data)}`} style={{ "--c": k.color } as CSSProperties}>
      {lines && <pre className="block-mini" dangerouslySetInnerHTML={{ __html: html }} />}
      <Screen>
        <div className="block-head">
          <b>{k.icon}</b>
          <Scroll className="item-name">
            <span className="mono" title={g.label}>{g.label}{s && s.kind !== "class" && s.kind !== "object" ? "()" : ""}</span>
          </Scroll>
          <small>{nLines(g.loc)}</small>
        </div>
        <Scroll className="block-body">
          {(s?.ai_summary || data.ai?.summary) && <div className="item-ai">AI{t("：", ": ")}{data.ai?.summary || s?.ai_summary}</div>}
          {!!data.members?.length && (
            <ul className="item-list mono block-members">
              {data.members.map((m) => <li key={m.id}>ƒ {m.label}()</li>)}
            </ul>
          )}
        </Scroll>
      </Screen>
      <Steps steps={data.steps} />
      <Handles />
    </div>
  );
});

/** The code level: an editor-like card per block, its real code at the map's scale. The one
 * selected card is an editor: its text takes the mouse (select, type), its tab drags the card. */
const Code = memo(function Code({ data, selected }: NodeProps<MapNode>) {
  const lang = useLang();
  const { g, dim, moved } = data;
  const k = kindOf(g);
  const file = data.fileOf as string | undefined;
  const { start, end, lines, legible, links, textAt } = useBlockLines(data);
  const ed = useCodeEdit(g.id, file, start, end, legible && Array.isArray(lines) && data.change !== "deleted" ? lines : null, textAt);
  const shown = ed.text === null ? null : ed.text.split("\n");
  const nav = useContext(CodeNav);
  // calls lead to their definitions, and a definition's own name to who calls it (on the code as
  // it is in the file: not on an unsaved edit, whose lines the index has not seen)
  const placed = useMemo(() => {
    if (!lines || !links || ed.dirty) return null;
    const defs: Def[] = [...(g.sym ? [g.sym] : []), ...(data.members ?? [])];
    return placeLinks(lines, start, links, defs);
  }, [lines, links, ed.dirty, start, g.sym, data.members, lang]); // eslint-disable-line react-hooks/exhaustive-deps -- lang: the titles
  const html = useMemo(
    () => (ed.text !== null ? highlight(ed.text, (data.lang as string) ?? "", placed?.marks) : ""),
    [ed.text, data.lang, placed],
  );
  const follow = (target: EventTarget | null, x: number, y: number) => {
    const el = target instanceof Element ? target.closest("[data-link]") : null;
    const spot = el && placed?.spots[Number(el.getAttribute("data-link"))];
    if (!spot) return false;
    nav.follow(spot, x, y);
    return true;
  };
  // arriving here from a link: scroll the line into the card and light it up
  const textRef = useRef<HTMLPreElement>(null);
  const land = nav.landing?.block === g.id ? nav.landing : null;
  const landAt = land ? Math.max(0, Math.min(land.line, end) - start) : -1;
  useEffect(() => {
    const body = textRef.current?.closest<HTMLElement>(".code-body"); // the editor nests its code one deeper
    if (!body) return;
    // a card drawn again (zoomed or panned back) opens where it was left; a new landing scrolls it once
    if (land && land !== scrolledTo) {
      body.scrollTop = landingIn(landAt, g.h, end - start + 1).scrollTop;
      scrolledTo = land;
      cardScroll.set(g.id, body.scrollTop); // remembered at once: StrictMode runs this effect twice
    } else body.scrollTop = cardScroll.get(g.id) ?? 0;
    const keep = () => cardScroll.set(g.id, body.scrollTop);
    body.addEventListener("scroll", keep, { passive: true });
    return () => body.removeEventListener("scroll", keep);
  }, [land?.seq, !!shown]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className={`code-card ${selected ? "sel" : ""} ${dim ? "dim" : ""} ${moved ? "moved" : ""}${ed.editable ? " editing" : ""}${chg(data)}`} style={{ "--c": k.color } as CSSProperties}>
      <div className="code-tab">
        <b style={{ color: k.color }}>{k.icon}</b>
        <span className="mono">{g.label}</span>
        <small>{file} · {t(`第 ${start}–${end} 行`, `lines ${start}–${end}`)}</small>
        <EditStatus ed={ed} />
      </div>
      <Scroll className="code-body">
        <pre className="code-gut">{shown ? shown.map((_, i) => start + i).join("\n") : ""}</pre>
        {land && shown && <div key={land.seq} className="code-land" style={{ top: CODE_PAD + landAt * LINE }} />}
        {ed.editable ? (
          <CodeEditor
            preRef={textRef}
            text={ed.text!}
            html={html}
            lang={(data.lang as string) ?? ""}
            busy={ed.busy}
            onChange={ed.setText}
            onSave={ed.submit}
            onLink={(e) => follow(e.target, e.clientX, e.clientY)}
          />
        ) : shown ? (
          <pre
            ref={textRef}
            className="code-text"
            dangerouslySetInnerHTML={{ __html: html }}
            onClick={(e) => {
              if (follow(e.target, e.clientX, e.clientY)) e.stopPropagation(); // a link is not a click on the card: it doesn't select it
            }}
          />
        ) : (
          <pre className="code-text muted">
            {!legible
              ? ""
              : data.change === "deleted"
                ? t("这个文件被删掉了：在左边文件树里点它，可以看删掉前的内容", "This file was deleted: click it in the file tree on the left to see what it held")
                : lines === false
                  ? t("无法读取这个文件（可能已删除或移动，重新索引后再看）", "Cannot read this file (deleted or moved? re-index to see it again)")
                  : t("加载代码…", "Loading code…")}
          </pre>
        )}
      </Scroll>
      <Steps steps={data.steps} />
      <Handles />
    </div>
  );
});

const nodeTypes = { frame: Frame, item: Item, block: Block, code: Code };

/** the last landing a code card scrolled to */
let scrolledTo: Landing | null = null;
/** where each code card's code was scrolled to, so a card drawn again opens there */
const cardScroll = new Map<string, number>();

/** What the code cards need from the map to follow links. */
const CodeNav = createContext<{ landing: Landing | null; follow: (spot: LinkSpot, x: number, y: number) => void }>({
  landing: null,
  follow: () => {},
});

/* ------------------------------------------------------------------------- */
/* edges                                                                      */
/* ------------------------------------------------------------------------- */

const TIER_COLOR: Record<Tier, string> = {
  resolved: "var(--edge-resolved)",
  ambiguous: "var(--edge-ambiguous)",
  inferred: "var(--edge-inferred)",
};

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
  flyTo: MapRequest | null;
  /** the steps of a flow from the Q&A, in order: numbered on their blocks while the selection is
   * only blocks that hold its steps */
  flow: string[] | null;
  onSelect: (ids: string[]) => void;
  /** ask the AI about these blocks (switches to the Q&A panel) */
  onAsk: (ids: string[]) => void;
  /** the code was edited and saved, and the server re-indexed: load the map again */
  onEdited: () => void;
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
/** What "copy path" gives: a file or folder path, or file:line for a block. */
function pathOf(g: GeoNode, fileOf: (module: string) => string | undefined): string {
  if (g.kind === "file" && g.mod) return g.mod.file;
  if (g.file) return g.file;
  if (g.kind === "dir" && g.full) return g.full;
  if (g.sym) return `${fileOf(g.sym.module) ?? g.sym.module}:${g.sym.line}`;
  return g.id;
}

const typing = (t: EventTarget | null) =>
  t instanceof HTMLElement && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName));

interface Menu {
  x: number;
  y: number;
  ids: string[]; // empty: the menu of the empty canvas
  /** instead of block actions: places a link can lead to, under a heading */
  jumps?: { title: string; items: Jump[] };
}

/** A place a link leads to: a definition, or a call site of one. */
interface Jump {
  id: string;
  line: number;
  label: string;
  where: string;
  tag?: string;
}

const toJump = (x: LinkTarget): Jump => ({ id: x.id, line: x.line, label: x.name, where: `${x.file}:${x.line}`, tag: x.ai ? "AI" : undefined });
const fromCaller = (c: CallerSite): Jump => ({
  id: c.caller, line: c.line, label: c.caller_name, where: `${c.file}:${c.line}`,
  tag: c.tier === "inferred" ? "AI" : c.tier === "resolved" ? undefined : "?",
});

const FADE_MS = 360;

export function MapView(props: Props) {
  const { overview, hideTests } = props;
  // The pane's size when the first map is there to build: the directory level is fitted into it, so a
  // top entry's floor is the size it shows at on this screen. It is measured once: neither resizing
  // the pane nor reloading the map after that moves the blocks.
  const paneRef = useRef<HTMLDivElement>(null);
  const [pane, setPane] = useState<[number, number] | null>(null);
  const hasOverview = overview !== null;
  useLayoutEffect(() => {
    const el = paneRef.current;
    if (!el || !hasOverview || pane) return;
    const measure = () => {
      if (el.clientWidth && el.clientHeight) setPane([el.clientWidth, el.clientHeight]);
    };
    measure();
    const ro = new ResizeObserver(measure); // a pane without a size yet is measured once it has one
    ro.observe(el);
    return () => ro.disconnect();
  }, [hasOverview, pane]);
  // the geometry depends on the code only (and on hiding tests), never on zoom, selection or AI notes
  const geo = useMemo(
    () => (overview && pane ? buildGeo(overview, (m: ModuleNode) => !(hideTests && isTestModule(m.file)), pane) : null),
    [overview, hideTests, pane],
  );
  return (
    <div ref={paneRef} className="map-pane">
      {geo && overview && (geo.roots.length
        ? <TheMap {...props} geo={geo} overview={overview} />
        : <div className="map-empty muted">{t("没有可显示的文件", "No files to show")}</div>)}
    </div>
  );
}

function TheMap({
  geo, overview, showAmbiguous, showInferred, selection: appSelection, storeKey, aiNotes, flyTo, flow, onSelect: appSelect, onAsk: appAsk, onEdited,
}: Props & { geo: Geo; overview: Overview }) {
  const lang = useLang();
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
  // until the map has been fitted (or flown to a block) React Flow's zoom is its default, 1: stay
  // at the first level instead of building the code level for one frame
  const [placed, setPlaced] = useState(false);
  const scaleLevel = useStore(
    useCallback((s) => (placed ? (levelRef.current = levelFor(geo.K, s.transform[2], levelRef.current)) : 1), [geo, placed]),
  );
  // the clutch: a locked level stays while zooming; unlocked, the level follows the scale again
  const [lock, setLock] = useState<number | null>(null);
  const [landing, setLanding] = useState<Landing | null>(null);
  const readingChat = useStore((state) => landingAtZoom(landing, state.transform[2])?.fromChat);
  const level = lock ?? (readingChat ? MAX_LEVEL : scaleLevel);
  useEffect(() => {
    const set = (z: number) => {
      wrap.current?.style.setProperty("--z", String(z));
      wrap.current?.style.setProperty("--inv", String(1 / z));
    };
    set(store.getState().transform[2]);
    return store.subscribe((s) => set(s.transform[2]));
  }, [store]);
  // The wheel and a two-finger swipe: over a selected block they belong to that block and scroll
  // its content (the browser does it), never the map, even at the end of the content; anywhere else
  // they pan the map. A pinch (ctrl/⌘ + wheel) zooms everywhere. Caught on the way down, before
  // React Flow's pane sees it.
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      if (e.ctrlKey || e.metaKey || !(e.target instanceof Element)) return;
      if (e.target.closest(".react-flow__node.selected:not(.react-flow__node-frame)")) e.stopPropagation();
    };
    el.addEventListener("wheel", wheel, { capture: true, passive: true });
    return () => el.removeEventListener("wheel", wheel, { capture: true });
  }, []);
  const [fading, setFading] = useState(false);
  // the block under the mouse may be unmounted by a zoom without a mouse-leave
  useEffect(() => setHover(null), [level]);
  const prevLevel = useRef(level);
  useEffect(() => {
    if (prevLevel.current === level) return;
    prevLevel.current = level;
    setFading(true);
    const timer = setTimeout(() => setFading(false), FADE_MS);
    return () => clearTimeout(timer);
  }, [level]);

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

  // ---- what the comparison changed, per folder, file and block (once per map) -----------------
  const changes = useMemo(() => mapChanges(geo, overview.comparison), [geo, overview]);

  // a new map (re-indexed, precise pass done, AI notes landed) loads the files' texts and links anew
  const srcRev = useMemo(() => ++mapRevs, [overview]);

  // ---- the nodes of this level (only when the level or the map changes) -------------------
  const laid = useMemo(() => {
    const ir = itemRank(level);
    const out: MapNode[] = [];
    const visit = (id: string) => {
      const g = geo.nodes.get(id)!;
      const item = isItem(g, ir);
      const color = extra.color.get(id)!;
      const ai = extra.ai.get(id);
      const change = changes.get(id);
      const base = {
        id,
        position: { x: g.x, y: g.y },
        parentId: g.parent ?? undefined,
        width: g.w,
        height: g.h,
        style: { width: g.w, height: g.h },
      };
      if (!item) {
        out.push({ ...base, type: "frame", data: { g, color, ai, change }, zIndex: -1 });
        g.children.forEach(visit);
        return;
      }
      const data: MapData = { g, color, ai, change };
      if (g.kind === "block") {
        data.rev = srcRev;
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
        .map((n) => (n.kind === "block" ? `${kindOf(n).icon} ${n.label}` : `${n.label}  ${nLines(fmt(n.loc))}`));
      out.push({ ...base, type: "item", data });
    };
    geo.roots.forEach(visit);
    return out;
  }, [geo, level, extra, overview, changes, lang, srcRev]); // eslint-disable-line react-hooks/exhaustive-deps -- lang: the texts in it

  const byId = useMemo(() => new Map(laid.map((n) => [n.id, n])), [laid]);
  // the app knows a file's top-level-code block as the file itself: where the file is a frame
  // around its blocks (function and code levels) and has that block, the selected file is the block
  const selection = useMemo(
    () => appSelection.map((id) => (byId.has(id + TOP) && isFrame(byId.get(id)) ? id + TOP : id)),
    [appSelection, byId],
  );
  selRef.current = selection;
  /** Where the map draws this id at this level: itself, its class's block, or the file or folder it sits in. */
  const drawnAs = useCallback(
    (id: string) => [id, geo.blockOf(id), shownAs(geo, id, level)].find((x): x is string => !!x && byId.has(x)),
    [geo, level, byId],
  );
  const items = useMemo(() => laid.filter((n) => !isFrame(n)), [laid]);

  // ---- edges of this level: calls between the blocks drawn here ---------------------------
  const allEdges = useMemo(
    () =>
      levelEdges(geo, overview, level, (id) => byId.has(id), showAmbiguous, showInferred).map(
        (e): Edge => ({
          id: e.id,
          source: e.source,
          target: e.target,
          data: { tier: e.tier, weight: e.weight },
          markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14, color: TIER_COLOR[e.tier] },
        }),
      ),
    [geo, overview, level, byId, showAmbiguous, showInferred],
  );

  // ---- what the selection covers, and how it links (cheap) ----------------
  const focus = useMemo(() => {
    const sel = new Set(selection.map(drawnAs).filter((x): x is string => !!x));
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
  }, [selection, byId, geo, allEdges, drawnAs]);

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
    // a selected method is drawn on its class's block; a selected block, zoomed out, on its file
    const sel = new Set(selection.map(drawnAs));
    const steps = flowMarks(flow ?? [], selection, drawnAs);
    return laid.map((n) => {
      const note = aiNotes[n.id];
      const dim = focus !== null && !isFrame(n) && !focus.near.has(n.id);
      const step = steps.get(n.id)?.sort((a, b) => a - b);
      const data = note || dim || offsets[n.id] || step ? { ...n.data, ai: note ?? n.data.ai, dim, moved: !!offsets[n.id], steps: step } : n.data;
      // a block moves only once it is selected: dragging an unselected block draws a selection box
      return { ...n, selected: sel.has(n.id), draggable: sel.has(n.id), data };
    });
  }, [laid, selection, aiNotes, focus, offsets, drawnAs, flow]);

  const nodes = useMemo(
    () =>
      styled.map((n) => {
        const off = offsets[n.id];
        return off ? { ...n, position: { x: n.position.x + off.dx, y: n.position.y + off.dy } } : n;
      }),
    [styled, offsets],
  );

  // ---- moving around the one map ---------------------------------------------------------
  const [history, setHistory] = useState<ViewHistory | null>(null);
  const movePhase = useRef<MovePhase>(null);
  const finishMove = (viewport: Viewport) => {
    const action = moveEndAction(movePhase.current, viewport, rf.getViewport());
    if (action === "ignore") return;
    movePhase.current = null;
    if (action === "replay") return;
    const settled = landingAtZoom(landing, viewport.zoom);
    if (settled !== landing) setLanding(settled);
    const view = { ...viewport, lock, selection: appSelection, landing: settled };
    setHistory((previous) => previous ? recordView(previous, view) : initialHistory(view));
  };
  const restore = (direction: "back" | "forward") => {
    if (!history || !history[direction].length) return;
    const next = stepView(history, direction);
    const view = next.current;
    movePhase.current = "queuedReplay";
    setHistory(next);
    rf.setViewport(view);
    setLock(view.lock);
    setLanding(view.landing);
    appSelect(view.selection);
  };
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
  // ---- fit the whole map once, when it first appears ------------------------
  // (not when a search result was picked while the map loaded: then the map flies there)
  // fit to the map's own bounds: nodes off screen are never measured (only visible ones render)
  const fitAll = useCallback(
    (duration = 0) => {
      const rs = geo.roots.map((id) => absOf(id)!);
      const x = Math.min(...rs.map((r) => r[0])), y = Math.min(...rs.map((r) => r[1]));
      const w = Math.max(...rs.map((r) => r[0] + r[2])) - x, h = Math.max(...rs.map((r) => r[1] + r[3])) - y;
      return rf.fitBounds({ x, y, width: w, height: h }, { padding: 0.04, duration });
    },
    [geo, rf, absOf],
  );
  useEffect(() => {
    if (placed) return;
    if (!flyTo) {
      fitAll().then((fitted) => {
        if (!fitted) return;
        const view = { ...rf.getViewport(), lock, selection: appSelection, landing };
        setHistory((previous) => previous ?? initialHistory(view));
      });
    }
    setPlaced(true);
  }, [placed, fitAll]); // eslint-disable-line react-hooks/exhaustive-deps

  const beginOverviewJump = useCallback(() => {
    movePhase.current = "queuedJump";
    setLanding(null);
  }, []);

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
      beginOverviewJump();
      rf.setCenter((x0 + x1) / 2, cy, { zoom, duration: 400 });
      // going somewhere on purpose (search, double-click, "go a level deeper"): a locked level
      // shifts to the level that shows it, and stays locked
      setLock((l) => (l !== null && l < minLevel ? minLevel : l));
    },
    [absOf, geo, rf, beginOverviewJump],
  );
  const zoomToLevel = useCallback(
    (l: number) => {
      beginOverviewJump();
      if (l === 1) return fitAll(400);
      const { transform } = store.getState();
      const el = wrap.current;
      const cx = ((el?.clientWidth ?? 800) / 2 - transform[0]) / transform[2];
      const cy = ((el?.clientHeight ?? 600) / 2 - transform[1]) / transform[2];
      rf.setCenter(cx, cy, { zoom: Math.min(geo.K[l] * 1.12, MAX_ZOOM), duration: 400 });
    },
    [rf, store, geo, fitAll, beginOverviewJump],
  );

  // ---- actions on a selection ---------------------------------------------
  const present = useCallback((ids: string[]) => ids.filter((id) => byId.has(id)), [byId]);
  const flash = useCallback((text: string) => {
    setToast(text);
    setTimeout(() => setToast((t) => (t === text ? null : t)), 1800);
  }, []);
  const copyPaths = useCallback(
    (ids: string[]) => {
      const paths = [...new Set(ids.map((id) => geo.nodes.get(id)).filter((g): g is GeoNode => !!g).map((g) => pathOf(g, (m) => extra.file.get(m))))];
      if (!paths.length) return;
      const denied = t("浏览器不允许写剪贴板", "The browser does not allow writing to the clipboard");
      if (!navigator.clipboard) return flash(denied); // only on 127.0.0.1 / https
      navigator.clipboard.writeText(paths.join("\n")).then(
        () => flash(paths.length > 1 ? t(`已复制 ${paths.length} 条路径`, `Copied ${paths.length} paths`) : t(`已复制 ${paths[0]}`, `Copied ${paths[0]}`)),
        () => flash(denied),
      );
    },
    [geo, flash, extra],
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

  // ---- following links in the code: to a definition, or to a call site ------------------------
  const goTo = useCallback(
    (id: string, line: number, fromChat = false) => {
      // a file's own code (a module id) is its top-level-code block, when the file has one
      const at0 = geo.blockOf(id);
      const block = at0 && geo.nodes.get(at0)!.kind !== "block" && geo.nodes.has(id + TOP) ? id + TOP : at0;
      const r = block && absOf(block);
      if (!block || !r) return flash(t("这个定义不在地图上（可能在隐藏的测试文件里）", "That definition is not on the map (in a hidden test file?)"));
      // top-level code of a file that also has functions is drawn on no block: show the file
      if (geo.nodes.get(block)!.kind !== "block") return show([block], MAX_LEVEL);
      const g = geo.nodes.get(block)!;
      const start = g.sym?.line ?? 1;
      const end = g.sym?.end_line ?? g.loc;
      const zoom = fromChat ? CHAT_ZOOM : Math.min(Math.max(rf.getZoom(), geo.K[MAX_LEVEL] * 1.12), MAX_ZOOM);
      const center = codeCenter(r, start, end, line, wrap.current?.clientWidth ?? 800, zoom);
      movePhase.current = "queuedJump";
      rf.setCenter(center.x, center.y, { zoom: center.zoom, duration: 450 });
      setLock((l) => (l !== null && l < MAX_LEVEL ? MAX_LEVEL : l));
      setLanding((ld) => ({ block, line, seq: (ld?.seq ?? 0) + 1, fromChat }));
      if (!fromChat || appSelection[0] === g.parent) onSelect([block]);
    },
    [geo, absOf, show, flash, rf, onSelect, appSelection],
  );
  useEffect(() => {
    if (!flyTo) return;
    const target = chatLanding(flyTo, geo, overview.symbols);
    if (target) return goTo(target.block, target.line, true);
    const targets = [...new Set(flyTo.ids.map((id) => geo.blockOf(id)))].filter((id): id is string => !!id);
    if (!targets.length) return;
    const g = geo.nodes.get(targets[0])!;
    show(targets, targets.length > 1 ? 1 : g.kind === "block" ? 3 : g.kind === "file" ? 2 : 1);
  }, [flyTo]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (movePhase.current === "queuedJump" || movePhase.current === "jump") return;
    setHistory((previous) => previous && {
      ...previous, current: { ...previous.current, lock, selection: appSelection },
    });
  }, [lock, appSelection]);
  const follow = useCallback(
    (spot: LinkSpot, x: number, y: number) => {
      setMenu(null);
      if (spot.kind === "call") {
        const { link } = spot;
        if (link.targets.length === 1) return goTo(link.targets[0].id, link.targets[0].line);
        const title = link.tier === "unresolved"
          ? t(`叫 ${link.name} 的定义（静态分析不能确定是哪个）`, `Definitions named ${link.name} (static analysis can't tell which)`)
          : t(`${link.name} 可能是这些之一`, `${link.name} may be one of these`);
        return setMenu({ x, y, ids: [], jumps: { title, items: link.targets.map(toJump) } });
      }
      api.callers(spot.id).then(
        (cs) =>
          cs.length
            ? setMenu({ x, y, ids: [], jumps: { title: t(`谁调用了 ${spot.name}（${cs.length}）`, `Who calls ${spot.name} (${cs.length})`), items: cs.map(fromCaller) } })
            : flash(t(`没找到调用 ${spot.name} 的地方`, `Found no calls to ${spot.name}`)),
        () => flash(t("读取调用者失败", "Could not load the callers")),
      );
    },
    [goTo, flash],
  );
  const nav = useMemo(() => ({ landing, follow }), [landing, follow]);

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

  // ---- keyboard: Esc, ⇧1, ⇧2, L, ⌘A, ⌘C ----------------------------------------
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (typing(e.target)) return;
      const action = mapShortcut(e);
      if (action === "clear") {
        setMenu(null);
        onSelect([]);
      } else if (action === "fit") {
        e.preventDefault();
        zoomToLevel(1);
      } else if (action === "selection" && selection.length) {
        e.preventDefault();
        show(selection.map((id) => geo.blockOf(id) ?? id));
      } else if (action === "lock") {
        setLock((l) => (l === null ? level : null));
      } else if (action === "all") {
        e.preventDefault();
        onSelect(items.map((n) => n.id));
      } else if (action === "copy" && selection.length && !window.getSelection()?.toString()) {
        e.preventDefault();
        copyPaths(selection);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selection, items, onSelect, show, zoomToLevel, copyPaths, geo, level]);

  const selIds = present(selection);
  const multi = selIds.length > 1;

  // ---- editing: the one selected card at the code level ------------------------
  const editing = level >= 4 && selIds.length === 1 ? selIds[0] : null;
  const edit = useMemo(
    () => ({
      editing,
      save: async (r: EditRequest) => {
        const saved = await api.editSource(r).catch((e: Error) => {
          // changed elsewhere: load the new code under the edit, which the next save may overwrite
          if (e.message.startsWith("409 ")) api.reindex().then(onEdited, () => undefined);
          throw e;
        });
        onEdited();
        return saved.indexed_at;
      },
    }),
    [editing, onEdited],
  );

  return (
    <div ref={wrap} className={`tp-map lv-${level} ${fading ? "fading" : ""}`} style={{ "--code-tab": `${CARD_HEAD * CODE_K}px` } as CSSProperties}>
      <CodeNav.Provider value={nav}>
      <EditContext.Provider value={edit}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        onlyRenderVisibleElements
        onNodeClick={() => setMenu(null)}
        onNodeDoubleClick={(e, n) => !typing(e.target) && enter(n.id)}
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
        onMoveStart={() => {
          movePhase.current = startMove(movePhase.current);
          setMenu(null);
        }}
        onMoveEnd={(_, viewport) => finishMove(viewport)}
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
        <MapControls history={history} onStep={restore} onFitView={() => setLanding(null)} />
        <MiniMap pannable zoomable nodeColor={(n) => (isFrame(n) ? "transparent" : "var(--minimap-node)")} />
        <NodeToolbar nodeId={selIds} isVisible={multi && !menu} position={Position.Top} className="sel-bar">
          <span className="sel-count" title={t("选区内部的连线加粗高亮；和选区外相连的连线变淡", "Edges inside the selection are bold; edges leaving it fade")}>
            {t(
              `${selIds.length} 个 · 内部 ${focus?.inner.size ?? 0} 条连线 · 对外 ${focus?.outer.size ?? 0} 条`,
              `${selIds.length} selected · ${focus?.inner.size ?? 0} edges inside · ${focus?.outer.size ?? 0} out`,
            )}
          </span>
          <button onClick={() => onAsk(selIds)}>{t("问 AI", "Ask AI")}</button>
          <button onClick={() => show(selIds)} title="⇧2">{t("缩放到选区", "Zoom to selection")}</button>
          <button onClick={() => copyPaths(selIds)} title="⌘C">{t("复制路径", "Copy paths")}</button>
          {anyMoved(selIds) && <button onClick={() => putBack(selIds)}>{t("放回原处", "Put back")}</button>}
        </NodeToolbar>
      </ReactFlow>
      </EditContext.Provider>
      </CodeNav.Provider>
      <Ladder
        K={geo.K}
        level={level}
        lock={lock}
        onPick={(l) => (lock === null ? zoomToLevel(l) : setLock(l))}
        onLock={(on) => setLock(on ? level : null)}
      />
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
          {menu.jumps ? (
            <>
              <div className="ctx-title">{menu.jumps.title}</div>
              <div className="ctx-jumps">
                {menu.jumps.items.map((j, i) => (
                  <button key={i} onClick={() => { setMenu(null); goTo(j.id, j.line); }}>
                    <span className="mono">{j.label}{j.tag && <i className="ctx-tag">{j.tag}</i>}</span>
                    <kbd>{j.where}</kbd>
                  </button>
                ))}
              </div>
            </>
          ) : menu.ids.length ? (
            <>
              {menu.ids.length === 1 && level < MAX_LEVEL && !isFrame(byId.get(menu.ids[0])) && (
                <button onClick={() => { setMenu(null); enter(menu.ids[0]); }}>{t("进入下一级", "Go a level deeper")}<kbd>{t("双击", "double-click")}</kbd></button>
              )}
              <button onClick={() => { setMenu(null); onAsk(menu.ids); }}>
                {menu.ids.length > 1 ? t(`问 AI 这 ${menu.ids.length} 个`, `Ask AI about these ${menu.ids.length}`) : t("问 AI", "Ask AI")}
              </button>
              <button onClick={() => { setMenu(null); show(menu.ids); }}>{menu.ids.length > 1 ? t("缩放到选区", "Zoom to selection") : t("缩放到这里", "Zoom here")}<kbd>⇧2</kbd></button>
              <button onClick={() => { setMenu(null); copyPaths(menu.ids); }}>{t("复制路径", "Copy path")}<kbd>⌘C</kbd></button>
              {anyMoved(menu.ids) && <button onClick={() => { setMenu(null); putBack(menu.ids); }}>{t("放回原处", "Put back")}</button>}
            </>
          ) : (
            <>
              <button onClick={() => { setMenu(null); zoomToLevel(1); }}>{t("看全图", "Whole map")}<kbd>⇧1</kbd></button>
              <button onClick={() => { setMenu(null); onSelect(items.map((n) => n.id)); }}>
                {t("全选", "Select all")}<kbd>⌘A</kbd>
              </button>
              {Object.keys(offsets).length > 0 && (
                <button onClick={() => { setMenu(null); putBack(null); }}>{t("全部放回原处", "Put everything back")}</button>
              )}
            </>
          )}
        </div>
      )}
      {toast && <div className="map-toast">{toast}</div>}
    </div>
  );
}

export function MapControls({ history, onStep, onFitView }: {
  history: ViewHistory | null;
  onStep: (direction: "back" | "forward") => void;
  onFitView?: () => void;
}) {
  return (
    <Controls showInteractive={false} onFitView={onFitView}>
      {(["back", "forward"] as const).map((direction) => {
        const back = direction === "back";
        const label = back ? t("后退", "Back") : t("前进", "Forward");
        return (
          <ControlButton key={direction} className="map-history" title={label} aria-label={label}
            disabled={!history?.[direction].length} onClick={() => onStep(direction)}>
            <svg viewBox="0 0 16 16" aria-hidden="true">
              <path transform={back ? undefined : "rotate(180 8 8)"} d="M7 1 0 8l7 7 1.5-1.5L4 9h12V7H4l4.5-4.5z" />
            </svg>
          </ControlButton>
        );
      })}
    </Controls>
  );
}

/** The scale: a log track from the whole map to the nearest zoom; its marks are where the whole
 * map switches level. Click a level to zoom there. */
function Ladder({ K, level, lock, onPick, onLock }: { K: number[]; level: number; lock: number | null; onPick: (l: number) => void; onLock: (on: boolean) => void }) {
  const zoom = useStore((s) => s.transform[2]);
  const lo = Math.log(Math.min(K[2] / 4, zoom));
  const hi = Math.log(MAX_ZOOM);
  const pos = (k: number) => Math.max(0, Math.min(1, (Math.log(k) - lo) / (hi - lo)));
  // tucked: only the track and the level numbers, the whole panel while the mouse is on it
  const [pinned, setPinned] = usePinned("scale");
  const { open, handlers } = useAutoHide(!pinned);
  const mini = !pinned && !open;
  return (
    <div
      className={`ladder ${lock !== null ? "locked" : ""} ${mini ? "mini" : ""}`}
      aria-label={t("比例尺和层级", "Scale and level")}
      {...handlers}
    >
      <div className="track">
        {K.slice(2).map((k, i) => (
          <div key={i} className="tick" style={{ top: `${pos(k) * 100}%` }} />
        ))}
        <div className="knob" style={{ top: `${pos(zoom) * 100}%` }} />
      </div>
      <div className="lv">
        {LEVELS.map((x, i) => (
          <button key={i} type="button" className={level === i + 1 ? "on" : ""} title={t(...x.sub)} onClick={() => onPick(i + 1)}>
            <i>{i + 1}</i>
            <span>{t(...x.name)}</span>
            <small>{t(...x.sub)}</small>
          </button>
        ))}
      </div>
      <label
        className="lock"
        title={t(
          "像离合器：勾上后缩放只改比例，不换层级；取消后回到当前比例对应的层级（快捷键 L）",
          "Like a clutch: ticked, zooming changes only the scale, not the level; unticked, the level follows the scale again (key L)",
        )}
      >
        <input type="checkbox" checked={lock !== null} onChange={(e) => onLock(e.target.checked)} />
        {t("固定层级", "Lock level")}
        <small>L</small>
      </label>
      <div className="cap">
        <span>
          {lock !== null
            ? t("已固定：缩放只改比例，点上面的层级可以换挡", "Locked: zoom changes only the scale; click a level above to shift")
            : t("双指缩放，过刻度整张图换层级", "Pinch to zoom; past a mark the whole map changes level")}
        </span>
        <button
          type="button"
          className={`icon-btn ${pinned ? "on" : ""}`}
          aria-pressed={pinned}
          title={
            pinned
              ? t("收成一根刻度条，鼠标移上来时展开", "Tuck it into a slim scale that opens when the mouse is on it")
              : t("一直展开", "Keep it open")
          }
          onClick={() => setPinned(!pinned)}
        >
          <Pin on={pinned} />
        </button>
      </div>
    </div>
  );
}
