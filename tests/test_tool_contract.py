from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from git_finalizer import __version__ as GF_VERSION
from git_finalizer.delivery import (
    integration_publish,
    repo_bootstrap,
    retirement_plan,
)
from git_finalizer.delivery import (
    parser as cli_parser,
)
from git_finalizer.toolchain import tool_skill_sync as sync

# Every canonical Skill payload tree that a released line shipped, paired
# with the revision that carries it. The registry gate and the history
# cross-check share this single list.
RELEASED_CANONICAL_LINEAGE = (
    ("c640bb1", "ff6d5bea2807b2c884c2ec5bee441e5fe8060abd9d03c0520c57ce39fe37adb5"),
    ("v1.1.0", "3c8679b6cfd6578da41007feeea43e7ff83e8152e3daea9ab9154055642a92e2"),
    ("v1.1.1", "3c8679b6cfd6578da41007feeea43e7ff83e8152e3daea9ab9154055642a92e2"),
    ("v1.2.0", "7b85ec9da739bd60f76736ae6352e642dbf880bbd089058cce4cf7a9c0b5c665"),
    ("v1.3.0", "9c05e5b279731a37b3ce15e2fbda7ae9962f81355cbafb86fa410f28ec19f527"),
    # The integration-boundary release and the first public release shipped the
    # same canonical payload, so both refs attest one digest.
    ("v1.4.0", "0c82bceb12edde749aa6deddab25acb4ec083aeea92a37970ec64179ef92726b"),
    ("v1.5.0", "0c82bceb12edde749aa6deddab25acb4ec083aeea92a37970ec64179ef92726b"),
    ("v1.6.0", "943ebf4e56ae344cf88ab3dc579d5e497663b052c8ccbade5c42f1f52b5efa93"),
    ("67e3e6c", "288d3126d9459913714aa2e3934773111b2d4430fb73a8385fd33511807a823c"),
    ("v1.9.9", "010cb09faf50921149b5d22b26093d9445d15461e8d3f10b7faff35259cd8e45"),
    ("v2.0.0", "d1525f9aeb9dcdda18fc9a5e8914ba3ba7c7ed26d9ec5463ca1359b428940bf1"),
    ("v2.0.1", "9e4790e58bd9677e06d9b5e95ff2d071874e744baf243d245fbabbc88b5ba9eb"),
    ("0592df97", "846e9fc974b14ccddf6ee8f91913237fd18dcb5804ebfd69ef350b01c9710e75"),
)


class ToolContractTests(unittest.TestCase):
    def test_retirement_probe_fails_closed_on_malformed_or_timed_out_capabilities(self) -> None:
        cases = (
            subprocess.CompletedProcess([], 0, json.dumps({"decision": []}), ""),
            subprocess.CompletedProcess([], 0, json.dumps({"decision": {"branch_retirement_version": True}}), ""),
            subprocess.TimeoutExpired("synthetic-controller", 30),
        )
        for result in cases:
            with self.subTest(result=type(result).__name__):
                outcome = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
                with (
                    mock.patch("shutil.which", return_value="synthetic-controller"),
                    mock.patch("subprocess.run", **outcome),
                    self.assertRaises(retirement_plan.RetirementBlocked),
                ):
                    retirement_plan.verify_capabilities(ROOT)

    def test_standalone_source_only_check_accepts_interleaved_arguments(self) -> None:
        argv = ["--source-repo", f"git-finalizer={ROOT}", "check", "--source-only", "git-finalizer"]
        with mock.patch.object(sync, "load_agent_toolchain_module", return_value=None), \
                mock.patch("sys.stdout"):
            self.assertEqual(sync.main(argv), 0)

    def test_readme_declares_the_current_cli_contract_version(self) -> None:
        contract = json.loads((ROOT / "tool_cli_contract.json").read_text(encoding="utf-8"))
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        declared = re.findall(r"\(`contract_version` (\d+)\)", readme)
        self.assertEqual(declared, [str(contract["contract_version"])])

    def test_finalizer_contract_manifest_and_source_agree(self) -> None:
        contract_path = ROOT / "tool_cli_contract.json"
        manifest_path = ROOT / "tool_skill_manifest.json"
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(sync.read_json(contract_path), contract)
        self.assertEqual(sync.read_json(manifest_path), manifest)
        pyproject_version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        self.assertEqual(contract["schema_version"], 1)
        self.assertEqual(manifest["schema_version"], 2)
        self.assertEqual(contract["contract_version"], 11)
        self.assertEqual(contract["tool_name"], "git-finalizer")
        self.assertEqual(contract["tool_version"], manifest["tool_version"])
        self.assertEqual(contract["tool_version"], pyproject_version)
        self.assertEqual(contract["tool_version"], GF_VERSION)
        self.assertEqual(contract["tool_version"], integration_publish.VERSION)
        self.assertEqual(contract["tool_version"], repo_bootstrap.VERSION)
        self.assertEqual(manifest["tool_commit"], "@release")
        self.assertEqual(
            manifest["public_cli_contract_sha256"],
            hashlib.sha256(contract_path.read_bytes()).hexdigest(),
        )
        self.assertEqual(
            manifest["canonical_skill_sha256"],
            sync.tree_sha256(
                ROOT / "skills" / sync.SKILL_NAME,
                sync.SKILL_PAYLOAD,
            ),
        )
        self.assertEqual(
            manifest["compatibility_skill"]["sha256"],
            sync.sha256_file(
                ROOT
                / "skills"
                / sync.COMPATIBILITY_SKILL_NAME
                / "SKILL.md"
            ),
        )
        commands = {command["name"]: command for command in contract["commands"]}
        self.assertEqual(
            set(commands),
            {
                "repo_plan",
                "repo_ensure",
                "verify_only",
                "commit_only",
                "initial_commit_only",
                "normal_publish",
                "initial_publish",
                "initial_branch_publish",
                "resume_initial_publish",
                "resume_publish",
                "sync_published_branch",
                "publish_existing_branch",
                "publish_existing_history",
                "resume_existing_history_publish",
                "integration_candidate_publish",
                "retire_remote_branch",
                "retire_local_branch",
            },
        )
        self.assertEqual(
            commands["retire_remote_branch"]["operation_class"], "remote_mutation"
        )
        self.assertEqual(
            commands["retire_local_branch"]["operation_class"], "local_mutation"
        )
        self.assertEqual(
            commands["integration_candidate_publish"]["operation_class"],
            "remote_mutation",
        )
        self.assertEqual(commands["repo_plan"]["operation_class"], "read_only")
        self.assertEqual(commands["repo_ensure"]["operation_class"], "remote_mutation")
        for name in ("verify_only", "commit_only"):
            self.assertIn("--fixture-exceptions", commands[name]["flags"])
            self.assertIn("exact_backend_test_assignment_review_when_requested",
                          commands[name]["preconditions"])
        self.assertIn(
            "REMOTE_DELETE_UNVERIFIED",
            commands["retire_remote_branch"]["result_statuses"],
        )

    def test_every_contract_and_companion_flag_is_recognized_by_parser(self) -> None:
        contract = json.loads((ROOT / "tool_cli_contract.json").read_text(encoding="utf-8"))
        known_flags = set(cli_parser.VALUE_FLAGS) | set(cli_parser.BOOLEAN_FLAGS)

        contract_flags: set[str] = set()
        for command in contract["commands"]:
            for raw_flag in command["flags"]:
                token = raw_flag.split()[0]
                if token == "--":
                    continue
                contract_flags.add(token)
        for meta_flag in contract["flags"]["metadata"]:
            contract_flags.add(meta_flag)

        for companion_parser in (
            repo_bootstrap.build_parser(),
            integration_publish.build_parser(),
        ):
            for action in companion_parser._actions:
                for opt in action.option_strings:
                    if opt in {"-h", "--help"}:
                        continue
                    contract_flags.add(opt)

        missing = sorted(contract_flags - known_flags)
        self.assertEqual(missing, [], f"public CLI flags missing from parser: {missing}")

        plan_cli = cli_parser.parse_cli(
            [
                "--repo-plan",
                "--repo",
                str(ROOT),
                "--gitea-url",
                "http://127.0.0.1:3000",
                "--gitea-profile",
                "local-dev",
                "--owner",
                "alice",
                "--repo-name",
                "demo",
                "--visibility",
                "private",
                "--summary",
            ]
        )
        self.assertIsNone(plan_cli.parse_error)
        self.assertEqual(plan_cli.dispatch, "bootstrap")
        ensure_cli = cli_parser.parse_cli(
            [
                "--repo-ensure",
                "--repo",
                str(ROOT),
                "--gitea-url",
                "http://127.0.0.1:3000",
                "--gitea-profile",
                "local-dev",
                "--owner",
                "alice",
                "--repo-name",
                "demo",
                "--visibility",
                "private",
                "--description",
                "Demo repository",
                "--summary",
            ]
        )
        self.assertIsNone(ensure_cli.parse_error)
        self.assertEqual(ensure_cli.dispatch, "bootstrap")

    def test_git_finalizer_owns_only_git_finalize_console_script(self) -> None:
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        scripts = pyproject["project"]["scripts"]
        self.assertEqual(scripts, {"git-finalize": "git_finalizer.delivery.cli:main"})
        manifest = sync.read_json(ROOT / "tool_skill_manifest.json")
        self.assertEqual(manifest["executable"]["entrypoints"], ["git-finalize"])
        self.assertEqual(manifest["install_targets"]["stable_entries"], ["git-finalize"])
        self.assertFalse((ROOT / "toolchain_compatibility.json").exists())
        self.assertFalse((ROOT / "manifests").exists())

    def test_skill_payload_digest_matches_manifest_and_lineage_history(self) -> None:
        skill_dir = ROOT / "skills" / sync.SKILL_NAME
        payload_digest = sync.tree_sha256(skill_dir, sync.SKILL_PAYLOAD)
        manifest = sync.read_json(ROOT / "tool_skill_manifest.json")
        self.assertEqual(manifest["canonical_skill_sha256"], payload_digest)
        self.assertEqual(
            manifest["canonical_skill"],
            {"owner": "git-finalizer", "path": f"skills/{sync.SKILL_NAME}/SKILL.md"},
        )
        self.assertEqual(manifest["compatible_toolchain_contract_version"], 6)
        self.assertEqual(manifest["skill_contract_version"], 2)

        for ref, digest in RELEASED_CANONICAL_LINEAGE:
            with self.subTest(ref=ref):
                tree = self._tagged_skill_tree(ref)
                if tree is None:
                    self.skipTest(f"{ref} is absent in this checkout")
                self.assertEqual(tree, digest)

    def _tagged_skill_tree(self, ref: str) -> str | None:
        lines = []
        for relative in sync.SKILL_PAYLOAD:
            result = subprocess.run(
                ["git", "show", f"{ref}:skills/git-change-delivery/{relative}"],
                cwd=ROOT,
                capture_output=True,
                check=False,
            )
            if result.returncode != 0:
                return None
            digest = hashlib.sha256(result.stdout).hexdigest()
            lines.append(f"{digest}  {relative}\n")
        return hashlib.sha256("".join(lines).encode()).hexdigest()

    def test_reviewed_source_commands_declare_controller_linkage(self) -> None:
        contract = json.loads(
            (ROOT / "tool_cli_contract.json").read_text(encoding="utf-8")
        )
        commands = {command["name"]: command for command in contract["commands"]}
        linkage = ["--repository-id", "--allocation-id", "--task-key", "--authority-key"]
        precondition = "controller_linkage_required_with_reviewed_sensitive_source"
        for name in (
            "verify_only",
            "commit_only",
            "normal_publish",
            "publish_existing_branch",
        ):
            with self.subTest(command=name):
                command = commands[name]
                self.assertIn("--reviewed-sensitive-source", command["flags"])
                for flag in linkage:
                    self.assertIn(flag, command["flags"])
                self.assertIn(precondition, command["preconditions"])
        help_text = cli_parser.usage_text()
        for flag in linkage:
            self.assertIn(f"{flag} <", help_text)
        self.assertNotIn(
            "Optional Worktree Controller repository linkage.", help_text
        )

    def test_contract_declares_truthful_exit_code_surface(self) -> None:
        contract = json.loads(
            (ROOT / "tool_cli_contract.json").read_text(encoding="utf-8")
        )
        exit_codes = contract["exit_codes"]
        self.assertEqual(
            sorted(key for key in exit_codes if key != "scope"),
            ["0", "1", "2", "3"],
        )
        cli_text = (ROOT / "src" / "git_finalizer" / "delivery" / "cli.py").read_text(encoding="utf-8")
        self.assertIn("return 0", cli_text)
        self.assertIn("return 1", cli_text)
        self.assertIn("return exc.exit_code", cli_text)
        self.assertIn("bash-owned commands", exit_codes["scope"])

    def test_exit_code_contract_matches_companion_classification(self) -> None:
        contract = json.loads(
            (ROOT / "tool_cli_contract.json").read_text(encoding="utf-8")
        )
        exit_codes = contract["exit_codes"]
        bootstrap = (
            ROOT / "src" / "git_finalizer" / "delivery" / "repo_bootstrap.py"
        ).read_text(encoding="utf-8")
        self.assertIn(
            'return (2 if decision.startswith("BLOCK_") else 3), receipt', bootstrap
        )
        self.assertIn("status=blocked", exit_codes["2"])
        self.assertIn("repo_plan", exit_codes["2"])
        self.assertIn("could not be classified", exit_codes["3"])
        self.assertNotIn("integration_candidate_publish", exit_codes["3"])
        # The contract may not claim an ordering the implementation breaks: a
        # BLOCK_REMOTE_MISMATCH is raised after the repository may exist, so
        # only the receipt's bootstrap.executed field may report mutation.
        self.assertIn("bootstrap refusal", exit_codes["2"])
        self.assertIn("bootstrap.executed", exit_codes["2"])
        self.assertNotIn("before any remote mutation", json.dumps(exit_codes))
        self.assertIn("remote changed before origin update", bootstrap)
        self.assertIn("bootstrap_executed = True", bootstrap)
        self.assertNotIn("confirmation", json.dumps(exit_codes, ensure_ascii=False))
        self.assertNotIn("input(", bootstrap)
        self.assertNotIn("sys.exit(1)", bootstrap)
        self.assertNotIn("SystemExit(1)", bootstrap)
        self.assertIn("unclassifiable failure", exit_codes["scope"])
        self.assertIn("pre-execution guard", exit_codes["scope"])
        self.assertNotIn("never returns", exit_codes["scope"])
        self.assertIn('"executed": bootstrap_executed', bootstrap)
        boundaries = (
            ROOT / "docs" / "integration-boundaries.md"
        ).read_text(encoding="utf-8")
        self.assertIn("决策无法归类", boundaries)
        self.assertNotIn(
            "destructive confirmation condition”描述与", boundaries
        )

    def test_promotion_rule_and_glossary_are_documented(self) -> None:
        doc = (ROOT / "docs" / "tool-skill-sync.md").read_text(encoding="utf-8")
        self.assertIn("## Contract 升格规则", doc)
        readme = (
            ROOT / "skills" / "git-change-delivery" / "README.md"
        ).read_text(encoding="utf-8")
        self.assertIn("source canonical", readme)
        self.assertIn("RELEASED_CANONICAL_SKILL_SHA256", readme)

    def test_phase_closure_sop_links_existing_template(self) -> None:
        sop = ROOT / "docs" / "process" / "phase-closure.md"
        template = ROOT / "docs" / "process" / "phase-closure-report-template.md"
        self.assertTrue(sop.is_file())
        self.assertTrue(template.is_file())
        self.assertIn(
            "(phase-closure-report-template.md)",
            sop.read_text(encoding="utf-8"),
        )


if __name__ == "__main__":
    unittest.main()
