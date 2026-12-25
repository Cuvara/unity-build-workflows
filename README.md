# unity-build-workflows

Docker-mandatory reusable GitHub Actions workflows for building, testing, and releasing Unity projects. All Unity operations run inside pinned, versioned Docker containers — the CI runner never executes Unity directly.

---

## What This Repository Is

`unity-build-workflows` is a CI/CD platform toolkit. Unity project repositories call its reusable workflows as consumers. This repository manages:

- Docker image definitions for Unity build environments
- Container entrypoints that invoke Unity in batch mode
- Reusable GitHub Actions workflows for build orchestration
- Build configuration schemas and validation
- Image security scanning and SBOM generation

**Docker is mandatory.** There is no native Unity execution fallback (iOS uses a macOS runner with Xcode — not Docker).

**As a consumer, you own:**
- Your Unity project
- A `BuildConfig/` directory
- A small caller workflow
- GitHub secrets

**You copy nothing from this toolkit.** Your workflow calls `uses: <WORKFLOW_OWNER>/unity-build-workflows/...` and everything else is managed here.

---

## Architecture

```
Your Project Repo (templates/consumer-*.yml)
  01-ci / 10-build-development / 11-build-release
       │ uses: <WORKFLOW_OWNER>/unity-build-workflows/.github/workflows/unity-pipeline.yml@v6
       ▼
  unity-pipeline.yml            stages 01–08: resolve, validate, test, build matrix, report, Discord
       │ one job per platform
       ▼
  reusable-build-platform.yml   the one executor: Docker lane or a self-hosted
                                Windows/macOS lane (scripts/build/run_unity_player.sh),
                                then deliver-build (Firebase / R2 / stores)

  20…24-release-<platform>
       │ uses: …/pipeline-<platform>-release.yml@v6
       ▼
  pipeline-*-release.yml        promote a Build / Release artifact: verify identity,
                                validate, publish phase by phase (builds nothing)
```

The older `unity-build.yml` family was removed in 7.0.0 — see
[docs/MIGRATION_V7.md](docs/MIGRATION_V7.md).

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the complete layer diagram, and
[docs/PIPELINE_ARCHITECTURE.md](docs/PIPELINE_ARCHITECTURE.md) for the pipeline stage graph.

---

## Supported Platforms

> See [docs/PLATFORM_MATRIX.md](docs/PLATFORM_MATRIX.md) for the canonical platform support matrix (maintained by the platform architect).

| Platform | Executor | Runner OS | Status |
|---|---|---|---|
| Android | `docker-unity` | ubuntu-latest | **Supported** |
| WebGL | `docker-unity` | ubuntu-latest | **Supported** |
| Linux Standalone | `docker-unity` | ubuntu-latest | **Supported** |
| Linux Dedicated Server | `docker-unity` | ubuntu-latest | **Supported** |
| **iOS** | `macos-unity-xcode` | macos-13 | **Supported** (native macOS + Xcode lane) |
| Windows | — | — | **Unsupported** — see [docs/PLATFORM_LIMITATIONS.md](docs/PLATFORM_LIMITATIONS.md) |

Unsupported targets fail with an actionable error message. The repository never silently falls back to native Unity execution.

---

## Consumer Quickstart

Copy the numbered entry workflows from `templates/` — see
[Use in Another Project (Quick Start)](#use-in-another-project-quick-start) below —
and follow [docs/CONSUMER_SETUP.md](docs/CONSUMER_SETUP.md) for secrets, repository
variables and runners. Coming from the `unity-build.yml` workflows removed in 7.0.0:
[docs/MIGRATION_V7.md](docs/MIGRATION_V7.md).

---

## Local Build Commands

Local Android/WebGL/Linux builds also use Docker:

```bash
# Android build
python3 scripts/docker/run_unity_container.py \
  --project-path . \
  --unity-version 6000.0.26f1 \
  --target-platform Android \
  --environment development \
  --build-config-path BuildConfig

# EditMode tests
python3 scripts/docker/run_unity_container.py \
  --project-path . \
  --unity-version 6000.0.26f1 \
  --target-platform Android \
  --test-level editmode
```

**Prerequisites:** Docker Engine installed and running. No local Unity installation required for Docker-lane builds.

> **Image availability:** Local builds require a published Docker image for your Unity version and variant. If no image is published yet, see [docs/IMAGE_LIFECYCLE.md](docs/IMAGE_LIFECYCLE.md#bootstrap) for the bootstrap process.

---

## Docker Image Strategy

Images extend pinned [GameCI](https://game.ci/) base images with an organizational tooling layer:

```
unityci/editor:6000.0.26f1-android-3  (pinned GameCI base)
  └─ ghcr.io/<IMAGE_NAMESPACE>/unity-builder:6000.0.26f1-android-v2.0.0  (org layer)
       └─ entrypoint.sh, license scripts, healthcheck, python3, jq
```

Production workflows resolve and pin images by digest:
```
ghcr.io/<IMAGE_NAMESPACE>/unity-builder@sha256:<digest>
```

> **Important:** Images must be built and published before they can be used. See [docs/IMAGE_LIFECYCLE.md](docs/IMAGE_LIFECYCLE.md) for the full image lifecycle including the bootstrap process.

See [docs/IMAGE_LIFECYCLE.md](docs/IMAGE_LIFECYCLE.md) for the full image strategy.

---

## Required Docker Version

- Docker Engine 20.10+ (BuildKit support)
- Docker Compose is not required

---

## Versioning Policy

Semantic versioning (`MAJOR.MINOR.PATCH`).

```yaml
# Development / pre-release — tracks latest changes
uses: <WORKFLOW_OWNER>/unity-build-workflows/.github/workflows/unity-pipeline.yml@main

# Pinned to exact commit SHA — fully reproducible
uses: <WORKFLOW_OWNER>/unity-build-workflows/.github/workflows/unity-pipeline.yml@abc1234

# Stable release — use the exact published tag
uses: <WORKFLOW_OWNER>/unity-build-workflows/.github/workflows/unity-pipeline.yml@vX.Y.Z
```

> **`@v7` is the current floating major tag**, repointed at each `7.x.y`
> release. `@v6` stays at the last 6.x release, the last one that still ships
> the `unity-build.yml` workflows (removed in 7.0.0 — see
> [docs/MIGRATION_V7.md](docs/MIGRATION_V7.md)). Projects that call only
> `unity-pipeline.yml` and `pipeline-*-release.yml` can move from `@v6` to
> `@v7` without other changes.
>
> `@v2` predates the release layer: `Build / Release`, the Release Set, the
> promotion workflows, the platform capability model and the immutable artifact
> boundary all arrived in 3.0.0, so pinning there gets the build half and none
> of the release half. 3.0.0 is a major because the promotion workflows dropped
> inputs that never did anything — see the migration notes in
> [CHANGELOG.md](CHANGELOG.md).
>
> Use `@v7` to track stable, `@v7.0.0` for an exact pin, `@main` for
> development, or a SHA for full reproducibility.
>
> Release tags are created by hand, and they must be **lightweight**:
> ```bash
> git tag vX.Y.Z && git push origin vX.Y.Z           # NOT git tag -a
> git tag -f vMAJOR && git push -f origin vMAJOR     # only after the first vMAJOR.x.x tag
> ```
>
> **Do not use `git tag -a`.** An annotated tag makes
> `uses: …/unity-pipeline.yml@vX.Y.Z` fail with `startup_failure`, no jobs and
> no logs — the run simply never begins, and nothing says why. `@main` and a
> commit SHA keep working, so the fault looks like it is anywhere but the tag.
> Release notes belong on the GitHub Release, which is where people read them
> anyway.

Major version increments indicate breaking changes to the workflow input interface.

Current version: **3.0.0** — see [CHANGELOG.md](CHANGELOG.md).

---

## Documentation

| Document | Contents |
|---|---|
| **[docs/README.md](docs/README.md)** | **The documentation index — which docs are current, which are reference, which are superseded** |
| **[docs/CONSUMER\_SETUP.md](docs/CONSUMER_SETUP.md)** | **Setting a project up: entry workflows, secrets, variables, environments, first build** |
| **[.github/pipeline-policy/invariants.md](.github/pipeline-policy/invariants.md)** | **The seventeen rules the pipeline enforces in CI, and why each exists** |
| [docs/STEAM_DISTRIBUTION.md](docs/STEAM_DISTRIBUTION.md) | Shipping Windows and Linux through Steam |
| **[docs/NEW\_PROJECT\_END\_TO\_END.md](docs/NEW_PROJECT_END_TO_END.md)** | **Start here — one pass from an empty Unity repo to a green build, then to building on your own runner. Picks between the two consumption paths and says which images each needs** |
| **[docs/PIPELINE\_ARCHITECTURE.md](docs/PIPELINE_ARCHITECTURE.md)** | **Pipeline stages 01–08, node naming, quality gate, artifact flow, publish/release separation, retry, approval, adding a platform** |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Layer diagram, executor lanes (docker-unity + macos-unity-xcode), extension points |
| [docs/PLATFORM_MATRIX.md](docs/PLATFORM_MATRIX.md) | **Canonical platform support matrix** — authoritative source for all platform/executor/status combinations |
| [docs/DOCKER_BUILD.md](docs/DOCKER_BUILD.md) | Container flow, mounts, caches, licensing, debugging |
| [docs/IMAGE_LIFECYCLE.md](docs/IMAGE_LIFECYCLE.md) | Base image, variants, bootstrap, scanning, SBOM, tagging, deprecation |
| [docs/MIGRATION_V7.md](docs/MIGRATION_V7.md) | Moving off the `unity-build.yml` workflows removed in 7.0.0 |
| [docs/BUILD_CONFIG.md](docs/BUILD_CONFIG.md) | Every BuildConfig field documented (including full iOS section) |
| [docs/BUILD_ENV.md](docs/BUILD_ENV.md) | The `build-env` workflow input: pass extra environment variables to the Unity build — format, reserved names, delivery per lane |
| [docs/ANDROID.md](docs/ANDROID.md) | Android signing, AAB, symbol export via Docker, image bootstrap |
| [docs/IOS.md](docs/IOS.md) | Full iOS pipeline: Unity → Xcode → archive → IPA → TestFlight |
| [docs/IOS_SIGNING.md](docs/IOS_SIGNING.md) | Certificate, provisioning profile, ASC key setup |
| [docs/IOS_RELEASE.md](docs/IOS_RELEASE.md) | Release workflow, protected environment, versioning, TestFlight |
| [docs/IOS_VERIFICATION.md](docs/IOS_VERIFICATION.md) | macOS runner verification runbook (Level 0–3, checklist) |
| [docs/WEBGL.md](docs/WEBGL.md) | WebGL compression, hosting via Docker |
| [docs/LINUX.md](docs/LINUX.md) | Linux standalone and dedicated server builds |
| [docs/PLATFORM_LIMITATIONS.md](docs/PLATFORM_LIMITATIONS.md) | iOS (macOS lane, dispatch-only), Windows (Mono on Docker, IL2CPP needs a Windows runner), GPU/native plugin limits |
| [docs/RELEASE_FLOW.md](docs/RELEASE_FLOW.md) | Tag-based release, environments, digest enforcement |
| [docs/SELF_HOSTED_RUNNER.md](docs/SELF_HOSTED_RUNNER.md) | Runner setup with Docker requirements |
| **[docs/SELF\_HOSTED\_ORG\_RUNNER.md](docs/SELF_HOSTED_ORG_RUNNER.md)** | **Register your own machine as an organization runner and route builds to it — runner groups, org variables, public-repo risks** |
| **[docs/MULTI\_RUNNER\_SCHEDULING.md](docs/MULTI_RUNNER_SCHEDULING.md)** | **Several build machines: a runner policy sends each platform to an eligible, available self-hosted runner by priority, with explicit fallback, availability checks and runner groups** |
| [docs/INCREMENTAL\_BUILDS.md](docs/INCREMENTAL_BUILDS.md) | Self-hosted runners keep `Library/` between runs: settings, forcing a clean build, one build target per runner, measured savings |
| [docs/SECURITY.md](docs/SECURITY.md) | Secret handling, iOS credentials, image trust, fork safety |
| [docs/DISCORD_NOTIFICATIONS.md](docs/DISCORD_NOTIFICATIONS.md) | Discord build-completion notifications: setup, security, embed format |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Docker, Unity, and iOS errors; cert rotation; Xcode migration |
| [docs/adr/001-docker-mandatory-architecture.md](docs/adr/001-docker-mandatory-architecture.md) | Architecture decision record |
| [docs/adr/002-ios-native-exception.md](docs/adr/002-ios-native-exception.md) | iOS macOS-lane exception decision record |
| **[docs/UNITY\_PERSONAL\_DOCKER\_LICENSE.md](docs/UNITY_PERSONAL_DOCKER_LICENSE.md)** | **Unity Personal/free Docker licensing — `personal-combined` strategy, secret setup, troubleshooting** |
| **[docs/UNITY\_VERSION\_UPGRADE.md](docs/UNITY_VERSION_UPGRADE.md)** | **Step-by-step Unity version upgrade checklist — images, config, consumer builds** |
| **[docs/GITHUB\_ACTIONS\_BUILD\_RUNBOOK.md](docs/GITHUB_ACTIONS_BUILD_RUNBOOK.md)** | **Operational runbook — triggering builds, reading logs, artifacts, common errors** |

---

## Unity Personal / Free License Support

This toolkit uses the **`personal-combined` strategy** for Unity Personal/free
license activation in ephemeral Docker containers — the only reliable method:

- Provide `UNITY_LICENSE` (raw `.ulf` contents), `UNITY_EMAIL`, and
  `UNITY_PASSWORD` **together** as repository secrets.
- `.ulf` alone fails with `TimeStamp validation failed`; credentials alone fail
  with `0 entitlements`; all three together produce `Activation successful`.
- `UNITY_LICENSE` must be the raw `.ulf` XML. Do **not** base64-encode it.

See [docs/UNITY\_PERSONAL\_DOCKER\_LICENSE.md](docs/UNITY_PERSONAL_DOCKER_LICENSE.md)
for full setup instructions, secret commands, and a troubleshooting table.

---

## Docker Image Variants

Images are published to `ghcr.io/cuvara/unity-editor:<version>-<variant>`.

| Variant | Build targets | Image suffix |
|---|---|---|
| `android` | Android (APK, AAB) | `-android` |
| `webgl` | WebGL | `-webgl` |
| `linux` | Linux64, LinuxServer | `-linux` |

Build variants using `build-unity-image.yml` in this repository:

```bash
gh workflow run build-unity-image.yml \
  --repo Cuvara/unity-build-workflows \
  --ref main \
  -f unity-version=6000.0.26f1 \
  -f image-variant=android \
  -f push-image=true
```

See [docs/UNITY\_VERSION\_UPGRADE.md](docs/UNITY_VERSION_UPGRADE.md) for the
full rebuild procedure.

---

## Using From a Consumer Repository

The consumer repository (e.g. `Cuvara/NDCUnityTemplate`) calls this
toolkit via reusable workflows:

```yaml
jobs:
  pipeline:
    uses: Cuvara/unity-build-workflows/.github/workflows/unity-pipeline.yml@main
    with:
      platform: Android
      project-path: '.'
      # Unity version is read from ProjectSettings/ProjectVersion.txt (SSOT);
      # platforms/tests/etc. are configured via Repository Variables — see
      # docs/REPOSITORY_VARIABLES.md.
    secrets:
      UNITY_LICENSE:  ${{ secrets.UNITY_LICENSE }}
      UNITY_EMAIL:    ${{ secrets.UNITY_EMAIL }}
      UNITY_PASSWORD: ${{ secrets.UNITY_PASSWORD }}
```

Required consumer secrets: `UNITY_LICENSE`, `UNITY_EMAIL`, `UNITY_PASSWORD`.

---

## Upgrading Unity Version

When the Unity version changes, you must rebuild all Docker image variants and
update the config. Follow the step-by-step checklist in
[docs/UNITY\_VERSION\_UPGRADE.md](docs/UNITY_VERSION_UPGRADE.md).

The Unity version single source of truth is the consumer's
`ProjectSettings/ProjectVersion.txt`. The toolkit default is stored in
`config/unity-build-defaults.json`.

---

## Use in Another Project (Quick Start)

The fastest way to add this pipeline to a new Unity project:

```bash
# 1. Copy the entry workflows — one per lifecycle layer
mkdir -p .github/workflows
BASE=https://raw.githubusercontent.com/Cuvara/unity-build-workflows/main/templates
for f in 01-ci 09-build-diagnostics 10-build-development 11-build-release \
         20-release-android 21-release-ios 22-release-webgl \
         23-release-windows 24-release-linux; do
  curl -fsSL "${BASE}/consumer-${f}.yml" -o ".github/workflows/${f}.yml"
done

# 2. Set required secrets
gh secret set UNITY_EMAIL    --repo YOUR_ORG/YOUR_REPO
gh secret set UNITY_PASSWORD --repo YOUR_ORG/YOUR_REPO
gh secret set UNITY_LICENSE  --repo YOUR_ORG/YOUR_REPO < Unity_lic.ulf

# 3. Commit and push — CI is now live
git add .github/workflows/
git commit -m "ci: add the Unity build and release entry workflows"
git push
```

Keep only the release files for platforms you ship. Each entry point is a thin
caller using `secrets: inherit` — no per-secret wiring, no build scripts to
copy. `01-ci.yml` validates and tests on every push and **builds nothing**;
`11-build-release.yml` produces the immutable Release Set that the `20`–`24`
files promote without rebuilding.

**Pin the version**: `@v3` (latest stable 3.x) or `@v3.0.0` (exact) for
production; `@main` only for development. Keep `toolkit-ref:` set to the same
ref. See [docs/CONSUMER_SETUP.md](docs/CONSUMER_SETUP.md).

Automatic branch flows:
- push → `develop` → builds Android + WebGL
- push → `staging` → builds Android + WebGL + Linux64 + LinuxServer
- push → `release-*` → full build + Addressables + Android release signing
- PR → any of the above → tests only (no binary builds, no environment secrets exposed)

For the complete setup guide including GitHub Environments, Addressables,
Discord notifications, and Repository Variables, see
**[docs/CONSUMER\_SETUP.md](docs/CONSUMER_SETUP.md)**.

---

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE) — © 2024 <WORKFLOW_OWNER>
