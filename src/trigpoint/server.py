"""Local HTTP server: JSON API + the prebuilt web UI + the agent endpoint."""
from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from trigpoint import __version__, config
from trigpoint.agent import AgentUnavailable
from trigpoint.project import Project

WEB_DIST = Path(str(resources.files("trigpoint"))) / "web" / "dist"

NOT_BUILT = """<!doctype html><meta charset=utf-8><title>Trigpoint</title>
<body style="font:15px system-ui;padding:40px;max-width:640px">
<h2>Trigpoint 服务已启动，但前端没有打包</h2>
<p>你装的是没有前端产物的源码版本。在仓库里运行 <code>cd web && npm install && npm run build</code>
后重启即可。API 已可用：<a href="/api/status">/api/status</a></p></body>"""


class Ask(BaseModel):
    question: str
    focus: str | None = None


def _require_local_header(request: Request) -> None:
    # A custom header forces a CORS preflight, which this server never grants,
    # so other web pages in the browser can't trigger POSTs (e.g. agent calls).
    if request.headers.get("x-trigpoint") != "1":
        raise HTTPException(403, "missing X-Trigpoint header")


def _found(payload, what: str, key: str):
    if payload is None:
        raise HTTPException(404, f"unknown {what} {key}")
    return payload


def create_app(project: Project) -> FastAPI:
    codemap = project.codemap
    app = FastAPI(title="Trigpoint", version=__version__, docs_url=None, redoc_url=None)
    app.router.on_shutdown.append(project.close)
    # Only answer to localhost names (guards against DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]"])

    @app.get("/api/status")
    def status():
        return {"version": __version__, "root": str(project.root), "name": project.root.name,
                "summary": codemap.summary(), "agent": project.agent.status()}

    @app.get("/api/overview")
    def overview():
        return codemap.overview()

    # Opening a package (or a file or symbol in it) computes its call graph on first use.
    @app.get("/api/package")
    def package(id: str):
        return _found(codemap.package(id), "package", id)

    @app.get("/api/module")
    def module(id: str):
        return _found(codemap.module(id), "file", id)

    @app.get("/api/symbol")
    def symbol(id: str):
        return _found(codemap.symbol(id), "symbol", id)

    @app.get("/api/search")
    def search(q: str = ""):
        return codemap.search(q)

    @app.post("/api/reindex")
    def reindex(request: Request):
        _require_local_header(request)
        changed = codemap.refresh()
        return {"reindexed": changed, "summary": codemap.summary()}

    @app.post("/api/agent/consent")
    def consent(request: Request):
        _require_local_header(request)
        config.grant_consent(project.root)
        project.agent.runtime.prepare_async()  # fetch Node/pi in the background if needed
        return project.agent.status()

    @app.post("/api/agent/new")
    def new_conversation(request: Request):
        _require_local_header(request)
        project.agent.new_conversation()
        return {"ok": True}

    @app.post("/api/agent/tool/{name}")
    async def agent_tool(name: str, request: Request):
        # Called by the pi extension, not the browser.
        if request.headers.get("x-trigpoint-token") != project.agent.token:
            raise HTTPException(403, "bad token")
        args = await request.json()
        result = await run_in_threadpool(project.agent.tools.call, name, args if isinstance(args, dict) else {})
        return PlainTextResponse(result)

    @app.post("/api/agent/ask")
    def ask(body: Ask, request: Request):
        _require_local_header(request)
        try:
            events = project.agent.ask(body.question, body.focus)
            first = next(events)  # surface setup errors as HTTP errors
        except AgentUnavailable as e:
            raise HTTPException(409, str(e)) from e
        except StopIteration:
            first, events = None, iter(())

        def stream():
            if first is not None:
                yield f"data: {json.dumps(first, ensure_ascii=False)}\n\n"
            try:
                for ev in events:
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            except Exception as e:  # keep the stream well-formed for the UI
                yield f"data: {json.dumps({'type': 'error', 'message': repr(e)})}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    # -- web UI ------------------------------------------------------------------
    @app.get("/{path:path}", include_in_schema=False)
    def web(path: str):
        if path.startswith("api/"):
            raise HTTPException(404)
        index = WEB_DIST / "index.html"
        if not index.exists():
            return HTMLResponse(NOT_BUILT)
        candidate = (WEB_DIST / path).resolve()
        if path and candidate.is_file() and WEB_DIST.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(index)

    return app
