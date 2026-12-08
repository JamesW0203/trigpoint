// pi extension: Trigpoint's read-only code-map tools.
//
// Loaded by `pi --mode rpc -ne -e <this file>`. Every tool forwards to the
// local Trigpoint server, which answers from its index and confines file reads
// to the repository. TRIGPOINT_URL and TRIGPOINT_TOKEN are set by Trigpoint
// when it starts pi.

const BASE = process.env.TRIGPOINT_URL;
const TOKEN = process.env.TRIGPOINT_TOKEN;

const str = (description) => ({ type: "string", description });
const int = (description) => ({ type: "integer", description });

const TOOLS = [
  {
    name: "tp_search_symbols",
    label: "Search symbols",
    description:
      "Find files, classes, functions and methods whose name or id contains the query.",
    promptSnippet: "Find symbols in the code map by name",
    parameters: {
      type: "object",
      properties: { query: str('Substring, e.g. "session" or "orders/service"'), limit: int("Max results (default 20)") },
      required: ["query"],
    },
  },
  {
    name: "tp_get_symbol",
    label: "Get symbol",
    description:
      "Get a symbol's (or file's) signature, docs, source code, and its callers and callees. Each edge has a tier: resolved (proven by static analysis) or ambiguous (name-matched candidate).",
    promptSnippet: "Read a symbol's source and its call edges",
    parameters: {
      type: "object",
      properties: {
        qualname: str('Code id: a file path, or path::qualified name, e.g. "src/orders/service.ts::OrderService.create"'),
      },
      required: ["qualname"],
    },
  },
  {
    name: "tp_read_file",
    label: "Read file",
    description: "Read a line range of a file inside the repository (at most 400 lines per call).",
    promptSnippet: "Read lines of a repository file",
    parameters: {
      type: "object",
      properties: {
        path: str("Path relative to the repository root"),
        start_line: int("First line, 1-based (default 1)"),
        end_line: int("Last line, inclusive (default start_line + 199)"),
      },
      required: ["path"],
    },
  },
  {
    name: "tp_grep",
    label: "Grep",
    description: "Search the repository's source files (Python, TypeScript, JavaScript) with a regular expression. Returns matching lines with file and line number.",
    promptSnippet: "Search repository source with a regex",
    parameters: {
      type: "object",
      properties: { pattern: str("Python regular expression"), limit: int("Max matches (default 50)") },
      required: ["pattern"],
    },
  },
  {
    name: "tp_module_dependencies",
    label: "Module dependencies",
    description: "List which repository files a file imports, which files import it, and its package.",
    promptSnippet: "Show a file's incoming and outgoing imports",
    parameters: {
      type: "object",
      properties: { module: str('File path, e.g. "src/orders/service.ts"') },
      required: ["module"],
    },
  },
];

export default function (pi) {
  for (const tool of TOOLS) {
    pi.registerTool({
      ...tool,
      async execute(_toolCallId, params, signal) {
        if (!BASE) throw new Error("TRIGPOINT_URL is not set; start pi through trigpoint");
        const r = await fetch(`${BASE}/api/agent/tool/${tool.name}`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Trigpoint-Token": TOKEN ?? "" },
          body: JSON.stringify(params ?? {}),
          signal,
        });
        const text = await r.text();
        if (!r.ok) throw new Error(`trigpoint ${r.status}: ${text}`);
        return { content: [{ type: "text", text }], details: undefined };
      },
    });
  }
}
