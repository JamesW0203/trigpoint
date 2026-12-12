// The explorer's logic, kept apart from React so it can be tested: the file tree, what a
// comparison changed (for files, folders and the map's blocks), and how a path in the tree and
// an id on the map name the same thing.
import type { ChangeStatus, ComparisonInfo, Overview } from "./api";
import type { Geo } from "./geo";
import { t } from "./i18n";

export const changeLabel = (s: ChangeStatus) =>
  ({ added: t("新增", "Added"), modified: t("修改", "Modified"), deleted: t("删除", "Deleted") })[s];

/** id prefix of a file the comparison deleted, put back on the map (trigpoint/graph.py DELETED) */
export const DELETED = "deleted:";

/** One status for a folder or a class: all its parts new → added, all gone → deleted, else modified. */
export function combine(parts: (ChangeStatus | undefined)[]): ChangeStatus | undefined {
  const changed = parts.filter((p): p is ChangeStatus => !!p);
  if (!changed.length) return undefined;
  const first = changed[0];
  return changed.length === parts.length && changed.every((p) => p === first) ? first : "modified";
}

/* ---- the file tree ------------------------------------------------------------------------- */

export interface TreeNode {
  name: string;
  /** "" for the repository itself */
  path: string;
  dir: boolean;
  children: TreeNode[];
}

/** The tree of these paths, folders first and each level by name, like VS Code. */
export function buildTree(paths: string[]): TreeNode {
  const root: TreeNode = { name: "", path: "", dir: true, children: [] };
  const dirs = new Map<string, TreeNode>([["", root]]);
  const dirOf = (path: string): TreeNode => {
    const known = dirs.get(path);
    if (known) return known;
    const cut = path.lastIndexOf("/");
    const node: TreeNode = { name: path.slice(cut + 1), path, dir: true, children: [] };
    dirOf(cut < 0 ? "" : path.slice(0, cut)).children.push(node);
    dirs.set(path, node);
    return node;
  };
  for (const p of new Set(paths)) {
    const cut = p.lastIndexOf("/");
    dirOf(cut < 0 ? "" : p.slice(0, cut)).children.push({ name: p.slice(cut + 1), path: p, dir: false, children: [] });
  }
  const order = (a: TreeNode, b: TreeNode) =>
    a.dir !== b.dir ? (a.dir ? -1 : 1) : a.name.localeCompare(b.name, undefined, { sensitivity: "base", numeric: true });
  const sort = (n: TreeNode) => {
    n.children.sort(order);
    n.children.forEach(sort);
  };
  sort(root);
  return root;
}

/** Statuses of every changed file and folder of the tree (folders from what is inside them). */
export function treeChanges(root: TreeNode, files: Map<string, ChangeStatus>): Map<string, ChangeStatus> {
  const out = new Map<string, ChangeStatus>();
  const visit = (n: TreeNode): ChangeStatus | undefined => {
    const s = n.dir ? combine(n.children.map(visit)) : files.get(n.path);
    if (s) out.set(n.path, s);
    return s;
  };
  visit(root);
  out.delete("");
  return out;
}

/** The folders that lead to a path, outermost first. */
export function ancestors(path: string): string[] {
  const parts = path.split("/");
  return parts.slice(0, -1).map((_, i) => parts.slice(0, i + 1).join("/"));
}

/* ---- the map ------------------------------------------------------------------------------- */

/** Statuses of the map's nodes: folders, files and blocks (a changed method marks its class). */
export function mapChanges(geo: Geo, comparison: ComparisonInfo | undefined): Map<string, ChangeStatus> {
  const out = new Map<string, ChangeStatus>();
  if (!comparison) return out;
  const files = new Map(comparison.files.map((f) => [f.path, f.status]));
  for (const [sid, status] of Object.entries(comparison.symbols)) {
    const block = geo.blockOf(sid);
    if (block === sid) out.set(sid, status);
    else if (block && !out.has(block)) out.set(block, "modified"); // a method inside an unchanged class
  }
  const visit = (id: string): ChangeStatus | undefined => {
    const g = geo.nodes.get(id)!;
    let s: ChangeStatus | undefined;
    if (g.kind === "file") {
      s = g.mod?.deleted ? "deleted" : files.get(g.mod?.file ?? "");
      g.children.forEach(visit);
    } else if (g.kind === "block" && g.file) {
      // a file without classes or functions is one block: its status is the file's
      const file = g.parent ? geo.nodes.get(g.parent) : undefined;
      s = file?.mod?.deleted ? "deleted" : files.get(g.file);
    } else if (g.kind === "block") {
      s = out.get(id);
    } else {
      s = combine(g.children.map(visit));
    }
    if (s) out.set(id, s);
    return s;
  };
  geo.roots.forEach(visit);
  return out;
}

/** The map ids that stand for a tree path: a file's module, or the folder's group. A folder the
 * map does not draw as one block stands for its outermost subfolders on the map ("src" holding
 * only "src/app" is drawn as "src/app"). Empty: not on the map. */
export function mapIdsForPath(path: string, dir: boolean, overview: Overview): string[] {
  if (!dir) return overview.nodes.filter((n) => n.file === path).map((n) => n.id);
  if (overview.groups.some((g) => g.id === `pkg:${path}`)) return [`pkg:${path}`];
  const inside = overview.groups.filter((g) => g.full.startsWith(`${path}/`));
  return inside.filter((g) => !inside.some((o) => o.id === g.parent)).map((g) => g.id);
}

/** The tree path of a map id: a folder, a file, or the file a class or function is in. */
export function pathForMapId(id: string, overview: Overview): { path: string; dir: boolean } | null {
  const group = overview.groups.find((g) => g.id === id);
  if (group) return { path: group.full, dir: true };
  const fileOf = (module: string) => overview.nodes.find((n) => n.id === module)?.file;
  const file = fileOf(id) ?? fileOf(overview.symbols.find((s) => s.id === id)?.module ?? "");
  return file ? { path: file, dir: false } : null;
}

/** The map id a piece of inline code in an answer leads to: a symbol id (`a.b.c()`, `src/x.ts#A.b`),
 * or a file path, maybe `./`-prefixed and with `:line` or `:start-end`; null when the map has none. */
export function linkTarget(text: string, known: Set<string>, overview: Overview): { id: string; line?: number } | null {
  const id = text.trim().replace(/\(\)$/, "");
  if (known.has(id)) return { id };
  const range = /:(\d+)(?:-\d+)?$/.exec(id);
  const path = id.slice(0, range?.index).replace(/^\.\//, "");
  const file = /[/.]/.test(path) && mapIdsForPath(path, false, overview)[0];
  if (!file) return null;
  return range ? { id: file, line: Number(range[1]) } : { id: file };
}
