from __future__ import annotations

from functools import lru_cache
from importlib.resources import files


def _load_template(relative_path: str) -> str:
    resource = files("nanobot").joinpath("templates", *relative_path.split("/"))
    return resource.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def load_default_persona() -> str:
    """Load the bundled personality used by every new Bot."""
    return _load_template("bot/AGENTS.md")


def load_legacy_template(relative_path: str) -> str:
    """Load a bundled pre-Bot template for lossless migration detection."""
    return _load_template(relative_path)
