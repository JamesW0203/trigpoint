export type Tier = "resolved" | "ambiguous" | "inferred";
export type Language = "python" | "typescript" | "javascript";

export interface CallSites {
  resolved: number;
  ambiguous: number;
  unresolved: number;
  external: number;
}

export interface Summary {
  root: string;
  scanned_at: number;
  counts: { packages: number; files: number; class: number; function: number; method: number; object: number };
  languages: Partial<Record<Language, number>>;
  analyzed_files: number;
  call_sites: CallSites;
  coverage: number | null;
  parse_errors: { file: string; error: string }[];
  has_python_packages: boolean;
}

export interface AgentRuntime {
  state: "idle" | "preparing" | "ready" | "error";
  detail: string;
  node: string | null;
  pi_version: string;
}

export interface AgentStatus {
  backend: string;
  has_key: boolean;
  consented: boolean;
  model: string;
  runtime: AgentRuntime;
  what_is_sent: string;
  runtime_note: string;
}

export interface Status {
  version: string;
  root: string;
  name: string;
  summary: Summary;
  agent: AgentStatus;
}

/** Edges between packages or files: how many imports, inheritances and calls they sum up. */
export interface MapEdge {
  id: string;
  source: string;
  target: string;
  tier: Tier;
  imports: number;
  inherits: number;
  calls: Record<Tier, number>;
}

export interface PackageNode {
  id: string;
  label: string;
  kind: "npm" | "python" | "root";
  files: number;
  analyzed_files: number;
  loc: number;
  languages: Partial<Record<Language, number>>;
  classes: number;
  functions: number;
  call_sites: CallSites;
  coverage: number | null;
  parse_errors: number;
}

export interface Overview {
  nodes: PackageNode[];
  edges: MapEdge[];
  summary: Summary;
}

export interface Group {
  id: string;
  label: string;
  full: string;
  parent: string | null;
}

export interface FileNode {
  id: string;
  label: string;
  group: string | null;
  file: string;
  language: Language;
  package: string;
  loc: number;
  doc: string;
  classes: number;
  functions: number;
  analyzed: boolean;
  call_sites: CallSites;
  coverage: number | null;
  parse_error: string;
  analysis_error: string;
}

/** Another package, standing in for all the edges into or out of it. */
export interface PackageRef {
  id: string; // "pkg:<package id>"
  label: string;
  kind: "package";
  package: string;
  direction: "in" | "out";
}

export interface PackageView {
  package: PackageNode;
  groups: Group[];
  nodes: FileNode[];
  external: PackageRef[];
  edges: MapEdge[];
}

export interface SymNode {
  id: string;
  label: string;
  kind: string;
  parent: string | null;
  line: number;
  loc: number;
  signature: string;
  doc: string;
}

export interface ExternalNode {
  id: string;
  label: string;
  kind: "external";
  module: string; // the file it lives in
  direction: "in" | "out";
}

export interface SymEdge {
  id: string;
  source: string;
  target: string;
  kind: string;
  tier: Tier;
  count: number;
}

export interface ModuleView {
  module: FileNode;
  nodes: SymNode[];
  external: ExternalNode[];
  edges: SymEdge[];
}

export interface Neighbor {
  id: string;
  tier: Tier;
  kind: string;
  n: number;
}

export interface SymbolDetail {
  id: string;
  kind: string;
  name: string;
  file: string;
  package: string | null;
  language: Language;
  line: number;
  end_line: number;
  loc: number;
  doc: string;
  signature: string;
  code: string;
  calls_analyzed: boolean;
  callers: Neighbor[];
  callees: Neighbor[];
}

export interface SearchHit {
  id: string;
  kind: string;
  name: string;
  file: string;
  line: number;
  language: Language;
}

export type AgentEvent =
  | { type: "tool"; name: string; input: Record<string, unknown> }
  | { type: "text_delta"; delta: string }
  | { type: "status"; text: string }
  | { type: "done"; aborted?: boolean }
  | { type: "error"; message: string };

/** `src/a.ts::Foo.bar` -> `src/a.ts`; a file id is its own file. */
export const fileOf = (id: string) => id.split("::")[0];

/** `src/a.ts::Foo.bar` -> `Foo.bar · a.ts`; a file id stays a path. */
export function shortLabel(id: string): string {
  const [file, qual] = id.split("::");
  return qual ? `${qual} · ${file.split("/").pop()}` : file;
}

async function get<T>(url: string): Promise<T> {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json() as Promise<T>;
}

async function post<T>(url: string, body?: unknown): Promise<T> {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Trigpoint": "1" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json() as Promise<T>;
}

const enc = encodeURIComponent;

export const api = {
  status: () => get<Status>("/api/status"),
  overview: () => get<Overview>("/api/overview"),
  /** Opening a package computes its call graph on first use (can take a moment). */
  package: (id: string) => get<PackageView>(`/api/package?id=${enc(id)}`),
  module: (id: string) => get<ModuleView>(`/api/module?id=${enc(id)}`),
  symbol: (id: string) => get<SymbolDetail>(`/api/symbol?id=${enc(id)}`),
  search: (q: string) => get<SearchHit[]>(`/api/search?q=${enc(q)}`),
  reindex: () => post<{ reindexed: boolean; summary: Summary }>("/api/reindex"),
  consent: () => post<AgentStatus>("/api/agent/consent"),
  newConversation: () => post<{ ok: boolean }>("/api/agent/new"),

  /** Stream agent events (server-sent events over a POST). */
  async ask(question: string, focus: string | null, onEvent: (e: AgentEvent) => void): Promise<void> {
    const r = await fetch("/api/agent/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Trigpoint": "1" },
      body: JSON.stringify({ question, focus }),
    });
    if (!r.ok || !r.body) {
      let msg = `${r.status}`;
      try {
        msg = (await r.json()).detail ?? msg;
      } catch {
        /* not JSON */
      }
      onEvent({ type: "error", message: msg });
      return;
    }
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i: number;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i);
        buf = buf.slice(i + 2);
        const line = chunk.split("\n").find((l) => l.startsWith("data: "));
        if (line) onEvent(JSON.parse(line.slice(6)) as AgentEvent);
      }
    }
  },
};
