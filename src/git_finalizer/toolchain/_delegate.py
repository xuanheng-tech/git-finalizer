"""Locate and import the authoritative `agent_toolchain` package when available."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
import sys
from types import ModuleType

_REPO_ROOT = Path(__file__).resolve().parents[3]


def load_agent_toolchain_module(submodule: str) -> ModuleType | None:
    """Import `agent_toolchain.<submodule>` from installed site-packages or sibling checkout."""
    target = f"agent_toolchain.{submodule}"
    try:
        return importlib.import_module(target)
    except ModuleNotFoundError as exc:
        if exc.name not in {"agent_toolchain", target}:
            raise

    candidates: list[Path] = []
    env_src = os.environ.get("AGENT_TOOLCHAIN_SRC", "").strip()
    if env_src:
        candidates.append(Path(env_src).expanduser())
    sibling = _REPO_ROOT.parent / "agent-toolchain" / "src"
    if sibling.is_dir():
        candidates.append(sibling)

    for candidate in candidates:
        resolved = str(candidate.resolve())
        if not (candidate / "agent_toolchain").is_dir():
            continue
        if resolved not in sys.path:
            sys.path.insert(0, resolved)
        try:
            return importlib.import_module(target)
        except ModuleNotFoundError as exc:
            if exc.name not in {"agent_toolchain", target}:
                raise
    return None
