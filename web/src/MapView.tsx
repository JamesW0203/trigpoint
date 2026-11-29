import { useEffect, useMemo, useRef, useState } from "react";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  type Edge,
  type Node,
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

function edgeStyle(tier: Tier, weight: number, active: boolean | null) {
  return {
    stroke: TIER_COLOR[tier],
    strokeWidth: Math.min(1 + Math.log2(1 + weight) * 0.6, 4),
    strokeDasharray: tier === "ambiguous" ? "6 4" : tier === "inferred" ? "2 4" : undefined,
    opacity: active === null ? 0.7 : active ? 1 : 0.1,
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
  selected: string | null;
  /** AI notes that landed after the map was laid out: shown in place, no new layout */
  aiNotes: Record<string, AiNoteRow>;
  onSelect: (id: string | null) => void;
  onOpenModule: (id: string) => void;
}

interface Laid {
  nodes: Node[];
  edges: Edge[];
}

export function MapView({ overview, moduleView, hideTests, showAmbiguous, showInferred, selected, aiNotes, onSelect, onOpenModule }: Props) {
  const [laid, setLaid] = useState<Laid>({ nodes: [], edges: [] });
  const { fitView } = useReactFlow();
  const fitted = useRef("");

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

  // ---- highlight the selection's neighbourhood, lay AI notes over it (cheap) -
  const { nodes, edges } = useMemo(() => {
    const withAi = (n: Node) => {
      const note = aiNotes[n.id];
      if (!note) return n.data;
      return n.type === "group" ? { ...n.data, ai_name: note.title, ai_summary: note.summary } : { ...n.data, ai_summary: note.summary };
    };
    const isGroup = selected !== null && laid.nodes.some((n) => n.id === selected && n.type === "group");
    if (!selected || isGroup) {
      return {
        nodes: laid.nodes.map((n) => ({ ...n, selected: n.id === selected, data: { ...withAi(n), dim: false } })),
        edges: laid.edges.map((e) => ({ ...e, style: edgeStyle(e.data!.tier as Tier, e.data!.weight as number, null) })),
      };
    }
    const near = new Set<string>([selected]);
    for (const e of laid.edges) {
      if (e.source === selected) near.add(e.target);
      if (e.target === selected) near.add(e.source);
    }
    return {
      nodes: laid.nodes.map((n) => ({
        ...n,
        selected: n.id === selected,
        data: { ...withAi(n), dim: n.type !== "group" && n.type !== "classgroup" && !near.has(n.id) },
      })),
      edges: laid.edges.map((e) => {
        const active = e.source === selected || e.target === selected;
        return { ...e, style: edgeStyle(e.data!.tier as Tier, e.data!.weight as number, active) };
      }),
    };
  }, [laid, selected, aiNotes]);

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      onNodeClick={(_, n) => onSelect(n.id)}
      onNodeDoubleClick={(_, n) => {
        if (n.type === "module") onOpenModule(n.id);
        const d = n.data as { kind?: string; module?: string };
        if (n.type === "symbol" && d.kind === "external" && d.module) onOpenModule(d.module);
      }}
      onPaneClick={() => onSelect(null)}
      zoomOnDoubleClick={false}
      nodesDraggable={false}
      nodesConnectable={false}
      minZoom={0.05}
      maxZoom={2.5}
      proOptions={{ hideAttribution: true }}
    >
      <Background gap={24} size={1} color="var(--grid)" />
      <Controls showInteractive={false} />
      <MiniMap pannable zoomable nodeColor={(n) => (n.type === "group" || n.type === "classgroup" ? "transparent" : "var(--minimap-node)")} />
    </ReactFlow>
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
      selectable: false,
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
