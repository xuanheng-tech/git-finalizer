"""Compatibility delegation shim to `agent_toolchain.tool_temp_dir`."""

from __future__ import annotations

from collections.abc import Sequence
import sys
from typing import Any

from git_finalizer.toolchain._delegate import load_agent_toolchain_module


def __getattr__(name: str) -> Any:
    upstream = load_agent_toolchain_module("tool_temp_dir")
    if upstream is not None and hasattr(upstream, name):
        return getattr(upstream, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def main(argv: Sequence[str] | None = None) -> int:
    upstream = load_agent_toolchain_module("tool_temp_dir")
    if upstream is not None:
        return int(upstream.main(list(sys.argv[1:] if argv is None else argv)))
    print(
        "tool-temp-dir: authoritative implementation lives in coding-agent-toolchain "
        "(agent-toolchain); install coding-agent-toolchain or set AGENT_TOOLCHAIN_SRC.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
