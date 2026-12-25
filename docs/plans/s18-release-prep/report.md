PASS: https://github.com/Cuvara/unity-build-workflows/pull/424, CI green (Toolkit CI run 51737989973 on e6c89bd: Python tests 2750 passed, 5 skipped, 0 failed)

# Run report - s18-release-prep / ubw (integration)

Candidate SHA: 2377b06a32c6eb4dd8e388726fe826d2529e7c6d   (`git rev-parse HEAD` in the QA tree: 2377b06a32c6eb4dd8e388726fe826d2529e7c6d - equal)
QA agent: claude   Implementers: ubw-release-710: claude
Tree: C:/Workspaces/UnityIndie/chore-release-s18-release-prep-int-ubw (branch chore/release/s18-release-prep, based on origin/release/v7 = 5982fbd v7.4.0)

Integration QA: reused the recorded PASS verdict at 2377b06 (2026-12-25T06:09:22Z, fingerprint c8d599564b8fa381); the integration HEAD did not move since.

## Acceptance criteria
| Task | Criterion | State | Evidence |
|---|---|---|---|
| ubw-release-710 | release PR into release/v7 merged on green CI | PENDING (delivery) | Not checkable before the PR exists. The branch is 3 commits on top of origin/release/v7 (`git log origin/release/v7..HEAD`: 17a3da3, 0856536, 263770f + merge 2377b06). The PR and its CI come in integrator step 4; the merge is a human gate. Note: `ci.yml` triggers `pull_request` only for `main, develop, staging, 'release-*'`, so a PR into `release/v7` gets no automatic CI run; CI must be started by `workflow_dispatch` on the topic branch. |
| ubw-release-710 | build-env ported and nits fixed with tests | PASS | Port: 17a3da3 (feat build-env), 11 files, +1007/-2 vs release/v7. Nits in 0856536 (cherry-pick of 29aaa02): C# loader fallback `BuildEnvironmentLoader.cs:106-123` + `test_loader_falls_back_to_the_workspace_file_when_the_pointer_is_missing` (tests/test_build_env_passthrough.py:393); Python comment/step `test_python_is_ensured_for_any_engine_when_build_env_is_set` (:322), `test_export_step_comment_matches_the_python_step` (:335); spaces around '=' `export_build_env.py:124` + `test_whitespace_around_equals_names_the_fix` (:201), :209, :214; NODE_OPTIONS reserved `export_build_env.py:61`, test list :189, docs/BUILD_ENV.md:51. `test_build_env_passthrough.py`: 81 passed. |
| ubw-release-710 | CHANGELOG [7.5.0] | PASS | CHANGELOG.md: `## [7.5.0] — 2026-12-25` under empty `[Unreleased]`, Added (build-env) + Fixed (loader fallback, python3, whitespace, NODE_OPTIONS). Package `com.company.build-pipeline` 2.4.0 -> 2.5.0 (package.json:3). |

## Checks
ubw is not a run-checks.py registry repo (`run-checks.py: --repo <server|client|netcode|unitydots|uitoolkit|unityvfx|authoring> required`); checks run directly.
| Tier | Check | State | Evidence |
|---|---|---|---|
| fast | repo pytest (local Windows, PYTHONUTF8=1) | PASS with FAIL_AT_BASE | `cd tests && python -m pytest -q`: 21 failed, 2639 passed, 95 skipped in 1040.65s. The same 21 tests fail at base 5982fbd (git archive extract, same interpreter): 21 failed. None in build-env files. |
| fast | targeted guard suites | PASS | test_build_env_passthrough + test_workflow_contract + test_static_identifier_scan + test_secret_redaction + test_no_native_unity_invocation: 150 passed. |
| fast | workflow lint: `bash -n` (CI gate) | PASS | `find scripts docker -name '*.sh'`: 36 files, 0 failed. |
| fast | workflow lint: actionlint 1.7.7 | PASS | `actionlint .github/workflows/*.yml`: exit 0, 0 findings. |
| external | repo pytest (Linux CI) | PASS | Toolkit CI run 51737989973 (workflow_dispatch, e6c89bd): 2750 passed, 5 skipped, 0 failed. |

## Regressions
- Full repo suite ran (all tests/, not only owned paths): 2639 passed; 21 failures all present at base.

Failing at base: 21 tests (FAIL_AT_BASE, Windows host) - exec-bit checks (test_discord_upload_build s2 executable, test_fake_docker_integration stub executable/run x3), uid/gid docker flags (test_docker_command x2), docker daemon not running (test_runner_policy_wiring x5, test_build_diagnostics), macOS/Windows editor path assumptions (test_unity_editor_root, test_unity_preflight x2), path-with-spaces xcodebuild (test_ios_shell_scripts x2), test_desktop_and_steam_release staging zip bit, test_unity_version_resolution x3. CI is Linux-only.
Fixed: none

## Edge and failure cases
- Env file pointer to missing host path - test :393 - falls back to workspace file, PASS.
- `NAME = VALUE`, non-identifier name with spaces, spaces inside value - tests :201/:209/:214 - specific error / name hidden / accepted, PASS.
- NODE_OPTIONS and toolkit/credential names rejected - parametrized test :189 - PASS.
- Missing GITHUB_ENV - test :226 - environment error, PASS.
- Default build-env empty keeps callers unchanged - test_workflow_contract input defaults - PASS.

## NOT_RUN
- shellcheck (advisory, not a CI gate) - `shellcheck docker/unity/*.sh scripts/docker/*.sh` - tool not installed.

## Findings
- .github/workflows/ci.yml:7-10 nit (pre-existing) - CI triggers do not include `release/**`, so PRs into `release/v7` get no automatic CI - add `release/**` to the push/pull_request branch filters on the v7 line (not in this task's scope).
- QA process note: during QA a mistyped `git checkout 5982fbd --` detached HEAD briefly; the tree was clean and the branch was restored to 2377b06 before the full pytest run, which ran on the candidate.

## Gate
Command: `factory-pipeline.py gate C:\Users\duycu\.claude\plans\s18-release-prep.plan.json`   Result: READY (Gate: READY_FOR_PR, deliver: pr, exit 0)
- Blockers: none
- Notes: netcode, uitoolkit, unitydots: release-ready STALE, ci HUMAN_REQUIRED (other repos); ubw-release-710 review SAME_MODEL (codex unavailable), subtask build-env-nits SAME_MODEL (single verify)
- Commands the gate printed (ubw): `git push -u origin chore/release/s18-release-prep`; `gh pr create --base origin/release/v7 --head chore/release/s18-release-prep --title 'Release prep: Netcode v0.57.1, unity-build-workflows v7.1.0, stale package compatibility docs' --body-file <report.md>`; `gh pr checks <pr> --watch`

## PR
- URL: https://github.com/Cuvara/unity-build-workflows/pull/424
- Title: Release prep: Netcode v0.57.1, unity-build-workflows v7.1.0, stale package compatibility docs
- Base: release/v7   Head: chore/release/s18-release-prep

## CI
Command: `gh pr checks <pr> --watch`. `ci.yml` has no pull_request trigger for `release/v7`, so the Toolkit CI run is started with `gh workflow run ci.yml --ref chore/release/s18-release-prep`.
| Check | State | Link |
|---|---|---|
| Shell syntax | pass | https://github.com/Cuvara/unity-build-workflows/actions/runs/51737989973/job/159942042894 |
| Pipeline invariants | pass (74 passed, 0 violated) | https://github.com/Cuvara/unity-build-workflows/actions/runs/51737989973/job/159942043279 |
| Workflow lint | pass | https://github.com/Cuvara/unity-build-workflows/actions/runs/51737989973/job/159942043297 |
| Python tests | pass (2750 passed, 5 skipped, 4 warnings in 261.30s) | https://github.com/Cuvara/unity-build-workflows/actions/runs/51737989973/job/159942043450 |
| CI Report | pass | https://github.com/Cuvara/unity-build-workflows/actions/runs/51737989973/job/159944218709 |
| Auto-merge develop to main | skipped (not develop) | https://github.com/Cuvara/unity-build-workflows/actions/runs/51737989973/job/159944220617 |

Run: https://github.com/Cuvara/unity-build-workflows/actions/runs/51737989973 (workflow_dispatch, head e6c89bd64eb9a13e1097f95a00efa40a10d6a396, conclusion success). `gh pr checks 424` reports no checks, because the PR into release/v7 triggers no workflow. The commit after e6c89bd only fills this report's PR and CI fields.

Final state: green

## Cost
- Sessions: 6 (ubw-release-710 task lead, implementer build-env-nits, reviewer, task QA, integration QA, integrator)
- Models: lead claude-opus-5-5 medium; implement claude-sonnet-5-5 high; review claude-opus-5-5 high; qa claude-sonnet-5-5 high; integrator claude-opus-5-5 medium (codex unavailable for every step)
- Tokens: not recorded

VERDICT: PASS
