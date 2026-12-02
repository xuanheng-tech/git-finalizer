"""Compatibility delegation shim to `agent_toolchain.tool_skill_sync`.

`coding-agent-toolchain` (`agent-toolchain`) is the single authoritative owner of
`tool-skill-sync`. When it is not installed (for example in standalone Git Finalizer
CI), this shim still serves `check --source-only git-finalizer` via `manifest_check`
and exposes Git Finalizer's Skill/manifest helpers.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
import sys
from typing import Any

from git_finalizer.toolchain._delegate import load_agent_toolchain_module
from git_finalizer.toolchain.manifest_check import (
    COMPATIBILITY_SKILL_NAME,
    SCHEMA_VERSION,
    SKILL_NAME,
    SKILL_PAYLOAD,
    TOOL_SKILL_MANIFEST_SCHEMA_VERSION,
    SyncError,
    canonical_json,
    check_self_manifest,
    finalizer_execution_lock,
    read_json,
    sha256_bytes,
    sha256_file,
    tree_sha256,
)

__all__ = [
    "COMPATIBILITY_SKILL_NAME",
    "SCHEMA_VERSION",
    "SKILL_NAME",
    "SKILL_PAYLOAD",
    "SyncError",
    "TOOL_SKILL_MANIFEST_SCHEMA_VERSION",
    "canonical_json",
    "check_self_manifest",
    "finalizer_execution_lock",
    "main",
    "read_json",
    "sha256_bytes",
    "sha256_file",
    "tree_sha256",
]


def __getattr__(name: str) -> Any:
    upstream = load_agent_toolchain_module("tool_skill_sync")
    if upstream is not None and hasattr(upstream, name):
        return getattr(upstream, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _standalone_source_only_check(argv: Sequence[str]) -> int | None:
    parser = argparse.ArgumentParser(prog="tool-skill-sync", add_help=False)
    parser.add_argument("--source-root", type=Path)
    parser.add_argument("--source-repo", action="append", default=[])
    parser.add_argument("command", nargs="?")
    parser.add_argument("--source-only", action="store_true")
    parser.add_argument("tool", nargs="?")
    # Interleaved positionals (`check --source-only git-finalizer`) parse correctly before
    # Python 3.12.7 only with the intermixed parser.
    args, unknown = parser.parse_known_intermixed_args(list(argv))
    if unknown or args.command != "check" or not args.source_only or args.tool != "git-finalizer":
        return None
    repo = Path(__file__).resolve().parents[3]
    for item in args.source_repo:
        name, sep, path = item.partition("=")
        if sep and name == "git-finalizer":
            repo = Path(path)
    result = check_self_manifest(repo)
    print(canonical_json(result).decode(), end="")
    return 0 if result["status"] == "PASS" else 1


def main(arguments: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if arguments is None else arguments)
    upstream = load_agent_toolchain_module("tool_skill_sync")
    if upstream is not None:
        return int(upstream.main(raw))
    standalone_rc = _standalone_source_only_check(raw)
    if standalone_rc is not None:
        return standalone_rc
    print(
        "tool-skill-sync: authoritative implementation lives in coding-agent-toolchain "
        "(agent-toolchain); install coding-agent-toolchain or set AGENT_TOOLCHAIN_SRC.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
