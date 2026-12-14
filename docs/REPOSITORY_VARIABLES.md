# Repository Variables — Configuration Guide

GitHub Repository Variables let you customize Unity version/build settings,
which platforms are built, whether tests run, addressables pre-building,
runner selection, caching, and artifact retention — per branch flow — without
editing workflow files. Variables are grouped by concern (`UNITY_*`,
`BUILD_*`, `TEST_*`, `ADDRESSABLES_*`, `RUNNER_*`, `CACHE_*`, `ARTIFACT_*`).

> **Variables vs Secrets:** Variables are for non-sensitive configuration
> (platform lists, versions, boolean flags). Secrets are for sensitive values
> like `UNITY_LICENSE`, `UNITY_EMAIL`, `UNITY_PASSWORD`, keystore passwords,
> and Apple signing credentials. Config is always resolved server-side inside
> the workflow — never put secrets in variables. See
> [BRANCH_FLOW_CONTRACT.md](BRANCH_FLOW_CONTRACT.md) for how the resolver
> consumes these variables and what it outputs to downstream jobs.

## How to configure

1. Go to your repository on GitHub
2. Navigate to **Settings → Secrets and variables → Actions → Variables**
3. Click **New repository variable**
4. Enter the variable name and value
5. Click **Add variable**

Variables take effect on the next workflow run — no code changes needed.

## Configuration priority

Every setting is resolved by `scripts/common/resolve_build_flow.sh` using the
same layered priority, highest first:

1. **`workflow_dispatch` input** — an explicit value chosen when manually
   running the workflow (e.g. the `clean-build` dispatch input). Only present
   for manual runs; skipped entirely for `push`/`pull_request` events.
2. **New repo variable** — the grouped variable documented below (e.g.
   `BUILD_DEVELOP_PLATFORMS`), if set to a non-empty value.
3. **Legacy repo variable** — the old, ungrouped variable name (e.g.
   `DEVELOP_BUILD_PLATFORMS`), if set to a non-empty value. Used only when the
   new variable is unset, so existing repos keep working unchanged. The
   resolver logs a deprecation note naming the new variable to migrate to.
4. **`ProjectVersion.txt`** — Unity editor version only, and its single source
   of truth. The version is read directly from
   `ProjectSettings/ProjectVersion.txt`. A `UNITY_VERSION` variable (or the
   `unity-version` dispatch input) may pin it, but is validated against this
   file and cannot override it — a mismatch fails the build.
5. **Toolkit default** — the hardcoded fallback baked into the resolver,
   documented in the "Default" column of each table below.

For `push`/`pull_request` events (no dispatch layer), priority is simply
**New variable → Legacy variable → (ProjectVersion.txt for Unity version) →
Toolkit default**. The resolver never *requires* a new variable to be set —
an unconfigured repo behaves exactly as it did before this refactor.

### Per-environment values

Any variable below can also be set in a GitHub Environment (`development`,
`staging`, `production`); for a run that targets that environment it overrides
the repository value of the same name. The per-branch families have a single
generic name meant for this, which wins over them:

| Generic name (set per environment) | Replaces |
|---|---|
| `BUILD_PLATFORMS` | `BUILD_DEVELOP_PLATFORMS`, `BUILD_STAGING_PLATFORMS`, `BUILD_RELEASE_PLATFORMS` |
| `TEST_ENABLED` | `TEST_DEVELOP_ENABLED`, `TEST_STAGING_ENABLED`, `TEST_RELEASE_ENABLED` |
| `ADDRESSABLES_ENABLED` | `ADDRESSABLES_DEVELOP_ENABLED`, `ADDRESSABLES_STAGING_ENABLED`, `ADDRESSABLES_RELEASE_ENABLED` |
| `UNITY_DEFINE_SYMBOLS` | `UNITY_DEVELOP_DEFINE_SYMBOLS`, `UNITY_STAGING_DEFINE_SYMBOLS`, `UNITY_RELEASE_DEFINE_SYMBOLS` |

Pull requests have no environment and see repository values only; a few
variables are read before the environment is known and stay repository-only.
Details, setup commands and migration: [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md).

## UNITY

| Variable | Default | Applies to | Notes |
|---|---|---|---|
| `UNITY_VERSION` | *(read from `ProjectVersion.txt`)* | all flows | **Validated pin**, not an override. If set, it must equal the editor version in `ProjectSettings/ProjectVersion.txt` — a mismatch fails the build. `ProjectVersion.txt` stays the source of truth (a different value would select a Unity image that can't open the project). The detected version is printed in the Resolve Config report. |
| `UNITY_BUILD_METHOD` | *(empty = game-ci default)* | all flows | Override the Unity build method invoked by game-ci (docker lane, non-Addressables). |
| `UNITY_EDITOR_ROOT_WINDOWS` | *(empty = runner configuration)* | self-hosted Windows runners (`build-engine=local`) | Where the Unity editors are, e.g. `D:\GameDev\UnityEditor`: either one editor folder (`<folder>\Editor\Unity.exe`) or a Hub-style root (`<root>\<version>\Editor\Unity.exe`). Read by Unity preflight, only on Windows runners. See [UNITY_PREFLIGHT.md](UNITY_PREFLIGHT.md#in-ci-self-hosted-native-lanes). |
| `UNITY_EDITOR_ROOT_MACOS` | *(empty = runner configuration)* | self-hosted macOS runners (`build-engine=local`) | Same, for macOS: `<folder>/Unity.app`, or `<root>/<version>/Unity.app`. |
| `UNITY_DEFINE_SYMBOLS` | *(empty)* | push/PR on every branch; dispatch when the `define-symbols` field is empty | Generic name, meant to be set **per environment**; wins over the three per-branch names below. See [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md). |
| `UNITY_BUILD_PROFILES` | *(empty = project Player Settings)* | all flows when the `build-profiles` input is empty | Comma-separated `Platform=Profile` pairs. Set per environment to choose committed Unity 6 profiles; an explicit input wins. Requires the toolkit's PlayerBuilder on a supported lane. See [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md#unity-build-profiles). |
| `UNITY_DEVELOP_DEFINE_SYMBOLS` | *(empty)* | `push/PR → develop` | Legacy: `DEVELOP_DEFINE_SYMBOLS`. |
| `UNITY_STAGING_DEFINE_SYMBOLS` | *(empty)* | `push/PR → staging` | Legacy: `STAGING_DEFINE_SYMBOLS`. |
| `UNITY_RELEASE_DEFINE_SYMBOLS` | *(empty)* | `push/PR → release-*` | Legacy: `RELEASE_DEFINE_SYMBOLS`. |

> **To change the Unity editor version:** edit `ProjectSettings/ProjectVersion.txt` (the SSOT). Keep `UNITY_VERSION` in sync (or unset) — it only *confirms* the version, it cannot change it.
>
> **Not a repository variable:** **project path** is set once by the calling entry workflow (`project-path` input of `unity-pipeline.yml`, default `'.'`), not per-run configuration. There is no `UNITY_PROJECT_PATH` variable.

Define-symbols variables are **additive** — the listed symbols are merged
into every platform group at build time; existing project symbols (e.g.
`ODIN_INSPECTOR`, `DOTWEEN`) are preserved and duplicates de-duplicated.
Format: `';'` or `','` separated (whitespace trimmed), e.g.
`STAGING;PROFILER_ENABLED`. Manual `workflow_dispatch` runs ignore these
variables (they are branch-scoped) — pass the `define-symbols` dispatch input
instead.

```
UNITY_DEVELOP_DEFINE_SYMBOLS=DEVELOPMENT_BUILD;VERBOSE_LOGGING
UNITY_STAGING_DEFINE_SYMBOLS=STAGING;PROFILER_ENABLED
UNITY_RELEASE_DEFINE_SYMBOLS=PRODUCTION;LIVE_BACKEND
```

## BUILD

| Variable | Default | Applies to | Notes |
|---|---|---|---|
| `BUILD_PLATFORMS` | *(unset → per-branch name below)* | push on every branch; dispatch `All` | Generic name, meant to be set **per environment**; wins over the three per-branch names below. Selection, not capability: `BUILD_PLATFORMS_ENABLED` still filters it. See [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md). |
| `BUILD_DEVELOP_PLATFORMS` | `Android,WebGL` | `push → develop` | Legacy: `DEVELOP_BUILD_PLATFORMS`. |
| `BUILD_STAGING_PLATFORMS` | `Android,WebGL,Linux64,LinuxServer,Windows64` | `push → staging` | Legacy: `STAGING_BUILD_PLATFORMS`. |
| `BUILD_RELEASE_PLATFORMS` | `Android,WebGL,Linux64,LinuxServer,Windows64` | `push → release-*` | Legacy: `RELEASE_BUILD_PLATFORMS`. |
| `BUILD_TIMEOUT_MINUTES` | `120` | all build jobs | Positive integer; per-job timeout in minutes. |
| `BUILD_CLEAN` | `false` | all build jobs | See [BUILD_CLEAN](#build_clean-clean-vs-incremental-builds) below. |
| `BUILD_NUMBER_OFFSET_RELEASE` | *(unset → `BUILD_NUMBER_OFFSET`)* | release builds | Non-negative integer added to `github.run_number` for the store-facing build number (Android `versionCode`, iOS `CFBundleVersion`). Set once to the highest build number the store already has. See [VERSIONING.md](VERSIONING.md). |
| `BUILD_NUMBER_OFFSET_DEVELOPMENT` | *(unset → `BUILD_NUMBER_OFFSET`)* | development builds | Same for development builds; e.g. `100000` keeps them in their own range above releases. See [VERSIONING.md](VERSIONING.md#why-two-offsets). |
| `BUILD_NUMBER_OFFSET` | `0` | all builds | Shared fallback for both offsets above (the original variable). |
| `BUILD_IOS_SIGN_DEVELOPMENT` | `false` | iOS development builds | `true` = a development iOS build is also signed and exported as an IPA (next to the Xcode project), with the export method the `development` environment's provisioning profile allows (Ad Hoc or Development). With `BUILD_DELIVERY=firebase` testers get an install link. Needs the iOS signing secrets in that environment. See [IOS_SIGNING.md](IOS_SIGNING.md#signed-development-builds). |
| `BUILD_ENVIRONMENT_SECRETS` | `true` | platform build jobs | The build job declares the GitHub Environment matching the build environment (`development` \| `staging` \| `production`), so **environment-scoped secrets override repository secrets of the same name** — signing keys per environment. Applies to push and manual dispatch, never to PRs; each build creates a deployment and passes that environment's protection rules. `false` = no environment, repository secrets only. See [GITHUB_ENVIRONMENTS.md § Environment-scoped build secrets](GITHUB_ENVIRONMENTS.md#environment-scoped-build-secrets). |

Platform lists are comma-separated and case-sensitive. **Allowed platform
names:** `Android`, `WebGL`, `Linux64`, `LinuxServer`, `Windows64`, `iOS`.

> **iOS note:** iOS in a platform variable is silently ignored for branch
> flows because iOS requires a self-hosted macOS runner. Use
> `workflow_dispatch` with `platform=iOS` for iOS builds — see
> [Known limitations](#known-limitations).

```
BUILD_DEVELOP_PLATFORMS=Android,WebGL
BUILD_STAGING_PLATFORMS=Android,WebGL,Linux64,LinuxServer,Windows64
BUILD_RELEASE_PLATFORMS=Android,WebGL,Linux64,LinuxServer,Windows64
BUILD_TIMEOUT_MINUTES=120
BUILD_CLEAN=false
```

### BUILD_CLEAN: clean vs incremental builds

- **`true` (clean):** forces a clean build — no stale artifacts carried over.
  The Library cache is cleared only when the selected runner mode requires it
  to guarantee a clean state. Use this when you need certainty over speed.
- **`false` (incremental, default):** reuses the Library/Gradle/NuGet caches
  from the previous run for faster builds. On a self-hosted runner the project's
  own `Library/` stays in the workspace between runs: the build and test jobs
  check out with `clean: false` and reset the tree with
  `scripts/common/clean_workspace.sh`, which removes every other untracked file
  but keeps `<project>/Library/`. `true` removes it too. How to use it, and
  what it saves: [INCREMENTAL_BUILDS.md](INCREMENTAL_BUILDS.md).

Manual runs can override the variable with the `Clean Build` `workflow_dispatch`
input, which accepts `auto | true | false`:

- `auto` — use the `BUILD_CLEAN` variable (or its default if unset).
- `true` / `false` — force the value for this run only, ignoring the variable.

Priority: **`workflow_dispatch` input → `BUILD_CLEAN` variable → default
(`false`)**. The resolver emits both `clean-build` (`true`/`false`) and
`clean-build-source` (`workflow_dispatch` | `variable` | `default`).

**Recommended defaults:** leave `develop`, `staging`, and `release` all
incremental (`false`). Only force `true` (via the variable or the dispatch
input) when:

- the Library cache is suspected corrupted,
- stale build outputs are suspected,
- you just upgraded the Unity version,
- you changed scripting backend (Mono/IL2CPP) or a build pipeline setting, or
- you're debugging CI caching behavior.

**Performance impact:** clean builds skip the Library/Gradle/Addressables
caches and re-import/re-compile everything, which is significantly slower
(often several times longer) than an incremental build. Reserve `true` for
the cases above rather than as a default.

## TEST

| Variable | Default | Applies to | Notes |
|---|---|---|---|
| `TEST_ENABLED` | *(unset → per-branch name below)* | push/PR on every branch | Generic name, meant to be set **per environment**; wins over the three per-branch names below. Not used by a dispatch (the `run-tests` checkbox decides). See [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md). |
| `TEST_DEVELOP_ENABLED` | `true` | `push/PR → develop` | Legacy: `DEVELOP_RUN_TESTS`. |
| `TEST_STAGING_ENABLED` | `true` | `push/PR → staging` | Legacy: `STAGING_RUN_TESTS`. |
| `TEST_RELEASE_ENABLED` | `true` | `push/PR → release-*` | Legacy: `RELEASE_RUN_TESTS`. |
| `TEST_EDITMODE_ENABLED` | `true` | all test runs | Toggles EditMode suite. |
| `TEST_PLAYMODE_ENABLED` | `true` | all test runs | Toggles PlayMode suite. |
| `TEST_FAIL_FAST` | `false` | all test runs | Stop on first failure instead of running the full suite. |

Values must be exactly `true` or `false`; anything else fails the workflow.

`test-mode` is derived from the EditMode/PlayMode toggles: both enabled →
`All`, EditMode only → `EditMode`, PlayMode only → `PlayMode`, neither →
`None`. If the branch's `TEST_*_ENABLED` resolves to `false`, `test-mode` is
forced to `None` regardless of the EditMode/PlayMode toggles.

```
TEST_DEVELOP_ENABLED=true
TEST_STAGING_ENABLED=true
TEST_RELEASE_ENABLED=true
TEST_EDITMODE_ENABLED=true
TEST_PLAYMODE_ENABLED=true
TEST_FAIL_FAST=false
```

## ADDRESSABLES

| Variable | Default | Applies to | Notes |
|---|---|---|---|
| `ADDRESSABLES_ENABLED` | *(unset → per-branch name below)* | push/PR on every branch | Generic name, meant to be set **per environment**; wins over the three per-branch names below. Not used by a dispatch (the `build-addressables` checkbox decides). See [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md). |
| `ADDRESSABLES_DEVELOP_ENABLED` | `false` | `push/PR → develop` | Legacy: `DEVELOP_BUILD_ADDRESSABLES`. |
| `ADDRESSABLES_STAGING_ENABLED` | `false` | `push/PR → staging` | Legacy: `STAGING_BUILD_ADDRESSABLES`. |
| `ADDRESSABLES_RELEASE_ENABLED` | `true` | `push/PR → release-*` | Legacy: `RELEASE_BUILD_ADDRESSABLES`. |

Values must be exactly `true` or `false`. Resolver output: `build-addressables`.

```
ADDRESSABLES_DEVELOP_ENABLED=false
ADDRESSABLES_STAGING_ENABLED=false
ADDRESSABLES_RELEASE_ENABLED=true
```

## REMOTE CONTENT

Read by `publish-content.yml` callers and the content templates, not by the resolver. See [REMOTE_CONTENT.md](REMOTE_CONTENT.md).

| Name | Kind | Notes |
|---|---|---|
| `CONTENT_TARGETS` | variable | JSON list of storages (`r2`, `ccd`, `s3`) with their public URLs and priority. |
| `HUB_CONTENT_REGISTER_URL` | variable | Optional hub endpoint that registers each published build. |
| `CONTENT_STORAGE_CREDENTIALS` | secret | JSON keyed by storage id with that storage's keys. |
| `HUB_TOKEN` | secret | Optional bearer token for the hub endpoint. |

## RUNNER

The toolkit separates **where** a job runs (`RUNNER_TYPE` + `RUNNER_LABELS`)
from **how** Unity builds (`BUILD_ENGINE`). The two are independent settings —
pick a runner type and a build engine separately, and the resolver combines
them into an *execution strategy*. See
[RUNNER_AND_BUILD_ENGINE.md](RUNNER_AND_BUILD_ENGINE.md) for the full
architecture, diagrams, and licensing guidance per mode.

| Variable | Allowed values | Default | Applies to | Notes |
|---|---|---|---|---|
| `RUNNER_TYPE` | `github-hosted`, `self-hosted` | `github-hosted` | all flows | WHERE the job runs. |
| `BUILD_ENGINE` | `docker`, `local` | `docker` | all flows | HOW Unity builds. |
| `RUNNER_LABELS` | comma-separated labels | *(derived, see below)* | all flows | `runs-on` labels for the job. |

`RUNNER_LABELS` is **the switch that names a machine**. When it is unset (or
set to `none`, `off` or `disabled`) and none of the per-OS labels below is set
either, no self-hosted machine has been named, so the run falls back to
`github-hosted` + `docker` + `ubuntu-latest`. This happens even if
`RUNNER_TYPE=self-hosted` or `BUILD_ENGINE=local` is set, and a warning says so.
GitHub queues a job whose labels match no runner indefinitely rather than failing
it, so a build on GitHub's runners is the better default. `none` exists because
GitHub rejects an empty variable value (`422 Variable value cannot be empty`).

When a machine *is* named, an unset `RUNNER_LABELS` defaults to:

- `RUNNER_TYPE=github-hosted` → `ubuntu-latest`
- `RUNNER_TYPE=self-hosted` → `RUNNER_LINUX_LABEL`, else `self-hosted,linux`

(Before 5.2.0 the self-hosted default was `self-hosted,windows` for every
project. Its only remnant is the legacy `RUNNER_DEFAULT_MODE=self-hosted-windows`
mapping below.)

```
RUNNER_TYPE=github-hosted
BUILD_ENGINE=docker
RUNNER_LABELS=ubuntu-latest
```

### Resolution priority

Each of the three settings above is resolved independently, in this order:

1. `workflow_dispatch` input (`runner-type` / `build-engine` / `runner-labels`)
2. Repository variable (`RUNNER_TYPE` / `BUILD_ENGINE` / `RUNNER_LABELS`)
3. Legacy `RUNNER_DEFAULT_MODE` mapping (see migration table below). It is
   consulted only when **neither** `RUNNER_TYPE` nor `BUILD_ENGINE` is set by
   step 1 or 2, and it then decides both of them. An explicit `RUNNER_LABELS`
   still overrides the labels it would imply.
4. Toolkit default (`github-hosted` / `docker` / derived labels)

A **runner policy** (`RUNNER_POLICY` / `RUNNER_POLICY_FILE`, below) takes over
routing for the jobs it covers. It is consulted after a non-empty `runner-labels`
dispatch input, which pins every job, and before steps 2–4. See
[MULTI_RUNNER_SCHEDULING.md](MULTI_RUNNER_SCHEDULING.md#14-configuration-reference).

### Supported combinations

| RUNNER_TYPE | BUILD_ENGINE | Execution strategy | Build step |
|---|---|---|---|
| `github-hosted` | `docker` | `github-docker` | GameCI Docker image |
| `self-hosted` | `local` | `selfhosted-local` | Local `Unity.exe` / `.app` |
| `self-hosted` | `docker` | `selfhosted-docker` | GameCI Docker image via Docker Desktop |

**Invalid:** `RUNNER_TYPE=github-hosted` + `BUILD_ENGINE=local` fails fast in
Resolve Config — GitHub-hosted runners have no local Unity install. Use
`BUILD_ENGINE=docker` or switch to `RUNNER_TYPE=self-hosted`.

### RUNNER_LABELS normalization

`RUNNER_LABELS` is comma-split, each entry trimmed, empty entries dropped, and
duplicates removed (order preserved). The workflow fails if zero labels remain
after normalization. Examples:

```
RUNNER_LABELS=self-hosted,windows
RUNNER_LABELS=self-hosted,windows,unity
RUNNER_LABELS=self-hosted,windows,gpu
RUNNER_LABELS=self-hosted,macOS
RUNNER_LABELS=ubuntu-latest
```

### Legacy: `RUNNER_DEFAULT_MODE`

`RUNNER_DEFAULT_MODE` (legacy: `DEFAULT_RUNNER_MODE`) still works when
`RUNNER_TYPE`/`BUILD_ENGINE` are unset. It is mapped as follows, with a
deprecation warning logged pointing at the new variables:

| Legacy `RUNNER_DEFAULT_MODE` | Maps to |
|---|---|
| `docker` | `RUNNER_TYPE=github-hosted`, `BUILD_ENGINE=docker` |
| `auto` | `RUNNER_TYPE=github-hosted`, `BUILD_ENGINE=docker` |
| `self-hosted-windows` | `RUNNER_TYPE=self-hosted`, `BUILD_ENGINE=local` (labels default `self-hosted,windows`) |
| `self-hosted-macos` | `RUNNER_TYPE=self-hosted`, `BUILD_ENGINE=local` (labels default `self-hosted,macOS`) |

Explicit `RUNNER_TYPE`/`BUILD_ENGINE`/`RUNNER_LABELS` (repo variable or
`workflow_dispatch`) always win over the legacy mapping. A repo that sets
nothing behaves exactly as before: `github-hosted` + `docker` +
`ubuntu-latest`.

### Per-OS label variables

`RUNNER_WINDOWS_LABEL`, `RUNNER_MACOS_LABEL`, and `RUNNER_LINUX_LABEL` route
each platform of the build matrix to the machine that can build it (since
5.2.0). Labels follow the **executor**, not the target platform's OS:

| | `BUILD_ENGINE=docker` | `BUILD_ENGINE=local` |
|---|---|---|
| Android / WebGL / Linux / Windows64 | `RUNNER_LINUX_LABEL` | Windows64 → `RUNNER_WINDOWS_LABEL`, others → `RUNNER_LINUX_LABEL` |
| iOS | `RUNNER_MACOS_LABEL` | `RUNNER_MACOS_LABEL` |

An explicit `RUNNER_LABELS` overrides all three, for the one-machine-does-everything
setup. Setting any of them counts as naming a machine (see the switch above).

| Variable | Default (`github-hosted`) | Default (`self-hosted`) |
|---|---|---|
| `RUNNER_WINDOWS_LABEL` | `windows-latest` | `self-hosted,windows` |
| `RUNNER_MACOS_LABEL` | `macos-latest` | `self-hosted,macOS` |
| `RUNNER_LINUX_LABEL` | `ubuntu-latest` | `self-hosted,linux` |

### Runner policy (multi-runner scheduling)

Optional. When present it schedules each Unity job individually: self-hosted
runners first, with priority, capability matching, availability and explicit
fallback. When absent, everything above applies unchanged. Full guide:
[MULTI_RUNNER_SCHEDULING.md](MULTI_RUNNER_SCHEDULING.md).

| Name | Kind | Default | Notes |
|---|---|---|---|
| `RUNNER_POLICY` | variable | *(unset)* | The policy as inline JSON. Wins over the file. Must be a repository or organization variable, not environment-scoped. |
| `DISCORD_CONFIG_FILE` | variable | `.github/discord.json` | Path of the per-platform Discord thread config in the repository, relative to its root. Read by `resolve-config`; missing file = no routing. See [DISCORD_NOTIFICATIONS.md § Per-platform threads](DISCORD_NOTIFICATIONS.md#per-platform-threads-unity-pipelineyml). |
| `RUNNER_POLICY_FILE` | variable | `.github/unity-runner-policy.json` | Path of the policy file in the repository, relative to its root. The pipeline reads the default path even when this is unset; the **standalone** workflows apply a policy only when this or `RUNNER_POLICY` is set, so their extra GitHub-hosted resolver job runs only for projects that opted in. |
| `RUNNER_STATUS_TOKEN` | **secret** | *(unset)* | Read-only token for runner online/busy state: repository **Administration: read** (fine-grained) or `repo` (classic); for organization runners and groups, organization **Self-hosted runners: read** or `admin:org`. `GITHUB_TOKEN` cannot read runner status. Without it, scheduling uses declared capabilities with availability `unknown`. Never store it as a variable. |

The `runner-policy` input of `unity-pipeline.yml` (`auto` | `legacy`) ignores the
policy for a run when a caller sets it to `legacy`. On the dispatch forms, a
`runner-labels` value pins every job and bypasses the policy the same way.

## CACHE

All cache toggles default to `true`. Set a variable to `false` to disable
the corresponding cache.

| Variable | Default | Notes |
|---|---|---|
| `CACHE_LIBRARY_ENABLED` | `true` | Caches Unity's `Library/` folder between runs. Uploads/downloads via GitHub Actions cache. Per run, the `cache-library` input of `unity-pipeline.yml` (`auto` \| `true` \| `false`) overrides it; `auto` uses this variable. On a self-hosted runner a multi-GB download can be slower than the import it saves, or time out (`Failed to restore`), so `false` is often the faster choice there. |
| `CACHE_GRADLE_ENABLED` | `true` | Caches Gradle dependencies for Android builds (`BUILD_ENGINE=local` on GitHub-hosted runners only; skipped on the docker lane and on self-hosted runners, whose `~/.gradle` persists). |
| `CACHE_ADDRESSABLES_ENABLED` | `true` | Caches built Addressables content (docker lane only). |
| `CACHE_NUGET_ENABLED` | `true` | Caches NuGet packages (docker lane only). |

```
CACHE_LIBRARY_ENABLED=true
CACHE_GRADLE_ENABLED=true
CACHE_ADDRESSABLES_ENABLED=true
CACHE_NUGET_ENABLED=true
```

> **Self-hosted runners:** The `Library/` folder persists on disk between runs
> at `<runner-work>/<repo>/<repo>/<project-path>/Library/`. Uploading and
> downloading it through GitHub Actions cache adds significant overhead
> (10–20+ minutes per run for large projects) with no benefit — the local
> copy is already warm. **Set `CACHE_LIBRARY_ENABLED=false` when using
> `RUNNER_TYPE=self-hosted`.**
>
> The Gradle cache step is skipped on self-hosted runners whatever
> `CACHE_GRADLE_ENABLED` says (Gradle caches persist in the user's home
> directory); setting it to `false` there only makes that explicit.
> The docker-lane caches (`CACHE_ADDRESSABLES_ENABLED`, `CACHE_NUGET_ENABLED`)
> are only active when `BUILD_ENGINE=docker`.

## ARTIFACT

| Variable | Default | Notes |
|---|---|---|
| `ARTIFACT_RETENTION_DAYS` | per build type | Positive integer. **Unset** the pipeline tiers it: release **90** days, staging 14, development 7 — a release artifact that expires can never be promoted, while a development one is disposable (I-002). Logs and reports always keep 7. Setting this is a decision and overrides every tier. |
| `BUILD_DELIVERY` | `none` | Where a finished build is copied so people can download it: `r2`, `local`, `firebase`, or `none`. A GitHub artifact link 404s for anyone not signed in with repository access. See [BUILD_DELIVERY.md](BUILD_DELIVERY.md) |
| `ARTIFACT_STORAGE` | `github` | Where the build binary is stored: `github` (GitHub Actions artifacts) or `firebase` (Firebase App Distribution only — skips GitHub binary upload to save storage on private repos). When `firebase`, release builds use Fastlane to upload directly to stores, and the template `21-release-ios.yml` promotes the App Store Connect build instead of a GitHub artifact (`binary-source: auto`). Logs/manifests always go to GitHub |
| `R2_BUCKET` · `R2_ACCOUNT_ID` · `R2_PUBLIC_BASE_URL` | — | Cloudflare R2 target, when `BUILD_DELIVERY=r2`. `R2_ACCOUNT_ID` falls back to `CLOUDFLARE_ACCOUNT_ID`. Secrets `R2_ACCESS_KEY_ID` / `R2_SECRET_ACCESS_KEY` carry the credentials |
| `BUILD_PUBLISH_DIR` · `BUILD_PUBLISH_BASE_URL` | — | Directory and public base URL, when `BUILD_DELIVERY=local`. Self-hosted lane only — the file has to be on the machine that serves it |
| `FIREBASE_APP_ID_ANDROID` | — | Firebase App ID for Android builds (e.g. `1:123456789:android:abcdef`). Required when `BUILD_DELIVERY=firebase` |
| `FIREBASE_APP_ID_IOS` | — | Firebase App ID for iOS builds. Required when `BUILD_DELIVERY=firebase` and building iOS |
| `FIREBASE_TESTER_GROUPS` | — | Comma-separated Firebase tester group names (e.g. `internal-testers,qa`). Optional — omit to skip group assignment |
| `ANDROID_PACKAGE_NAME` | — | Android package name (e.g. `com.studio.game`). Required for Fastlane Google Play upload when `ARTIFACT_STORAGE=firebase` |
| `GOOGLE_PLAY_RELEASE_NOTES_LOCALE` | — (no notes) | A language of the app's Play listing (e.g. `en-US`, `vi`). With it, the Google Play upload of a firebase-storage Production build carries release notes from the recent commits; without it, the release goes up without notes |
| `IOS_APP_ID` | — | Apple App ID (numeric). Required for Fastlane TestFlight upload when `ARTIFACT_STORAGE=firebase` |
| `ARTIFACT_COMPRESSION` | `zip` | See [Known limitations](#known-limitations) — only `zip` is supported today. |

### Secrets for delivery and release

| Secret | Required when |
|---|---|
| `DISCORD_WEBHOOK_URL` | Discord notifications enabled |
| `FIREBASE_SERVICE_ACCOUNT_JSON` | `BUILD_DELIVERY=firebase` — Google service account JSON with Firebase App Distribution Admin role |
| `R2_ACCESS_KEY_ID` · `R2_SECRET_ACCESS_KEY` | `BUILD_DELIVERY=r2` |
| `GOOGLE_PLAY_SERVICE_ACCOUNT_JSON` | `ARTIFACT_STORAGE=firebase` + Android release, or Release / Android pipeline |
| `APP_STORE_CONNECT_KEY_ID` · `APP_STORE_CONNECT_ISSUER_ID` · `APP_STORE_CONNECT_PRIVATE_KEY` | `ARTIFACT_STORAGE=firebase` + iOS release, or Release / iOS pipeline. `APP_STORE_CONNECT_ISSUER_ID` only for a team key; leave it unset for an individual key ([IOS_SIGNING.md § Step 3](IOS_SIGNING.md#step-3-create-an-app-store-connect-api-key)) |

```
# Example: Firebase delivery + direct-to-store for a private repo
ARTIFACT_STORAGE=firebase
BUILD_DELIVERY=firebase
FIREBASE_APP_ID_ANDROID=1:123456789:android:abcdef
ANDROID_PACKAGE_NAME=com.studio.game
ARTIFACT_RETENTION_DAYS=30
ARTIFACT_COMPRESSION=zip
```

## Migration guide: legacy → new variables

Legacy (ungrouped) variables **still work** — they are read whenever the
corresponding new variable is unset, so no existing consumer needs to change
anything. New variables take priority when both are set. Migrate at your own
pace; the resolver logs a deprecation note pointing at the new name whenever
it falls back to a legacy variable.

| Legacy variable | New variable |
|---|---|
| `DEVELOP_BUILD_PLATFORMS` | `BUILD_DEVELOP_PLATFORMS` |
| `STAGING_BUILD_PLATFORMS` | `BUILD_STAGING_PLATFORMS` |
| `RELEASE_BUILD_PLATFORMS` | `BUILD_RELEASE_PLATFORMS` |
| `DEVELOP_RUN_TESTS` | `TEST_DEVELOP_ENABLED` |
| `STAGING_RUN_TESTS` | `TEST_STAGING_ENABLED` |
| `RELEASE_RUN_TESTS` | `TEST_RELEASE_ENABLED` |
| `DEVELOP_BUILD_ADDRESSABLES` | `ADDRESSABLES_DEVELOP_ENABLED` |
| `STAGING_BUILD_ADDRESSABLES` | `ADDRESSABLES_STAGING_ENABLED` |
| `RELEASE_BUILD_ADDRESSABLES` | `ADDRESSABLES_RELEASE_ENABLED` |
| `DEFAULT_RUNNER_MODE` | `RUNNER_DEFAULT_MODE` |
| `DEVELOP_DEFINE_SYMBOLS` | `UNITY_DEVELOP_DEFINE_SYMBOLS` |
| `STAGING_DEFINE_SYMBOLS` | `UNITY_STAGING_DEFINE_SYMBOLS` |
| `RELEASE_DEFINE_SYMBOLS` | `UNITY_RELEASE_DEFINE_SYMBOLS` |

Everything in the BUILD_CLEAN and ARTIFACT groups is new — there is no legacy
equivalent, so those simply default until you set them.

### Legacy → new: runner / build engine

| Legacy `RUNNER_DEFAULT_MODE` | New `RUNNER_TYPE` | New `BUILD_ENGINE` | Default `RUNNER_LABELS` |
|---|---|---|---|
| `docker` | `github-hosted` | `docker` | `ubuntu-latest` |
| `auto` | `github-hosted` | `docker` | `ubuntu-latest` |
| `self-hosted-windows` | `self-hosted` | `local` | `self-hosted,windows` |
| `self-hosted-macos` | `self-hosted` | `local` | `self-hosted,macOS` |

`RUNNER_DEFAULT_MODE` still works (deprecation-logged); it is only consulted
when `RUNNER_TYPE`/`BUILD_ENGINE` are unset. See
[RUNNER_AND_BUILD_ENGINE.md](RUNNER_AND_BUILD_ENGINE.md) for the full
runner/build-engine model.

## GitHub configuration examples

**Settings → Secrets and variables → Actions → Variables:**

```
# UNITY

# BUILD
BUILD_DEVELOP_PLATFORMS=Android,WebGL
BUILD_STAGING_PLATFORMS=Android,WebGL,Linux64,LinuxServer,Windows64
BUILD_RELEASE_PLATFORMS=Android,WebGL,Linux64,LinuxServer,Windows64
BUILD_TIMEOUT_MINUTES=120
BUILD_CLEAN=false

# TEST
TEST_DEVELOP_ENABLED=true
TEST_STAGING_ENABLED=true
TEST_RELEASE_ENABLED=true
TEST_EDITMODE_ENABLED=true
TEST_PLAYMODE_ENABLED=true
TEST_FAIL_FAST=false

# ADDRESSABLES
ADDRESSABLES_DEVELOP_ENABLED=false
ADDRESSABLES_STAGING_ENABLED=false
ADDRESSABLES_RELEASE_ENABLED=true

# RUNNER
RUNNER_TYPE=github-hosted
BUILD_ENGINE=docker
RUNNER_LABELS=ubuntu-latest

# CACHE
CACHE_LIBRARY_ENABLED=true
CACHE_GRADLE_ENABLED=true
CACHE_ADDRESSABLES_ENABLED=true
CACHE_NUGET_ENABLED=true

# ARTIFACT
ARTIFACT_RETENTION_DAYS=30
ARTIFACT_COMPRESSION=zip
```

**Settings → Secrets and variables → Actions → Secrets** (never variables):

| Secret | Purpose |
|---|---|
| `UNITY_LICENSE` | Unity license file content (`.ulf`) |
| `UNITY_EMAIL` | Unity account email |
| `UNITY_PASSWORD` | Unity account password |

**Settings → Environments → `development` / `staging` / `production` → Environment secrets**
(one set per environment, under these exact names):

| Secret | Purpose |
|---|---|
| `ANDROID_KEYSTORE_PASS`, `ANDROID_KEY_PASS` | Android signing keystore passwords |
| `IOS_DISTRIBUTION_CERTIFICATE_BASE64`, `IOS_DISTRIBUTION_CERTIFICATE_PASSWORD`, `IOS_PROVISIONING_PROFILE_BASE64` | iOS distribution certificate and provisioning profile |

See [MIGRATING_TO_ENVIRONMENT_SECRETS.md](MIGRATING_TO_ENVIRONMENT_SECRETS.md).

## Best practices

### Unity Personal license

- `UNITY_SERIAL` is not required and should not be used.
- `UNITY_LICENSE` is optional — the activation strategy system handles this.
- **Recommended for Personal/Free:** `RUNNER_TYPE=self-hosted` +
  `BUILD_ENGINE=local`. It reuses your existing Unity Hub activation, needs no
  license secrets, and sidesteps Docker activation issues entirely. Docker
  remains a fully-supported advanced option. See
  [RUNNER_AND_BUILD_ENGINE.md](RUNNER_AND_BUILD_ENGINE.md) and
  [UNITY_PERSONAL_DOCKER_LICENSE.md](UNITY_PERSONAL_DOCKER_LICENSE.md).

### Docker build engine

- Keep `RUNNER_TYPE=github-hosted` + `BUILD_ENGINE=docker` for the default CI
  path — it's the only combination CI itself verifies end-to-end.
- `CACHE_LIBRARY_ENABLED` / `CACHE_GRADLE_ENABLED` matter most here since
  Docker jobs run on ephemeral GitHub-hosted runners with no persistent disk
  between separate machines.
- Leave `BUILD_CLEAN=false` in Docker unless you're troubleshooting — clean
  builds are considerably more expensive on shared runners.

### Self-hosted runner + local build engine

- Set `RUNNER_TYPE=self-hosted`, `BUILD_ENGINE=local`, and set
  `RUNNER_LABELS` (or the per-OS labels) to the label(s) of your provisioned
  runner(s). With no label set, the run falls back to GitHub-hosted + docker.
  With several machines, prefer a runner policy
  ([MULTI_RUNNER_SCHEDULING.md](MULTI_RUNNER_SCHEDULING.md)).
- **Disable caches that are already local:** set `CACHE_LIBRARY_ENABLED=false`
  and `CACHE_GRADLE_ENABLED=false`. The `Library/` and Gradle caches persist
  on the runner's disk — uploading them to GitHub Actions cache wastes
  10–20+ minutes per run on large projects. See [CACHE](#cache).
- Required for IL2CPP Windows64 builds (the Docker lane only supports Mono
  scripting backend for Windows64).
- See [RUNNER_AND_BUILD_ENGINE.md](RUNNER_AND_BUILD_ENGINE.md) for the
  architecture and [SELF_HOSTED_WINDOWS_RUNNER.md](SELF_HOSTED_WINDOWS_RUNNER.md)
  for provisioning steps.

## Known limitations

- **`ARTIFACT_COMPRESSION`** only supports `zip` today (maps directly to
  `actions/upload-artifact`'s zip packaging). Other formats are not
  implemented; setting anything else fails validation.
- **`RUNNER_TYPE=self-hosted`** requires you to provision and register the
  runner(s) yourself. CI for this toolkit only verifies `github-hosted` +
  `docker` end-to-end at runtime; `self-hosted` + `docker` is verified at the
  Resolve Config level only (needs Docker Desktop on the host). See
  [RUNNER_AND_BUILD_ENGINE.md](RUNNER_AND_BUILD_ENGINE.md#known-limitations).
- **`RUNNER_TYPE=github-hosted` + `BUILD_ENGINE=local` is invalid** — fails
  fast at Resolve Config since GitHub-hosted runners have no local Unity
  install.
- **iOS is manual-dispatch only** — iOS in any `BUILD_*_PLATFORMS` variable
  is silently ignored for automatic branch flows; there is no automatic path
  to a macOS runner. Trigger iOS via `workflow_dispatch` with `platform=iOS`
  (self-hosted macOS runner, `BUILD_ENGINE=local`, forced regardless of the
  resolved runner/engine settings).
- **`RUNNER_LABELS` / `RUNNER_*_LABEL` customization** is best-effort: the
  toolkit passes the labels through to the job's `runs-on`, but it cannot
  validate that a runner with those labels is actually online or configured
  correctly.

## Validation summary

- Platform names: case-sensitive, one of `Android`, `WebGL`, `Linux64`,
  `LinuxServer`, `Windows64`, `iOS`.
- `RUNNER_TYPE`: one of `github-hosted`, `self-hosted`.
- `BUILD_ENGINE`: one of `docker`, `local`.
- `RUNNER_LABELS`: comma-separated, trimmed, deduplicated; fails if empty
  after normalization.
- Legacy `RUNNER_DEFAULT_MODE`: one of `docker`, `self-hosted-windows`,
  `self-hosted-macos`, `auto` (only consulted when the new variables are
  unset).
- Booleans (`*_ENABLED`, `TEST_FAIL_FAST`, `BUILD_CLEAN` when not `auto`):
  exactly `true` or `false`.
- `BUILD_TIMEOUT_MINUTES` / `ARTIFACT_RETENTION_DAYS`: positive integers.
- `ARTIFACT_COMPRESSION`: `zip` only.
- Invalid values fail the workflow fast with a clear error message; whitespace
  around CSV platform entries is trimmed automatically.

See [BRANCH_FLOW_CONTRACT.md](BRANCH_FLOW_CONTRACT.md) for the full resolver
input/output contract and per-flow behavior.
