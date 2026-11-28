export type Tier = "resolved" | "ambiguous" | "inferred";

export interface CallSites {
  resolved: number;
  ambiguous: number;
  unresolved: number;
  external: number;
}

export interface Summary {
  root: string;
  indexed_at: number;
  counts: Record<string, number>;
  call_sites: CallSites;
  coverage: number | null;
  parse_errors: { module: string; parse_error: string }[];
  languages: { lang: string; modules: number; coverage: number | null; call_sites: CallSites }[];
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
  key_source: "env" | "saved" | null;
  key_hint: string | null;
  consented: boolean;
  model: string;
  runtime: AgentRuntime;
  what_is_sent: string;
  runtime_note: string;
}

export interface PreciseResult {
  at: number;
  seconds: number;
  indexers: string[];
  errors: Record<string, string>;
  files: number;
  upgraded: number;
  to_external: number;
  clang?: { compdb: string; units: number; failed_units: number };
}

export interface PreciseStatus {
  enabled: boolean;
  installed: boolean;
  state: "idle" | "installing" | "running" | "done" | "error";
  detail: string;
  result: PreciseResult | null;
}

export interface Status {
  version: string;
  root: string;
  name: string;
  summary: Summary;
  agent: AgentStatus;
  precise: PreciseStatus;
}

export interface Group {
  id: string;
  label: string;
  full: string;
  parent: string | null;
}

export interface ModuleNode {
  id: string;
  label: string;
  group: string | null;
  file: string;
  loc: number;
  doc: string;
  classes: number;
  functions: number;
  call_sites: CallSites;
  coverage: number | null;
  parse_error: string;
  lang: string;
}

export interface OverviewEdge {
  id: string;
  source: string;
  target: string;
  tier: Tier;
  imports: number;
  inherits: number;
  calls: Record<Tier, number>;
}

export interface Overview {
  groups: Group[];
  nodes: ModuleNode[];
  edges: OverviewEdge[];
  summary: Summary;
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
  module: string;
  file: string;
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
  module: { id: string; file: string; doc: string; loc: number; coverage: number | null; call_sites: CallSites | null };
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
  module: string;
  file: string;
  line: number;
  end_line: number;
  loc: number;
  doc: string;
  signature: string;
  code: string;
  callers: Neighbor[];
  callees: Neighbor[];
}

export interface SearchHit {
  id: string;
  kind: string;
  name: string;
  module: string;
  file: string;
  line: number;
}

export type AgentEvent =
  | { type: "tool"; name: string; input: Record<string, unknown> }
  | { type: "text_delta"; delta: string }
  | { type: "status"; text: string }
  | { type: "done"; aborted?: boolean }
  | { type: "error"; message: string };

async function fail(r: Response): Promise<never> {
  const text = await r.text();
  let msg = text;
  try {
    const d = JSON.parse(text).detail;
    if (typeof d === "string") msg = d;
  } catch {
    /* not JSON */
  }
  throw new Error(`${r.status} ${msg}`);
}

async function get<T>(url: string): Promise<T> {
  const r = await fetch(url);
  if (!r.ok) return fail(r);
  return r.json() as Promise<T>;
}

async function post<T>(url: string, body?: unknown): Promise<T> {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Trigpoint": "1" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) return fail(r);
  return r.json() as Promise<T>;
}

const enc = encodeURIComponent;

export const api = {
  status: () => get<Status>("/api/status"),
  overview: () => get<Overview>("/api/overview"),
  module: (id: string) => get<ModuleView>(`/api/module/${enc(id)}`),
  symbol: (id: string) => get<SymbolDetail>(`/api/symbol/${enc(id)}`),
  search: (q: string) => get<SearchHit[]>(`/api/search?q=${enc(q)}`),
  reindex: () => post<{ reindexed: boolean; summary: Summary }>("/api/reindex"),
  consent: () => post<AgentStatus>("/api/agent/consent"),
  enablePrecise: () => post<PreciseStatus>("/api/precise/enable"),
  saveKey: (key: string | null) => post<AgentStatus>("/api/agent/key", { key }),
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
