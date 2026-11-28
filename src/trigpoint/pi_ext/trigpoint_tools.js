// pi extension: Trigpoint's tools for the pi agent backend.
//
// Loaded by `pi --mode rpc -ne -e <this file>`. The tool specs come from the
// JSON file in TRIGPOINT_TOOL_SPECS, written by Trigpoint (trigpoint/agent_tools.py),
// so every backend shares one definition.
//
// * "read" tools forward to the local Trigpoint server, which answers from its
//   index and confines file reads to the repository (TRIGPOINT_URL, TRIGPOINT_TOKEN).
// * "submit" tools carry the structured answer as their arguments. pi checks them
//   against the schema before execute() (an invalid answer goes back to the model
//   as a tool error); a valid one ends the run (terminate), and Trigpoint takes
//   it from the tool_execution_end event.

import { readFileSync } from "node:fs";

const BASE = process.env.TRIGPOINT_URL;
const TOKEN = process.env.TRIGPOINT_TOKEN;
const SPECS = process.env.TRIGPOINT_TOOL_SPECS;

export default function (pi) {
  const tools = SPECS ? JSON.parse(readFileSync(SPECS, "utf8")) : [];
  for (const { kind, ...tool } of tools) {
    pi.registerTool({
      ...tool,
      async execute(_toolCallId, params, signal) {
        if (kind === "submit") {
          return { content: [{ type: "text", text: "Received." }], details: { answer: params }, terminate: true };
        }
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
