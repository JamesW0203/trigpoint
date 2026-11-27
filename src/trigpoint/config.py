"""Where Trigpoint keeps its state, and the user's settings.

Everything lives under ``~/.trigpoint`` (override with ``TRIGPOINT_HOME``) so the
analysed repository is never written to.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path


def home() -> Path:
    p = Path(os.environ.get("TRIGPOINT_HOME") or Path.home() / ".trigpoint")
    p.mkdir(parents=True, exist_ok=True)
    return p


def project_dir(root: Path) -> Path:
    root = root.resolve()
    digest = hashlib.sha1(str(root).encode()).hexdigest()[:10]
    p = home() / "projects" / f"{root.name}-{digest}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _config_path() -> Path:
    return home() / "config.json"


def load_config() -> dict:
    try:
        return json.loads(_config_path().read_text())
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict) -> None:
    path = _config_path()
    path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # it may hold an API key


def api_key() -> str | None:
    """User's own Anthropic key: env var first, then ``trigpoint set-key``."""
    return os.environ.get("ANTHROPIC_API_KEY") or load_config().get("anthropic_api_key")


def model() -> str:
    """A pi model pattern (``provider/id``), e.g. ``openai/gpt-5`` to use another provider."""
    return os.environ.get("TRIGPOINT_MODEL") or load_config().get("model") or "anthropic/claude-opus-5-5"


def has_consent(root: Path) -> bool:
    return str(root.resolve()) in load_config().get("agent_consent", [])


def grant_consent(root: Path) -> None:
    cfg = load_config()
    consents = set(cfg.get("agent_consent", []))
    consents.add(str(root.resolve()))
    cfg["agent_consent"] = sorted(consents)
    save_config(cfg)
