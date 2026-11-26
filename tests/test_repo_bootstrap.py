from __future__ import annotations

from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from unittest import mock
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from git_finalizer.delivery import repo_bootstrap as bootstrap


def declared_finalizer_version() -> str:
    """The version pyproject.toml declares, so this gate survives a version batch."""
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = data.get("project", {}).get("version")
    assert isinstance(version, str) and version, "cannot read the declared Finalizer version"
    return version


def git(repo: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *arguments],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


class GiteaState:
    def __init__(self) -> None:
        self.username = "alice"
        self.organizations = {"team"}
        self.page_size = 50
        self.repositories: dict[str, dict[str, object]] = {}
        self.posts: list[dict[str, object]] = []
        self.deny = False
        self.invalid_json = False
        self.delay = 0.0
        self.next_id = 100

    def repository(self, owner: str, name: str, *, private: bool, empty: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "id": self.next_id,
            "name": name,
            "owner": {"login": owner},
            "private": private,
            "empty": empty,
        }
        self.next_id += 1
        self.repositories[f"{owner}/{name}"] = value
        return value


class FakeGitea:
    def __init__(self) -> None:
        self.state = GiteaState()
        state = self.state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format: str, *_arguments: object) -> None:
                return

            def _send(self, status: int, value: object) -> None:
                if state.delay:
                    time.sleep(state.delay)
                raw = b"{invalid" if state.invalid_json else json.dumps(value).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                with suppress(BrokenPipeError):
                    self.wfile.write(raw)

            def do_GET(self) -> None:
                if state.deny:
                    self._send(403, {"message": "denied"})
                    return
                path = urllib.parse.urlsplit(self.path).path.removeprefix("/api/v1")
                if path == "/user":
                    self._send(200, {"login": state.username})
                    return
                if path == "/user/orgs":
                    query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    page = int(query.get("page", ["1"])[0])
                    names = sorted(state.organizations)
                    start = (page - 1) * state.page_size
                    self._send(200, [{"username": name} for name in names[start:start + state.page_size]])
                    return
                if path.startswith("/orgs/"):
                    owner = urllib.parse.unquote(path.removeprefix("/orgs/"))
                    self._send(200 if owner in state.organizations else 404, {"username": owner})
                    return
                if path.startswith("/repos/"):
                    key = urllib.parse.unquote(path.removeprefix("/repos/"))
                    repository = state.repositories.get(key)
                    self._send(200 if repository else 404, repository or {"message": "not found"})
                    return
                self._send(404, {"message": "not found"})

            def do_POST(self) -> None:
                if state.deny:
                    self._send(403, {"message": "denied"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                state.posts.append(payload)
                path = urllib.parse.urlsplit(self.path).path.removeprefix("/api/v1")
                if path == "/user/repos":
                    owner = state.username
                elif path.startswith("/orgs/") and path.endswith("/repos"):
                    owner = urllib.parse.unquote(path.removeprefix("/orgs/").removesuffix("/repos"))
                else:
                    self._send(404, {"message": "not found"})
                    return
                created = state.repository(
                    owner,
                    payload["name"],
                    private=payload["private"],
                    empty=payload.get("auto_init") is False,
                )
                self._send(201, created)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self.server.server_address
        return f"http://{host}:{port}"

    def __enter__(self) -> FakeGitea:
        self.thread.start()
        return self

    def __exit__(self, *_arguments: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class RepositoryBootstrapTests(unittest.TestCase):
    def setUp(self) -> None:
        # The fake loopback service must never inherit the caller's proxy routing.
        self.enterContext(
            mock.patch.dict(os.environ, {
                name: "" for name in (
                    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
                    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                )
            })
        )
        self.temporary = tempfile.TemporaryDirectory(prefix="git-finalizer-bootstrap-")
        self.repo = Path(self.temporary.name) / "repo"
        subprocess.run(
            ["git", "init", "--quiet", "--initial-branch=main", str(self.repo)], check=True
        )
        git(self.repo, "config", "user.name", "Bootstrap Test")
        git(self.repo, "config", "user.email", "bootstrap@example.invalid")
        git(self.repo, "commit", "--quiet", "--allow-empty", "-m", "initial")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def arguments(
        self,
        server: FakeGitea,
        *,
        ensure: bool = False,
        owner: str = "alice",
        visibility: str = "private",
        add_origin: bool = False,
        timeout: float = 2.0,
    ) -> object:
        values = [
            "--repo-ensure" if ensure else "--repo-plan",
            "--repo",
            str(self.repo),
            "--gitea-url",
            server.url,
            "--gitea-profile",
            "disposable-test",
            "--owner",
            owner,
            "--repo-name",
            "example",
            "--visibility",
            visibility,
            "--timeout",
            str(timeout),
            "--summary",
            "--repository-id",
            "controller-repository",
            "--allocation-id",
            "allocation",
            "--task-key",
            "task",
            "--authority-key",
            "authority",
            "--worktree-path",
            str(self.repo),
            "--role",
            "control-plane",
        ]
        if add_origin:
            values.append("--add-origin")
        return bootstrap.build_parser().parse_args(values)

    def execute(self, arguments: object, password: str = "fake-token") -> tuple[int, dict[str, object]]:
        credential = bootstrap.Credential(username="alice", password=password)
        with mock.patch.object(bootstrap, "resolve_credential", return_value=credential):
            return bootstrap.execute(arguments)

    def test_repo_plan_nonexistent_and_existing_match(self) -> None:
        with FakeGitea() as server:
            code, missing = self.execute(self.arguments(server))
            self.assertEqual(code, 0)
            self.assertEqual(missing["decision"], "CREATE_ALLOWED")
            server.state.repository("alice", "example", private=True)
            code, existing = self.execute(self.arguments(server))
            self.assertEqual(code, 0)
            self.assertEqual(existing["decision"], "ALREADY_EXISTS_MATCH")

    def test_organization_membership_checks_later_pages_with_a_server_limit(self) -> None:
        with FakeGitea() as server:
            server.state.organizations = {"a-team", "b-team", "z-target"}
            server.state.page_size = 1
            code, result = self.execute(self.arguments(server, owner="z-target"))
        self.assertEqual(code, 0, result)
        self.assertEqual(result["decision"], "CREATE_ALLOWED")

    def test_existing_visibility_mismatch_is_blocked(self) -> None:
        with FakeGitea() as server:
            server.state.repository("alice", "example", private=False)
            code, receipt = self.execute(self.arguments(server, visibility="private"))
            self.assertEqual(code, 2)
            self.assertEqual(receipt["decision"], "BLOCK_REMOTE_MISMATCH")

    def test_permission_denied_and_invalid_owner(self) -> None:
        with FakeGitea() as server:
            server.state.deny = True
            code, denied = self.execute(self.arguments(server))
            self.assertEqual(code, 2)
            self.assertEqual(denied["decision"], "BLOCK_PERMISSION")
        with FakeGitea() as server:
            code, invalid = self.execute(self.arguments(server, owner="missing-owner"))
            self.assertEqual(code, 2)
            self.assertEqual(invalid["decision"], "BLOCK_INVALID_OWNER")

    def test_origin_missing_correct_and_conflicting(self) -> None:
        with FakeGitea() as server:
            server.state.repository("alice", "example", private=True)
            code, missing = self.execute(self.arguments(server))
            self.assertEqual(code, 0)
            self.assertEqual(missing["remote"]["state"], "missing")
            expected = f"{server.url}/alice/example.git"
            git(self.repo, "remote", "add", "origin", expected)
            code, correct = self.execute(self.arguments(server))
            self.assertEqual(code, 0)
            self.assertEqual(correct["remote"]["state"], "correct")
            git(self.repo, "remote", "set-url", "origin", f"{server.url}/alice/other.git")
            code, conflict = self.execute(self.arguments(server))
            self.assertEqual(code, 2)
            self.assertEqual(conflict["decision"], "BLOCK_REMOTE_MISMATCH")

    def test_conflicting_remote_never_exposes_embedded_credentials(self) -> None:
        marker = "SYNTHETIC-MUST-NOT-APPEAR"
        with FakeGitea() as server:
            git(self.repo, "remote", "add", "origin", f"https://alice:{marker}@example.invalid/repo.git")
            code, receipt = self.execute(self.arguments(server))
            self.assertEqual(code, 2)
            self.assertNotIn(marker, json.dumps(receipt))
            self.assertNotIn(marker, bootstrap.render_human(receipt))

    def test_malformed_urls_and_nonfinite_timeout_are_controlled_refusals(self) -> None:
        with FakeGitea() as server:
            for value in ("https://[invalid", "https://example.invalid:not-a-port", "https://example.invalid/\npath"):
                with self.subTest(url=value):
                    arguments = self.arguments(server)
                    arguments.gitea_url = value
                    code, receipt = self.execute(arguments)
                    self.assertEqual(code, 2)
                    self.assertEqual(receipt["decision"], "BLOCK_INVALID_CONFIG")
            code, receipt = self.execute(self.arguments(server, timeout=float("nan")))
            self.assertEqual(code, 2)
            self.assertEqual(receipt["decision"], "BLOCK_INVALID_CONFIG")

    def test_create_is_idempotent_empty_and_does_not_publish(self) -> None:
        with FakeGitea() as server:
            arguments = self.arguments(server, ensure=True)
            first_code, first = self.execute(arguments)
            second_code, second = self.execute(arguments)
            self.assertEqual((first_code, second_code), (0, 0))
            self.assertEqual(len(server.state.posts), 1)
            self.assertFalse(server.state.posts[0]["auto_init"])
            self.assertEqual(first["bootstrap"]["outcome"], "created_empty_verified")
            self.assertEqual(second["bootstrap"]["outcome"], "already_exists_verified")
            self.assertEqual(first["publication"], {"executed": False, "outcome": "not_run"})
            self.assertEqual(git(self.repo, "rev-list", "--count", "HEAD"), "1")

    def test_add_origin_only_when_missing(self) -> None:
        with FakeGitea() as server:
            code, receipt = self.execute(self.arguments(server, ensure=True, add_origin=True))
            self.assertEqual(code, 0)
            self.assertEqual(receipt["remote"]["outcome"], "added_verified")
            self.assertEqual(
                git(self.repo, "remote", "get-url", "origin"),
                f"{server.url}/alice/example.git",
            )

    def test_organization_creation_uses_explicit_owner(self) -> None:
        with FakeGitea() as server:
            code, receipt = self.execute(self.arguments(server, ensure=True, owner="team"))
            self.assertEqual(code, 0)
            self.assertEqual(receipt["bootstrap"]["owner_kind"], "organization")
            self.assertIn("team/example", server.state.repositories)

    def test_invalid_json_and_timeout_are_unknown(self) -> None:
        with FakeGitea() as server:
            server.state.invalid_json = True
            code, invalid = self.execute(self.arguments(server))
            self.assertEqual(code, 3)
            self.assertEqual(invalid["decision"], "UNKNOWN")
        with FakeGitea() as server:
            server.state.delay = 0.2
            code, timed_out = self.execute(self.arguments(server, timeout=0.02))
            self.assertEqual(code, 3)
            self.assertEqual(timed_out["decision"], "UNKNOWN")

    def test_receipt_schema_linkage_and_token_redaction(self) -> None:
        marker = "TOKEN-MUST-NOT-LEAK"
        with FakeGitea() as server:
            code, receipt = self.execute(self.arguments(server), password=marker)
            self.assertEqual(code, 0)
            self.assertEqual(receipt["summary_schema_version"], 1)
            self.assertEqual(
                receipt["finalizer_version"], declared_finalizer_version()
            )
            self.assertEqual(receipt["repository_id"], "controller-repository")
            self.assertEqual(receipt["allocation_id"], "allocation")
            self.assertEqual(receipt["task_key"], "task")
            self.assertEqual(receipt["authority_key"], "authority")
            self.assertEqual(receipt["role"], "control-plane")
            self.assertNotIn(marker, json.dumps(receipt))

    def test_git_credential_resolution_is_not_exposed(self) -> None:
        with FakeGitea() as server:
            arguments = self.arguments(server)
            target = bootstrap._target(arguments)
            completed = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="username=alice\npassword=secret\n", stderr=""
            )
            with mock.patch.object(bootstrap, "_git", return_value=completed):
                credential = bootstrap.resolve_credential(target)
            self.assertEqual(credential.username, "alice")
            self.assertEqual(credential.password, "secret")

    def test_public_entrypoint_dispatches_without_exposing_credential(self) -> None:
        marker = "ENTRYPOINT-FAKE-TOKEN"
        helper = f"!f() {{ printf 'username=alice\\npassword={marker}\\n'; }}; f"
        git(self.repo, "config", "credential.helper", helper)
        with FakeGitea() as server:
            result = subprocess.run(
                [
                    str(ROOT / "git-finalize"),
                    "--repo-plan",
                    "--repo",
                    str(self.repo),
                    "--gitea-url",
                    server.url,
                    "--owner",
                    "alice",
                    "--repo-name",
                    "example",
                    "--visibility",
                    "private",
                    "--summary",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["decision"], "CREATE_ALLOWED")
        self.assertNotIn(marker, result.stdout)
        self.assertNotIn(marker, result.stderr)

    def test_public_entrypoint_accepts_gitea_profile_and_description(self) -> None:
        helper = "!f() { printf 'username=alice\\npassword=fake-token\\n'; }; f"
        git(self.repo, "config", "credential.helper", helper)
        with FakeGitea() as server:
            plan_res = subprocess.run(
                [
                    str(ROOT / "git-finalize"),
                    "--repo-plan",
                    "--repo",
                    str(self.repo),
                    "--gitea-url",
                    server.url,
                    "--gitea-profile",
                    "local-gitea",
                    "--owner",
                    "alice",
                    "--repo-name",
                    "profile-demo",
                    "--visibility",
                    "private",
                    "--summary",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(plan_res.returncode, 0, plan_res.stderr or plan_res.stdout)
            self.assertEqual(json.loads(plan_res.stdout)["decision"], "CREATE_ALLOWED")

            ensure_res = subprocess.run(
                [
                    str(ROOT / "git-finalize"),
                    "--repo-ensure",
                    "--repo",
                    str(self.repo),
                    "--gitea-url",
                    server.url,
                    "--gitea-profile",
                    "local-gitea",
                    "--owner",
                    "alice",
                    "--repo-name",
                    "profile-demo",
                    "--visibility",
                    "private",
                    "--description",
                    "Created via public git-finalize",
                    "--summary",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(ensure_res.returncode, 0, ensure_res.stderr or ensure_res.stdout)
            ensure_doc = json.loads(ensure_res.stdout)
            self.assertEqual(ensure_doc["bootstrap"]["outcome"], "created_empty_verified")
            self.assertEqual(server.state.posts[-1]["description"], "Created via public git-finalize")


if __name__ == "__main__":
    unittest.main()
