PASS: <PR URL pending>, CI <pending>

# Run report - s16-followups / ubw (integration)

Candidate SHA: bf15429a7888b892a60e7d6a3b0e84c4a908b667   (`git rev-parse HEAD` in the QA tree: bf15429a7888b892a60e7d6a3b0e84c4a908b667 - equal)
QA agent: claude   Implementers: ubw-env-passthrough: (task lead worker)
Tree: integration worktree (branch chore/mvp/s16-followups)

## Acceptance criteria
| Task | Criterion | State | Evidence |
|---|---|---|---|
| ubw-env-passthrough | env vars reach the Unity build step | PASS | `build-env` input added to unity-pipeline.yml and passed to both reusable-build-platform.yml callers (build-addressables, build). Step "Export build env" writes $GITHUB_ENV (native lanes), the `--env-file` arg on the Windows docker lane, and `.toolkit-build-env` read by `BuildEnvironmentLoader` (game-ci lanes). The build package install step runs unconditionally (except iOS-blocked), so the loader is present. Manual run of export_build_env.py: `Exported 2 build env variable(s): FOO, QUX`, `count=2`, file body `FOO=bar baz` / `QUX=1`. tests/test_build_env_passthrough.py (30 tests) pass. |
| ubw-env-passthrough | no 'Unknown platform None' for the documented inputs | PASS | resolve_build_flow.sh with EVENT_NAME=workflow_dispatch IN_PLATFORM=None: exit 0, `platform=None: tests and validation only, no player build`, all `build-*` outputs false (iOS included), run-tests=true and test-mode=EditMode kept. `Nonee` and `None,Android` still exit 1 as documented (not combinable). TestDispatchNone in test_build_flow.py passes. |
| ubw-env-passthrough | existing callers unchanged | PASS | `build-env` is optional with default ''. "Export build env" and "Remove build env file" are guarded by `inputs.build-env != ''`; the docker `--env-file` arg is empty when count is 0/empty. No existing input changed type or default (test_workflow_contract.py passes). pipeline-*-release.yml callers do not pass build-env. |

## Checks
ubw is not a run-checks.py registry repo (`--repo` accepts server|client|netcode|unitydots|uitoolkit|unityvfx|authoring), so the repo's own CI gates ran directly.
| Tier | Check | State | Evidence |
|---|---|---|---|
| fast | actionlint reusable-build-platform.yml unity-pipeline.yml | PASS | exit 0, 0 findings |
| fast | `bash -n` over scripts/ and docker/ *.sh | PASS | 35 files, 0 failed |
| fast | pytest full suite (PYTHONUTF8=1, Windows host) | PASS with FAIL_AT_BASE | 2447 passed, 21 failed, 69 skipped in 1116.89s; all 21 also fail at base edfb5f4 (21 failed of 21 rerun) |
| fast | pytest owned + guard-rail files (test_build_env_passthrough, test_build_flow, test_workflow_contract, test_secret_redaction, test_static_identifier_scan, test_no_native_unity_invocation) | PASS | 416 passed in 410.48s |
| fast | test caller workflow run | NOT_RUN | repo has no dedicated test caller; PR CI (ci.yml: pytest + bash -n on Linux) is the remaining evidence |

A first pytest run without PYTHONUTF8 gave 2294 passed, 86 failed, 88 errors, all UnicodeDecodeError from the Windows cp1252 default encoding (host issue; CI runs Linux UTF-8). Superseded by the PYTHONUTF8=1 run above. No Unity test run (none needed; no Editor in this repo).

## Regressions
- Full suite ran (2537 collected); only the 21 host-specific failures below, identical at base.

Failing at base: test_runner_policy_wiring.py::TestRunnersStepExecuted x5 (WinError 1314 symlink privilege), test_fake_docker_integration.py x3 and test_discord_upload_build.py::test_s2_script_is_executable (file mode 0o100666 on NTFS), test_docker_command.py::TestUserFlag x2 (no uid/gid on Windows), test_unity_preflight.py x2, test_unity_editor_root.py x1, test_ios_shell_scripts.py x2 (Windows path forms), test_unity_version_resolution.py x3, test_build_diagnostics.py x1, test_desktop_and_steam_release.py x1 (host environment) - all FAIL_AT_BASE on this Windows host
Fixed: none

## Edge and failure cases
- build-env with reserved names (GITHUB_TOKEN, unity_license lower-case), no `=`, digit-leading name, duplicate name (case-insensitive) - manual run - exit 1, one `::error::` per line with line number, no value printed
- empty build-env - manual run - exit 0, `count=0`, no file written
- comments and blank lines - manual run - skipped; value with a space preserved
- IN_PLATFORM=Nonee / None,Android - resolver run - exit 1 `Unknown platform` (documented: None is exact and not combinable)

## NOT_RUN
- test caller workflow run - `gh workflow run ...` in a consumer repo - external, human gate; PR CI covers the pytest and bash -n gates

## Findings
- scripts/common/resolve_build_flow.sh:1145 nit: `None,Android` reports `Unknown platform 'None'`, which reads oddly since None is valid alone; a dedicated "None cannot be combined" message would be clearer. Not blocking.

## Gate
Command: `factory-pipeline.py gate s16-followups.plan.json`   Result: NOT READY (plan-wide); no blocker names ubw
- Blockers (all for other repos, not blocking this repo per the run lead's per-repo PR decision):
  - netcode: fast checks not PASS on the integrated tree: check-metas STALE, headless-tests STALE
  - uitoolkit: chore/mvp/s16-followups is not checked out in any worktree
  - unitydots: chore/mvp/s16-followups is not checked out in any worktree
  - nc-docs-probe (netcode): review is STALE - owned paths changed (run report)
  - platform-openapi-destructive (platform): review is STALE - owned paths changed (run report)
- ubw notes only: ubw-env-passthrough SAME_MODEL (codex unavailable), subtasks build-env and dispatch-none single verify
- Commands the gate printed: none (NOT READY); push and PR commands from the integrator spec

## PR
- URL: pending
- Title: feat(workflows): pass caller build-env to the Unity build; accept platform None on dispatch
- Base: develop   Head: chore/mvp/s16-followups

## CI
Command: `gh pr checks <pr> --watch`
| Check | State | Link |
|---|---|---|
| pending | pending | pending |

Final state: pending

Develop baseline: latest develop push run 40299445480 is red only in `Auto-merge develop → main` (push-only job); Shell syntax, Workflow lint, Pipeline invariants, Python tests and CI Report are green there.

## Cost
- Sessions: task lead and verify sessions for ubw-env-passthrough, 1 integrator
- Models: claude-opus-5-5 (integrator; codex unavailable for cross-model review)
- Tokens: not recorded

VERDICT: PASS
