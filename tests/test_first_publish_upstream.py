"""First-publication ordering and recovery against disposable Git repositories."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

FINALIZER = Path(__file__).resolve().parents[1] / "git-finalize"


class FirstPublishUpstreamTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="first publish ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "local repo"
        self.remote = self.root / "remote.git"
        self.env = {
            "PATH": os.defpath,
            "HOME": str(self.root),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "LANG": "C.UTF-8",
        }
        self.git("init", "-q", "-b", "topic", str(self.repo), cwd=self.root)
        self.git("init", "-q", "--bare", str(self.remote), cwd=self.root)
        self.git("config", "user.name", "Test Author")
        self.git("config", "user.email", "test@example.invalid")
        self.git("remote", "add", "origin", str(self.remote))
        self.file = self.repo / "one.txt"
        self.file.write_text("first\n")
        self.config = self.repo / ".git/config"

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.check_output(
            ["/usr/bin/git", "-C", str(cwd or self.repo), *args], env=self.env, text=True,
        ).strip()

    def call(self, *args: str, success: bool) -> dict:
        result = subprocess.run(args, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0 if success else 1, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def publish(self, *args: str, success: bool) -> dict:
        return self.call(str(FINALIZER), "--summary", "--repo", str(self.repo), "--remote", "origin",
                         *args, success=success)

    def assert_readonly_refusal(self, *args: str) -> None:
        self.config.chmod(0o444)
        try:
            if os.access(self.config, os.W_OK):
                self.skipTest("test account can write mode 0444 files")
            receipt = self.publish(*args, success=False)
            self.assertEqual(receipt["error_code"], "UPSTREAM_CONFIG_UNWRITABLE", receipt)
            self.assertEqual(receipt["next_action"], "run_publish_command_directly")
            self.assertFalse(receipt["commit"]["created"])
            self.assertFalse(receipt["push"]["executed"])
            self.assertEqual(self.git("ls-remote", "--refs", "origin"), "")
        finally:
            self.config.chmod(0o644)

    def test_readonly_config_blocks_before_staging_commit_or_push(self) -> None:
        args = ["-m", "first publication", "--", self.file.name]
        self.assert_readonly_refusal("--initial-publish", *args)
        self.assertEqual(self.git("ls-files", "--stage"), "")
        self.assertEqual(self.git("for-each-ref", "refs/heads"), "")
        self.git("add", self.file.name)
        self.git("commit", "-qm", "base")
        oid = self.git("rev-parse", "HEAD")
        target = ["--remote-branch", "topic"]
        for mode in ("--publish-existing-branch", "--publish-existing-history", "--resume-existing-history-publish"):
            with self.subTest(mode=mode):
                self.assert_readonly_refusal(mode, oid, *target)
        self.assert_readonly_refusal("--resume-initial-publish", oid)
        self.file.write_text("next\n")
        self.assert_readonly_refusal("--initial-branch-publish", *target, *args)
        self.assertEqual(self.git("rev-parse", "HEAD"), oid)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")

    def test_commit_and_push_hooks_observe_exact_upstream(self) -> None:
        for name in ("pre-commit", "pre-push"):
            hook = self.repo / ".git/hooks" / name
            hook.write_text(
                '#!/bin/sh\nset -eu\n'
                '[ "$(git config --local --get-all branch.topic.remote)" = origin ]\n'
                '[ "$(git config --local --get-all branch.topic.merge)" = refs/heads/topic ]\n'
            )
            hook.chmod(0o755)
        self.publish("--initial-publish", "-m", "root", "--", self.file.name, success=True)
        self.assertEqual(self.git("rev-parse", "@{upstream}"), self.git("rev-parse", "HEAD"))

    def test_command_scoped_binding_cannot_substitute_for_local_prewrite(self) -> None:
        self.git("add", self.file.name)
        self.git("commit", "-qm", "root")
        self.env.update(GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="branch.topic.remote",
                        GIT_CONFIG_VALUE_0="origin", GIT_CONFIG_KEY_1="branch.topic.merge",
                        GIT_CONFIG_VALUE_1="refs/heads/topic")
        result = self.publish("--publish-existing-branch", self.git("rev-parse", "HEAD"),
                              "--remote-branch", "topic", success=False)
        self.assertEqual(result["error_code"], "UPSTREAM_CONFLICT")
        self.assertFalse(result["push"]["executed"])
        self.assertEqual(self.git("ls-remote", "--refs", "origin"), "")

    def test_bootstrap_post_verify_receipt_replays_without_push(self) -> None:
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        probe = self.root / "bin"
        probe.mkdir()
        wrapper = probe / "git"
        marker = self.root / "push-seen"
        self.env.update(PATH=f"{probe}:{self.env['PATH']}", PUSH_MARKER=str(marker))
        wrapper.write_text(
            '#!/bin/sh\nset -eu\nfor arg do\n'
            '  if [ "$arg" = push ]; then\n'
            '    [ ! -e "$PUSH_MARKER" ] || exit 89\n'
            '    /usr/bin/git "$@"\n'
            '    touch "$PUSH_MARKER"\n'
            '    exec /usr/bin/git -C "$REPO" update-ref -d refs/remotes/origin/main\n'
            '  fi\ndone\nexec /usr/bin/git "$@"\n'
        )
        wrapper.chmod(0o755)
        self.env["REPO"] = str(self.repo)
        result = self.publish("--initial-publish", "-m", "root", "--", self.file.name, success=False)
        self.assertTrue(marker.is_file())
        self.assertEqual(result["error_code"], "POST_VERIFY_FAILED", result)
        self.assertEqual(result["next_action"], "resume_publish_post_verify_only")
        argv = result["resume"]["argv"]
        self.assertEqual(argv[0], str(FINALIZER))
        self.assertIn("--require-sole-remote-ref", argv)
        self.assertEqual(argv[argv.index("--resume-publish") + 1], self.git("rev-parse", "HEAD"))
        self.git("update-ref", "refs/tags/extra", "refs/heads/main", cwd=self.remote)
        self.assertEqual(self.call(*argv, success=False)["error_code"], "REMOTE_DIVERGED")
        self.git("update-ref", "-d", "refs/tags/extra", cwd=self.remote)
        repaired = self.call(*argv, success=True)
        self.assertFalse(repaired["push"]["executed"])
        self.assertEqual(self.git("rev-parse", "@{upstream}"), self.git("rev-parse", "HEAD"))
