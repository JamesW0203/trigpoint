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
    """Write atomically, readable only by this user from the first byte (it may hold an API key)."""
    path = _config_path()
    tmp = path.with_name(f".config.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(cfg, indent=2, ensure_ascii=False))
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)  # in case the file already existed
    os.replace(tmp, path)


def api_key() -> str | None:
    """User's own Anthropic key: env var first, then the saved one."""
    return os.environ.get("ANTHROPIC_API_KEY") or load_config().get("anthropic_api_key")


def key_source() -> str | None:
    """Where :func:`api_key` comes from: ``"env"``, ``"saved"`` or ``None``."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "env"
    return "saved" if load_config().get("anthropic_api_key") else None


def key_hint() -> str | None:
    """The key with everything but its last four characters hidden, for the UI."""
    key = api_key()
    return f"…{key[-4:]}" if key and len(key) >= 8 else ("已设置" if key else None)


def save_api_key(key: str | None) -> None:
    """Persist the key for every future run (``None`` forgets it)."""
    cfg = load_config()
    if key:
        cfg["anthropic_api_key"] = key
    else:
        cfg.pop("anthropic_api_key", None)
    save_config(cfg)


def check_api_key(key: str) -> str:
    """Normalise a pasted key; raise ValueError with a user-facing message if it can't be one."""
    key = key.strip().strip('"').strip("'")
    if key.lower().startswith("export ") or key.startswith("ANTHROPIC_API_KEY="):
        key = key.split("=", 1)[-1].strip().strip('"').strip("'")
    if not key:
        raise ValueError("key 是空的")
    if any(c.isspace() for c in key) or not key.isascii():
        raise ValueError("key 里不应该有空格、换行或中文字符，请检查是否复制完整")
    if len(key) < 20:
        raise ValueError("key 太短，可能没有复制完整")
    return key


def model() -> str | None:
    """A pi model pattern (``provider/id``, e.g. ``openai/gpt-5``) the user chose for Trigpoint;
    None means use pi's own default model."""
    return os.environ.get("TRIGPOINT_MODEL") or load_config().get("model") or None


def has_consent(root: Path) -> bool:
    return str(root.resolve()) in load_config().get("agent_consent", [])


def grant_consent(root: Path) -> None:
    cfg = load_config()
    consents = set(cfg.get("agent_consent", []))
    consents.add(str(root.resolve()))
    cfg["agent_consent"] = sorted(consents)
    save_config(cfg)
