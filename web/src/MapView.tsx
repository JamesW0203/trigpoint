import { useCallback, useEffect, useMemo, useRef, useState } from "react";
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
} from "@xyflow/react";
import type { AiNoteRow, ModuleNode, ModuleView, Overview, Tier } from "./api";
import { layoutGraph } from "./layout";

const TEST_PARTS = new Set(["tests", "test", "__tests__", "spec", "__mocks__", "conftest", "e2e"]);
/** Judge by file path, not id: a Python id drops directories that are not packages
 * (tests/test_apps/cliapp/app.py is `cliapp.app`), so the id alone misses most test trees. */
export const isTestModule = (file: string) =>
  file.split(/[./#]/).some((p) => TEST_PARTS.has(p) || p.startsWith("test_") || p.endsWith("_test"));

export const LANG_SHORT: Record<string, string> = { python: "py", typescript: "ts", javascript: "js", c: "c", cpp: "c++" };

/* ------------------------------------------------------------------------- */
/* node renderers                                                             */
/* ------------------------------------------------------------------------- */

function CoverageBar({ value }: { value: number | null }) {
  if (value === null) return <div className="cov cov-none" title="没有可能指向仓库内部的调用" />;
  return (
    <div className="cov" title={`调用边解析率 ${(value * 100).toFixed(0)}%`}>
      <div style={{ width: `${Math.max(4, value * 100)}%` }} />
    </div>
  );
}

type ModuleData = ModuleNode & { dim?: boolean } & Record<string, unknown>;

function ModuleCard({ data, selected }: NodeProps<Node<ModuleData>>) {
  return (
    <div
      className={`mod ${selected ? "sel" : ""} ${data.dim ? "dim" : ""} ${data.parse_error ? "err" : ""}`}
      title={data.ai_summary ? `AI 摘要：${data.ai_summary}` : data.doc || (data.main?.length ? `主要定义：${data.main.join("、")}` : undefined)}
    >
      <Handle type="target" position={Position.Left} />
      <div className="mod-name">{data.label}</div>
      <div className="mod-meta">
        <span className={`lang lang-${data.lang}`}>{LANG_SHORT[data.lang] ?? data.lang}</span>
        {data.classes > 0 && <span>{data.classes} 类</span>}
        <span>{data.functions} 函数</span>
        <span>{data.loc} 行</span>
      </div>
      <CoverageBar value={data.coverage} />
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

type GroupData = { label: string; full: string; ai_name?: string; ai_summary?: string };

function GroupBox({ data, selected }: NodeProps<Node<GroupData>>) {
  const tip = [data.full, data.ai_summary && `AI：${data.ai_summary}`].filter(Boolean).join("\n");
  return (
    <div className={`grp ${selected ? "sel" : ""}`} title={tip}>
      <span className="grp-label">
        {data.ai_name ? (
          <>
            <span className="grp-ai">{data.ai_name}</span>
            <span className="grp-path">{data.label}</span>
          </>
        ) : (
          data.label
        )}
      </span>
    </div>
  );
}

type SymData = { label: string; kind: string; signature?: string; ai_summary?: string; dim?: boolean; direction?: string };

const KIND_BADGE: Record<string, string> = { class: "C", object: "O", function: "f", method: "m", external: "↗" };

function SymbolCard({ data, selected }: NodeProps<Node<SymData>>) {
  return (
    <div
      className={`sym kind-${data.kind} ${selected ? "sel" : ""} ${data.dim ? "dim" : ""}`}
      title={[data.signature, data.ai_summary && `AI：${data.ai_summary}`].filter(Boolean).join("\n")}
    >
      <Handle type="target" position={Position.Left} />
      <span className="badge">{KIND_BADGE[data.kind] ?? "?"}</span>
      <span className="sym-name">{data.label}</span>
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

const nodeTypes = { module: ModuleCard, group: GroupBox, symbol: SymbolCard, classgroup: GroupBox };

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
  const width = Math.min(1 + Math.log2(1 + weight) * 0.6, 4);
  return {
    stroke: TIER_COLOR[tier],
    strokeWidth: mode === "focus" ? width + 0.8 : width,
    strokeDasharray: tier === "ambiguous" ? "6 4" : tier === "inferred" ? "2 4" : undefined,
    opacity: mode === null ? 0.7 : mode === "focus" ? 1 : mode === "side" ? 0.4 : 0.08,
  };
}

/* ------------------------------------------------------------------------- */
/* views                                                                      */
/* ------------------------------------------------------------------------- */

interface Props {
  overview: Overview | null;
  moduleView: ModuleView | null;
  hideTests: boolean;
  showAmbiguous: boolean;
  showInferred: boolean;
  /** selected node ids: one block, or a box selection */
  selection: string[];
  /** where the blocks the user dragged are remembered (one key per repo and view) */
  storeKey: string;
  /** AI notes that landed after the map was laid out: shown in place, no new layout */
  aiNotes: Record<string, AiNoteRow>;
  onSelect: (ids: string[]) => void;
  /** ask the AI about these blocks (switches to the Q&A panel) */
  onAsk: (ids: string[]) => void;
  onOpenModule: (id: string) => void;
}

interface Laid {
  nodes: Node[];
  edges: Edge[];
}

/** How far the user dragged a block from where the layout put it. Stored as an offset, not a
 * position, so a block stays where it was put relative to its home when the layout shifts. */
type Offsets = Record<string, { dx: number; dy: number }>;

const isContainer = (n: Node | undefined) => n?.type === "group" || n?.type === "classgroup";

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

/** What "copy path" puts on the clipboard for a block. */
function pathOf(n: Node): string {
  const d = n.data as { file?: string; full?: string };
  if (n.type === "module" && d.file) return d.file;
  if (n.type === "group" && d.full) return d.full;
  return n.id;
}

const typing = (t: EventTarget | null) =>
  t instanceof HTMLElement && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName));

interface Menu {
  x: number;
  y: number;
  ids: string[]; // empty: the menu of the empty canvas
}

export function MapView({
  overview, moduleView, hideTests, showAmbiguous, showInferred, selection, storeKey, aiNotes, onSelect, onAsk, onOpenModule,
}: Props) {
  const [laid, setLaid] = useState<Laid>({ nodes: [], edges: [] });
  const { fitView } = useReactFlow();
  const fitted = useRef("");
  const boxing = useRef(false);
  // the selection as of the last change React Flow reported: it can report a click as two batches
  // (deselect all, then select one) before React renders again, so the prop alone may be stale
  const selRef = useRef(selection);
  selRef.current = selection;
  const [menu, setMenu] = useState<Menu | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  // ---- dragged blocks, remembered per repo and view ------------------------
  const [moved, setMoved] = useState<{ key: string; o: Offsets }>(() => ({ key: storeKey, o: loadOffsets(storeKey) }));
  if (moved.key !== storeKey) setMoved({ key: storeKey, o: loadOffsets(storeKey) });
  const offsets = moved.o;
  /** `save`: write to localStorage too (not on every mouse move of a drag, only when it ends) */
  const setOffsets = useCallback(
    (o: Offsets, save = true) => {
      setMoved({ key: storeKey, o });
      if (save) saveOffsets(storeKey, o);
    },
    [storeKey],
  );

  // ---- layout (expensive: only when the graph itself changes) -------------
  useEffect(() => {
    let cancelled = false;
    (async () => {
      let result: Laid;
      if (moduleView) result = await layoutModule(moduleView, showAmbiguous, hideTests, showInferred);
      else if (overview) result = await layoutOverview(overview, hideTests, showAmbiguous, showInferred);
      else return;
      if (!cancelled) {
        setLaid(result);
        // Re-fit when the view, its toggles or its set of nodes change, but not when only labels
        // change: AI notes landing mid-run must not yank the viewport back while someone is zoomed in.
        const shape = [moduleView?.module.id ?? "", hideTests, showAmbiguous, showInferred,
          ...result.nodes.map((n) => n.id).sort()].join("\n");
        if (shape !== fitted.current) {
          fitted.current = shape;
          setTimeout(() => fitView({ padding: 0.08, duration: 300 }), 30);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [overview, moduleView, hideTests, showAmbiguous, showInferred, fitView]);

  const byId = useMemo(() => new Map(laid.nodes.map((n) => [n.id, n])), [laid]);

  // ---- what the selection covers, and how it links (cheap) ----------------
  const focus = useMemo(() => {
    const sel = new Set(selection.filter((id) => byId.has(id)));
    // a single directory or class shows its own panel and leaves the map as it is
    if (sel.size === 0 || (sel.size === 1 && isContainer(byId.get([...sel][0])))) return null;
    // a selected container stands for every block inside it
    const kids = new Map<string, string[]>();
    for (const n of laid.nodes) if (n.parentId) kids.set(n.parentId, [...(kids.get(n.parentId) ?? []), n.id]);
    const covered = new Set<string>();
    const add = (id: string) => {
      covered.add(id);
      for (const k of kids.get(id) ?? []) add(k);
    };
    sel.forEach(add);
    const inner: Edge[] = [];
    const outer: Edge[] = [];
    const near = new Set(covered);
    for (const e of laid.edges) {
      const a = covered.has(e.source);
      const b = covered.has(e.target);
      if (a && b) inner.push(e);
      else if (a || b) {
        outer.push(e);
        near.add(a ? e.target : e.source);
      }
    }
    return { multi: sel.size > 1, covered, near, inner: new Set(inner.map((e) => e.id)), outer: new Set(outer.map((e) => e.id)) };
  }, [selection, byId, laid]);

  // ---- the nodes and edges as drawn ----------------------------------------
  // Everything but the position, so a drag (one offset change per mouse move) keeps every node's
  // data object and React Flow doesn't re-render the cards.
  const styled = useMemo(() => {
    const sel = new Set(selection);
    const withAi = (n: Node) => {
      const note = aiNotes[n.id];
      if (!note) return n.data;
      return n.type === "group" ? { ...n.data, ai_name: note.title, ai_summary: note.summary } : { ...n.data, ai_summary: note.summary };
    };
    return laid.nodes.map((n) => ({
      ...n,
      selected: sel.has(n.id),
      // a block moves only once it is selected: dragging an unselected block does nothing
      draggable: sel.has(n.id),
      data: { ...withAi(n), dim: focus !== null && !isContainer(n) && !focus.near.has(n.id) },
    }));
  }, [laid, selection, aiNotes, focus]);

  const nodes = useMemo(
    () =>
      styled.map((n) => {
        const off = offsets[n.id];
        return off ? { ...n, position: { x: n.position.x + off.dx, y: n.position.y + off.dy } } : n;
      }),
    [styled, offsets],
  );

  const edges = useMemo(() => {
    return laid.edges.map((e) => {
      const tier = e.data!.tier as Tier;
      const weight = e.data!.weight as number;
      if (!focus) return { ...e, style: edgeStyle(tier, weight, null) };
      // one block: its links stand out; a box selection: links inside it stand out, links to the
      // rest of the map stay visible but quieter (no animation: dashes already mean the edge tier)
      const mode = focus.inner.has(e.id) ? "focus" : focus.outer.has(e.id) ? (focus.multi ? "side" : "focus") : "off";
      return { ...e, style: edgeStyle(tier, weight, mode) };
    });
  }, [laid, focus]);

  // ---- actions on a selection ---------------------------------------------
  const present = useCallback((ids: string[]) => ids.filter((id) => byId.has(id)), [byId]);
  const flash = useCallback((text: string) => {
    setToast(text);
    setTimeout(() => setToast((t) => (t === text ? null : t)), 1800);
  }, []);
  const zoomTo = useCallback(
    (ids: string[]) => fitView({ nodes: present(ids).map((id) => ({ id })), padding: 0.25, duration: 300, maxZoom: 1.5 }),
    [fitView, present],
  );
  const copyPaths = useCallback(
    (ids: string[]) => {
      const paths = [...new Set(present(ids).map((id) => pathOf(byId.get(id)!)))];
      if (!paths.length) return;
      if (!navigator.clipboard) return flash("浏览器不允许写剪贴板"); // only on 127.0.0.1 / https
      navigator.clipboard.writeText(paths.join("\n")).then(
        () => flash(paths.length > 1 ? `已复制 ${paths.length} 条路径` : `已复制 ${paths[0]}`),
        () => flash("浏览器不允许写剪贴板"),
      );
    },
    [byId, present, flash],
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
          // a box takes blocks, not the directories or classes around them
          if (c.selected && boxing.current && isContainer(byId.get(c.id))) continue;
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
          else delete next[c.id]; // back home: nothing to put back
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

  // ---- the right-click menu closes on any press outside it -----------------
  useEffect(() => {
    if (!menu) return;
    const close = (e: PointerEvent) => {
      if (!(e.target instanceof Element && e.target.closest(".ctx-menu"))) setMenu(null);
    };
    window.addEventListener("pointerdown", close, true);
    return () => window.removeEventListener("pointerdown", close, true);
  }, [menu]);

  // ---- keyboard: Esc, ⇧2, ⌘A, ⌘C -------------------------------------------
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (typing(e.target)) return;
      const mod = e.metaKey || e.ctrlKey;
      if (e.key === "Escape") {
        setMenu(null);
        onSelect([]);
      } else if (e.shiftKey && e.code === "Digit2" && selection.length) {
        e.preventDefault();
        zoomTo(selection);
      } else if (mod && e.key.toLowerCase() === "a") {
        e.preventDefault();
        onSelect(laid.nodes.filter((n) => !isContainer(n)).map((n) => n.id));
      } else if (mod && e.key.toLowerCase() === "c" && selection.length && !window.getSelection()?.toString()) {
        e.preventDefault();
        copyPaths(selection);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selection, laid, onSelect, zoomTo, copyPaths]);

  const selIds = present(selection);
  const multi = selIds.length > 1;

  return (
    <>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        onNodeClick={() => setMenu(null)}
        onNodeDoubleClick={(_, n) => {
          if (n.type === "module") onOpenModule(n.id);
          const d = n.data as { kind?: string; module?: string };
          if (n.type === "symbol" && d.kind === "external" && d.module) onOpenModule(d.module);
        }}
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
        // Figma-style: two-finger swipe / mouse wheel pans, pinch or ⌘/Ctrl + wheel zooms,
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
        minZoom={0.05}
        maxZoom={2.5}
        proOptions={{ hideAttribution: true }}
      >
        <Background gap={24} size={1} color="var(--grid)" />
        <Controls showInteractive={false} />
        <MiniMap pannable zoomable nodeColor={(n) => (isContainer(n) ? "transparent" : "var(--minimap-node)")} />
        <NodeToolbar nodeId={selIds} isVisible={multi && !menu} position={Position.Top} className="sel-bar">
          <span className="sel-count" title="选区内部的连线加粗高亮；和选区外相连的连线变淡">
            {selIds.length} 个 · 内部 {focus?.inner.size ?? 0} 条连线 · 对外 {focus?.outer.size ?? 0} 条
          </span>
          <button onClick={() => onAsk(selIds)}>问 AI</button>
          <button onClick={() => zoomTo(selIds)} title="⇧2">缩放到选区</button>
          <button onClick={() => copyPaths(selIds)} title="⌘C">复制路径</button>
          {anyMoved(selIds) && <button onClick={() => putBack(selIds)}>放回原处</button>}
        </NodeToolbar>
      </ReactFlow>
      {menu && (
        <div
          className="ctx-menu"
          ref={(el) => {
            if (!el) return;
            // open toward the inside of the window near its right or bottom edge
            const r = el.getBoundingClientRect();
            el.style.left = `${Math.max(4, Math.min(menu.x, window.innerWidth - r.width - 4))}px`;
            el.style.top = `${Math.max(4, Math.min(menu.y, window.innerHeight - r.height - 4))}px`;
          }}
          style={{ left: menu.x, top: menu.y }}
          onContextMenu={(e) => e.preventDefault()}
        >
          {menu.ids.length ? (
            <>
              <button onClick={() => { setMenu(null); onAsk(menu.ids); }}>
                {menu.ids.length > 1 ? `问 AI 这 ${menu.ids.length} 个` : "问 AI"}
              </button>
              <button onClick={() => { setMenu(null); zoomTo(menu.ids); }}>缩放到{menu.ids.length > 1 ? "选区" : "这里"}<kbd>⇧2</kbd></button>
              <button onClick={() => { setMenu(null); copyPaths(menu.ids); }}>复制路径<kbd>⌘C</kbd></button>
              {anyMoved(menu.ids) && <button onClick={() => { setMenu(null); putBack(menu.ids); }}>放回原处</button>}
            </>
          ) : (
            <>
              <button onClick={() => { setMenu(null); fitView({ padding: 0.08, duration: 300 }); }}>看全图</button>
              <button onClick={() => { setMenu(null); onSelect(laid.nodes.filter((n) => !isContainer(n)).map((n) => n.id)); }}>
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
    </>
  );
}

/* ------------------------------------------------------------------------- */
/* layout builders                                                            */
/* ------------------------------------------------------------------------- */

const MOD_W = 184;
const MOD_H = 66;

async function layoutOverview(ov: Overview, hideTests: boolean, showAmbiguous: boolean, showInferred: boolean): Promise<Laid> {
  const mods = ov.nodes.filter((n) => !(hideTests && isTestModule(n.file)));
  const keep = new Set(mods.map((m) => m.id));
  const edgesIn = ov.edges
    // with AI edges hidden, a pair the AI picked among candidates falls back to its static tier
    .map((e) => (e.tier === "inferred" && !showInferred && e.calls.ambiguous ? { ...e, tier: "ambiguous" as Tier } : e))
    .filter(
      (e) =>
        keep.has(e.source) &&
        keep.has(e.target) &&
        (showAmbiguous || e.tier !== "ambiguous") &&
        (showInferred || e.tier !== "inferred"),
    );
  const { boxes, groupOrder, parentOf } = await layoutGraph(
    ov.groups.map((g) => ({ id: g.id, parent: g.parent })),
    mods.map((m) => ({ id: m.id, group: m.group, width: MOD_W, height: MOD_H })),
    edgesIn,
  );
  const groupById = new Map(ov.groups.map((g) => [g.id, g]));
  const nodes: Node[] = [];
  for (const gid of groupOrder) {
    const b = boxes.get(gid)!;
    const g = groupById.get(gid)!;
    nodes.push({
      id: gid,
      type: "group",
      position: { x: b.x, y: b.y },
      style: { width: b.width, height: b.height },
      parentId: parentOf.get(gid) ?? undefined,
      data: { label: g.label, full: g.full, ai_name: g.ai_name, ai_summary: g.ai_summary },
      zIndex: -1,
    });
  }
  for (const m of mods) {
    const b = boxes.get(m.id);
    if (!b) continue;
    nodes.push({
      id: m.id,
      type: "module",
      position: { x: b.x, y: b.y },
      parentId: parentOf.get(m.id) ?? undefined,
      data: { ...m },
      width: MOD_W,
      height: MOD_H,
    });
  }
  const edges: Edge[] = edgesIn.map((e) => {
    const weight = e.imports + e.inherits + e.calls.resolved + e.calls.ambiguous + (e.calls.inferred ?? 0);
    return {
      id: e.id,
      source: e.source,
      target: e.target,
      data: { tier: e.tier, weight },
      markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14, color: TIER_COLOR[e.tier] },
    };
  });
  return { nodes, edges };
}

const SYM_W = 170;
const SYM_H = 30;

async function layoutModule(mvIn: ModuleView, showAmbiguous: boolean, hideTests: boolean, showInferred: boolean): Promise<Laid> {
  const testExt = new Set(mvIn.external.filter((x) => hideTests && isTestModule(x.file ?? x.module)).map((x) => x.id));
  const edgesKept = mvIn.edges.filter(
    (e) =>
      (showAmbiguous || e.tier !== "ambiguous") &&
      (showInferred || e.tier !== "inferred") &&
      !testExt.has(e.source) &&
      !testExt.has(e.target),
  );
  const linked = new Set(edgesKept.flatMap((e) => [e.source, e.target]));
  const mv = { ...mvIn, edges: edgesKept, external: mvIn.external.filter((x) => linked.has(x.id)) };
  // classes and object literals with methods (`export const api = { get() {} }`) are containers
  const classes = mv.nodes.filter((n) => n.kind === "class" || n.kind === "object");
  const classIds = new Set(classes.map((c) => c.id));
  // a class becomes a group when it has methods; otherwise a plain node
  const classWithMembers = new Set(mv.nodes.filter((n) => n.parent && classIds.has(n.parent)).map((n) => n.parent!));
  const groups = [...classWithMembers].map((id) => {
    const parent = mv.nodes.find((n) => n.id === id)?.parent;
    return { id, parent: parent && classWithMembers.has(parent) ? parent : null };
  });
  const leafSyms = mv.nodes.filter((n) => !classWithMembers.has(n.id));
  const extIn = mv.external.filter((x) => x.direction === "in");
  const extOut = mv.external.filter((x) => x.direction === "out");
  const layoutNodes = [
    ...leafSyms.map((n) => ({
      id: n.id,
      group: n.parent && classWithMembers.has(n.parent) ? n.parent : null,
      width: SYM_W,
      height: SYM_H,
    })),
    ...extIn.map((x) => ({ id: x.id, group: null, width: SYM_W + 40, height: SYM_H })),
    ...extOut.map((x) => ({ id: x.id, group: null, width: SYM_W + 40, height: SYM_H })),
  ];
  // calls into a class (constructor) land on the class box
  const { boxes, groupOrder, parentOf } = await layoutGraph(groups, layoutNodes, mv.edges);
  const byId = new Map(mv.nodes.map((n) => [n.id, n]));
  const nodes: Node[] = [];
  for (const gid of groupOrder) {
    const b = boxes.get(gid)!;
    const s = byId.get(gid)!;
    nodes.push({
      id: gid,
      type: "classgroup",
      position: { x: b.x, y: b.y },
      style: { width: b.width, height: b.height },
      parentId: parentOf.get(gid) ?? undefined,
      data: { label: `${s.kind === "object" ? "object" : "class"} ${s.label}`, full: s.signature },
      className: "classgroup",
      zIndex: -1,
    });
  }
  for (const n of leafSyms) {
    const b = boxes.get(n.id);
    if (!b) continue;
    nodes.push({
      id: n.id,
      type: "symbol",
      position: { x: b.x, y: b.y },
      parentId: parentOf.get(n.id) ?? undefined,
      width: b.width,
      height: b.height,
      data: { label: n.label, kind: n.kind, signature: n.signature, ai_summary: n.ai_summary },
    });
  }
  for (const x of [...extIn, ...extOut]) {
    const b = boxes.get(x.id);
    if (!b) continue;
    nodes.push({
      id: x.id,
      type: "symbol",
      position: { x: b.x, y: b.y },
      width: b.width,
      height: b.height,
      data: { label: x.label, kind: "external", module: x.module, signature: x.id },
    });
  }
  const present = new Set(nodes.map((n) => n.id));
  const edges: Edge[] = mv.edges
    .filter((e) => present.has(e.source) && present.has(e.target) && e.source !== e.target)
    .map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      data: { tier: e.tier, weight: e.count },
      markerEnd: { type: MarkerType.ArrowClosed, width: 12, height: 12, color: TIER_COLOR[e.tier] },
    }));
  return { nodes, edges };
}
