"""Build the frontend into src/trigpoint/web/dist before packaging.

Wheels published to PyPI ship the built frontend, so end users never need Node.
Building from a git checkout needs Node + npm once; set TRIGPOINT_SKIP_WEB=1 to
skip (the server then shows a short "frontend not built" page).
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class WebBuildHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:
        root = Path(self.root)
        dist = root / "src" / "trigpoint" / "web" / "dist" / "index.html"
        web = root / "web"
        if dist.exists() or os.environ.get("TRIGPOINT_SKIP_WEB") or not web.exists():
            return
        npm = shutil.which("npm")
        if npm is None:
            raise RuntimeError(
                "Building Trigpoint from source needs Node.js + npm to build the web UI "
                "(or set TRIGPOINT_SKIP_WEB=1)."
            )
        if not (web / "node_modules").exists():
            subprocess.run([npm, "ci" if (web / "package-lock.json").exists() else "install"], cwd=web, check=True)
        subprocess.run([npm, "run", "build"], cwd=web, check=True)
