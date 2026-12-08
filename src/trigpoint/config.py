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
    """Write atomically, readable only by this user from the first byte (it lists their repositories)."""
    path = _config_path()
    tmp = path.with_name(f".config.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(cfg, indent=2, ensure_ascii=False))
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)  # in case the file already existed
    os.replace(tmp, path)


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


LANGS = ("zh", "en")


_saved_lang: tuple[object, str | None] = (None, None)  # (config.json's mtime, its "lang"): read once per change


def language() -> str:
    """The language Trigpoint speaks — page, messages, command line, AI summaries: ``zh`` or ``en``.
    ``TRIGPOINT_LANG`` wins; otherwise the user's choice (the page's 中/EN switch, or ``--lang``); Chinese by default."""
    global _saved_lang
    lang = os.environ.get("TRIGPOINT_LANG")
    if lang not in LANGS:
        path = _config_path()
        try:
            stamp: object = (str(path), path.stat().st_mtime_ns)
        except OSError:
            stamp = (str(path), None)
        if _saved_lang[0] != stamp:  # another process (`trigpoint --lang`) may have changed it
            _saved_lang = (stamp, load_config().get("lang"))
        lang = _saved_lang[1]
    return lang if lang in LANGS else "zh"


def set_language(lang: str) -> None:
    """Remember the user's choice; while TRIGPOINT_LANG is set it decides, and a choice is not kept."""
    if lang not in LANGS:
        raise ValueError(lang)
    if os.environ.get("TRIGPOINT_LANG") in LANGS:
        return
    global _saved_lang
    cfg = load_config()
    cfg["lang"] = lang
    save_config(cfg)
    _saved_lang = (None, None)  # read it again: two switches can share a file timestamp
