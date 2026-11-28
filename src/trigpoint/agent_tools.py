"""The tools Trigpoint gives an agent backend, in one place for every backend.

* Read tools (``tp_search_symbols`` …) answer from the index; the backend's
  plugin (a pi extension, or an MCP server for Claude Code) forwards each call
  to the local Trigpoint server.
* Submit tools (``tp_submit_*``) are how the AI layer gets structured answers
  from any model: their parameters are the answer's JSON schema. The plugin
  checks the arguments against it (an invalid answer goes back to the model as a
  tool error, so it can try again) and ends the turn on a valid one; Trigpoint
  takes the answer from the event stream once the call has succeeded.

The specs are written to a JSON file whose path the plugin gets in
``TRIGPOINT_TOOL_SPECS``, so the pi extension and the MCP server never carry a
copy of their own.
"""
from __future__ import annotations

import json
from pathlib import Path


def _str(description: str) -> dict:
    return {"type": "string", "description": description}


def _int(description: str) -> dict:
    return {"type": "integer", "description": description}


READ_TOOLS: list[dict] = [
    {
        "name": "tp_search_symbols", "label": "Search symbols",
        "description": "Find modules, classes, functions and methods whose name or qualified name contains the query.",
        "promptSnippet": "Find symbols in the code map by name",
        "parameters": {"type": "object", "required": ["query"], "properties": {
            "query": _str('Substring, e.g. "session" or "app.Flask"'), "limit": _int("Max results (default 20)")}},
    },
    {
        "name": "tp_get_symbol", "label": "Get symbol",
        "description": ("Get a symbol's signature, docstring, source code, and its callers and callees. Each edge has "
                        "a tier: resolved (proven by static analysis), ambiguous (name-matched candidate) or inferred "
                        "(guessed by Trigpoint's AI layer, with evidence)."),
        "promptSnippet": "Read a symbol's source and its call edges",
        "parameters": {"type": "object", "required": ["qualname"], "properties": {
            "qualname": _str('Fully qualified name, e.g. "pkg.module.Class.method"')}},
    },
    {
        "name": "tp_read_file", "label": "Read file",
        "description": "Read a line range of a file inside the repository (at most 400 lines per call).",
        "promptSnippet": "Read lines of a repository file",
        "parameters": {"type": "object", "required": ["path"], "properties": {
            "path": _str("Path relative to the repository root"),
            "start_line": _int("First line, 1-based (default 1)"),
            "end_line": _int("Last line, inclusive (default start_line + 199)")}},
    },
    {
        "name": "tp_grep", "label": "Grep",
        "description": "Search the repository's source files with a regular expression. Returns matching lines with file and line number.",
        "promptSnippet": "Search repository source with a regex",
        "parameters": {"type": "object", "required": ["pattern"], "properties": {
            "pattern": _str("Python regular expression"), "limit": _int("Max matches (default 50)")}},
    },
    {
        "name": "tp_module_dependencies", "label": "Module dependencies",
        "description": "List which repository modules a module depends on and which depend on it, with edge tiers.",
        "promptSnippet": "Show a module's incoming and outgoing dependencies",
        "parameters": {"type": "object", "required": ["module"], "properties": {
            "module": _str('Module id, e.g. "pkg.module" or "src/api/client.ts"')}},
    },
]

SUBMIT_MODULE = "tp_submit_module"
SUBMIT_GROUPS = "tp_submit_groups"

SUBMIT_TOOL_NAMES = [SUBMIT_MODULE, SUBMIT_GROUPS]
READ_TOOL_NAMES = [t["name"] for t in READ_TOOLS]


def _submit_tools() -> list[dict]:
    from trigpoint.ai import prompts  # the answer schemas live with the prompts (imported late: no cycle)
    return [
        {
            "name": SUBMIT_MODULE, "label": "Submit module explanation", "kind": "submit",
            "description": "Submit your explanation of the module. Call it exactly once, with the complete answer.",
            "promptSnippet": "Submit the module explanation",
            "parameters": prompts.MODULE_SCHEMA,
        },
        {
            "name": SUBMIT_GROUPS, "label": "Submit directory names", "kind": "submit",
            "description": "Submit the names and summaries of the directories. Call it exactly once, with the complete answer.",
            "promptSnippet": "Submit directory names",
            "parameters": prompts.GROUP_SCHEMA,
        },
    ]


def specs(names: list[str]) -> list[dict]:
    known = {t["name"]: t for t in READ_TOOLS + _submit_tools()}
    return [{"kind": "read", **known[n]} for n in names]


def write_specs(names: list[str], directory: Path) -> Path:
    path = directory / "tools.json"
    path.write_text(json.dumps(specs(names), ensure_ascii=False), encoding="utf-8")
    return path


_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "number": (int, float), "integer": int}


def validate(schema: dict, value, path: str = "$") -> list[str]:
    """Check ``value`` against the subset of JSON Schema the tool specs use
    (type, properties, required, additionalProperties: false, items, enum)."""
    t = schema.get("type")
    if t:
        ok = isinstance(value, _TYPES[t]) and not (t in ("integer", "number") and isinstance(value, bool))
        if not ok:
            return [f"{path}: expected {t}"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{path}: must be one of {schema['enum']}"]
    errors: list[str] = []
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        errors += [f"{path}.{k}: missing" for k in schema.get("required") or [] if k not in value]
        for k, v in value.items():
            if k in props:
                errors += validate(props[k], v, f"{path}.{k}")
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}.{k}: not allowed")
    elif isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            errors += validate(schema["items"], v, f"{path}[{i}]")
    return errors


def check_answer(name: str, args) -> list[str]:
    """Problems with a submit tool's arguments; [] when they match its schema."""
    spec = next((t for t in _submit_tools() if t["name"] == name), None)
    return validate(spec["parameters"], args) if spec else [f"unknown submit tool {name}"]
