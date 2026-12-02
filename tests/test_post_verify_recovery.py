"""Feature post-verify recovery on local disposable remotes."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

FINALIZER = Path(__file__).resolve().parents[1] / "git-finalize"


class FeaturePostVerifyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="gf-post-verify-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.remote = self.root / "remote.git"
        self.env = {
            "PATH": os.defpath,
            "LANG": "C.UTF-8",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "TMPDIR": str(self.root),
        }
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=self.root)
        self.git("init", "-q", "--bare", "-b", "main", str(self.remote), cwd=self.root)
        self.git("config", "user.name", "Test Author")
        self.git("config", "user.email", "test@example.invalid")
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-q", "origin", "main")
        self.branch = "feature/recover"
        self.target = f"refs/heads/{self.branch}"
        self.tracking = f"refs/remotes/origin/{self.branch}"
        self.git("switch", "-qc", self.branch)
        self.git("commit", "-q", "--allow-empty", "-m", "feature")
        self.tip = self.git("rev-parse", "HEAD")
        # The push succeeded but the local tracking ref / upstream were lost.
        self.git("push", "-q", "origin", self.branch)
        self.git("update-ref", "-d", self.tracking)
        # Reproduce an unrelated ref namespace collision during broad fetch.
        self.git("update-ref", "refs/remotes/origin/old", self.base)
        self.git("update-ref", "refs/heads/old/nested", self.base, cwd=self.remote)
        probe = self.root / "bin"
        probe.mkdir()
        script = probe / "git"
        script.write_text(
            "#!/usr/bin/python3\nimport os,subprocess,sys\nargs=sys.argv[1:]\n"
            "if 'push' in args or 'fetch' in args:\n"
            "    open(os.environ['PROBE_FORBIDDEN'], 'a').write(str(args)+'\\n')\n"
            "    sys.exit(54)\n"
            "if os.environ.get('PROBE_LOCK') and ('--file' in args or any(a.startswith('--set-upstream-to') for a in args)):\n"
            "    from pathlib import Path\n"
            "    marker=Path(os.environ['PROBE_LOCK'])\n"
            "    if not marker.exists():\n"
            "        proc=subprocess.run(['/usr/bin/git','-C',os.environ['PROBE_LOCAL'],'config',"
            "'branch.feature/recover.remote','elsewhere'],capture_output=True)\n"
            "        marker.write_text(str(proc.returncode)+' '+proc.stderr.decode())\n"
            "if 'ls-remote' in args and os.environ.get('PROBE_REBIND'):\n"
            "    subprocess.run(['/usr/bin/git','-C',os.environ['PROBE_REBIND'],'config',"
            "'branch.feature/recover.remote','elsewhere'],check=True)\n"
            "if 'ls-remote' in args and os.environ.get('PROBE_DRIFT'):\n"
            "    count=os.environ['PROBE_DRIFT']; import pathlib; n=pathlib.Path(count)\n"
            "    if n.exists():\n"
            "        subprocess.run(['/usr/bin/git','-C',os.environ['PROBE_REMOTE'],'update-ref',"
            "os.environ['PROBE_TARGET'],os.environ['PROBE_BASE']],check=True)\n"
            "    n.touch()\n"
            "os.execv('/usr/bin/git',['git',*args])\n"
        )
        script.chmod(0o700)
        self.forbidden = self.root / "forbidden"
        self.env.update(
            PATH=f"{probe}:{os.defpath}",
            PROBE_FORBIDDEN=str(self.forbidden),
            PROBE_REMOTE=str(self.remote),
            PROBE_TARGET=self.target,
            PROBE_BASE=self.base,
        )

    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["/usr/bin/git", "-C", str(cwd or self.repo), *args],
            env=self.env,
            check=True,
            text=True,
            capture_output=True,
            timeout=10,
        ).stdout.strip()

    def call(
        self, *extra: str, oid: str | None = None, branch: str | None = None, mode: str = "repair"
    ) -> dict:
        args = ["--resume-publish", oid or self.tip]
        if mode == "repair":
            args += [
                "--post-verify-only",
                "--remote",
                "origin",
                "--remote-branch",
                branch or self.branch,
            ]
        result = subprocess.run(
            [str(FINALIZER), "--summary", "--repo", str(self.repo), *args, *extra],
            env=self.env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertFalse(self.forbidden.exists(), "recovery attempted a fetch or push")
        receipt = json.loads(result.stdout)
        self.assertFalse(receipt["push"]["executed"])
        self.assertEqual(receipt["push"]["result"], "not_run")
        return receipt

    def test_missing_upstream_and_projection_then_idempotent(self) -> None:
        for _ in range(2):
            result = self.call()
            self.assertEqual(result["status"], "success", result)
            self.assertEqual(result["mode_result"]["publish_kind"], "feature_post_verify_only")
            self.assertEqual(result["mode_result"]["post_verify"], "passed")
            self.assertEqual(self.git("rev-parse", "@{upstream}"), self.tip)
            self.assertEqual(self.git("rev-parse", self.tracking), self.tip)
            self.assertEqual(self.git("rev-parse", "refs/remotes/origin/old"), self.base)
            self.assertEqual(self.git("rev-parse", "main"), self.base)
            self.assertEqual(self.git("status", "--porcelain"), "")
            self.assertEqual(self.git("rev-parse", self.target, cwd=self.remote), self.tip)

    def test_configured_missing_or_stale_projection(self) -> None:
        self.git("config", f"branch.{self.branch}.remote", "origin")
        self.git("config", f"branch.{self.branch}.merge", self.target)
        for before in (None, self.base):
            if before:
                self.git("update-ref", self.tracking, before)
            result = self.call()
            self.assertEqual(result["status"], "success", result)
            self.assertEqual(self.git("rev-parse", "@{upstream}"), self.tip)

    def test_refuses_mismatch_missing_wrong_branch_and_dirty_tree(self) -> None:
        self.assertNotEqual(self.call(oid=self.base)["status"], "success")
        self.assertNotEqual(self.call(branch="other")["status"], "success")
        self.git("update-ref", self.target, self.base, cwd=self.remote)
        self.assertNotEqual(self.call()["status"], "success")
        self.git("update-ref", "-d", self.target, cwd=self.remote)
        self.assertNotEqual(self.call()["status"], "success")
        self.git("update-ref", self.target, self.tip, cwd=self.remote)
        (self.repo / "dirty").write_text("untracked\n")
        self.assertNotEqual(self.call()["status"], "success")
        self.assertEqual(self.git("for-each-ref", self.tracking), "")

    def test_refuses_divergent_live_tip_without_writing_local_tracking(self) -> None:
        self.git("switch", "-qc", "sibling", self.base)
        self.git("commit", "-q", "--allow-empty", "-m", "divergent")
        sibling = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "origin", "sibling")
        self.git("update-ref", self.target, sibling, cwd=self.remote)
        self.git("switch", "-q", self.branch)
        self.assertEqual(self.call()["error_code"], "REMOTE_DIVERGED")
        self.assertEqual(self.git("for-each-ref", self.tracking), "")
        self.assertEqual(self.git("rev-parse", self.target, cwd=self.remote), sibling)

    def test_rejects_conflicts_before_any_mutation(self) -> None:
        self.git("config", f"branch.{self.branch}.pushRemote", "elsewhere")
        self.assertNotEqual(self.call()["status"], "success")
        self.git("config", "--unset", f"branch.{self.branch}.pushRemote")
        self.git("config", f"branch.{self.branch}.remote", "origin")
        self.git("config", f"branch.{self.branch}.merge", "refs/heads/main")
        self.assertNotEqual(self.call()["status"], "success")
        self.git("config", "--unset", f"branch.{self.branch}.merge")
        self.git("config", "--unset", f"branch.{self.branch}.remote")
        self.git(
            "config",
            "--replace-all",
            "remote.origin.fetch",
            "+refs/heads/*:refs/remotes/elsewhere/*",
        )
        self.assertNotEqual(self.call()["status"], "success")
        self.assertEqual(self.git("for-each-ref", self.tracking), "")

    def test_symbolic_tracking_and_protected_branch(self) -> None:
        self.git("symbolic-ref", self.tracking, "refs/heads/main")
        self.assertNotEqual(self.call()["status"], "success")
        self.assertEqual(self.git("rev-parse", "main"), self.base)
        self.git("switch", "-q", "main")
        self.assertNotEqual(self.call(oid=self.base, branch="main")["status"], "success")

    def test_remote_moves_after_observation(self) -> None:
        self.env["PROBE_DRIFT"] = str(self.root / "move-after-observation")
        result = self.call()
        self.assertNotEqual(result["status"], "success")
        self.assertNotEqual(result["mode_result"]["post_verify"], "passed")

    def test_concurrent_rebind_and_divergent_tracking(self) -> None:
        self.env["PROBE_REBIND"] = str(self.repo)
        self.assertNotEqual(self.call()["status"], "success")
        self.assertEqual(self.git("config", f"branch.{self.branch}.remote"), "elsewhere")
        self.assertEqual(self.git("for-each-ref", self.tracking), "")
        del self.env["PROBE_REBIND"]
        self.git("config", "--unset", f"branch.{self.branch}.remote")
        self.git("switch", "-qc", "side", self.base)
        self.git("commit", "-q", "--allow-empty", "-m", "side")
        sibling = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", self.branch)
        self.git("update-ref", self.tracking, sibling)
        self.assertNotEqual(self.call()["status"], "success")
        self.assertEqual(self.git("rev-parse", self.tracking), sibling)

    def test_opa_denial_preserves_unbound_projection(self) -> None:
        policy = self.root / "policy.rego"
        policy.touch()
        seen = self.root / "observed.json"
        self.env["OPA_SEEN"] = str(seen)
        opa = self.root / "bin" / "opa"
        opa.write_text(
            "#!/usr/bin/python3\nimport json,os,sys\n"
            "from pathlib import Path\nPath(os.environ['OPA_SEEN']).write_text(sys.stdin.read())\n"
            "print(json.dumps({'result':[{'expressions':[{'value':['denied by contract']}]}]}))\n"
        )
        opa.chmod(0o700)
        self.assertNotEqual(self.call("--opa-policy", str(policy))["status"], "success")
        document = json.loads(seen.read_text())
        self.assertIs(document["post_verify_only"], True)
        self.assertEqual(document["remote"], "origin")
        self.assertEqual(document["target_branch"], self.branch)
        self.assertEqual(document["head_oid"], self.tip)
        self.assertEqual(self.git("for-each-ref", self.tracking), "")

    def test_competing_config_writer_cannot_be_overwritten(self) -> None:
        receipt = self.root / "competing-writer"
        self.env.update(PROBE_LOCAL=str(self.repo), PROBE_LOCK=str(receipt))
        own = self.call()
        contender = receipt.read_text()
        if contender.startswith("0 "):
            # A competing Git writer that succeeded must retain its binding.
            self.assertNotEqual(own["status"], "success")
            self.assertEqual(self.git("config", f"branch.{self.branch}.remote"), "elsewhere")
        else:
            self.assertIn("could not lock config file", contender)
            self.assertEqual(own["status"], "success", own)
            self.assertEqual(self.git("rev-parse", "@{upstream}"), self.tip)
        # Once our critical section ends, the other writer can proceed normally.
        self.git("config", f"branch.{self.branch}.remote", "elsewhere")
        self.assertEqual(self.git("config", f"branch.{self.branch}.remote"), "elsewhere")

    def test_preexisting_git_config_lock_is_preserved(self) -> None:
        lock = self.repo / ".git" / "config.lock"
        lock.write_text("another writer")
        self.assertNotEqual(self.call()["status"], "success")
        self.assertEqual(lock.read_text(), "another writer")
        self.assertEqual(self.git("for-each-ref", self.tracking), "")

    def test_config_symlink_never_mutates_its_external_target(self) -> None:
        config = self.repo / ".git" / "config"
        outside = self.root / "external.gitconfig"
        config.rename(outside)
        config.symlink_to(outside)
        before = outside.read_bytes()
        self.assertNotEqual(self.call()["status"], "success")
        self.assertTrue(config.is_symlink())
        self.assertEqual(outside.read_bytes(), before)
        self.assertFalse(outside.with_name(outside.name + ".lock").exists())
        self.assertEqual(self.git("for-each-ref", self.tracking), "")

        # An ordinary repository-local config retains mode and unrelated keys.
        config.unlink()
        outside.rename(config)
        config.chmod(0o640)
        self.git("config", "example.keep", "untouched")
        self.assertEqual(self.call()["status"], "success")
        self.assertEqual(self.git("config", "example.keep"), "untouched")
        self.assertEqual(config.stat().st_mode & 0o777, 0o640)
