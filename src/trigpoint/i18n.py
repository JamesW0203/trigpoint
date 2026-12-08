"""Trigpoint speaks Chinese or English (``config.language()``). Each message is written in both,
side by side where it is used: ``tr("索引", "Index")``."""
from __future__ import annotations

from . import config


def tr(zh: str, en: str) -> str:
    return en if config.language() == "en" else zh
