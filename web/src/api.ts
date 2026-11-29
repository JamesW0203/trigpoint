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
  /** AI layer: notes shown, call sites it pinned to one candidate, hidden links, coverage counting its picks */
  ai?: { notes: number; picked: number; links: number; coverage: number | null };
}

export interface AiRun {
  at: number;
  seconds: number;
  model: string;
  modules: number;
  groups: number;
  failed: number;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number | null;
}

export interface AiStatus {
  enabled: boolean;
  available: boolean;
  has_key: boolean;
  /** what to do when has_key is false (the backend's own login), may be empty */
  login_hint: string;
  state: "idle" | "running" | "done" | "paused" | "error" | "no_key";
  detail: string;
  progress: { done: number; total: number };
  pending: { modules: number; groups: number; est_usd: number | null };
  last_run: AiRun | null;
  errors: string[];
  /** the agent backend's display name, e.g. "pi" or "Claude Code" */
  backend: string;
  model: string;
  priced: boolean;
  /** the user's optional cap per run (TRIGPOINT_AI_BUDGET); null = none */
  budget_usd: number | null;
  what_is_sent: string;
}

/** Why the AI layer drew an inferred edge: the call site or code line it rests on. */
export interface AiEvidence {
  type: "pick" | "link";
  module: string;
  file?: string;
  line: number;
  code: string;
  reason: string;
  model: string;
  name?: string;
  candidates?: string[];
  confidence?: "high" | "medium";
  kind?: string;
}

export interface AgentRuntime {
  state: "idle" | "preparing" | "ready" | "error";
  detail: string;
  node: string | null;
  /** pi backend only */
  pi_version?: string;
  /** pi backend only: "local" = the user's own pi (and its config), "bundled" = Trigpoint's copy */
  source?: "local" | "bundled";
  pi_path?: string | null;
  /** claude-code backend only: the claude binary */
  claude?: string | null;
}

export interface AgentStatus {
  /** which agent backend drives Q&A and the AI layer: "pi" | "claude-code" */
  backend: string;
  backend_label: string;
  backends: string[];
  has_key: boolean;
  /** what to do when has_key is false (the backend's own login), may be empty */
  login_hint: string;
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
  ai?: AiStatus;
}

export interface Group {
  id: string;
  label: string;
  full: string;
  parent: string | null;
  ai_name?: string;
  ai_summary?: string;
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
  ai_summary?: string;
  ai_picked?: number;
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
  ai_summary?: string;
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
  evidence?: AiEvidence[];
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
  ai_summary?: string;
  ai_model?: string;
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
  /** ask the agent backend again whether it has a login, instead of its cached answer */
  recheckAgent: () => post<{ agent: AgentStatus }>("/api/agent/recheck"),
  overview: () => get<Overview>("/api/overview"),
  module: (id: string) => get<ModuleView>(`/api/module/${enc(id)}`),
  symbol: (id: string) => get<SymbolDetail>(`/api/symbol/${enc(id)}`),
  search: (q: string) => get<SearchHit[]>(`/api/search?q=${enc(q)}`),
  reindex: () => post<{ reindexed: boolean; summary: Summary }>("/api/reindex"),
  consent: () => post<AgentStatus>("/api/agent/consent"),
  enablePrecise: () => post<PreciseStatus>("/api/precise/enable"),
  saveKey: (key: string | null) => post<AgentStatus>("/api/agent/key", { key }),
  newConversation: () => post<{ ok: boolean }>("/api/agent/new"),
  aiPlan: () => get<AiStatus>("/api/ai/plan"),
  aiEnable: () => post<AiStatus>("/api/ai/enable"),
  aiRun: () => post<AiStatus>("/api/ai/run"),
  aiStop: () => post<AiStatus>("/api/ai/stop"),
  aiDisable: () => post<AiStatus>("/api/ai/disable"),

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
