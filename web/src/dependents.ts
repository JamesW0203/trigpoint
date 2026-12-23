import type { ModuleNode, Overview } from "./api";

/** The kept files that the most other kept files use (proven calls, imports and inheritance), most
 * used first. A file nothing uses is left out. */
export function mostUsedFiles(overview: Overview, keep: (file: ModuleNode) => boolean): { file: ModuleNode; users: number }[] {
  const files = new Map(overview.nodes.filter(keep).map((file) => [file.id, file]));
  const usersOf = new Map<string, Set<string>>();
  for (const edge of overview.edges) {
    const proven = edge.imports + edge.inherits + edge.calls.resolved > 0;
    if (!proven || edge.source === edge.target || !files.has(edge.source) || !files.has(edge.target)) continue;
    usersOf.set(edge.target, (usersOf.get(edge.target) ?? new Set()).add(edge.source));
  }
  return [...usersOf]
    .map(([id, users]) => ({ file: files.get(id)!, users: users.size }))
    .sort((a, b) => b.users - a.users || (a.file.file < b.file.file ? -1 : 1));
}
