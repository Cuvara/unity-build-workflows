# Discord Build Notifications

This document describes the optional Discord build-completion notification system for the `unity-build-workflows` platform.

---

## Overview

The `.github/actions/discord-upload-build` composite action, run by the Notify Discord job of `unity-pipeline.yml`, posts a Discord embed to a configured webhook URL at the end of each build run; the store-release pipelines post through `.github/actions/release-report`. No third-party GitHub Action is involved, eliminating supply-chain risk.

Notifications are **optional**: if `DISCORD_WEBHOOK_URL` is not set the action no-ops silently and the build succeeds normally. A webhook misconfiguration or Discord service outage will never fail your pipeline.

---

## Setup

### Secret: `DISCORD_WEBHOOK_URL`

| Secret | Scope | Required |
|---|---|---|
| `DISCORD_WEBHOOK_URL` | Repository or Environment | No (optional) |

The webhook URL is read from the `DISCORD_WEBHOOK_URL` environment variable inside the action — it is **never** an action `input`. This keeps the value away from workflow inputs (which can appear in run summaries and API responses) and limits exposure to the job environment.

#### How to create a Discord webhook

1. Open your Discord server → **Server Settings → Integrations → Webhooks**.
2. Click **New Webhook**, give it a name (e.g. `Unity CI`), select the target channel, and copy the URL.
3. In your GitHub repository: **Settings → Secrets and variables → Actions → New repository secret**.
4. Name: `DISCORD_WEBHOOK_URL` — Value: the copied webhook URL.

For production builds using GitHub Environments, add the secret to the environment instead of the repository if you want channel-level isolation between development and production.

### Variable: `DISCORD_THREAD_ID` (optional)

| Variable | Scope | Required |
|---|---|---|
| `DISCORD_THREAD_ID` | Repository or Environment | No (optional) |

Set this to route notifications into a specific **Discord thread or forum post** rather than the channel root.

The value must be a Discord **thread snowflake ID** (a 17–20 digit number). It is:

- **NOT** the parent channel ID (channel IDs look identical numerically — using one here silently fails; Discord ignores an invalid `thread_id`).
- **NOT** the webhook ID or webhook token.
- **NOT** a secret — store it as a repository **variable**, not a secret.

To find a thread ID: enable **Developer Mode** in Discord (User Settings → Advanced), then right-click the thread or forum post name → **Copy Thread ID**.

```bash
# Set the thread ID as a repository variable (not a secret — it is not sensitive)
gh variable set DISCORD_THREAD_ID --repo YOUR_ORG/YOUR_REPO --body "1234567890123456789"
```

#### Routing behaviour

| Configuration | Destination |
|---|---|
| `DISCORD_WEBHOOK_URL` only | Webhook's configured channel (root) |
| `DISCORD_WEBHOOK_URL` + `DISCORD_THREAD_ID` | Specified thread / forum post |

When `DISCORD_THREAD_ID` is set, `discord-upload-build` appends `?thread_id=<id>` to the webhook URL. When unset, messages go to the channel root — existing behaviour is unchanged.

#### Example

```
DISCORD_WEBHOOK_URL = <secret — set via gh secret set>
DISCORD_THREAD_ID   = 1234567890123456789
```

The `discord-upload-build` action receives it as the `thread-id` input (Notify Discord passes the resolved thread, falling back to `vars.DISCORD_THREAD_ID`).

#### Validation

The action validates the thread ID as a 17–20 digit numeric string (Discord snowflake format). A malformed value produces a `::warning::` annotation and the message falls back to the channel root — the pipeline is never affected.

### Per-platform threads (`unity-pipeline.yml`)

Each platform can post into its own thread — Android builds into an Android
thread, iOS builds into an iOS thread — and the thread can differ per
environment. Configure it in a file committed to the project repository:

**`.github/discord.json`** (another path: repository variable `DISCORD_CONFIG_FILE`)

```json
{
  "threads": {
    "development": { "Android": "1555415823538065530", "iOS": "1555415958141804554" },
    "staging":     { "default": "1555415000000000003" },
    "production":  { "default": "1555415000000000004" },
    "*":           { "default": "1555415000000000005" }
  }
}
```

- Environment keys: `development`, `staging`, `production`, or `*` for every
  environment.
- Platform keys: `Android`, `iOS`, `WebGL`, `Linux64`, `LinuxServer`,
  `Windows64`, or `default` for every platform without its own thread.
- Keys are case-insensitive. Values are thread IDs (17–20 digits).
- Thread IDs are not secrets, so the file is versioned and reviewed like any
  other configuration. A new project copies `templates/discord.example.json`
  and replaces the IDs.

The file is read by the `resolve-config` job at the start of the run. An
invalid file, an unknown environment or platform key, or a value that is not a
thread ID is reported as an `::error::` annotation on the run and that entry is
ignored — a notification setting never fails a build.

**Environment or repository variables override the file** without a commit — useful for a
temporary redirect:

| Variable | Scope |
|---|---|
| `DISCORD_THREAD_ID_<ENV>_<PLATFORM>` | One platform in one environment, e.g. `DISCORD_THREAD_ID_DEVELOPMENT_ANDROID` |
| `DISCORD_THREAD_ID_<PLATFORM>` | One platform in the selected GitHub Environment, falling back to a repository value, e.g. `DISCORD_THREAD_ID_IOS` |
| `DISCORD_THREAD_ID_<ENV>` | Default thread for one environment |
| `DISCORD_THREAD_ID` | Default thread for everything (the original variable) |

`<PLATFORM>` is `ANDROID`, `IOS`, `WEBGL`, `LINUX64`, `LINUXSERVER` or
`WINDOWS64`; `<ENV>` is `DEVELOPMENT`, `STAGING` or `PRODUCTION`.

Set `DISCORD_THREAD_ID_ANDROID` and `DISCORD_THREAD_ID_IOS` under **Settings >
Environments > development / staging / production > Environment variables**.
Each environment can route to different threads using the same two names.
`resolve-config` already declares the selected environment and resolves these
values before passing the routes to `notify-discord`; the notification job
does not need another environment declaration or approval. Pull requests have
no environment and read repository values only. Existing names such as
`DISCORD_THREAD_ID_DEVELOPMENT_ANDROID` remain fallbacks when the generic name
is unset. If both names are set, the generic platform name now wins.

Lookup for one platform, first set wins:

1. `DISCORD_THREAD_ID_<PLATFORM>` (environment value, then repository)
2. `DISCORD_THREAD_ID_<ENV>_<PLATFORM>` (legacy fallback)
3. file `threads.<env>.<Platform>`
4. file `threads."*".<Platform>`
5. the default thread: `DISCORD_THREAD_ID_<ENV>`, `DISCORD_THREAD_ID`,
   file `threads.<env>.default`, file `threads."*".default` — else the channel root.

How the messages split:

- Platforms that land in the same thread share **one** message listing only
  them. A run where every platform shares a thread — including a project with
  only `DISCORD_THREAD_ID` set — posts exactly one message, as before.
- A message's status is its own platforms' status: an iOS failure turns the
  iOS message red and leaves the Android message green.
- Addressables is shared by every platform, so it is listed in every message.
- A platform the run set out to build still posts to its own thread when it
  never ran (for example, a failed Unity Tests stage stopped the quality
  gate), with the run's status and failed stage. Only a run that planned no
  platform at all (`platform: None`) posts one message to the default thread.
- All threads must belong to the channel of `DISCORD_WEBHOOK_URL`: a webhook
  can only post into threads of its own channel.

Routing is resolved by `scripts/common/resolve_discord_threads.py` and applied
by the `platform-thread-ids` input of `discord-upload-build`.

---

## Which Workflows Notify

| Workflow | Job | Condition | Platform(s) |
|---|---|---|---|
| `unity-pipeline.yml` | `notify-discord` | `if: always()` — fires on success, failure, and cancelled | Every platform of the run, each to its own thread |
| `publish-content.yml` | `notify` | `if: always()`; one message per content release (Assets / Data) in the webhook's **own channel**, never a thread (a `thread_id` in the URL is dropped). The caller passes `DISCORD_WEBHOOK_URL`, `build-result`, `content`, `platforms` and runs the workflow with `if: always()` (see `templates/consumer-12-content-release.yml`); the content builds themselves get no webhook, so they post nothing | Content / Release |
| `pipeline-*-release.yml` | `report` | `if: always()`; posts to the `production` thread of its platform from `.github/discord.json` (same lookup and variable overrides as builds). The caller passes `DISCORD_WEBHOOK_URL` | Store releases (Release / Android, iOS, WebGL, Windows, Linux) |

The `unity-build.yml` workflows that notified on their own were removed in 7.0.0 ([MIGRATION_V7.md](MIGRATION_V7.md)).

---

## Behavior by Build Status

| Status | Embed colour | Emoji | Description |
|---|---|---|---|
| `success` | Green (`#2ECC71`) | ✅ | Build completed successfully |
| `failure` | Red (`#E74C3C`) | ❌ | Build failed — includes platform, version, and a link to the failed run |
| `cancelled` | Grey (`#9B9B9B`) | ⚠️ | Workflow was cancelled mid-run |

Any unrecognised status value is treated as `cancelled` (grey / ⚠️).

---

## No-op When Unset

If `DISCORD_WEBHOOK_URL` is empty or unset the action writes a `::notice::` log line and exits with code `0`. The build outcome is unchanged. No network call is made.

This means:
- Projects that don't configure Discord work with zero changes.
- Removing the secret disables notifications without touching workflow YAML.
- CI forks (e.g. open-source PRs) that don't have the secret skip notifications automatically.

---

## Embed Structure

The `discord-upload-build` composite action (`actions/discord-upload-build/action.yml`)
builds a Discord embed with up to four logical sections.

### Title and description

- **Title:** `<emoji> Unity Build <Status> — <environment>` — links to the GitHub Actions run URL.
- **Description:** `commit-sha` (7 chars, hyperlinked to commit page) · first line of commit message (≤120 chars) · commit author name.

### Inline fields (3 per row)

| Group | Field | Value |
|---|---|---|
| 1 | Branch | Branch name (≤50 chars) |
| 1 | Flow | `flow-type` from `resolve-config` (e.g. `push-release`, `manual`) |
| 1 | Run | `#<run-number>` |
| 2 | Triggered by | `github.actor` |
| 2 | Event | `github.event_name` (`push`, `workflow_dispatch`, …) |
| 2 | Duration | Human-readable build duration (e.g. `4m 23s`) |
| 3 | Unity | Unity version used (e.g. `6000.0.26f1`) |
| 3 | Tests | Result emoji + result string (`✅ success`, `❌ failure`, `⏭️ skipped`) |
| 3 | Diagnostics | `❌ N errors · ⚠️ N warnings` (omitted when both counts are absent) |

### 🏗️ Build Info block (full-width field)

Shown only when at least one build-metadata value is provided. Lines are omitted individually when their values are empty.

| Line | Content |
|---|---|
| 1 | `**Product:** <name>  •  **Version:** <app-version>` |
| 2 | `**Bundle ID:** <bundle-id>` |
| 3 | `**Backend:** <IL2CPP\|Mono>  •  **Arch:** <ARM64\|…>  •  **Orientation:** <Portrait\|…>  •  **Output:** APK` or `AAB (App Bundle)` |
| 4 | `**Defines:** N symbols` (omitted when 0 or absent) |
| 5 | `**Store:** [Google Play](<url>)` (omitted when `store-link` is empty) |

The **Output** line on row 3 is driven by the `android-export-type` resolver output (`apk` or `aab`). On `push → release-*` flows the resolver always emits `aab`; on all other flows it defaults to `apk` unless overridden by the `android-export` dispatch input.

### 📦 Platforms block (full-width field)

One row per platform in the order: Android, WebGL, Linux64, LinuxServer, Windows64, iOS, Addressables. Skipped platforms are shown with ⏭️.

Each row format:

```
<emoji> **<Platform>**: `<result>` — <size> MB · [⬇️ download](<url>) · ⚠️ N · ❌ N · [📄 logs](<url>)
```

| Element | Present when |
|---|---|
| Result emoji | Always — ✅ success, ❌ failure, ⏭️ skipped, 🚫 cancelled, ⛔ blocked |
| Size + download link | `result == success` and a binary artifact ID is available |
| `(attached)` | File was attached to the Discord message (under size threshold) |
| `([linked])` | File exceeded threshold — links to the Actions run instead |
| ⚠️ / ❌ counts | The build leg read a Unity Editor log (`logMeasured` in its result file; the counts are its log summary's). Omitted for a lane that wrote none — Docker / game-ci — rather than shown as 0 |
| 📄 logs link | Logs artifact ID is available |

### 🔥 Crashlytics block (full-width field)

Present when an Android leg ran with `crashlytics-symbols: true`. One row per such
platform, kept out of the Artifacts block because a Firebase build's row (signed
direct link) is already near Discord's 1024-character field limit:

```
**Android**: [open crashes](<console url>) · symbols ✅ uploaded
```

The link is the app's Crashlytics page in the Firebase console: the project from
`FIREBASE_SERVICE_ACCOUNT_JSON`, the package from the APK's manifest (or the
`ANDROID_PACKAGE_NAME` variable for an AAB). `symbols ❌ not uploaded` means native
frames of this build's crashes stay unsymbolicated; the build log says why.

---

## File Attachment vs Link Behaviour

The action zips each successful platform's `unity-build-<Platform>/` artifact directory and attaches it directly to the Discord message when the **cumulative** size of all attachments is under the threshold (default **24 MB** — safely under the Discord 25 MB non-boosted server limit).

Attachment order: Android → WebGL → Linux64 → LinuxServer → Windows64 → iOS → Addressables.

When adding a platform's zip would push the cumulative total over the threshold, that platform (and all subsequent ones) switch to a `[⬇️ download](<GitHub artifact URL>)` link instead of a file attachment. The download link requires the viewer to be logged in to GitHub.

The threshold is configurable via the `attach-size-threshold-mb` action input (default `24`).

`unity-pipeline.yml` downloads only the builds that can be attached: its
Notify Discord job reads each platform's result file and downloads a binary
artifact only when the build succeeded and its measured size is within the
threshold the pipeline passes (8 MB). Everything else is linked, so a run with
a 300 MB APK no longer pulls 300 MB onto the notification runner to attach
nothing.

---

## Example Embed

```
✅ Unity Build Success — production
`a3f7c9d` Initial release build — cuongnd

Branch        develop      Flow    push-release    Run   #42
Triggered by  cuongnd      Event   push            Duration  6m 14s
Unity         6000.0.26f1  Tests   ✅ success      Diagnostics  ❌ 0 errors · ⚠️ 3 warnings

🏗️ Build Info
Product: NDC Game  •  Version: 1.0.0
Bundle ID: com.archergame.ndc
Backend: IL2CPP  •  Arch: ARM64  •  Orientation: Portrait  •  Output: AAB (App Bundle)
Defines: 12 symbols
Store: [Google Play](https://play.google.com/store/apps/details?id=com.archergame.ndc)

📦 Platforms
✅ **Android**: `success` — 48 MB · [⬇️ download](...) · ⚠️ 3 · ❌ 0 · [📄 logs](...)
✅ **WebGL**: `success` — 12 MB (attached) · ⚠️ 0 · ❌ 0 · [📄 logs](...)
⏭️ **Linux64**: `skipped`
⏭️ **LinuxServer**: `skipped`
⏭️ **iOS**: `skipped`
```

---

## Security Notes

1. **Webhook URL never logged.** The action calls `set +x` before any reference to the URL and calls `::add-mask::` to add the value to GitHub's log masker. Even if the value somehow leaks to output, Actions redacts it.
2. **No third-party action.** All HTTP calls go through `curl` in a `bash` step — no code from an external action repository is executed.
3. **Failure is non-fatal.** `curl` errors (network timeouts, non-2xx responses) log a `::warning::` and exit `0`. A Discord outage cannot block a release.
4. **Payload validated before sending.** The JSON payload is validated with `python3 -c "import json,sys; json.load(sys.stdin)"` before the `curl` call. If validation fails the notification is skipped (not a pipeline failure).
5. **No sensitive build values in payload.** The embed contains version strings, commit SHAs, actor names, and platform names — nothing from signing secrets or license files.

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| No notification, no warning | `DISCORD_WEBHOOK_URL` not set in repo secrets | Add the secret (see above) |
| `::warning:: Discord notify: unexpected HTTP 401` | Invalid or revoked webhook | Regenerate the webhook in Discord and update the secret |
| `::warning:: Discord notify: unexpected HTTP 404` | Webhook deleted in Discord | Recreate the webhook |
| `::warning:: Discord notify: curl failed` | Network timeout / runner DNS issue | Transient — retry or check runner network; build is unaffected |
| Embed posted but fields are empty | `github.*` context not available (unusual) | File an issue with the workflow name and trigger |
