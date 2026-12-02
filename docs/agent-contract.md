# Agent contract

Machine-readable results for automation. This page is the public, versioned description of what
`git-finalize --summary` emits and how to act on it. Human-readable output is a convenience; an
agent should request `--summary` exactly once per invocation and parse the single JSON object it
prints.

Exact-root recovery may explicitly repeat `--allow-test-fixture tests/<exact-path>` for a reviewed
fixture from an interrupted initial publication. Its `warnings` name the canonical path and blob
in the expected root commit. This creates no commit and grants no publication authority; default
scanning, other-file checks, scanner failures and all recovery identity guards remain mandatory.

`tests/test_agent_contract.py` extracts the vocabularies below from the implementation and
fails if a value exists in code but not here, so this page cannot silently drift.
(`tests/test_integration_boundaries.sh` is the analogous guard for
`docs/integration-boundaries.md`, not for this page.)

## Envelope

One JSON object per run, always present when a core lifecycle command runs with
`--summary`, including on refusals. Field set is mode-independent:

```
allocation_id, authority_key, branch, commit, dry_run, exit_code, final_phase,
finalizer_version, mode, mode_result, next_action, next_action_omitted_characters, push,
reason, reason_omitted_characters, repository, repository_id, requested_path_count, role,
status, summary_schema_version, task_key, upstream, warning_characters_omitted, warnings,
warnings_omitted, worktree_path
```

`summary_schema_version` is `1`. These keys are conditional and must be treated as optional:

| Key | Appears when |
| --- | --- |
| `error_code` | included on every non-success summary (`status != "success"`) with a structured `ErrorCode` |
| `resume` | a resume interface reported recovery context |
| `fixture_exceptions` | the run consumed documented fixture exceptions |
| `reviewed_sensitive_sources` | `--reviewed-sensitive-source` reviews were consumed |
| `diagnostics` | runtime identity was captured and a content/whitespace/CLI/retirement refusal or risk occurred, or `--diagnostics` was requested |

### Metadata-only diagnostics

`diagnostics` is an additive optional object with its own `schema_version: 1`. Existing fixed
keys, their order, the classification triple and exit codes remain unchanged. Consumers must
ignore unfamiliar optional keys and classify the operation from the existing triple.
Exec-forwarded companions and the serialization-failure fallback retain their existing shapes.
Ordinary summaries omit diagnostics to preserve their output efficiency budget. Content refusals,
dry-run content risks, whitespace violations (`diagnostics.whitespace`), CLI flag-matrix hints
(`diagnostics.cli_hint`), and Controller retirement-plan blocks (`diagnostics.retirement`) include
it automatically with metadata-only details (never source line excerpts, secret values, or raw
Controller stdout/stderr prose); `--summary --diagnostics` requests runtime identity even without
a finding. `--diagnostics` requires `--summary`, may appear once, and is
supported by the core lifecycle modes, not the companion bootstrap/integration commands.

`runtime.entrypoint` and `runtime.content_scanner` each contain `path` and `sha256`. The entrypoint
is the resolved script actually invoked, measured at startup and retained for companion lookup
throughout the invocation; the scanner checksum is observed
at startup and updated from the last successfully parsed scanner report. Missing/unreadable or
symlink scanner files have an unavailable startup checksum, never a hash of their target contents.
These identify observed local bytes, not a source-version inference or a build attestation.

`content_scan` is `null` unless a content scan refused or reported a dry-run risk. It records only
the first such finding, bound to the exact bytes from that scanner invocation:

| Field | Meaning |
| --- | --- |
| `path` | repository-relative file path |
| `stage` | `worktree` (raw file), `candidate` (Git clean-filter output), `index`, `history`, or `commit` |
| `verdict` | `PRIVATE`, `KNOWN`, `SSH`, `ASSIGNMENT`, or `ERROR` |
| `detector` | `private-key-header-v1`, `known-token-v1`, `ssh-key`, `credential-assignment-v1`, or `content-scan-error` |
| `byte_length`, `binary` | size and NUL-byte classification of the scanned bytes |
| `sha256` | SHA-256 of those exact scanned bytes |
| `blob_oid` | the actual candidate/index/history/commit Git blob OID; `null` for a raw file |

Failed reads/filters inside the content scan, or malformed scanner reports, remain fail-closed
with `ERROR`; unavailable
byte metadata is `null`. A dry-run finding does not change the existing dry-run status or create
authority to write. Non-content refusals, including sensitive-path and review-linkage checks, do
not manufacture a content finding. No matched value, source line, excerpt or filter diagnostic is
included. The scanner runs once per check; its verdict and metadata refer to the same bytes.

Governance identity fields (`allocation_id`, `authority_key`, `task_key`, `role`,
`worktree_path`, `repository_id`) are `null` for ordinary use; they exist so an orchestration
layer can correlate a run with its own records. Do not infer anything from their absence.

If the serializer itself cannot produce a compliant object, the fallback object uses a different
key shape (`summary_status`, `operation_status`, `operation_exit_code`). Treat that as a failure,
never as a partial success.

## Classification triple

Classify on `(final_phase, status, next_action)`. Never parse `reason`: it is human-oriented
diagnostic prose and may be localized; long values are truncated with the omitted count reported
in `reason_omitted_characters`.

### `status`

| Value | Meaning |
| --- | --- |
| `success` | the requested operation completed with its own verification passed |
| `blocked` | a precondition, authorization or safety gate refused; nothing was mutated that was not already authorized |
| `failed` | work started and could not be completed or confirmed; inspect `commit` and `push` before retrying |

`commit_retained` is **not** a status. It is mode-state vocabulary reported inside
`mode_result`/`summary_mode_state` to say "a commit exists but publication did not land".

### `final_phase`

| Value | Meaning |
| --- | --- |
| `cli` | argument or authorization validation |
| `preflight` | early repository/state preflight |
| `remote_preflight` | remote reachability and divergence preflight |
| `local_validation` | local submission checks |
| `staging` | index staging |
| `commit` | commit creation |
| `local_mutation` | a governed local write (for example a branch ref compare-and-set) |
| `remote_mutation` | the push or remote ref operation |
| `post_commit_verify` | verification immediately after commit |
| `post_verify` | live remote verification after publication |
| `push` | push transport stage |
| `complete` | finished, including its verification |

### `next_action`

Closed enumeration:

| Value | Agent behaviour |
| --- | --- |
| `none` | nothing to do; success |
| `resolve_blocker_and_retry` | governance, authorization, scope or safety blocker; stop and fix the precondition |
| `inspect_failure` | inspect the reported failure before deciding |
| `inspect_failure_with_local_commit_retained` | a commit exists locally and the failure is after it; read `commit.sha` |
| `inspect_local_root_commit` | a root commit exists locally; publication did not |
| `inspect_existing_branch_publish_failure` | first branch publication failed; inspect remote state before retrying |
| `inspect_initial_branch_publish_failure` | initial-branch publication failed; inspect before retrying |
| `run_publish_command_directly` | Run Finalizer directly with writable local Git config. A first publication stopped here has `push.executed=false`. |
| `resume_publish_post_verify_only` | Execute `resume.argv` as a single command to verify the exact published tip and repair local tracking. Preserve the original failure receipt. |
| `resume_initial_publish` | re-enter the initial-publication resume interface with the reported OID |
| `resume_existing_history_publish` | re-enter the existing-history resume interface |
| `retry_same_resume` | the same resume call is safe to repeat |
| `inspect_remote_state_then_rerun_same_retirement` | verify remote OID state, then rerun the same retirement request |
| `rerun_without_summary_for_diagnostics` | rerun without `--summary` to see full diagnostics |
| `run_without_dry_run_after_review` | reviewed; rerun without `--dry-run` |
| `publish_install_verify_then_run_without_dry_run` | complete the install/verify step, then rerun without `--dry-run` |

### `push.result`

| Value | Meaning |
| --- | --- |
| `not_run` | no push was attempted |
| `not_needed_already_aligned` | both live branch OIDs were already exact; no second push |
| `skipped_by_dry_run` | sync preflight passed; no push attempted |
| `succeeded` | the push completed or its receipt was confirmed from the remote. Check `status` and `mode_result.post_verify` for the verification outcome. |
| `confirmed_after_uncertain` | the push outcome was initially uncertain and was then confirmed from the remote |
| `uncertain` | the push could not be confirmed; **do not** treat the commit as published, and do not force-push a "fix" |
| `skipped_by_verify_only` | mode never touches the remote |
| `skipped_by_commit_only` | mode never touches the remote |
| `skipped_by_initial_commit_only` | mode never touches the remote |

`push.executed`, `push.branch_refspec_only` and `push.follow_tags_requested` describe how the push
was performed: publication is always a non-force, branch-only refspec with tag following disabled.

### `mode`

| Value | Selected by |
| --- | --- |
| `verify-only` | `--mode verify-only` |
| `commit-only` | `--mode commit-only` |
| `normal` | default mode: commit then publish |
| `initial` | initial publication of an unborn repository |
| `initial-commit-only` | local root commit only |
| `initial_branch` | first publication of a new branch with existing history |
| `publish_existing_branch` | `--publish-existing-branch` |
| `publish_existing_history` | `--publish-existing-history` |
| `resume` | `--resume-publish` and the other resume interfaces |
| `sync_published_branch` | `--sync-published-branch` |
| `retire_local_branch` | `--retire-local-branch` |
| `retire_remote_branch` | `--retire-remote-branch` |

`mode` is an internal envelope label and does not always equal a command name in
`tool_cli_contract.json`; match on the triple plus `mode`.

## Exit codes

Core lifecycle commands use **only 0 and 1**, and `exit_code` in the JSON equals the process
exit status: `0` for `success`, `1` otherwise (blocked or failed).

Companion commands (`--repo-plan`/`--repo-ensure` and `--publish-integration-candidate`) emit
their **own** receipt rather than this envelope, so do not assume the same keys:

- `--repo-plan` / `--repo-ensure`: keys include `operation`, `decision`, `target`, `remote`,
  `bootstrap`, `publication`, `errors`; no `exit_code`, `final_phase` or `mode_result`. Exit `0`
  success, `2` argparse usage error or a `BLOCK_*` refusal (`status=blocked`), `3` a failure whose
  decision could not be classified (`status=failed`). Whether any remote change already happened is
  reported by `bootstrap.executed`, not by the exit code: a `BLOCK_REMOTE_MISMATCH` can be raised
  after a repository was created.
- `--publish-integration-candidate`: a blocked verdict object
  (`error_code, final_phase, finalizer_version, mode, next_action, progress, reason, status, summary_schema_version`)
  with its own `next_action` vocabulary, for example
  `read_remote_fact_and_reenter_controller_publish_gate` (or `recheck_remote_and_recover` on push
  timeout). Success instead includes exact repository, allocation, lease/run, target/expected
  main/candidate identities, `record_id`, `push`, `remote_verify`, `controller_execution` and
  `progress`. `controller_execution` identifies the public Controller session and
  `lifecycle_completion_required=true`. Success returns `next_action=lease_complete` and
  `next_action_argv` with the exact Controller command. Run it once to close the lease.
  Plain-text output prints the shell-quoted command on its own line.
  Exit codes `0`, `1`, and argparse `2`.

Integration refusals retain the existing classification and add `progress` (schema version 1).
Its `phase` is one of `preflight`, `verify`, `authorize`, `push`, `remote_verify`,
`controller_complete`, or `complete`. Validated request and Controller-verified fields are
retained as `repository_id`, `allocation_id`, `candidate_oid`, `lease_id`, `run_id`, `record_id`,
`remote`, `target_ref`, and `expected_main_oid`; unavailable values are null.
`identity` is the validated public Controller identity or null. `mutation_attempted` is set before
starting push, so a transport timeout cannot erase an uncertain mutation. `push_returncode` is null
until the command returns. `remote_oid` and `remote_verified` report the independent live observation;
`controller_completed` requires a matching completed receipt and a successful session exit.
Thus a completion refusal may be `blocked` while `mutation_attempted=true` and
`remote_verified=true`. Keep the same candidate/lease/run and reenter the Controller gate; do not
infer absence of remote writes from the top-level status. No protocol capability token, Git output
or matched source content is added to this object.

The Python CLI core serializes `SummaryState` through `src/git_finalizer/delivery/runtime.py`;
argument order has no external effect. Serialization failures retain the documented fallback object.
The public core envelope and its schema version remain backward-compatible.

`1` is also possible on either companion when the entrypoint's pre-execution guard finds the
companion file missing or unsafe, or when an uncaught traceback occurs.

## Examples

Real output captured from the released `1.4.0` binary against a local scratch repository with a
local bare remote. `finalizer_version` always mirrors the running binary, so expect the version you
installed there; every other field is stable across releases and is asserted against the source by
`tests/test_agent_contract.py`.

Success (`--summary --repo <repo> --message 'docs: capture success example' -- f.txt`):

```json
{
 "summary_schema_version": 1,
 "finalizer_version": "1.4.0",
 "mode": "normal",
 "status": "success",
 "final_phase": "complete",
 "exit_code": 0,
 "repository": "/tmp/example/repo",
 "repository_id": null,
 "allocation_id": null,
 "task_key": null,
 "authority_key": null,
 "worktree_path": null,
 "role": null,
 "branch": "main",
 "upstream": "origin/main",
 "requested_path_count": 1,
 "dry_run": false,
 "commit": { "created": true, "sha": "6e14cfe95b57abf60ce0f56e7ffafbdb147e3c5b" },
 "push": { "executed": true, "result": "succeeded", "branch_refspec_only": true, "follow_tags_requested": false },
 "warnings": [],
 "warnings_omitted": 0,
 "warning_characters_omitted": 0,
 "reason": null,
 "reason_omitted_characters": 0,
 "next_action": "none",
 "next_action_omitted_characters": 0,
 "mode_result": { "post_verify": "passed" }
}
```

Blocked, before anything was written (`--summary --mode verify-only --reviewed-sensitive-source
<missing file> --repo <repo> -- f.txt`, exit status `1`):

```json
{
 "summary_schema_version": 1,
 "finalizer_version": "1.4.0",
 "mode": "verify-only",
 "status": "blocked",
 "final_phase": "cli",
 "exit_code": 1,
 "requested_path_count": 1,
 "reason": "source review 要求完整 Controller linkage",
 "next_action": "resolve_blocker_and_retry"
}
```

Only the fields that matter for the classification are shown; the real object always carries the
full key set. Note that `reason` is prose and may be Chinese — classify on
`status`/`final_phase`/`next_action`.

`mode_result` is mode-specific: `verify-only` reports local validation sub-results, `commit-only`
and `initial-commit-only` mark remote stages as skipped, and the publication modes report
`post_verify`. Read the keys you need for the mode you invoked; do not assume identical
sub-shapes across modes.

### `mode_result` sub-field vocabularies

`mode_result` is a small fixed set of per-stage verdicts. These are machine tokens, not prose.

`commit` (how the commit stage ended): `not_run`, `reused` (an existing commit was published without
creating a new one), `skipped_by_verify_only`.

`post_verify` (live verification after the write): `passed`, `failed`, `not_run`,
`skipped_by_dry_run`, `skipped_by_commit_only`, `skipped_by_initial_commit_only`,
`skipped_by_verify_only`.

`remote_conclusion` (what the live remote was found to hold):

| Family | Values |
| --- | --- |
| Not applicable | `not_checked`, `skipped_by_commit_only`, `skipped_by_initial_commit_only`, `skipped_by_verify_only` |
| Preflight observation | `empty_remote`, `empty_repository_reverified`, `expected_branch_present`, `fast_forward_publish_ready`, `retirement_preflight_passed`, `target_absent_reverified`, `target_absent_verified`, `empty_remote_reverified`, `empty_remote_verified` |
| Published | `published_and_upstream_aligned` |
| Already in place | `already_absent_verified`, `local_branch_already_absent_verified` |
| Retired | `local_branch_retired_verified`, `remote_branch_retired_verified` |
| After an uncertain push | `empty_after_failed_push`, `expected_target_present_after_failed_push`, `target_absent_after_failed_push`, `remote_state_unknown_after_failed_push`, `conflicting_or_ambiguous_after_failed_push`, `conflicting_or_unknown_after_failed_push`, `empty_or_expected_target_reverified` |
| Unsafe | `conflicting_or_ambiguous` |

`mode_state` (the run's overall stage label): `not_started`, `preflight`, `verified`, `dry_run_complete`,
`commit_created`, `committed`, `pushed`, `commit_retained` (a commit exists but publication did not
land), `recovering`, `passed`.

Retirement runs additionally report `mode_result.result` with the uppercase verdicts
`LOCAL_BRANCH_RETIRED_VERIFIED`, `LOCAL_DELETE_UNVERIFIED`, `REMOTE_BRANCH_RETIRED_VERIFIED`,
`ALREADY_ABSENT_VERIFIED`, `RETIREMENT_PREFLIGHT_PASSED`, `RETIREMENT_BLOCKED` and
`REMOTE_DELETE_UNVERIFIED`.

When provenance trailers, Agent Trace notes, external SARIF scanners, or OPA/Rego policy gates are
active on a run, `mode_result` additionally includes the corresponding additive keys:
`trailers_applied` (list of formatted `Key: Value` trailers applied to a created commit),
`agent_trace` (written `refs/notes/agent-trace` metadata), `external_scanners` (SARIF scanner
verdicts), and `policy` (OPA evaluation result).

### Documented asymmetry: nothing to stage

The same underlying condition, "the requested explicit paths contain no staged change", is
classified differently by mode. This is released behaviour (`1.3.0` and `1.4.0`, unchanged since)
`tests/test_agent_contract.py`-pinned, so an agent can rely on it:

| Mode | `status` | `final_phase` | `next_action` |
| --- | --- | --- | --- |
| `--mode verify-only` | `blocked` | `local_validation` | `resolve_blocker_and_retry` |
| `--mode commit-only` | `failed` | `staging` | `inspect_failure` |
| default (commit + publish) | `failed` | `staging` | `inspect_failure` |

In every case `commit.created` is `false`, `push.executed` is `false`, and no repository state was
written: the reason text is identical. `failed` here means "the write stage could not start", not
"the repository is broken"; do not retry with force options, and do not treat it as publication
failure. A future classification batch may normalise this to `blocked`; until then, read the table.

## Exact published-branch sync

`sync_published_branch` reports `mode_result.interface=sync-published-branch`, `source_remote`,
`published_oid`, `expected_target_oid`, `push_target`, `commit_count`, `post_verify`,
`remote_conclusion`, `final_remote_oid`, `local_head_unchanged` and `local_upstream_unchanged`.
The source and target use the same existing branch name and exact source OID. The local checkout
can name another clean attached branch; `commit.sha` is the copied published OID, not its HEAD.
No new commit, upstream rewrite, branch creation, force push or tag publication occurs.

`published_source_fast_forward_ready` is a preflight observation, not publication.
`source_and_target_exactly_aligned` plus `post_verify=passed` proves both live OIDs equal
`published_oid`. `--dry-run` returns `skipped_by_dry_run` and `post_verify=skipped_by_dry_run`;
it may fetch objects without changing branch refs or FETCH_HEAD. It does not prove delivery.
An already-aligned recovery returns `not_needed_already_aligned` and performs independent live
verification. An uncertain push is observed before retry; only exact live equality permits
`confirmed_after_uncertain`. The expected target gate is a pre-push check, not server-side CAS.
Divergence, remote drift or a refused non-force push never triggers an automatic repair.

## Interpretation rules for agents

1. `exit_code` and `status` are authoritative for the run; the process exit status equals
   `exit_code` for core lifecycle commands.
2. Never upgrade a result. `push.result` of `uncertain` is not a success and is not something to
   "fix" with a force push; only `succeeded` or `confirmed_after_uncertain`, together with
   `post_verify` evidence in `mode_result`, means the remote holds what you published.
3. `blocked` means the requested write did not happen **as a result of this call**. If `commit`
   shows `created: true`, a commit exists and you must report that fact.
4. `warnings` is bounded; `warnings_omitted` and `*_omitted_characters` tell you that detail was
   dropped. Rerun without `--summary` (or with `rerun_without_summary_for_diagnostics`) when the
   omitted part matters.
5. A blocker naming another project's authority (for example a missing governance lock or an
   unattested capability) is not a bug in this tool and must not be worked around by calling raw
   Git commands.
