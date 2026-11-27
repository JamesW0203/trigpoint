import ELK from "elkjs/lib/elk.bundled.js";

const elk = new ELK();

export interface LayoutGroup {
  id: string;
  parent: string | null;
}
export interface LayoutNode {
  id: string;
  group: string | null;
  width: number;
  height: number;
}
export interface LayoutEdge {
  id: string;
  source: string;
  target: string;
}
export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

interface ElkNode {
  id: string;
  width?: number;
  height?: number;
  x?: number;
  y?: number;
  children?: ElkNode[];
  layoutOptions?: Record<string, string>;
}

const ROOT_OPTIONS: Record<string, string> = {
  "elk.algorithm": "layered",
  "elk.direction": "RIGHT",
  "elk.hierarchyHandling": "INCLUDE_CHILDREN",
  "elk.layered.spacing.nodeNodeBetweenLayers": "56",
  "elk.spacing.nodeNode": "22",
  "elk.layered.nodePlacement.strategy": "BRANDES_KOEPF",
  "elk.layered.considerModelOrder.strategy": "NODES_AND_EDGES",
  "elk.edgeRouting": "SPLINES",
};

const GROUP_OPTIONS: Record<string, string> = {
  "elk.padding": "[top=34,left=14,bottom=14,right=14]",
};

/**
 * Lay out nodes inside nested groups with ELK. Positions come back relative to
 * the parent group, which is what React Flow expects for `parentId` children.
 * Empty groups are dropped.
 */
export async function layoutGraph(groups: LayoutGroup[], nodes: LayoutNode[], edges: LayoutEdge[]) {
  const elkGroups = new Map<string, ElkNode>();
  for (const g of groups) elkGroups.set(g.id, { id: g.id, children: [], layoutOptions: GROUP_OPTIONS });
  const root: ElkNode = { id: "__root__", children: [], layoutOptions: ROOT_OPTIONS };

  for (const n of nodes) {
    const parent = (n.group && elkGroups.get(n.group)) || root;
    parent.children!.push({ id: n.id, width: n.width, height: n.height });
  }
  // attach groups to their parents (in order, so nesting is preserved)
  for (const g of groups) {
    const node = elkGroups.get(g.id)!;
    const parent = (g.parent && elkGroups.get(g.parent)) || root;
    parent.children!.push(node);
  }
  // drop empty groups bottom-up
  const prune = (n: ElkNode): boolean => {
    if (!elkGroups.has(n.id)) return true;
    n.children = (n.children ?? []).filter(prune);
    return n.children.length > 0;
  };
  root.children = root.children!.filter(prune);

  const ids = new Set<string>();
  const collect = (n: ElkNode) => {
    ids.add(n.id);
    n.children?.forEach(collect);
  };
  root.children.forEach(collect);

  const graph = {
    ...root,
    edges: edges
      .filter((e) => ids.has(e.source) && ids.has(e.target) && e.source !== e.target)
      .map((e) => ({ id: e.id, sources: [e.source], targets: [e.target] })),
  };
  const out = (await elk.layout(graph as never)) as unknown as ElkNode;

  const boxes = new Map<string, Box>();
  const visit = (n: ElkNode) => {
    for (const c of n.children ?? []) {
      boxes.set(c.id, { x: c.x ?? 0, y: c.y ?? 0, width: c.width ?? 0, height: c.height ?? 0 });
      visit(c);
    }
  };
  visit(out);
  // groups in parent-before-child order, for React Flow
  const groupOrder: string[] = [];
  const order = (n: ElkNode) => {
    for (const c of n.children ?? []) {
      if (elkGroups.has(c.id)) {
        groupOrder.push(c.id);
        order(c);
      }
    }
  };
  order(out);
  const parentOf = new Map<string, string | null>();
  const parents = (n: ElkNode, p: string | null) => {
    for (const c of n.children ?? []) {
      parentOf.set(c.id, p);
      parents(c, elkGroups.has(c.id) ? c.id : p);
    }
  };
  parents(out, null);
  return { boxes, groupOrder, parentOf };
}
