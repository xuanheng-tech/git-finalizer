"""Minimal self-contained manifest, Skill-hash, and execution-lock helpers for Git Finalizer.

Multi-tool compatibility governance (`toolchain_compatibility.json`, cross-tool
`manifests/`, `tool-skill-sync`, `tool-temp-dir`, and `workflow_health`) is owned
authoritatively by `agent-toolchain` (`coding-agent-toolchain`). This helper stays
tiny so Git Finalizer's standalone release/contract checks keep working in isolated
CI checkouts where `agent-toolchain` is not installed.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import time
import tomllib
from typing import Any

SCHEMA_VERSION = 1
TOOL_SKILL_MANIFEST_SCHEMA_VERSION = 2
SKILL_NAME = "git-change-delivery"
COMPATIBILITY_SKILL_NAME = "three-tool-git-workflow"
SKILL_PAYLOAD = (
    "SKILL.md",
    "quick_validate.py",
    "unpublished_queue.py",
    "references/context-loader.md",
    "references/git-finalizer.md",
    "references/snapshot-runner.md",
    "references/unpublished-queue.md",
)
DEFAULT_LOCK_TIMEOUT = 10.0


class SyncError(Exception):
    """Raised when Git Finalizer's self-manifest validation fails."""


def canonical_json(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode()


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SyncError(f"invalid JSON {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise SyncError(f"JSON root must be an object: {path}")
    if raw != canonical_json(value):
        raise SyncError(f"JSON is not deterministically serialized: {path}")
    return value


def tree_sha256(root: Path, relative_paths: Sequence[str]) -> str:
    lines: list[str] = []
    for relative in relative_paths:
        path = root / relative
        if path.is_symlink() or not path.is_file():
            raise SyncError(f"Skill payload is not a regular file: {path}")
        lines.append(f"{sha256_file(path)}  {relative}\n")
    return sha256_bytes("".join(lines).encode())


@contextmanager
def finalizer_execution_lock(
    targets: Sequence[Path], *, timeout: float = DEFAULT_LOCK_TIMEOUT
) -> Iterator[None]:
    """Acquire exclusive `.git-finalizer-execution.lock` beside each target directory."""
    descriptors: list[int] = []
    try:
        for directory in sorted({target.parent.absolute() for target in targets}):
            if directory.is_symlink() or not directory.is_dir():
                raise OSError(f"unsafe lock directory: {directory}")
            lock_path = directory / ".git-finalizer-execution.lock"
            fd = os.open(
                lock_path,
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600,
            )
            descriptors.append(fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o077):
                raise OSError(f"unsafe execution lock: {lock_path}")
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"timed out waiting for execution lock: {lock_path}") from exc
                    time.sleep(0.05)
        yield
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def check_self_manifest(repo: Path) -> dict[str, Any]:
    """Validate Git Finalizer's own contract, manifest, pyproject scripts, and Skill payload."""
    repo = repo.resolve()
    errors: list[str] = []
    manifest: dict[str, Any] = {}
    contract_sha: str | None = None
    skill_sha: str | None = None
    try:
        manifest = read_json(repo / "tool_skill_manifest.json")
        contract_path = repo / "tool_cli_contract.json"
        contract = read_json(contract_path)
        contract_sha = sha256_file(contract_path)
        if manifest.get("schema_version") != TOOL_SKILL_MANIFEST_SCHEMA_VERSION:
            raise SyncError("unsupported ToolSkillManifest schema_version")
        if contract.get("schema_version") != SCHEMA_VERSION:
            raise SyncError("unsupported public CLI contract schema_version")
        if manifest.get("tool_name") != "git-finalizer" or contract.get("tool_name") != "git-finalizer":
            raise SyncError("tool_name mismatch")
        if manifest.get("tool_version") != contract.get("tool_version"):
            raise SyncError("tool version mismatch between manifest and CLI contract")
        if manifest.get("tool_commit") != "@release":
            raise SyncError("canonical source manifest tool_commit must be @release")
        with (repo / "pyproject.toml").open("rb") as stream:
            project = tomllib.load(stream).get("project", {})
        if project.get("version") != manifest.get("tool_version"):
            raise SyncError("pyproject.toml version does not match ToolSkillManifest")
        scripts = project.get("scripts", {})
        entrypoints = manifest.get("executable", {}).get("entrypoints")
        stable_entries = manifest.get("install_targets", {}).get("stable_entries")
        if (
            not isinstance(entrypoints, list)
            or entrypoints != stable_entries
            or tuple(sorted(scripts)) != tuple(sorted(entrypoints))
        ):
            raise SyncError("source public entrypoints do not match ToolSkillManifest")
        if manifest.get("public_cli_contract_sha256") != contract_sha:
            raise SyncError("public CLI contract SHA mismatch")
        skill_sha = tree_sha256(repo / "skills" / SKILL_NAME, SKILL_PAYLOAD)
        if manifest.get("canonical_skill_sha256") != skill_sha:
            raise SyncError("canonical Skill payload SHA mismatch")
        compat_sha = sha256_file(repo / "skills" / COMPATIBILITY_SKILL_NAME / "SKILL.md")
        if manifest.get("compatibility_skill", {}).get("sha256") != compat_sha:
            raise SyncError("compatibility Skill SHA mismatch")
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, SyncError) as exc:
        errors.append(str(exc))

    return {
        "tool": "git-finalizer",
        "status": "PASS" if not errors else "FAIL",
        "source_selection": "self_manifest_standalone",
        "canonical_tool_version": manifest.get("tool_version"),
        "canonical_skill_sha256": skill_sha,
        "public_cli_contract_sha256": contract_sha,
        "errors": errors,
    }
