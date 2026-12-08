import { useEffect, useMemo, useState } from "react";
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
import type { FileNode, Language, MapEdge, ModuleView, Overview, PackageNode, PackageView, Tier } from "./api";
import { layoutGraph } from "./layout";

const TEST_DIRS = new Set(["tests", "test", "__tests__", "spec", "e2e"]);

/** Test code, by the usual folder and file names of Python, TypeScript and JavaScript projects. */
export function isTestPath(path: string): boolean {
  const parts = path.split("/");
  const name = parts[parts.length - 1];
  return (
    parts.slice(0, -1).some((p) => TEST_DIRS.has(p)) ||
    /^test_.*\.py$|_test\.py$|^conftest\.py$|\.(test|spec)\.[cm]?[jt]sx?$/.test(name)
  );
}

const isTestPackage = (id: string) => id.split("/").some((p) => TEST_DIRS.has(p));

export const LANGUAGE_BADGE: Record<Language, string> = { python: "PY", typescript: "TS", javascript: "JS" };

/** What the map shows: all packages, one package's files, or one file's symbols. */
export type MapLevel =
  | { kind: "overview"; data: Overview }
  | { kind: "package"; data: PackageView }
  | { kind: "module"; data: ModuleView };

/* ------------------------------------------------------------------------- */
/* node renderers                                                             */
/* ------------------------------------------------------------------------- */

function CoverageBar({ value, analyzed }: { value: number | null; analyzed: boolean }) {
  if (!analyzed) return <div className="cov cov-none" title="打开所在的包时计算调用关系" />;
  if (value === null) return <div className="cov cov-none" title="没有可能指向仓库内部的调用" />;
  return (
    <div className="cov" title={`调用边解析率 ${(value * 100).toFixed(0)}%`}>
      <div style={{ width: `${Math.max(4, value * 100)}%` }} />
    </div>
  );
}

type PackageData = PackageNode & { dim?: boolean } & Record<string, unknown>;

function PackageCard({ data, selected }: NodeProps<Node<PackageData>>) {
  const languages = Object.keys(data.languages) as Language[];
  return (
    <div className={`mod pkg ${selected ? "sel" : ""} ${data.dim ? "dim" : ""} ${data.parse_errors ? "err" : ""}`}>
      <Handle type="target" position={Position.Left} />
      <div className="mod-name">
        {languages.map((l) => (
          <span key={l} className={`lang lang-${l}`}>
            {LANGUAGE_BADGE[l]}
          </span>
        ))}
        {data.label}
      </div>
      <div className="mod-meta">
        <span>{data.files} 文件</span>
        <span>{data.loc} 行</span>
        {data.id !== data.label && <span className="mod-path">{data.id}</span>}
      </div>
      <CoverageBar value={data.coverage} analyzed={data.analyzed_files > 0} />
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

type FileData = FileNode & { dim?: boolean } & Record<string, unknown>;

function FileCard({ data, selected }: NodeProps<Node<FileData>>) {
  return (
    <div className={`mod ${selected ? "sel" : ""} ${data.dim ? "dim" : ""} ${data.parse_error ? "err" : ""}`}>
      <Handle type="target" position={Position.Left} />
      <div className="mod-name">
        <span className={`lang lang-${data.language}`}>{LANGUAGE_BADGE[data.language]}</span>
        {data.label}
      </div>
      <div className="mod-meta">
        {data.classes > 0 && <span>{data.classes} 类</span>}
        <span>{data.functions} 函数</span>
        <span>{data.loc} 行</span>
      </div>
      <CoverageBar value={data.coverage} analyzed={data.analyzed} />
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

function GroupBox({ data }: NodeProps<Node<{ label: string; full: string }>>) {
  return (
    <div className="grp" title={data.full}>
      <span className="grp-label">{data.label}</span>
    </div>
  );
}

type SymData = { label: string; kind: string; signature?: string; dim?: boolean };

const KIND_BADGE: Record<string, string> = { class: "C", function: "f", method: "m", object: "o", external: "↗", package: "▣" };

function SymbolCard({ data, selected }: NodeProps<Node<SymData>>) {
  return (
    <div className={`sym kind-${data.kind} ${selected ? "sel" : ""} ${data.dim ? "dim" : ""}`} title={data.signature}>
      <Handle type="target" position={Position.Left} />
      <span className="badge">{KIND_BADGE[data.kind] ?? "?"}</span>
      <span className="sym-name">{data.label}</span>
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

const nodeTypes = { package: PackageCard, file: FileCard, group: GroupBox, symbol: SymbolCard, classgroup: GroupBox };
const isGroupType = (type: string | undefined) => type === "group" || type === "classgroup";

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

function flowEdge(e: MapEdge): Edge {
  const weight = e.imports + e.inherits + e.calls.resolved + e.calls.ambiguous + (e.calls.inferred ?? 0);
  return {
    id: e.id,
    source: e.source,
    target: e.target,
    data: { tier: e.tier, weight },
    markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14, color: TIER_COLOR[e.tier] },
  };
}

/* ------------------------------------------------------------------------- */
/* view                                                                       */
/* ------------------------------------------------------------------------- */

interface Props {
  level: MapLevel | null;
  hideTests: boolean;
  showAmbiguous: boolean;
  selected: string | null;
  onSelect: (id: string | null) => void;
  onOpen: (kind: "package" | "module", id: string) => void;
}

interface Laid {
  nodes: Node[];
  edges: Edge[];
}

export function MapView({ level, hideTests, showAmbiguous, selected, onSelect, onOpen }: Props) {
  const [laid, setLaid] = useState<Laid>({ nodes: [], edges: [] });
  const { fitView } = useReactFlow();

  // ---- layout (expensive: only when the graph itself changes) -------------
  useEffect(() => {
    if (!level) return;
    let cancelled = false;
    (async () => {
      const result =
        level.kind === "overview"
          ? await layoutPackages(level.data, hideTests)
          : level.kind === "package"
            ? await layoutFiles(level.data, hideTests, showAmbiguous)
            : await layoutModule(level.data, showAmbiguous, hideTests);
      if (!cancelled) {
        setLaid(result);
        setTimeout(() => fitView({ padding: 0.08, duration: 300 }), 30);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [level, hideTests, showAmbiguous, fitView]);

  // ---- highlight the selection's neighbourhood (cheap) --------------------
  const { nodes, edges } = useMemo(() => {
    if (!selected) {
      return {
        nodes: laid.nodes.map((n) => ({ ...n, selected: false, data: { ...n.data, dim: false } })),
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
        data: { ...n.data, dim: !isGroupType(n.type) && !near.has(n.id) },
      })),
      edges: laid.edges.map((e) => {
        const active = e.source === selected || e.target === selected;
        return { ...e, style: edgeStyle(e.data!.tier as Tier, e.data!.weight as number, active) };
      }),
    };
  }, [laid, selected]);

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      onNodeClick={(_, n) => {
        if (n.type === "group") return;
        onSelect(n.id);
      }}
      onNodeDoubleClick={(_, n) => {
        const d = n.data as { kind?: string; module?: string; package?: string };
        if (n.type === "package") onOpen("package", n.id);
        else if (n.type === "file") onOpen("module", n.id);
        else if (n.type === "symbol" && d.kind === "package" && d.package) onOpen("package", d.package);
        else if (n.type === "symbol" && d.kind === "external" && d.module) onOpen("module", d.module);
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
      <MiniMap pannable zoomable nodeColor={(n) => (isGroupType(n.type) ? "transparent" : "var(--minimap-node)")} />
    </ReactFlow>
  );
}

/* ------------------------------------------------------------------------- */
/* layout builders                                                            */
/* ------------------------------------------------------------------------- */

const CARD_W = 200;
const CARD_H = 70;

async function layoutPackages(ov: Overview, hideTests: boolean): Promise<Laid> {
  const packages = ov.nodes.filter((p) => !(hideTests && isTestPackage(p.id)));
  const keep = new Set(packages.map((p) => p.id));
  const edgesIn = ov.edges.filter((e) => keep.has(e.source) && keep.has(e.target));
  const { boxes } = await layoutGraph(
    [],
    packages.map((p) => ({ id: p.id, group: null, width: CARD_W, height: CARD_H })),
    edgesIn,
  );
  const nodes: Node[] = packages
    .filter((p) => boxes.has(p.id))
    .map((p) => {
      const b = boxes.get(p.id)!;
      return { id: p.id, type: "package", position: { x: b.x, y: b.y }, data: { ...p }, width: CARD_W, height: CARD_H };
    });
  return { nodes, edges: edgesIn.map(flowEdge) };
}

async function layoutFiles(pv: PackageView, hideTests: boolean, showAmbiguous: boolean): Promise<Laid> {
  const files = pv.nodes.filter((f) => !(hideTests && isTestPath(f.id)));
  const outside = pv.external.filter((x) => !(hideTests && isTestPackage(x.package)));
  const keep = new Set([...files.map((f) => f.id), ...outside.map((x) => x.id)]);
  const edgesIn = pv.edges.filter(
    (e) => keep.has(e.source) && keep.has(e.target) && (showAmbiguous || e.tier !== "ambiguous"),
  );
  const linked = new Set(edgesIn.flatMap((e) => [e.source, e.target]));
  const neighbours = outside.filter((x) => linked.has(x.id));
  const { boxes, groupOrder, parentOf } = await layoutGraph(
    pv.groups.map((g) => ({ id: g.id, parent: g.parent })),
    [
      ...files.map((f) => ({ id: f.id, group: f.group, width: CARD_W, height: CARD_H })),
      ...neighbours.map((x) => ({ id: x.id, group: null, width: CARD_W, height: 30 })),
    ],
    edgesIn,
  );
  const groupById = new Map(pv.groups.map((g) => [g.id, g]));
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
      data: { label: g.label, full: g.full },
      selectable: false,
      zIndex: -1,
    });
  }
  for (const f of files) {
    const b = boxes.get(f.id);
    if (!b) continue;
    nodes.push({
      id: f.id,
      type: "file",
      position: { x: b.x, y: b.y },
      parentId: parentOf.get(f.id) ?? undefined,
      data: { ...f },
      width: CARD_W,
      height: CARD_H,
    });
  }
  for (const x of neighbours) {
    const b = boxes.get(x.id);
    if (!b) continue;
    nodes.push({
      id: x.id,
      type: "symbol",
      position: { x: b.x, y: b.y },
      width: b.width,
      height: b.height,
      data: { label: x.label, kind: "package", package: x.package, signature: `包 ${x.package}（双击打开）` },
    });
  }
  return { nodes, edges: edgesIn.map(flowEdge) };
}

const SYM_W = 170;
const SYM_H = 30;

async function layoutModule(mvIn: ModuleView, showAmbiguous: boolean, hideTests: boolean): Promise<Laid> {
  const testExt = new Set(mvIn.external.filter((x) => hideTests && isTestPath(x.module)).map((x) => x.id));
  const edgesKept = mvIn.edges.filter(
    (e) => (showAmbiguous || e.tier !== "ambiguous") && !testExt.has(e.source) && !testExt.has(e.target),
  );
  const linked = new Set(edgesKept.flatMap((e) => [e.source, e.target]));
  const mv = { ...mvIn, edges: edgesKept, external: mvIn.external.filter((x) => linked.has(x.id)) };
  const containerKinds = new Set(["class", "object"]);
  const containers = new Set(mv.nodes.filter((n) => containerKinds.has(n.kind)).map((n) => n.id));
  // a class (or object of functions) becomes a group when it has members; otherwise a plain node
  const withMembers = new Set(mv.nodes.filter((n) => n.parent && containers.has(n.parent)).map((n) => n.parent!));
  const groups = [...withMembers].map((id) => {
    const parent = mv.nodes.find((n) => n.id === id)?.parent;
    return { id, parent: parent && withMembers.has(parent) ? parent : null };
  });
  const leafSyms = mv.nodes.filter((n) => !withMembers.has(n.id));
  const layoutNodes = [
    ...leafSyms.map((n) => ({
      id: n.id,
      group: n.parent && withMembers.has(n.parent) ? n.parent : null,
      width: SYM_W,
      height: SYM_H,
    })),
    ...mv.external.map((x) => ({ id: x.id, group: null, width: SYM_W + 40, height: SYM_H })),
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
      data: { label: s.kind === "class" ? `class ${s.label}` : s.label, full: s.signature },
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
      data: { label: n.label, kind: n.kind, signature: n.signature },
    });
  }
  for (const x of mv.external) {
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
