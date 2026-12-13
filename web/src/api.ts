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

export interface AiStatus {
  available: boolean;
  /** the agent backend's display name, e.g. "pi" or "Claude Code" */
  backend: string;
  model: string;
  what_is_sent: string;
  /** what the first request installs, when the agent isn't installed yet; else empty */
  runtime_note: string;
  running: number;
}

/** An AI note as the map shows it: a directory's name (title) or a module's or symbol's summary. */
export interface AiNoteRow {
  id: string;
  kind: "module" | "symbol" | "group";
  title: string;
  summary: string;
  model: string;
}

/** The AI explanation of one module (for a module or symbol id) or directory, asked for on demand. */
export interface AiResult {
  id: string;
  target: string;
  kind: "module" | "group";
  state: "done" | "running" | "error" | "no_login" | "consent" | "off";
  detail?: string;
  /** when done: every note it put on the map, by id */
  notes?: Record<string, AiNoteRow>;
  /** when done: inferred edges it added */
  edges?: number;
  /** when done: the index it was checked against (newer than the page's if sending it re-indexed first) */
  indexed_at?: number;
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
  /** codex backend only: the codex binary */
  codex?: string | null;
}

/** what the picker offers for one agent */
export interface AgentCatalog {
  /** models the agent lists; a model may take only some efforts (none listed: all of them) */
  models: { id: string; label: string; efforts?: string[]; default_effort?: string }[];
  efforts: string[];
  /** used when none is picked; "" = the model's own default */
  default_effort: string;
}

export interface AgentCatalogReply {
  backend: string;
  ready: boolean;
  detail: string;
  catalog: AgentCatalog;
  /** what was picked last for this agent (null: its default) */
  chosen: { model: string | null; effort: string | null };
}

export interface AgentStatus {
  /** which agent backend drives Q&A and the AI layer: "pi" | "claude-code" | "codex" */
  backend: string;
  backend_label: string;
  backends: { name: string; label: string }[];
  /** the model picked for this agent; null: its default (`model` says which that is, when known) */
  chosen_model: string | null;
  /** the agent's own default model, when it says which (Claude Code doesn't) */
  default_model: string | null;
  /** the effort picked for this agent; null: its default */
  chosen_effort: string | null;
  logged_in: boolean;
  /** what to do when logged_in is false (the backend's own login), may be empty */
  login_hint: string;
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
  lang: "zh" | "en";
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
  /** its largest top-level definitions: the rule-made gist when there is no docstring */
  main: string[];
  classes: number;
  functions: number;
  call_sites: CallSites;
  coverage: number | null;
  parse_error: string;
  lang: string;
  ai_summary?: string;
  ai_picked?: number;
  /** a file the comparison deleted, put back on the map where it was (id: "deleted:<path>") */
  deleted?: boolean;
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
  symbols: SymbolRow[];
  symbol_edges: BlockEdge[];
  summary: Summary;
  /** when the map was asked for with a base to compare against */
  comparison?: ComparisonInfo;
}

export type ChangeStatus = "added" | "modified" | "deleted";

export interface FileChangeInfo {
  path: string;
  /** a renamed file is "modified", with old_path */
  status: ChangeStatus;
  old_path: string | null;
  added: number;
  deleted: number;
}

/** The current code (with uncommitted edits) against `base`, from where the two diverged. */
export interface ComparisonInfo {
  base: string;
  head: string;
  merge_base: string;
  files: FileChangeInfo[];
  /** the classes and functions of the current code that changed, by symbol id */
  symbols: Record<string, ChangeStatus>;
}

export interface WorkspaceInfo {
  /** false: a folder outside git (files only, no branches) */
  repository: boolean;
  /** null when HEAD is detached */
  branch: string | null;
  commit: string;
  uncommitted: string[];
  files: string[];
}

export interface BranchInfo {
  /** "main", or "origin/feature" for a remote branch */
  name: string;
  remote: boolean;
  upstream: string | null;
  updated_at: number;
  subject: string;
}

export interface PullRequestInfo {
  number: number;
  title: string;
  author: string;
  head: string;
  base: string;
  url: string;
  draft: boolean;
  from_fork: boolean;
  updated_at: string;
}

export interface FileText {
  path: string;
  /** null for a binary or very large file; reason says which */
  text: string | null;
  reason: string;
}

/** A definition a call in the code can lead to. */
export interface LinkTarget {
  id: string;
  name: string;
  kind: string;
  file: string;
  line: number;
  /** the AI layer pinned the call to this candidate */
  ai: boolean;
}

/** A call in a file that leads to code in the repo (click-to-definition on the code level). */
export interface CodeLink {
  line: number;
  /** of the callee's name token; -1 when unknown (a reference the AI layer found) */
  col: number;
  name: string;
  /** resolved: one target; ambiguous: a few candidates; unresolved: every definition of that name;
   * inferred: a reference the AI layer found */
  tier: Tier | "unresolved";
  targets: LinkTarget[];
}

export interface SourceFile {
  file: string;
  text: string;
  links: CodeLink[];
}

/** A call site that may lead to a symbol ("who calls this"). */
export interface CallerSite {
  caller: string;
  caller_name: string;
  file: string;
  line: number;
  /** unresolved: a call of its name too common for static analysis to say where it goes */
  tier: Tier | "unresolved";
}

/** A class or function: a block of the map (top-level ones), or a member listed inside one. */
export interface SymbolRow {
  id: string;
  label: string;
  kind: string;
  module: string;
  /** the enclosing class or object; null for a top-level definition */
  parent: string | null;
  line: number;
  end_line: number;
  loc: number;
  signature: string;
  ai_summary?: string;
}

/** Calls between top-level blocks (a method's calls are counted on its class). */
export interface BlockEdge {
  id: string;
  source: string;
  target: string;
  /** call sites per tier (an AI pick among candidates counts as inferred, its candidates as ambiguous) */
  tiers: Partial<Record<Tier, number>>;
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

/** One step of a flow the agent showed: a symbol in the index, checked by the server. */
export interface FlowStep {
  id: string;
  note: string;
  name: string;
  kind: string;
  file: string;
  line: number;
}
/** How the call graph links two steps: a calls b, b calls a (which way the data goes, the edge does not say), one function
 * calls both, or nothing static analysis sees. */
export type FlowHop =
  | { kind: "call" | "return"; tier: Tier }
  | { kind: "via"; via: string; tier: Tier }
  | { kind: "none" };
export interface Flow {
  title: string;
  steps: FlowStep[];
  hops: FlowHop[];
}

export type AgentEvent =
  | { type: "chat"; id: string }
  | { type: "tool"; name: string; input: Record<string, unknown> }
  | ({ type: "flow" } & Flow)
  | { type: "text_delta"; delta: string }
  | { type: "status"; text: string }
  | { type: "done"; aborted?: boolean }
  | { type: "error"; message: string };

/** A chat in the Q&A history, as the list shows it. */
export interface ChatInfo {
  id: string;
  title: string;
  created: number;
  /** when it was last asked in (seconds) */
  updated: number;
  turns: number;
}

/** One kept turn: the question and the events its answer drew (text in one piece). */
export interface SavedTurn {
  question: string;
  focus: string[];
  events: AgentEvent[];
  /** stopped before the agent finished, or the page or server went away */
  aborted: boolean;
  agent: string;
  model: string;
  /** the git commit it was answered on; "" outside git */
  commit: string;
  started: number;
  ended: number | null;
}

export interface SavedChat {
  id: string;
  title: string;
  turns: SavedTurn[];
  /** the git commit now */
  commit: string;
}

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

async function get<T>(url: string, local = false): Promise<T> {
  // `local`: the request starts something (an agent) or reads what only this page may (the Q&A
  // history), so it carries the header other pages can't send
  const r = await fetch(url, local ? { headers: { "X-Trigpoint": "1" } } : undefined);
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

async function del<T>(url: string): Promise<T> {
  const r = await fetch(url, { method: "DELETE", headers: { "X-Trigpoint": "1" } });
  if (!r.ok) return fail(r);
  return r.json() as Promise<T>;
}

const enc = encodeURIComponent;

export const api = {
  status: () => get<Status>("/api/status"),
  /** ask the agent backend again whether it has a login, instead of its cached answer */
  recheckAgent: () => post<{ agent: AgentStatus }>("/api/agent/recheck"),
  /** the map; with a base, also what the current code changes against it */
  overview: (base?: string) => get<Overview>(base ? `/api/overview?base=${enc(base)}` : "/api/overview"),
  workspace: () => get<WorkspaceInfo>("/api/workspace"),
  /** any file of the tree; with a ref, as it is there (a file the comparison deleted) */
  file: (path: string, ref?: string) => get<FileText>(`/api/file?path=${enc(path)}${ref ? `&ref=${enc(ref)}` : ""}`),
  branches: () => get<{ branches: BranchInfo[] }>("/api/branches"),
  /** checks the branch out in the user's working tree; the server re-indexes before answering */
  switchBranch: (name: string) => post<{ workspace: WorkspaceInfo; summary: Summary }>("/api/branches/switch", { name }),
  pullRequests: () => get<{ pull_requests: PullRequestInfo[] }>("/api/pull-requests", true),
  /** checks out the PR's branch; compare against the returned base */
  openPullRequest: (n: number) =>
    post<{ pull_request: PullRequestInfo; base: string; workspace: WorkspaceInfo; summary: Summary }>(`/api/pull-requests/${n}/open`),
  /** a whole file's text, for the code level of the map */
  source: (file: string) => get<SourceFile>(`/api/source/${file.split("/").map(enc).join("/")}`),
  callers: (id: string) => get<CallerSite[]>(`/api/callers/${enc(id)}`),
  /** write a block's edited code into its file (lines start..end must still read `old`); the server
   * re-indexes and answers with the new index */
  editSource: (r: { file: string; start: number; end: number; old: string; text: string }) =>
    post<{ indexed_at: number }>("/api/source/edit", r),
  symbol: (id: string) => get<SymbolDetail>(`/api/symbol/${enc(id)}`),
  search: (q: string) => get<SearchHit[]>(`/api/search?q=${enc(q)}`),
  reindex: () => post<{ reindexed: boolean; summary: Summary }>("/api/reindex"),
  consent: () => post<AgentStatus>("/api/agent/consent"),
  enablePrecise: () => post<PreciseStatus>("/api/precise/enable"),
  setLang: (lang: "zh" | "en") => post<{ lang: "zh" | "en" }>("/api/lang", { lang }),
  /** the Q&A history, the latest chat first */
  chats: () => get<{ chats: ChatInfo[] }>("/api/chats", true),
  chat: (id: string) => get<SavedChat>(`/api/chats/${enc(id)}`, true),
  renameChat: (id: string, title: string) => post<{ ok: boolean }>(`/api/chats/${enc(id)}/rename`, { title }),
  deleteChat: (id: string) => del<{ ok: boolean }>(`/api/chats/${enc(id)}`),
  /** stop the answer being given; the conversation goes on */
  stopAnswer: () => post<{ ok: boolean }>("/api/agent/stop"),
  agentCatalog: (backend: string) => get<AgentCatalogReply>(`/api/agent/catalog?backend=${enc(backend)}`, true),
  /** switch the Q&A and AI explanations to this agent, model and effort (null: its default) */
  chooseAgent: (backend: string, model: string | null, effort: string | null) =>
    post<{ agent: AgentStatus; ai: AiStatus }>("/api/agent/choose", { backend, model, effort }),
  /** explain what this id belongs to (cached: at once; else starts it, call again to follow) */
  aiExplain: (id: string, again = false) => post<AiResult>("/api/ai/explain", { id, again }),

  /** Ask in `chat` (null: a new one) and stream the events (server-sent events over a POST); the
   * first says which chat it went in. */
  async ask(question: string, focus: string[], chat: string | null, onEvent: (e: AgentEvent) => void): Promise<void> {
    const r = await fetch("/api/agent/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Trigpoint": "1" },
      body: JSON.stringify({ question, focus, chat }),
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
