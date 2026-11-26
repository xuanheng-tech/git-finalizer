"""Compatibility delegation shim to `agent_toolchain.workflow_health`."""

from __future__ import annotations

from typing import Any

from git_finalizer.toolchain._delegate import load_agent_toolchain_module


def __getattr__(name: str) -> Any:
    upstream = load_agent_toolchain_module("workflow_health")
    if upstream is not None and hasattr(upstream, name):
        return getattr(upstream, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
