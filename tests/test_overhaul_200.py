"""Regression and frontier-feature verification tests for git-finalizer 2.0.0."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from git_finalizer.delivery import (
    content_scan,
    policy,
    repo_bootstrap,
    scanners,
    snapshot_verify,
    trailers,
)
from git_finalizer.errors import ErrorCode, FinalizerError

FINALIZER = ROOT / "git-finalize"


def _clean_env(extra: dict[str, str] | None = None, *, home: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
    ):
        env.pop(key, None)
    env.update(
        {
            "LC_ALL": "C",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Overhaul Tester",
            "GIT_AUTHOR_EMAIL": "tester@example.com",
            "GIT_COMMITTER_NAME": "Overhaul Tester",
            "GIT_COMMITTER_EMAIL": "tester@example.com",
        }
    )
    if home is not None:
        env["HOME"] = str(home)
    if extra:
        env.update(extra)
    return env


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env or _clean_env(),
        check=True,
    )
    return res.stdout.strip()


def _init_repo(base: Path, *, branch: str = "main", with_base_commit: bool = True) -> Path:
    repo = base / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    env = _clean_env()
    subprocess.run(
        ["git", "init", "--quiet", f"--initial-branch={branch}", str(repo)],
        env=env,
        check=True,
    )
    if with_base_commit:
        (repo / "base.txt").write_text("base\n", encoding="utf-8")
        _git(repo, "add", "--", "base.txt", env=env)
        _git(repo, "commit", "-m", "initial commit", env=env)
    return repo


class Overhaul200Tests(unittest.TestCase):
    """Verify P0/P1/P2 fixes and frontier 2.0.0 capabilities."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_finalizer(
        self, *args: str, extra_env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(FINALIZER), *args],
            capture_output=True,
            text=True,
            env=_clean_env(extra_env),
            check=False,
        )

    def test_state_aware_cli_parsing_prevents_flag_value_hijack_and_fake_success(self) -> None:
        repo = _init_repo(self.root / "parse")
        (repo / "note.txt").write_text("hello\n", encoding="utf-8")

        res1 = self._run_finalizer(
            "--mode",
            "commit-only",
            "--repo",
            str(repo),
            "--message",
            "--repo-plan",
            "--",
            "note.txt",
        )
        self.assertEqual(res1.returncode, 0, msg=res1.stderr)
        self.assertEqual(_git(repo, "log", "-1", "--format=%s"), "--repo-plan")

        (repo / "note.txt").write_text("hello2\n", encoding="utf-8")
        res2 = self._run_finalizer(
            "--mode",
            "commit-only",
            "--repo",
            str(repo),
            "--message",
            "--summary",
            "--",
            "note.txt",
        )
        self.assertEqual(res2.returncode, 0, msg=res2.stderr)
        self.assertNotIn('"summary_schema_version"', res2.stdout)
        self.assertEqual(_git(repo, "log", "-1", "--format=%s"), "--summary")

        for flag in ("--version", "--help"):
            with self.subTest(flag=flag):
                bad = self._run_finalizer("--summary", flag)
                self.assertNotEqual(bad.returncode, 0)
                payload = json.loads(bad.stdout)
                self.assertNotEqual(payload["status"], "success")
                self.assertEqual(payload["error_code"], ErrorCode.CLI_INVALID_ARGS)

    def test_atomic_staging_leaves_index_clean_when_validation_fails(self) -> None:
        repo = _init_repo(self.root / "atomic")
        (repo / "pre.txt").write_text("staged-already\n", encoding="utf-8")
        _git(repo, "add", "--", "pre.txt")
        index_before = _git(repo, "ls-files", "--stage")

        bad_payload = "ghp_" + ("A1b2C3d4E5" * 3) + "\n"
        (repo / "leak.txt").write_text(bad_payload, encoding="utf-8")

        res = self._run_finalizer(
            "--mode",
            "commit-only",
            "--summary",
            "--repo",
            str(repo),
            "--message",
            "should fail before touching index",
            "--",
            "leak.txt",
        )
        self.assertNotEqual(res.returncode, 0)
        index_after = _git(repo, "ls-files", "--stage")
        self.assertEqual(index_before, index_after)

    def test_execution_lock_fd_is_not_inherited_by_subprocesses(self) -> None:
        wrapper_dir = self.root / "lockbin"
        wrapper_dir.mkdir(mode=0o755)
        wrapper_dir.chmod(0o755)
        wrapper = wrapper_dir / "git-finalize"
        wrapper.symlink_to(FINALIZER)
        lockfile = wrapper_dir / ".git-finalizer-execution.lock"
        lockfile.write_text("", encoding="utf-8")
        lockfile.chmod(0o600)

        probe = wrapper_dir / "sarif-fd-probe.py"
        probe.write_text(
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import json, os, sys",
                    "from pathlib import Path",
                    "report_path = Path(sys.argv[2])",
                    "lock_name = '.git-finalizer-execution.lock'",
                    "fd_dir = Path('/proc/self/fd')",
                    "if fd_dir.is_dir():",
                    "    for item in fd_dir.iterdir():",
                    "        try:",
                    "            target = os.readlink(item)",
                    "        except OSError:",
                    "            continue",
                    "        if lock_name in target:",
                    "            raise SystemExit(f'inherited lock fd: {item.name} -> {target}')",
                    "report_path.write_text(json.dumps({'version': '2.1.0', 'runs': [{'results': []}]}), encoding='utf-8')",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        probe.chmod(0o700)

        repo = _init_repo(self.root / "lockrepo")
        (repo / "ok.txt").write_text("clean\n", encoding="utf-8")
        res = subprocess.run(
            [
                str(wrapper),
                "--mode",
                "commit-only",
                "--summary",
                "--repo",
                str(repo),
                "--scanner",
                "sarif-cmd",
                "--sarif-cmd",
                str(probe),
                "--message",
                "clean with cloexec lock",
                "--",
                "ok.txt",
            ],
            capture_output=True,
            text=True,
            env=_clean_env(),
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)

    def test_content_scan_precision_and_sr_epoch6_patterns(self) -> None:
        self.assertEqual(content_scan.scan(b"issue: SK-2026-ABCDEFGH1234567890"), "CLEAR")
        self.assertEqual(
            content_scan.scan(("header=eyJ" + "a1B2c3D4e5" + ".eyJ" + "f6G7h8I9j0" + "." + "k1L2m3N4o5").encode()),
            "KNOWN",
        )
        self.assertEqual(
            content_scan.scan(("bot=" + "xoxb-" + "1234567890-" + "AbCdEfGhIjKl").encode()),
            "KNOWN",
        )
        self.assertEqual(
            content_scan.scan(("stripe=" + "sk_live_" + "51" + ("AbCdEf1234" * 3)).encode()),
            "KNOWN",
        )
        self.assertEqual(
            content_scan.scan(("app_token=" + "unquoted_secret_val_123456").encode()),
            "ASSIGNMENT",
        )

    def test_ai_provenance_trailers_and_agent_trace_note(self) -> None:
        built = trailers.build_provenance_trailers(
            trailer_agent="copilot-agent",
            snapshot_id="a" * 40,
            trace_ref="urn:agent-trace:run-9",
        )
        self.assertEqual(
            built,
            [
                ("Assisted-by", "copilot-agent"),
                ("Snapshot-Evidence-Id", "a" * 40),
                ("Agent-Trace-Ref", "urn:agent-trace:run-9"),
            ],
        )

        repo = _init_repo(self.root / "trace")
        (repo / "feature.py").write_text("print('hi')\n", encoding="utf-8")
        res = self._run_finalizer(
            "--mode",
            "commit-only",
            "--summary",
            "--repo",
            str(repo),
            "--message",
            "feat: provenance commit",
            "--trailer-agent",
            "claude-sonnet",
            "--trace-ref",
            "urn:trace:run-42",
            "--agent-trace",
            "--",
            "feature.py",
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)
        summary = json.loads(res.stdout)
        self.assertEqual(summary["status"], "success")
        self.assertEqual(
            summary["mode_result"]["trailers_applied"],
            [
                "Assisted-by: claude-sonnet",
                "Agent-Trace-Ref: urn:trace:run-42",
            ],
        )
        body = _git(repo, "log", "-1", "--format=%B")
        self.assertIn("Assisted-by: claude-sonnet", body)
        self.assertIn("Agent-Trace-Ref: urn:trace:run-42", body)

        note_raw = _git(repo, "notes", "--ref", "refs/notes/agent-trace", "show", "HEAD")
        note = json.loads(note_raw)
        self.assertEqual(note["schema"], "https://agent-trace.dev/v0/record.schema.json")
        self.assertEqual(note["metadata"]["agent"], "claude-sonnet")
        self.assertEqual(note["metadata"]["trace_ref"], "urn:trace:run-42")
        self.assertEqual(note["files"][0]["path"], "feature.py")
        self.assertIn("sha256", note["files"][0])

    def test_declarative_delivery_policy_and_opa_hook(self) -> None:
        repo = _init_repo(self.root / "policy", branch="release/v1")
        agents_dir = repo / ".agents"
        agents_dir.mkdir()
        (agents_dir / "delivery-policy.toml").write_text(
            "\n".join(
                [
                    "schema_version = 1",
                    'extra_protected_branches = ["release/*"]',
                    'forbid_paths = ["*.pem"]',
                    'require_trailers = ["Assisted-by"]',
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        _git(repo, "add", "--", ".agents/delivery-policy.toml")
        _git(repo, "commit", "-m", "add delivery policy")

        (repo / "work.txt").write_text("ok\n", encoding="utf-8")
        res_branch = self._run_finalizer(
            "--mode",
            "commit-only",
            "--summary",
            "--repo",
            str(repo),
            "--message",
            "blocked by release/* pattern",
            "--trailer-agent",
            "agent",
            "--",
            "work.txt",
        )
        self.assertNotEqual(res_branch.returncode, 0)
        self.assertEqual(json.loads(res_branch.stdout)["error_code"], ErrorCode.BRANCH_PROTECTED)

        # Switch to allowed branch, test forbid_paths and require_trailers.
        _git(repo, "checkout", "-b", "feat/work")
        (repo / "cert.pem").write_text("nonsecret cert placeholder\n", encoding="utf-8")
        res_forbid = self._run_finalizer(
            "--mode",
            "commit-only",
            "--summary",
            "--repo",
            str(repo),
            "--message",
            "blocked path",
            "--trailer-agent",
            "agent",
            "--",
            "cert.pem",
        )
        self.assertNotEqual(res_forbid.returncode, 0)
        self.assertEqual(json.loads(res_forbid.stdout)["error_code"], ErrorCode.POLICY_DENIED)

        res_missing_trailer = self._run_finalizer(
            "--mode",
            "commit-only",
            "--summary",
            "--repo",
            str(repo),
            "--message",
            "missing required trailer",
            "--",
            "work.txt",
        )
        self.assertNotEqual(res_missing_trailer.returncode, 0)
        self.assertEqual(json.loads(res_missing_trailer.stdout)["error_code"], ErrorCode.POLICY_DENIED)

        # Invalid schema_version fails closed.
        bad_repo = _init_repo(self.root / "bad-policy")
        (bad_repo / ".agents").mkdir()
        (bad_repo / ".agents" / "delivery-policy.toml").write_text("schema_version = 99\n", encoding="utf-8")
        with self.assertRaises(FinalizerError) as ctx:
            policy.load_delivery_policy(bad_repo)
        self.assertEqual(ctx.exception.code, ErrorCode.POLICY_DENIED)

        # OPA policy hook: allow then deny.
        opa_bin = self.root / "opa_bin"
        opa_bin.mkdir()
        opa_exe = opa_bin / "opa"
        opa_exe.write_text(
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import json, os, sys",
                    "mode = os.environ.get('OPA_MODE', 'allow')",
                    "val = [] if mode == 'allow' else ['deny: policy gate failed']",
                    "print(json.dumps({'result': [{'expressions': [{'value': val}]}]}))",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        opa_exe.chmod(0o700)
        rego = self.root / "delivery.rego"
        rego.write_text("package git_finalizer.delivery\ndeny := []\n", encoding="utf-8")

        res_opa_ok = self._run_finalizer(
            "--mode",
            "commit-only",
            "--summary",
            "--repo",
            str(repo),
            "--message",
            "allowed by opa",
            "--trailer-agent",
            "agent",
            "--opa-policy",
            str(rego),
            "--",
            "work.txt",
            extra_env={"PATH": f"{opa_bin}:{os.environ.get('PATH', '')}", "OPA_MODE": "allow"},
        )
        self.assertEqual(res_opa_ok.returncode, 0, msg=res_opa_ok.stdout)

        (repo / "work.txt").write_text("ok2\n", encoding="utf-8")
        res_opa_deny = self._run_finalizer(
            "--mode",
            "commit-only",
            "--summary",
            "--repo",
            str(repo),
            "--message",
            "denied by opa",
            "--trailer-agent",
            "agent",
            "--opa-policy",
            str(rego),
            "--",
            "work.txt",
            extra_env={"PATH": f"{opa_bin}:{os.environ.get('PATH', '')}", "OPA_MODE": "deny"},
        )
        self.assertNotEqual(res_opa_deny.returncode, 0)
        self.assertEqual(json.loads(res_opa_deny.stdout)["error_code"], ErrorCode.POLICY_DENIED)

    def test_sarif_scanner_orchestration_and_fail_closed(self) -> None:
        script_dir = self.root / "scanners"
        script_dir.mkdir()
        sarif_exe = script_dir / "fake-sarif.py"
        sarif_exe.write_text(
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import json, os, sys",
                    "from pathlib import Path",
                    "mode = os.environ.get('SARIF_MODE', 'clean')",
                    "if mode == 'clean':",
                    "    doc = {'version': '2.1.0', 'runs': [{'results': [",
                    "        {'ruleId': 'suppressed', 'level': 'error', 'suppressions': [{'kind': 'inSource'}]},",
                    "        {'ruleId': 'info', 'level': 'note', 'kind': 'informational'},",
                    "    ]}]}",
                    "elif mode == 'block':",
                    "    doc = {'version': '2.1.0', 'runs': [{'results': [{'ruleId': 'hardcoded-secret', 'level': 'error', 'locations': [{'physicalLocation': {'artifactLocation': {'uri': 'app.py'}, 'region': {'startLine': 3}}}]}]}]}",
                    "else:",
                    "    doc = {'version': '1.0.0', 'runs': []}",
                    "Path(sys.argv[2]).write_text(json.dumps(doc), encoding='utf-8')",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        sarif_exe.chmod(0o700)

        repo = _init_repo(self.root / "sarif")
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        res_clean = self._run_finalizer(
            "--mode",
            "commit-only",
            "--summary",
            "--repo",
            str(repo),
            "--scanner",
            "sarif-cmd",
            "--sarif-cmd",
            str(sarif_exe),
            "--message",
            "clean sarif",
            "--",
            "app.py",
            extra_env={"SARIF_MODE": "clean"},
        )
        self.assertEqual(res_clean.returncode, 0, msg=res_clean.stdout)

        (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
        index_before = _git(repo, "ls-files", "--stage")
        res_block = self._run_finalizer(
            "--mode",
            "commit-only",
            "--summary",
            "--repo",
            str(repo),
            "--scanner",
            "sarif-cmd",
            "--sarif-cmd",
            str(sarif_exe),
            "--message",
            "blocked sarif",
            "--",
            "app.py",
            extra_env={"SARIF_MODE": "block"},
        )
        self.assertNotEqual(res_block.returncode, 0)
        self.assertEqual(json.loads(res_block.stdout)["error_code"], ErrorCode.EXTERNAL_SCANNER_BLOCKED)
        self.assertEqual(index_before, _git(repo, "ls-files", "--stage"))

        with self.assertRaises(FinalizerError):
            scanners.parse_sarif_findings(b'{"version": "1.0.0", "runs": []}', "sarif-cmd")

    def test_snapshot_verify_sr260_batch_read_content_and_size_guard(self) -> None:
        repo = _init_repo(self.root / "snap", with_base_commit=False)
        content_text = "alpha = 1\n"
        file_bytes = content_text.encode("utf-8")
        (repo / "a.py").write_bytes(file_bytes)

        file_sha = hashlib.sha256(file_bytes).hexdigest()
        ws = hashlib.sha256()
        ws.update(b"a.py\0" + str(len(file_bytes)).encode("ascii") + b"\0" + file_sha.encode("ascii") + b"\0" + b"0\n")
        snap_id = "c" * 64

        bin_dir = self.root / "sr260"
        bin_dir.mkdir()
        sr_log = self.root / "sr_calls.log"
        sr_bin = bin_dir / "snapshot-runner"
        sr_bin.write_text(
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import json, os, sys",
                    "from pathlib import Path",
                    "args = sys.argv[1:]",
                    "with open(os.environ['SR_LOG'], 'a', encoding='utf-8') as f:",
                    "    f.write(' '.join(args) + '\\n')",
                    "snap_id = args[1]",
                    "fields_order = ['status_short', 'staged_diff', 'unstaged_diff', 'file_context', 'baseline_kind', 'baseline_oid', 'initial_publication']",
                    "data_dict = {",
                    "  'status_short': '?? a.py\\n',",
                    "  'staged_diff': '',",
                    "  'unstaged_diff': '',",
                    "  'file_context': [{'path': 'a.py', 'content': os.environ['CTX_CONTENT']}],",
                    "  'baseline_kind': 'empty_tree',",
                    "  'baseline_oid': '4b825dc642cb6eb9a060e54bf8d69288fbee4904',",
                    "  'initial_publication': {",
                    "    'schema_version': 1,",
                    "    'mode': 'unborn',",
                    "    'complete': True,",
                    "    'sensitive_scan': 'complete',",
                    "    'changed_file_count': 1,",
                    "    'covered_file_count': 1,",
                    "    'content_file_count': 1,",
                    "    'generated_file_count': 0,",
                    "    'workspace_sha256': os.environ['WS_SHA'],",
                    "    'files': [{'path': 'a.py', 'bytes': int(os.environ['F_BYTES']), 'sha256': os.environ['F_SHA'], 'executable': False, 'coverage': 'content'}],",
                    "    'generated_trees': [],",
                    "  },",
                    "}",
                    "if '--fields' in args:",
                    "    sel = {'kind': 'fields', 'values': args[args.index('--fields') + 1].split(',')}",
                    "    ev = {'fields': data_dict}",
                    "elif '--field' in args:",
                    "    fname = args[args.index('--field') + 1]",
                    "    sel = {'kind': 'field', 'value': fname}",
                    "    ev = {'field': fname, 'value': data_dict[fname]}",
                    "else:",
                    "    sel = {'kind': 'index'}",
                    "    extras = [x for x in os.environ.get('SR_INDEX_EXTRAS', '').split(',') if x]",
                    "    ev = {'fields': [{'field': f} for f in [*fields_order, *extras]]}",
                    "doc = {",
                    "  'evidence_schema_version': 1,",
                    "  'command': 'diff-audit',",
                    "  'snapshot_id': snap_id,",
                    "  'repository': Path(os.environ['TARGET_REPO']).name,",
                    "  'status': 'complete',",
                    "  'truncated': False,",
                    "  'evidence_gap': False,",
                    "  'found': True,",
                    "  'runner_version': os.environ['SR_VER'],",
                    "  'selector': sel,",
                    "  'evidence': ev,",
                    "}",
                    "print(json.dumps(doc))",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        sr_bin.chmod(0o700)

        env_ok = {
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            "SR_LOG": str(sr_log),
            "SR_VER": "2.6.0",
            "SR_CONTRACT": "4",
            "SR_INDEX_EXTRAS": "current_branch,head",
            "TARGET_REPO": str(repo),
            "CTX_CONTENT": content_text,
            "WS_SHA": ws.hexdigest(),
            "F_BYTES": str(len(file_bytes)),
            "F_SHA": file_sha,
        }
        with mock.patch.dict(os.environ, env_ok):
            snapshot_verify.verify_snapshot_evidence(snap_id, repo, "worktree", ["a.py"])
        calls = sr_log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(any("--fields" in line for line in calls))

        # Unexpected extra index field fails closed even on 2.6.0.
        with (
            mock.patch.dict(os.environ, {**env_ok, "SR_INDEX_EXTRAS": "current_branch,head,rogue"}),
            self.assertRaises(FinalizerError) as rogue_ctx,
        ):
            snapshot_verify.verify_snapshot_evidence(snap_id, repo, "worktree", ["a.py"])
        self.assertEqual(rogue_ctx.exception.code, ErrorCode.SNAPSHOT_EVIDENCE_REJECTED)

        # Tampered file_context.content fails closed.
        sr_log.unlink()
        with mock.patch.dict(os.environ, {**env_ok, "CTX_CONTENT": "tampered\n"}):
            with self.assertRaises(FinalizerError) as ctx:
                snapshot_verify.verify_snapshot_evidence(snap_id, repo, "worktree", ["a.py"])
            self.assertEqual(ctx.exception.code, ErrorCode.SNAPSHOT_EVIDENCE_REJECTED)

        # Legacy SR 2.5.13 contract_version 3 continues working cleanly.
        sr_log.unlink()
        with mock.patch.dict(
            os.environ,
            {**env_ok, "SR_VER": "2.5.13", "SR_CONTRACT": "3", "SR_INDEX_EXTRAS": ""},
        ):
            snapshot_verify.verify_snapshot_evidence(snap_id, repo, "worktree", ["a.py"])
        legacy_calls = sr_log.read_text(encoding="utf-8").splitlines()
        self.assertFalse(any("--fields" in line for line in legacy_calls))

        # Oversized git object checks `cat-file -s` BEFORE materializing `cat-file blob`.
        seen_cmds: list[tuple[str, ...]] = []

        def fake_git(_repo: Path, *git_args: str, git_env: dict[str, str] | None = None):
            seen_cmds.append(git_args)
            if "ls-files" in git_args:
                return subprocess.CompletedProcess(git_args, 0, b"100644 " + b"b" * 40 + b" 0\ta.py\0", b"")
            if "cat-file" in git_args and "-s" in git_args:
                return subprocess.CompletedProcess(
                    git_args, 0, str(snapshot_verify.MAX_SCAN_BYTES + 1).encode("ascii") + b"\n", b""
                )
            raise AssertionError(f"unexpected git call: {git_args}")

        with (
            mock.patch.object(snapshot_verify, "_git_command", side_effect=fake_git),
            self.assertRaises(FinalizerError),
        ):
            snapshot_verify._read_git_version(repo, "index", "a.py", git_env=None)
        self.assertTrue(any(c[:2] == ("cat-file", "-s") for c in seen_cmds))
        self.assertFalse(any(c[:2] == ("cat-file", "blob") for c in seen_cmds))

    def test_repo_bootstrap_rejects_non_loopback_http_and_allows_loopback(self) -> None:
        with self.assertRaises(repo_bootstrap.BootstrapFailure):
            repo_bootstrap._validate_gitea_url("http://gitea.example.com:3000", allow_insecure_http=False)
        norm, host, port = repo_bootstrap._validate_gitea_url(
            "http://127.0.0.1:3000/", allow_insecure_http=False
        )
        self.assertEqual((norm, host, port), ("http://127.0.0.1:3000", "127.0.0.1", 3000))

    def _write_opa_stub(self, directory: Path) -> tuple[Path, Path, Path]:
        opa_bin = directory / "opa_bin"
        opa_bin.mkdir(parents=True, exist_ok=True)
        input_log = directory / "opa_inputs.jsonl"
        opa_exe = opa_bin / "opa"
        opa_exe.write_text(
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import json, os, sys",
                    "raw_in = sys.stdin.read()",
                    "with open(os.environ['OPA_INPUT_LOG'], 'a', encoding='utf-8') as f:",
                    "    f.write(raw_in.strip() + '\\n')",
                    "mode = os.environ.get('OPA_MODE', 'allow')",
                    "val = [] if mode == 'allow' else ['deny: opa blocked existing-commit delivery']",
                    "print(json.dumps({'result': [{'expressions': [{'value': val}]}]}))",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        opa_exe.chmod(0o700)
        rego = directory / "delivery.rego"
        rego.write_text("package git_finalizer.delivery\ndeny := []\n", encoding="utf-8")
        return opa_bin, rego, input_log

    def test_opa_policy_enforced_across_all_six_existing_commit_modes_and_policy_consistency(self) -> None:
        opa_dir = self.root / "opa_six"
        opa_bin, rego, input_log = self._write_opa_stub(opa_dir)
        base_path = f"{opa_bin}:{os.environ.get('PATH', '')}"

        def opa_env(mode: str) -> dict[str, str]:
            return {"PATH": base_path, "OPA_MODE": mode, "OPA_INPUT_LOG": str(input_log)}

        def init_bare(name: str) -> Path:
            remote = opa_dir / f"{name}.git"
            subprocess.run(
                ["git", "init", "--quiet", "--bare", "--initial-branch=main", str(remote)],
                env=_clean_env(),
                check=True,
            )
            return remote

        # 1. resume-initial-publish
        r1 = _init_repo(opa_dir / "c1", branch="main", with_base_commit=True)
        rem1 = init_bare("rem1")
        _git(r1, "remote", "add", "origin", str(rem1))
        h1 = _git(r1, "rev-parse", "HEAD")
        deny1 = self._run_finalizer(
            "--summary", "--resume-initial-publish", h1, "--remote", "origin",
            "--repo", str(r1), "--opa-policy", str(rego),
            extra_env=opa_env("deny"),
        )
        self.assertNotEqual(deny1.returncode, 0)
        self.assertEqual(json.loads(deny1.stdout)["error_code"], ErrorCode.POLICY_DENIED)
        self.assertEqual(_git(rem1, "for-each-ref"), "")
        ok1 = self._run_finalizer(
            "--summary", "--resume-initial-publish", h1, "--remote", "origin",
            "--repo", str(r1), "--opa-policy", str(rego),
            extra_env=opa_env("allow"),
        )
        self.assertEqual(ok1.returncode, 0, msg=ok1.stdout or ok1.stderr)
        self.assertEqual(json.loads(ok1.stdout)["mode_result"]["policy"]["decision"], "allow")

        # 2. resume-publish (plus .agents/delivery-policy.toml forbid_paths check)
        (r1 / "next.txt").write_text("next\n", encoding="utf-8")
        _git(r1, "add", "--", "next.txt")
        _git(r1, "commit", "-m", "second")
        h2 = _git(r1, "rev-parse", "HEAD")
        deny2 = self._run_finalizer(
            "--summary", "--resume-publish", h2, "--repo", str(r1),
            "--opa-policy", str(rego), "--opa-query", "data.git_finalizer.delivery.deny",
            extra_env=opa_env("deny"),
        )
        self.assertNotEqual(deny2.returncode, 0)
        self.assertEqual(json.loads(deny2.stdout)["error_code"], ErrorCode.POLICY_DENIED)
        self.assertEqual(_git(rem1, "rev-parse", "refs/heads/main"), h1)
        ok2 = self._run_finalizer(
            "--summary", "--resume-publish", h2, "--repo", str(r1),
            "--opa-policy", str(rego),
            extra_env=opa_env("allow"),
        )
        self.assertEqual(ok2.returncode, 0, msg=ok2.stdout or ok2.stderr)
        self.assertEqual(json.loads(ok2.stdout)["mode_result"]["policy"]["decision"], "allow")

        # 3. publish-existing-branch
        _git(r1, "checkout", "-b", "feat/opa")
        (r1 / "feat.txt").write_text("feat\n", encoding="utf-8")
        _git(r1, "add", "--", "feat.txt")
        _git(r1, "commit", "-m", "feat")
        h3 = _git(r1, "rev-parse", "HEAD")
        deny3 = self._run_finalizer(
            "--summary", "--publish-existing-branch", h3, "--remote", "origin",
            "--remote-branch", "feat/opa", "--repo", str(r1), "--opa-policy", str(rego),
            extra_env=opa_env("deny"),
        )
        self.assertNotEqual(deny3.returncode, 0)
        self.assertEqual(json.loads(deny3.stdout)["error_code"], ErrorCode.POLICY_DENIED)
        ok3 = self._run_finalizer(
            "--summary", "--publish-existing-branch", h3, "--remote", "origin",
            "--remote-branch", "feat/opa", "--repo", str(r1), "--opa-policy", str(rego),
            extra_env=opa_env("allow"),
        )
        self.assertEqual(ok3.returncode, 0, msg=ok3.stdout or ok3.stderr)
        self.assertEqual(json.loads(ok3.stdout)["mode_result"]["policy"]["decision"], "allow")

        # 4. publish-existing-history
        r4 = _init_repo(opa_dir / "c4", branch="main", with_base_commit=True)
        (r4 / "h.txt").write_text("history\n", encoding="utf-8")
        _git(r4, "add", "--", "h.txt")
        _git(r4, "commit", "-m", "history 2")
        rem4 = init_bare("rem4")
        _git(r4, "remote", "add", "origin", str(rem4))
        h4 = _git(r4, "rev-parse", "HEAD")
        deny4 = self._run_finalizer(
            "--summary", "--publish-existing-history", h4, "--remote", "origin",
            "--remote-branch", "main", "--repo", str(r4), "--opa-policy", str(rego),
            extra_env=opa_env("deny"),
        )
        self.assertNotEqual(deny4.returncode, 0)
        self.assertEqual(json.loads(deny4.stdout)["error_code"], ErrorCode.POLICY_DENIED)
        self.assertEqual(_git(rem4, "for-each-ref"), "")
        ok4 = self._run_finalizer(
            "--summary", "--publish-existing-history", h4, "--remote", "origin",
            "--remote-branch", "main", "--repo", str(r4), "--opa-policy", str(rego),
            extra_env=opa_env("allow"),
        )
        self.assertEqual(ok4.returncode, 0, msg=ok4.stdout or ok4.stderr)
        self.assertEqual(json.loads(ok4.stdout)["mode_result"]["policy"]["decision"], "allow")

        # 5. resume-existing-history-publish
        r5 = _init_repo(opa_dir / "c5", branch="main", with_base_commit=True)
        rem5 = init_bare("rem5")
        _git(r5, "remote", "add", "origin", str(rem5))
        h5 = _git(r5, "rev-parse", "HEAD")
        deny5 = self._run_finalizer(
            "--summary", "--resume-existing-history-publish", h5, "--remote", "origin",
            "--remote-branch", "main", "--repo", str(r5), "--opa-policy", str(rego),
            extra_env=opa_env("deny"),
        )
        self.assertNotEqual(deny5.returncode, 0)
        self.assertEqual(json.loads(deny5.stdout)["error_code"], ErrorCode.POLICY_DENIED)
        self.assertEqual(_git(rem5, "for-each-ref"), "")
        ok5 = self._run_finalizer(
            "--summary", "--resume-existing-history-publish", h5, "--remote", "origin",
            "--remote-branch", "main", "--repo", str(r5), "--opa-policy", str(rego),
            extra_env=opa_env("allow"),
        )
        self.assertEqual(ok5.returncode, 0, msg=ok5.stdout or ok5.stderr)
        self.assertEqual(json.loads(ok5.stdout)["mode_result"]["policy"]["decision"], "allow")

        # 6. sync-published-branch (non-aligned dry-run, real push, and already-aligned)
        rem_mirror = init_bare("rem_mirror")
        _git(r1, "checkout", "main")
        _git(r1, "remote", "add", "mirror", str(rem_mirror))
        _git(r1, "push", "mirror", f"{h1}:refs/heads/main")
        deny6_dry = self._run_finalizer(
            "--summary", "--sync-published-branch", h2, "--source-remote", "origin",
            "--remote", "mirror", "--remote-branch", "main", "--expected-target-oid", h1,
            "--dry-run", "--repo", str(r1), "--opa-policy", str(rego),
            extra_env=opa_env("deny"),
        )
        self.assertNotEqual(deny6_dry.returncode, 0)
        self.assertEqual(json.loads(deny6_dry.stdout)["error_code"], ErrorCode.POLICY_DENIED)
        deny6 = self._run_finalizer(
            "--summary", "--sync-published-branch", h2, "--source-remote", "origin",
            "--remote", "mirror", "--remote-branch", "main", "--expected-target-oid", h1,
            "--repo", str(r1), "--opa-policy", str(rego),
            extra_env=opa_env("deny"),
        )
        self.assertNotEqual(deny6.returncode, 0)
        self.assertEqual(json.loads(deny6.stdout)["error_code"], ErrorCode.POLICY_DENIED)
        self.assertEqual(_git(rem_mirror, "rev-parse", "refs/heads/main"), h1)
        ok6 = self._run_finalizer(
            "--summary", "--sync-published-branch", h2, "--source-remote", "origin",
            "--remote", "mirror", "--remote-branch", "main", "--expected-target-oid", h1,
            "--repo", str(r1), "--opa-policy", str(rego),
            extra_env=opa_env("allow"),
        )
        self.assertEqual(ok6.returncode, 0, msg=ok6.stdout or ok6.stderr)
        self.assertEqual(json.loads(ok6.stdout)["mode_result"]["policy"]["decision"], "allow")
        # Already-aligned sync still enforces OPA (never fail-open).
        deny6_aligned = self._run_finalizer(
            "--summary", "--sync-published-branch", h2, "--source-remote", "origin",
            "--remote", "mirror", "--remote-branch", "main", "--expected-target-oid", h2,
            "--repo", str(r1), "--opa-policy", str(rego),
            extra_env=opa_env("deny"),
        )
        self.assertNotEqual(deny6_aligned.returncode, 0)
        self.assertEqual(json.loads(deny6_aligned.stdout)["error_code"], ErrorCode.POLICY_DENIED)

        # Verify OPA received structured action & changed_paths for all 6 modes.
        recorded_actions = {
            json.loads(line)["action"]
            for line in input_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
        self.assertTrue(
            {
                "resume-initial-publish",
                "resume-publish",
                "publish-existing-branch",
                "publish-existing-history",
                "resume-existing-history-publish",
                "sync-published-branch",
            }.issubset(recorded_actions),
            recorded_actions,
        )

        # 7. Non-contracted retirement modes explicitly reject --opa-policy/--opa-query.
        retire_opa = self._run_finalizer(
            "--summary", "--retire-remote-branch", "feat/opa", "--remote", "origin",
            "--integrated-into", "main", "--expected-remote-oid", h3,
            "--repo", str(r1), "--opa-policy", str(rego),
        )
        self.assertNotEqual(retire_opa.returncode, 0)
        self.assertEqual(json.loads(retire_opa.stdout)["error_code"], ErrorCode.CLI_INVALID_ARGS)

        # 8. Declarative .agents/delivery-policy.toml forbid_paths & extra_protected_branches
        #    are also enforced on existing-commit publication modes.
        pol_repo = _init_repo(opa_dir / "pol", branch="release/v2", with_base_commit=True)
        (pol_repo / ".agents").mkdir()
        (pol_repo / ".agents/delivery-policy.toml").write_text(
            'schema_version = 1\nextra_protected_branches = ["release/*"]\nforbid_paths = ["*.forbidden"]\n',
            encoding="utf-8",
        )
        _git(pol_repo, "add", "--", ".agents/delivery-policy.toml")
        _git(pol_repo, "commit", "-m", "add policy")
        pol_rem = init_bare("pol_rem")
        _git(pol_repo, "remote", "add", "origin", str(pol_rem))
        pol_head = _git(pol_repo, "rev-parse", "HEAD")
        res_prot = self._run_finalizer(
            "--summary", "--publish-existing-history", pol_head, "--remote", "origin",
            "--remote-branch", "release/v2", "--repo", str(pol_repo),
        )
        self.assertNotEqual(res_prot.returncode, 0)
        self.assertEqual(json.loads(res_prot.stdout)["error_code"], ErrorCode.BRANCH_PROTECTED)

        _git(pol_repo, "checkout", "-b", "feat/forbid")
        (pol_repo / "bad.forbidden").write_text("nope\n", encoding="utf-8")
        _git(pol_repo, "add", "--", "bad.forbidden")
        _git(pol_repo, "commit", "-m", "add forbidden file")
        forbid_head = _git(pol_repo, "rev-parse", "HEAD")
        res_forb = self._run_finalizer(
            "--summary", "--publish-existing-branch", forbid_head, "--remote", "origin",
            "--remote-branch", "feat/forbid", "--repo", str(pol_repo),
        )
        self.assertNotEqual(res_forb.returncode, 0)
        self.assertEqual(json.loads(res_forb.stdout)["error_code"], ErrorCode.POLICY_DENIED)

    def test_snapshot_verify_exact_path_redaction_rejects_forgery(self) -> None:
        repo = _init_repo(self.root / "snap_redact", with_base_commit=False)
        repo_resolved = repo.resolve()
        raw_text = (
            "#!/usr/bin/env python3\n"
            f'REPO_FILE = "{repo_resolved}/src/mod.py"\n'
            'TOOL = "/opt/custom/bin/tool"\n'
            'CONFIG_PATH = "/etc/app/db.secrets.yaml"\n'
        )
        file_bytes = raw_text.encode("utf-8")
        (repo / "script.py").write_bytes(file_bytes)

        expected_redacted = snapshot_verify._redact_snapshot_paths(raw_text, repo_resolved)
        self.assertIn("<ABS_PATH:env:", expected_redacted)
        self.assertIn("<ABS_PATH:tool:", expected_redacted)
        self.assertIn("<ABS_PATH:path:", expected_redacted)
        self.assertIn('REPO_FILE = "src/mod.py"', expected_redacted)

        file_sha = hashlib.sha256(file_bytes).hexdigest()
        ws = hashlib.sha256()
        ws.update(
            b"script.py\0"
            + str(len(file_bytes)).encode("ascii")
            + b"\0"
            + file_sha.encode("ascii")
            + b"\0"
            + b"0\n"
        )
        snap_id = "d" * 64
        bin_dir = self.root / "sr_redact_bin"
        bin_dir.mkdir()
        sr_bin = bin_dir / "snapshot-runner"
        sr_bin.write_text(
            "\n".join(
                [
                    "#!/usr/bin/env python3",
                    "import json, os, sys",
                    "from pathlib import Path",
                    "args = sys.argv[1:]",
                    "snap_id = args[1]",
                    "fields_order = ['status_short', 'staged_diff', 'unstaged_diff', 'file_context', 'baseline_kind', 'baseline_oid', 'initial_publication']",
                    "data_dict = {",
                    "  'status_short': '?? script.py\\n',",
                    "  'staged_diff': '',",
                    "  'unstaged_diff': '',",
                    "  'file_context': [{'path': 'script.py', 'content': os.environ['CTX_CONTENT']}],",
                    "  'baseline_kind': 'empty_tree',",
                    "  'baseline_oid': '4b825dc642cb6eb9a060e54bf8d69288fbee4904',",
                    "  'initial_publication': {",
                    "    'schema_version': 1, 'mode': 'unborn', 'complete': True, 'sensitive_scan': 'complete',",
                    "    'changed_file_count': 1, 'covered_file_count': 1, 'content_file_count': 1, 'generated_file_count': 0,",
                    "    'workspace_sha256': os.environ['WS_SHA'],",
                    "    'files': [{'path': 'script.py', 'bytes': int(os.environ['F_BYTES']), 'sha256': os.environ['F_SHA'], 'executable': False, 'coverage': 'content'}],",
                    "    'generated_trees': [],",
                    "  },",
                    "}",
                    "if '--fields' in args:",
                    "    sel = {'kind': 'fields', 'values': args[args.index('--fields') + 1].split(',')}",
                    "    ev = {'fields': data_dict}",
                    "else:",
                    "    sel = {'kind': 'index'}",
                    "    ev = {'fields': [{'field': f} for f in [*fields_order, 'current_branch', 'head']]}",
                    "print(json.dumps({",
                    "  'evidence_schema_version': 1, 'command': 'diff-audit', 'snapshot_id': snap_id,",
                    "  'repository': Path(os.environ['TARGET_REPO']).name, 'status': 'complete',",
                    "  'truncated': False, 'evidence_gap': False, 'found': True, 'runner_version': '2.7.1',",
                    "  'selector': sel, 'evidence': ev,",
                    "}))",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        sr_bin.chmod(0o700)

        base_env = {
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
            "TARGET_REPO": str(repo),
            "WS_SHA": ws.hexdigest(),
            "F_BYTES": str(len(file_bytes)),
            "F_SHA": file_sha,
        }

        # Legitimate deterministic path redaction passes.
        with mock.patch.dict(os.environ, {**base_env, "CTX_CONTENT": expected_redacted}):
            snapshot_verify.verify_snapshot_evidence(snap_id, repo, "worktree", ["script.py"])

        # Any tampering or forged <ABS_PATH:...> marker MUST be rejected.
        for label, bad_ctx in (
            ("injected_fake_marker", "totally_tampered()\n# <ABS_PATH:fake:000000000000>\n"),
            ("tampered_code_with_real_marker", expected_redacted + "print('injected')\n"),
            ("wrong_digest", expected_redacted.replace("<ABS_PATH:tool:", "<ABS_PATH:tool:deadbeef0000:")),
            ("wrong_basename", expected_redacted.replace("<ABS_PATH:tool:", "<ABS_PATH:other:")),
        ):
            with (
                self.subTest(case=label),
                mock.patch.dict(os.environ, {**base_env, "CTX_CONTENT": bad_ctx}),
                self.assertRaises(FinalizerError) as ctx,
            ):
                snapshot_verify.verify_snapshot_evidence(snap_id, repo, "worktree", ["script.py"])
            self.assertEqual(ctx.exception.code, ErrorCode.SNAPSHOT_EVIDENCE_REJECTED)


if __name__ == "__main__":
    unittest.main()
