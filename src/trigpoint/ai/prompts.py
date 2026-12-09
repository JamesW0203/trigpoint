"""What the AI layer asks the model, and how it checks the answers.

Rules build the skeleton, the model explains it. Every answer is checked
against the index before it reaches the map:

* summaries may only name symbols that exist in the module;
* a call-site pick must be one of the candidates static analysis found;
* a hidden link must cite a line of the file whose text actually contains the
  quoted code, and its target must resolve to exactly one indexed symbol.

Anything that fails a check is dropped, not shown.
"""
from __future__ import annotations

import os
import re
from trigpoint import config

PROMPT_VERSION = "1"        # module requests; bump when their prompt or checks change
GROUP_PROMPT_VERSION = "2"  # directory names: from the layout and symbol names, no source

SOURCE_CHARS = 60_000      # source sent per module; longer files are cut (the outline still lists every symbol)
MAX_SYMBOL_SUMMARIES = 40  # per module, largest symbols first
MAX_SITES = 80             # undecided call sites sent per module
MAX_CANDIDATES = 12        # unresolved sites with more same-named candidates than this are skipped
GROUP_MODULES = 60         # files listed per directory
GROUP_SYMBOLS = 8          # main symbol names listed per file

LINK_KINDS = ["callback", "dispatch", "event", "registry", "http", "other"]


def output_language(lang: str | None = None) -> str:
    """The language AI summaries are written in: TRIGPOINT_AI_LANG, else Trigpoint's language
    (or ``lang``, to look up what was written in another)."""
    return os.environ.get("TRIGPOINT_AI_LANG") or ("English" if (lang or config.language()) == "en" else "简体中文")


SYSTEM = """You explain one repository for Trigpoint, a code map. Static analysis has already \
built the map (symbols, imports, calls); your job is to explain it and fill a few gaps, never to \
restate or override what it proved.
- Be concrete and short. Say what the code does and why it exists, not how it is written. \
No filler like "this module contains".
- Only use symbol ids exactly as listed. Do not invent symbols.
- When you are unsure, leave the field empty rather than guess.
- Write every human-readable field in {lang}.
- Answer only by calling the submit tool named in the request, once, with the complete answer. \
Do not write the answer as text and do not call any other tool."""


MODULE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "1-2 sentences: the module's job in the system"},
        "symbols": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "summary": {"type": "string"}},
                "required": ["id", "summary"],
                "additionalProperties": False,
            },
        },
        "calls": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "site": {"type": "integer"},
                    "target": {"type": "string", "description": "one of the site's candidates, or \"\" if none fits"},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                    "reason": {"type": "string"},
                },
                "required": ["site", "target", "confidence", "reason"],
                "additionalProperties": False,
            },
        },
        "links": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "from": {"type": "string"},
                    "to": {"type": "string"},
                    "kind": {"type": "string", "enum": LINK_KINDS},
                    "line": {"type": "integer"},
                    "quote": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["from", "to", "kind", "line", "quote", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "symbols", "calls", "links"],
    "additionalProperties": False,
}

GROUP_SCHEMA = {
    "type": "object",
    "properties": {
        "groups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "name": {"type": "string", "description": "2-8 word name for what this directory does"},
                    "summary": {"type": "string", "description": "one sentence"},
                },
                "required": ["id", "name", "summary"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["groups"],
    "additionalProperties": False,
}


def system() -> str:
    return SYSTEM.format(lang=output_language())


def _first_line(doc: str) -> str:
    return (doc or "").strip().split("\n", 1)[0][:160]


def module_prompt(repo: str, mod: dict, symbols: list[dict], source: str, sites: list[dict],
                  summarize: list[str]) -> str:
    lines = source.split("\n")  # numbered the way the index numbers lines
    numbered = []
    used = 0
    cut_at = None
    for i, line in enumerate(lines, 1):
        used += len(line) + 1
        if used > SOURCE_CHARS:
            cut_at = i
            break
        numbered.append(f"{i:>5}| {line}")
    out = [
        f"Repository: {repo}",
        f"Module `{mod['id']}` — file {mod['file']}, language {mod.get('lang') or 'python'}, {len(lines)} lines.",
        "",
        "Symbols defined here (id | kind | line | signature):",
    ]
    for s in symbols:
        sig = (s.get("signature") or "").replace("\n", " ")[:200]
        out.append(f"- {s['id']} | {s['kind']} | {s['line']} | {sig}")
    out += ["", "Source:", *numbered]
    if cut_at:
        out.append(f"… (source cut at line {cut_at} of {len(lines)}; rely on the symbol list for the rest)")
    out += ["", "Tasks:",
            "1. `summary`: the module's job in one or two sentences.",
            "2. `symbols`: one sentence each for these ids (skip none, add none): "
            + (", ".join(summarize) if summarize else "(none)")]
    if sites:
        out += ["3. `calls`: static analysis found these call sites but could not prove the callee. "
                "For each, set `target` to the candidate that is actually called, or \"\" if none of them is "
                "(e.g. the receiver is a third-party or standard-library object). Use `high` only when the "
                "code makes it certain (a constructor or type annotation in view). Give the reason in a few words.",
                ""]
        for s in sites:
            cands = "; ".join(f"{c['id']} ({(c.get('signature') or '').strip()[:120]})" for c in s["candidates"])
            out.append(f"[{s['n']}] line {s['line']} in {s['caller']}: `{s['code']}` → `{s['name']}` — candidates: {cands}")
    else:
        out.append("3. `calls`: [] (nothing to decide).")
    out += ["",
            "4. `links`: dependencies a static call graph cannot see because no direct call appears: a function "
            "passed as a callback or thread/task target, string- or table-based dispatch, event or signal "
            "handlers, registries/plugins, HTTP calls into this repository's own routes. Only include a link "
            "when the code makes it clear. `from` is a symbol id from the list above; `to` is the target's id or "
            "name; `line` and `quote` point at the source line (copy the code verbatim) that creates the link. "
            "Do not repeat ordinary direct calls or imports. Usually there are none: return [] then.",
            "", "Submit the answer by calling `tp_submit_module`."]
    return "\n".join(out)


def group_prompt(repo: str, group: dict) -> str:
    """One directory, described by its layout only: subdirectories, file names, each file's first doc
    line and the names of its main symbols. No source is sent."""
    out = [f"Repository: {repo}",
           "Name each directory listed below by what it does in the system (not by its path), and give a "
           "one-sentence summary. Names must be short and specific. You only see the layout, file names, "
           "their first doc line and the names of their main symbols, not the source: infer from those, and "
           "keep the summary modest when they say little.", "",
           f"## {group['id']} (path {group['full']})"]
    for c in group["children"]:
        out.append(f"- subdirectory {c['full']}" + (f": {c['name']}" if c.get("name") else ""))
    for m in group["modules"][:GROUP_MODULES]:
        line = f"- file {m['file']}"
        if m.get("doc"):
            line += f" — {m['doc'][:160]}"
        if m.get("symbols"):
            line += " — defines " + ", ".join(m["symbols"][:GROUP_SYMBOLS])
        out.append(line)
    if len(group["modules"]) > GROUP_MODULES:
        out.append(f"- … and {len(group['modules']) - GROUP_MODULES} more files")
    out += ["", f"Submit the answer by calling `tp_submit_groups` with one entry, id `{group['id']}`."]
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# checks
# --------------------------------------------------------------------------- #

_WS = re.compile(r"\s+")


def _norm(s: str) -> str:
    return _WS.sub("", s)


def quote_matches(lines: list[str], line: int, quote: str, slack: int = 2) -> int | None:
    """The line (1-based) within ±slack of ``line`` that contains ``quote``, ignoring whitespace."""
    q = _norm(quote)
    if len(q) < 3:
        return None
    for ln in sorted(range(line - slack, line + slack + 1), key=lambda x: abs(x - line)):
        if 1 <= ln <= len(lines):
            full = _norm(lines[ln - 1])
            # a fragment like `self.` or `return` proves nothing: the quote must be substantial
            if q in full and (len(q) >= 8 or 2 * len(q) >= len(full)):
                return ln
    return None


def clean_text(s: object, limit: int = 600) -> str:
    return str(s or "").strip()[:limit]
