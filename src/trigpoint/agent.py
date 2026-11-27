"""The code-reading agent: Claude with read-only tools over the local index.

The agent never sees the whole repository. It only receives what its tools
return (symbol names, call edges, and the source of the symbols or line ranges
it asks for), and the UI shows every tool call so the user sees what was sent.

The backend is behind ``Agent.ask`` so another runtime (for example the pi
coding agent over its RPC mode) can be swapped in later without touching the
server or the UI.
"""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import anthropic
from anthropic import beta_tool

from trigpoint import config, graph
from trigpoint.indexer.store import IndexStore

MAX_SOURCE_LINES = 400

WHAT_IS_SENT = (
    "Trigpoint 的 agent 使用你自己的 Anthropic API key，会把以下内容发送给 Anthropic API："
    "你的问题；agent 通过工具读取的内容（符号名、调用关系、它主动打开的函数/类源码或文件片段，"
    "每次最多 400 行）。不会整体上传仓库，每次工具调用都会在界面上列出。"
)

SYSTEM = """You are Trigpoint's code-reading agent. You help a developer understand one Python \
repository through a code map. Rules:
- Ground every claim in what your tools return. Use the tools before answering.
- Edges have tiers. "resolved" edges are proven by static analysis; "ambiguous" edges are \
name-matched candidates and may be wrong. Say which tier a relationship comes from. If you \
conclude something the static edges do not show, label it clearly as your inference.
- Refer to code by its qualified name (e.g. pkg.module.Class.method) so the UI can link it.
- Be concise. Answer in the language the user writes in.

Repository overview:
{overview}"""


class AgentUnavailable(RuntimeError):
    pass


class Agent:
    def __init__(self, store: IndexStore, root: Path):
        self.store = store
        self.root = root

    # -- status ------------------------------------------------------------------
    def status(self) -> dict:
        return {
            "has_key": bool(config.api_key()),
            "consented": config.has_consent(self.root),
            "model": config.model(),
            "what_is_sent": WHAT_IS_SENT,
        }

    # -- tools -------------------------------------------------------------------
    def _tools(self):
        store, root = self.store, self.root

        @beta_tool
        def search_symbols(query: str, limit: int = 20) -> str:
            """Find modules, classes, functions and methods whose name or qualified name contains the query.

            Args:
                query: Substring to look for, e.g. "session" or "app.Flask".
                limit: Maximum results (default 20).
            """
            rows = graph.search(store, query, limit=min(limit, 50))
            return json.dumps(rows, ensure_ascii=False)

        @beta_tool
        def get_symbol(qualname: str) -> str:
            """Get a symbol's signature, docstring, source code, callers and callees (with edge tiers).

            Args:
                qualname: Fully qualified name, e.g. "pkg.module.Class.method".
            """
            d = graph.symbol_detail(store, root, qualname)
            if d is None:
                return json.dumps({"error": f"no symbol named {qualname}; try search_symbols"})
            code_lines = d["code"].splitlines()
            if len(code_lines) > MAX_SOURCE_LINES:
                d["code"] = "\n".join(code_lines[:MAX_SOURCE_LINES])
                d["code_note"] = (f"source truncated to the first {MAX_SOURCE_LINES} of {len(code_lines)} lines; "
                                  "use read_file for the rest")
            return json.dumps(d, ensure_ascii=False)

        @beta_tool
        def read_file(path: str, start_line: int = 1, end_line: int = 200) -> str:
            """Read a line range of a file in the repository (at most 400 lines per call).

            Args:
                path: Path relative to the repository root, as shown in symbol results.
                start_line: First line, 1-based.
                end_line: Last line, inclusive.
            """
            end_line = min(end_line, start_line + MAX_SOURCE_LINES - 1)
            try:
                text = graph.read_source(root, path, start_line, end_line)
            except (OSError, ValueError) as e:
                return json.dumps({"error": str(e)})
            return json.dumps({"path": path, "start_line": start_line, "end_line": end_line, "text": text},
                              ensure_ascii=False)

        @beta_tool
        def module_dependencies(module: str) -> str:
            """List which repo modules a module depends on and which depend on it (aggregated edges with tiers).

            Args:
                module: Dotted module name, e.g. "pkg.module".
            """
            ov = graph.overview(store)
            out = [e for e in ov["edges"] if e["source"] == module]
            inc = [e for e in ov["edges"] if e["target"] == module]
            return json.dumps({"depends_on": out, "used_by": inc}, ensure_ascii=False)

        return [search_symbols, get_symbol, read_file, module_dependencies]

    def _overview_text(self) -> str:
        s = self.store.summary()
        mods = self.store.query("SELECT id, doc FROM symbols WHERE kind='module' ORDER BY id LIMIT 300")
        lines = [f"counts: {s['counts']}, call-edge coverage (resolved share): {s['coverage']}"]
        lines += [f"- {m['id']}" + (f": {m['doc']}" if m["doc"] else "") for m in mods]
        return "\n".join(lines)

    # -- run -------------------------------------------------------------------
    def ask(self, question: str, focus: str | None = None) -> Iterator[dict]:
        """Run one question; yield UI events: tool / text / done / error."""
        key = config.api_key()
        if not key:
            raise AgentUnavailable("no API key: set ANTHROPIC_API_KEY or run `trigpoint set-key`")
        if not config.has_consent(self.root):
            raise AgentUnavailable("consent required before sending code to the API")

        client = anthropic.Anthropic(api_key=key)
        prompt = question if not focus else f"(The user is looking at `{focus}` on the map.)\n\n{question}"
        runner = client.beta.messages.tool_runner(
            model=config.model(),
            max_tokens=16000,
            system=SYSTEM.format(overview=self._overview_text()),
            tools=self._tools(),
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": "medium"},
            # On a policy decline, let the API retry on a fallback model in the same call.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            max_iterations=20,
        )
        last = None
        try:
            for message in runner:
                last = message
                for block in message.content:
                    if block.type == "tool_use":
                        yield {"type": "tool", "name": block.name, "input": block.input}
                    elif block.type == "text" and block.text.strip() and message.stop_reason != "tool_use":
                        yield {"type": "text", "text": block.text}
        except anthropic.AuthenticationError:
            yield {"type": "error", "message": "API key 无效（401）。请检查 ANTHROPIC_API_KEY 或重新运行 trigpoint set-key。"}
            return
        except anthropic.RateLimitError:
            yield {"type": "error", "message": "触发了 API 限流（429），请稍后再试。"}
            return
        except anthropic.APIStatusError as e:
            yield {"type": "error", "message": f"API 错误 {e.status_code}: {e.message}"}
            return
        except anthropic.APIConnectionError:
            yield {"type": "error", "message": "连不上 Anthropic API，请检查网络或代理。"}
            return
        if last is not None and last.stop_reason == "refusal":
            yield {"type": "error", "message": "模型拒绝回答这个问题。"}
            return
        usage = getattr(last, "usage", None)
        yield {"type": "done", "usage": {"input_tokens": getattr(usage, "input_tokens", None),
                                         "output_tokens": getattr(usage, "output_tokens", None)}}
