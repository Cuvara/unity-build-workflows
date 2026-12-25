PASS: https://github.com/Cuvara/unity-build-workflows/pull/425 (into release/v7), CI green (Toolkit CI run 51753626132, event pull_request on ca69a7c: Python tests 2750 passed, 5 skipped, 0 failed); develop forward-port https://github.com/Cuvara/unity-build-workflows/pull/426, CI green (run 51753726073: 2532 passed, 5 skipped, 0 failed)

# Run report - s20-pins-ci-hardening / ubw (integration)

Candidate SHA: 0f23830b274fd1710a7a558453078bd8d3bf4674   (`git rev-parse HEAD` in the QA tree: 0f23830b274fd1710a7a558453078bd8d3bf4674 - equal)
QA agent: claude   Implementers: ubw-ci-release-branches: claude
Tree: C:/Workspaces/UnityIndie/ubw-s20-pins-ci-hardening (branch chore/mvp/s20-pins-ci-hardening, based on origin/release/v7 = 67d3a59 v7.5.0)

Change: 2ae30e0 `fix(workflows): run Toolkit CI on release/** branches` (+ merge 0f23830).
`.github/workflows/ci.yml` (+2/-2) and `CHANGELOG.md` (+7).

## Acceptance criteria
| Task | Criterion | State | Evidence |
|---|---|---|---|
| ubw-ci-release-branches | PRs into release/** get CI | PASS | `.github/workflows/ci.yml:8-10`: push and pull_request `branches` include `'release/**'`. PyYAML parse: pull_request branches = `['main', 'develop', 'staging', 'release-*', 'release/**']`; glob match `release/v7` = True. CHANGELOG `[Unreleased]` / Fixed entry present. Live: PR #425 into release/v7 got Toolkit CI automatically (run 51753626132, event `pull_request`, no workflow_dispatch). |

## Checks
ubw is not a run-checks.py registry repo (`run-checks: --repo <server|client|netcode|unitydots|uitoolkit|unityvfx|authoring> required`); the repo's two CI gates ran directly.
| Tier | Check | State | Evidence |
|---|---|---|---|
| fast | `bash -n` over `scripts/` + `docker/` `*.sh` (CI gate) | PASS | 36 files, 0 failed |
| fast | repo pytest (local Windows, `PYTHONUTF8=1`) | PASS with FAIL_AT_BASE | `cd tests && python -m pytest -q`: 2639 passed, 21 failed, 95 skipped in 880.99s |
| external | ci.yml runs on the PR itself | PASS | run 51753626132, event pull_request, success; Python tests 2750 passed, 5 skipped |

## Regressions
- Full repo suite ran (all `tests/`): 2639 passed, 21 failed, 95 skipped.
- Without `PYTHONUTF8=1`: 2492 passed, 80 failed, 88 errors (`UnicodeDecodeError`, Windows cp1252 locale; CI is Linux UTF-8).

Failing at base: the same 21 Windows-host failures (exec bit, `--user uid:gid`, no local Docker daemon,
fake-docker script execution, macOS/Windows editor discovery, iOS path tests, runner-policy step, Unity
version config fallback). The s18-release-prep run recorded the identical count at base 5982fbd
(2639 passed, 21 failed). No failing test file references `ci.yml` or `CHANGELOG`; no test in `tests/`
reads `workflows/ci.yml`. Base 67d3a59 Linux Toolkit CI: run 51739059782 = success.
Fixed: none

## Edge and failure cases
- Nested branch `release/v7/x` - glob check - matches `release/**`.
- Legacy `release-*` lines - glob check `release-v7.5` - still match.
- Workflow contract - `test_workflow_contract.py` in the full run - passed.

## NOT_RUN
- none locally; the PR CI run is recorded below.

## Findings
- none

## Gate
Command: `factory-pipeline.py gate s20-pins-ci-hardening.plan.json`   Result: NOT READY (plan-wide)
- Blockers: none for ubw. Other repos, own PRs:
  - client: integration branch chore/mvp/s20-pins-ci-hardening does not exist
  - netcode: integration tree has uncommitted changes
  - netcode: fast checks not PASS on the integrated tree: check-metas STALE
- Run lead decision (notes/per-repo-pr.md): blockers naming another repo do not block this repo's PR.
- Commands the gate printed: not printed - gate NOT READY plan-wide; push and PR commands built from the plan (deliver: pr, base release/v7).

## PR
- URL: https://github.com/Cuvara/unity-build-workflows/pull/425
- Title: fix(workflows): run Toolkit CI on release/** branches
- Base: release/v7   Head: chore/mvp/s20-pins-ci-hardening
- Second PR into develop (notes/ubw-develop.md): https://github.com/Cuvara/unity-build-workflows/pull/426, head chore/mvp/s20-pins-ci-hardening-develop = 22cdcbd, `cherry-pick -x` of 2ae30e0 onto origin/develop bd8c8f7. ci.yml applied cleanly; CHANGELOG conflict resolved by adding the entry to develop's existing `[Unreleased] / Fixed` section.

## CI
Command: `gh pr checks 425 --watch` (release/v7, run 51753626132 on ca69a7c)
| Check | State | Link |
|---|---|---|
| Python tests | pass (4m12s; 2750 passed, 5 skipped, 0 failed) | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753626132/job/159992026956 |
| Shell syntax | pass | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753626132/job/159992027036 |
| Workflow lint | pass | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753626132/job/159992027060 |
| Pipeline invariants | pass | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753626132/job/159992026807 |
| CI Report | pass | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753626132/job/159993834511 |
| Auto-merge develop → main | skipped (not a develop push) | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753626132/job/159993838343 |

Command: `gh pr checks 426 --watch` (develop, run 51753726073 on 22cdcbd)
| Check | State | Link |
|---|---|---|
| Python tests | pass (4m9s; 2532 passed, 5 skipped, 0 failed) | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753726073/job/159992339414 |
| Shell syntax | pass | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753726073/job/159992339380 |
| Workflow lint | pass | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753726073/job/159992339382 |
| Pipeline invariants | pass | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753726073/job/159992339003 |
| CI Report | pass | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753726073/job/159994122101 |
| Auto-merge develop → main | skipped (not a develop push) | https://github.com/Cuvara/unity-build-workflows/actions/runs/51753726073/job/159994124888 |

Final state: green on both PRs. Neither PR is merged; the run lead merges.

## Cost
- Sessions: 4 (task lead + implementer ci-release-triggers, review, task QA, integrator)
- Models: claude-opus-5-5 for every step (Codex off)
- Tokens: not recorded

VERDICT: PASS
