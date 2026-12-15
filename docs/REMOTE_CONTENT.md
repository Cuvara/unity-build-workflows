# Remote content

Ship content without a store update: CI builds it per platform, uploads it to
one or more storages, and the game downloads it at start-up. The toolkit does
the CI half. The game half (the content builder, the runtime that finds and
downloads content) is the project's, e.g. the GameFoundation `RemoteContent`
module, which writes the reports described below.

There are two content lines, both versioned apart from the app:

| Line | What it holds | Version | Example |
|---|---|---|---|
| **Assets** | every remote Addressables group, events included | `{assetSchema}.{n}` | `1.15` |
| **Data** | the game data alone, in its own catalog | `{blueprintVersion}.{n}` | `0.0.1.4` |

- **assetSchema** is a whole number in the project's `RemoteContentConfig`. Bump it
  when a code change breaks serialized assets (a type or serialized field removed or
  renamed): Assets of one schema load in every app of that schema, whatever its app
  version.
- **Every app build embeds a copy of the current Assets** (`embed-assets`), so a new
  install plays without downloading them, and a published Assets version only costs
  players the bundles that changed.
- Toolkit v9 removed Addressables content updates, baselines (content state files) and
  content packs. An event is an Assets group in the background download group; Data
  turns it on or off.

## Storage layout

The storage holds **versions only**. Which version each environment (dev,
staging, prod) serves is decided in a hub, which writes one small `live.json`.

```
{project}/{platform}/bundles/{bundle}                       immutable, content-hashed names shared by every version
{project}/{platform}/assets/{version}/catalog_assets.*      the catalog of one Assets version
{project}/{platform}/assets/{version}/asset-types.json      serialized types + fields the Assets use (schema check)
{project}/{platform}/assets/{version}/assets-build.json     what it holds (written last: present = complete)
{project}/{platform}/assets/{version}/addressables_content_state.bin   the content state its bundles were built with
{project}/{platform}/data/{version}/catalog_data.*          a Data version: the game data alone, in its own catalog
{project}/{platform}/data/{version}/data-build.json         what it holds (written last)
{project}/{platform}/live.json                              written by the hub only: what each environment serves
```

### Versions

- One release gets **one number on every platform**, so one hub choice names the same
  content on Android and iOS. Assets are numbered per asset schema, data per blueprint
  version.
- The number is allocated by `publish` as the first one free on every storage
  (a version's report is its marker; nothing deletes a report, so there are no
  gaps). `publish-content.yml` runs one publish per repository at a time.
- Unity builds into `assets/{releaseId}/` and `data/{releaseId}/` with a release id
  `a-YYYYMMDD-HHMMSS-xxxxxx` (Assets) or `d-YYYYMMDD-HHMMSS-xxxxxx` (Data). The files
  are uploaded under the version folder; the uploaded report and `asset-types.json`
  gain `version`, and the report also `notes` and `commitSubject`. The release id
  stays in the report for traceability. The catalog's own load path stays
  `rc://assets/{releaseId}/`: the game's router aliases it to the version folder.
- Everything is uploaded with `Cache-Control: public, max-age=31536000,
  immutable`: a version never changes. `live.json` is the hub's, with a short
  cache, so a change reaches players within a minute.

### `assets-build.json`

Written by Unity; `version`, `notes` and `commitSubject` are added on upload.

```json
{ "schema": 1, "kind": "assets", "project": "game", "platform": "Android",
  "releaseId": "a-20261208-120000-abcdef", "assetSchema": 1, "unityVersion": "6000.6.7f1",
  "appVersion": "0.0.2", "createdAt": "...", "gitSha": "...", "catalog": "catalog_assets.json",
  "embedded": false, "totalBytes": 0,
  "files": [ { "path": "game/Android/bundles/x.bundle", "size": 1, "md5": "..." } ],
  "version": "1.15", "notes": "...", "commitSubject": "..." }
```

`appVersion` is informational (the app the build was made with); `embedded: true`
marks the Assets an app build embedded.

### Asset schema check

`asset-types.json` lists the MonoScript types and serialized fields the Assets
groups reference:

```json
{ "schema": 1, "assetSchema": 1,
  "types": [ { "type": "Namespace.Type, Assembly", "fields": ["fieldA", "fieldB"] } ] }
```

Before anything is uploaded, `publish` reads the latest published
`asset-types.json` of the same platform and asset schema over the storages'
public URLs (in priority order) and compares:

- added types or fields: compatible, published;
- a type or field **removed or renamed**: the publish fails and uploads nothing. The
  fix is to bump the asset schema in `RemoteContentConfig` (the players of the old
  schema keep their Assets). `--allow-schema-break` (`publish-content.yml` input
  `allow-schema-break`) publishes anyway with a warning;
- no earlier version of the schema: nothing to compare, published;
- the earlier file cannot be read (no public URL, a storage error), or the build has
  no `asset-types.json`: the publish fails unless `--allow-schema-break`.

## Pipeline

| Run | Inputs of `unity-pipeline.yml` | What happens |
|---|---|---|
| App build with embedded Assets | `embed-assets: true` (leave `build-addressables` off) | each player job (not LinuxServer) first builds the current Assets for its own target with `-contentMode assets -contentEmbed`, which copies them into the player (`StreamingAssets/rc/...`), builds the player, and uploads `ServerData/` as `remote-content-<platform>` |
| Assets version | `remote-content: assets`, `build-addressables: true`, platform `None`, `content-platform`, `content-release-id` (`a-…`) | the Addressables job builds Assets for `content-platform` and uploads `remote-content-<platform>` |
| Data release | `remote-content: data`, `build-addressables: true`, platform `None`, `content-platform`, `content-release-id` (`d-…`), optional `content-data-version` | the Addressables job builds the data release for `content-platform` and uploads `remote-content-<platform>-data` (its own name: one run may build a platform's Assets and its data) |

Then the caller runs `publish-content.yml`, which downloads every
`remote-content-*` artifact of the run and publishes it. With the
`DISCORD_WEBHOOK_URL` secret its `notify` job posts the release to the webhook's
own channel (not a build thread): the version, files, size and storages of each
platform, or the failed jobs. For a failed build to be posted as well, call it
with `if: always() && needs.plan.result == 'success'` and pass
`build-result: ${{ needs.build.result }}` (it then publishes nothing), plus
`content`, `platforms` and `data-version` for the message.
`content-transfer: direct` publishes what the build jobs staged instead ([Transfer](#transfer)).
`content-publish: false` still builds (and embeds) the content but uploads nothing; the
caller then runs no `publish-content.yml`.

- **Release ids** are checked before Unity starts: `a-YYYYMMDD-HHMMSS-xxxxxx` for Assets
  (an empty one is made by the job, as for an app build), `d-YYYYMMDD-HHMMSS-xxxxxx` for
  data (required). Build every platform of one release with the same id (the Content /
  Release template makes it); the data version may hold letters, digits, `.`, `_` and
  `-`. Anything else stops the run.
- `remote-content` other than `''`, `assets` or `data` (v8's `full`, `update`, `pack`) fails
  the pipeline's first job, and `content-mode` other than those fails the platform job.
- **Unity's command line** is the same on every lane: `-contentMode assets|data
  -contentReleaseId <id> [-contentEmbed] [-contentDataVersion <version>]` (the docker
  lane passes them as game-ci `customParameters`; the native lanes and the Docker lane of
  a Windows runner through `scripts/build/run_unity_player.sh`, which also leaves
  `CONTENT_MODE`, `CONTENT_RELEASE_ID`, `CONTENT_EMBED` and `CONTENT_DATA_VERSION` in the
  environment). game-ci does not forward the environment into its container, so a content
  builder that must run on both should read the arguments. The build target is the
  content platform (`-buildTarget`), never the `StandaloneLinux64` default of a
  content-only build.
- Remote content builds on the runner its platform's player would use
  (`runs-on-content`) unless pinned. Any OS may build Assets, though: see
  [Content update against a baseline](#content-update-against-a-baseline).
- Before the build, `ServerData/` of the project is deleted (a self-hosted runner
  would otherwise upload an earlier run's content again); `project-path` must
  therefore be a relative path inside the workspace. The content target platforms are
  Android, iOS, WebGL, Windows64 and Linux64.

Tip: with remote content on, set `ADDRESSABLES_*_ENABLED=false`, or the
standalone Addressables job also builds (for Linux) on every push.

### Transfer

How `ServerData/` gets from a build job to `publish-content.yml` (`content-transfer`):

| `content-transfer` | Build job | `publish-content.yml` |
|---|---|---|
| `artifact` (default) | uploads the artifact `remote-content-<platform>` | `transfer: artifact`: downloads them; `delete-artifacts: true` deletes them once published (the calling job grants `permissions: actions: write`, else it warns) |
| `direct` | `publish_content.py stage`: bundles to their final place on every storage of `content-targets` (`content-storages` narrows it), the rest of the build to `_staging/<release id>/<platform>/`, `staged.json` last | `transfer: direct`, `release-id`, `staged-platforms`: `fetch-staged` reads the small files back over the public URLs, `publish` numbers and uploads the version (bundles already there are skipped), `clean-staged` deletes the staging keys |

`direct` uses no Actions artifact storage, so a GitHub Free quota never blocks a build. It
needs `content-targets`, one `content-release-id` for every platform, and the
`CONTENT_STORAGE_CREDENTIALS` secret passed to `unity-pipeline.yml`: the storage keys are
then on the build machines (as `BUILD_DELIVERY=r2` puts the R2 keys there), not only on the
clean publish runner.

```
_staging/{releaseId}/{platform}/{project}/{platform}/assets/{releaseId}/...   the build's non-bundle files and its report (no-store)
_staging/{releaseId}/{platform}/staged.json                                   marker: project, platform, kind, report, files (written last)
```

`_staging/` sits outside `{project}/`, which is what the hub lists, so a staged build is
never a version. Numbering, the asset schema check and the hub registration stay in the
publish job, once for every platform.

**A failed upload never fails the build.** Both upload steps are `continue-on-error`:
the app is still signed, exported and delivered, the job summary warns, and
`publish-content.yml` reports it: with `direct`, a platform in `staged-platforms` that has no
`staged.json` is published without (the others get their version) and the job fails
naming it.

Leftovers are harmless: bundles uploaded before a refused publish (asset schema break) are
content-hashed and unreferenced, and a staging folder whose publish never ran is never
served. Add an R2 lifecycle rule that expires `_staging/` after a few days (e.g. 7) to
remove them.

### Content update against a baseline

Bundles built from one commit on Windows and on macOS differ (shader compiler and
texture compressor output), and bundle names are content hashes: an Assets version
built on another OS than the app would replace every bundle the players have. An
Assets version (`remote-content: assets`, not `embed-assets`) is therefore an
Addressables **content update** against a published Assets version, the baseline:

1. "Prepare remote content" runs `publish_content.py fetch-baseline` after deleting
   `ServerData/`: it reads the baseline's `assets-build.json` over the storages'
   public URLs (no credentials), downloads every bundle it lists into
   `ServerData/{project}/{platform}/bundles/` and its `addressables_content_state.bin`
   into `{project-path}/ContentBaseline/`.
2. Unity gets `-contentState ContentBaseline/addressables_content_state.bin` (and
   `CONTENT_STATE`). The game's content builder runs Addressables' own content update:
   changed entries (and the entries that depend on a changed asset) go to a new
   bundle, every other entry keeps the baseline's bundle, whichever OS built it.
3. `publish` skips the bundles the storages already have; only the update bundles
   and the catalog are uploaded, and players download only those.

| Input of `unity-pipeline.yml` | Default | |
|---|---|---|
| `content-targets` | `''` | the storage list (`CONTENT_TARGETS`); only `public_base_url` and `priority` are read. Empty = a full build |
| `content-project` | `''` | the content project (`RemoteContentConfig` project) |
| `assets-baseline` | `latest` | `latest` (the last Assets version published of the project's asset schema, read from `RemoteContentConfig.asset`; versions have no gaps, so a short search finds it), `live` (legacy: the version a `live.json` serves in `assets-baseline-env`), a version (`1.15`) or `none` |
| `assets-baseline-env` | `prod` | the `live.json` environment for `live` (legacy) |

A full build is made, with a warning, when the baseline has no content state (a
version published before this, so the first Assets version after an app build of a
builder with content updates is full), was built with another Unity version, or no
storage can be read for `live`. A named version that cannot be downloaded fails the
job. Every Assets version publishes the state it was built with (an app build its
own, an update its baseline's), so later updates keep comparing with the bundles
the apps embed.

```bash
python3 scripts/content/publish_content.py fetch-baseline --root ServerData --project game --platform Android \
  --state-out ContentBaseline/addressables_content_state.bin [--baseline live|1.15|none] [--env prod] \
  [--asset-schema 1] [--unity-version 6000.6.7f1] [--targets '<json>'] [--github-output FILE]
```

### Templates

- `templates/consumer-12-content-release.yml` (**Content / Release**) ships content to
  players already in the stores: choose `Data`, `Assets` or `Data + Assets` and the
  platforms. A plan job makes one Assets release id and one data release id for every
  platform and one matrix row per (line, platform); every row runs `unity-pipeline.yml`
  on its platform's runner and one `publish-content.yml` job numbers and uploads them
  all, only when every row succeeded, with the run's `notes`, `storages` and
  `allow-schema-break`.
- `consumer-10-build-development.yml` and `consumer-11-build-release.yml` take the choice
  `content`: `Addressables` (the old `build-addressables`), `Embed Assets` (embed the
  current Assets in the players) or `Embed Assets + publish` (then publish those Assets
  as an Assets version, so the hub can serve them).

Serving is chosen in the hub.

## Storages: `CONTENT_TARGETS`

A repository variable, a JSON list. `kind` is `r2`, `s3` or `ccd`;
`public_base_url` is where players read the files (a prefix, or a template with
`{path}`) and where the asset schema check reads the previous `asset-types.json`;
`priority` orders the storages players try (lowest first).

```json
[
  {"id": "r2", "kind": "r2", "account_id": "<cloudflare account id>", "bucket": "<bucket>",
   "public_base_url": "https://cdn.example.com", "priority": 0},
  {"id": "ccd", "kind": "ccd", "project_id": "<ugs project id>", "environment_id": "<environment id>",
   "bucket_id": "<bucket id>", "priority": 1,
   "public_base_url": "https://<project id>.client-api.unity3dusercontent.com/client_api/v1/environments/<environment name>/buckets/<bucket id>/entry_by_path/content/?path={path}"},
  {"id": "backup", "kind": "s3", "endpoint": "https://s3.example.com", "region": "us-east-1",
   "bucket": "<bucket>", "public_base_url": "https://backup.example.com", "priority": 2}
]
```

Credentials are one secret, `CONTENT_STORAGE_CREDENTIALS`, keyed by storage id:

```json
{"r2":  {"access_key_id": "...", "secret_access_key": "..."},
 "ccd": {"key_id": "...", "secret": "..."},
 "backup": {"access_key_id": "...", "secret_access_key": "..."}}
```

Adding a storage is a new entry in both; no workflow changes.

- **R2**: an API token with Object Read & Write on the bucket. Serve it through a
  custom domain on Cloudflare (cache hits never reach R2); `r2.dev` URLs are
  rate-limited and for testing only.
- **CCD**: a Unity Gaming Services service account with the CCD Manager role.
  Files are bucket entries addressed by path; players read the latest entries,
  so no CCD release or badge is needed.
- **S3-compatible**: any bucket reachable with SigV4 and a public URL.

## Free tiers (as of 2026)

| | Cloudflare R2 | Unity CCD |
|---|---|---|
| Storage | 10 GB-month | free |
| Traffic | egress free; 1M writes, 10M reads / month | 50 GB / month, counted on upload **and** download |

So R2 is the natural primary storage and CCD a fallback: publishing to CCD
spends its bandwidth on uploads, and players only read it when R2 fails.
Bundles already present (same hashed name and size) are skipped on every storage.

## Hub

`hub-url` + secret `HUB_TOKEN`: after publishing, the script POSTs
`{"report": <assets-build.json | data-build.json>, "storages": [{"id", "ok", "uploaded", "skipped"}]}`
with `Authorization: Bearer <HUB_TOKEN>`; `report.kind` is `"assets"` or `"data"`.
A failed registration is a warning; the content is published either way, and the
hub finds it again with Sync (it scans `assets/*/assets-build.json` and
`data/*/data-build.json`).

Serving is done in the hub only: it writes `live.json` (schema 4: per environment
the data version and one Assets version per asset schema and Unity version, plus
rules and A/B experiments) after checking the players' data schema, and keeps the
history for rollback. CI never changes what players get.

## Script

```bash
python3 scripts/content/publish_content.py publish --root ServerData [--targets '<json>'] [--only r2,ccd] \
  [--notes TEXT] [--commit-subject TEXT] [--allow-schema-break] [--github-output FILE] [--hub-url URL] [--dry-run]
```

Exit 1 when any storage failed; the other storages are still published.

Direct transfer ([Transfer](#transfer)):

```bash
python3 scripts/content/publish_content.py stage --root ServerData [--release-id ID] [--platform P] [--targets '<json>'] [--only r2]
python3 scripts/content/publish_content.py fetch-staged --root ServerData --release-id ID --platforms Android,iOS [--github-output FILE]
python3 scripts/content/publish_content.py clean-staged --release-id ID --platforms Android,iOS
```

`fetch-staged` exits 0 when some platforms are missing and writes `found=` / `missing=`
to `--github-output`; `publish` then skips a bundle the storage already has even when it is
not in `--root`, and fails that storage when it has neither.

- A storage that cannot be read while numbering is left out of the run and
  reported failed; the others get the version.
- `--only` re-publishes to some storages; an id that is not in the list is an
  error. The schema check reads every storage of the list, `--only` or not.
- `--github-output` appends `versions={"assets-Android": "1.15", "data-Android": "0.0.1.4"}`.
- A v8 report (`content-build.json`, `pack-build.json`, an assets report without `kind`)
  is refused: rebuild it with a v9 content builder.
- `publish-content.yml` takes `toolkit-ref` (default `v9`): pass the same ref as
  its `uses:` so the workflow and the script come from one release.

## Migrating from v8

| v8 | v9 |
|---|---|
| `remote-content: full` on app builds (a baseline) | `embed-assets: true`; every app embeds the current Assets |
| `remote-content: update` + `content-baseline` / `content-state-url`, `resolve-baseline`, `fetch-state` | `remote-content: assets` with `content-release-id` (`a-…`); since 9.1 a content update against `assets-baseline` (an Assets version, `fetch-baseline`) |
| `remote-content: pack` + `content-pack-id` | removed: put the pack's groups in Assets, in the background download group |
| assets version `{appVersion}.{n}` (`0.0.1.3`), `content-build.json` | `{assetSchema}.{n}` (`1.15`), `assets-build.json` + `asset-types.json` |
| `publish-content.yml` `baseline-versions`, `only` | removed; `storages` replaces `only`; new `allow-schema-break` |
| Content / Release: `Assets`, `Assets + Data`, `Pack`, `app-version`, `pack` | `Data`, `Assets`, `Data + Assets`; inputs `allow-schema-break`, `runner-type` |

Data releases (`remote-content: data`, `d-…` ids, `data/{version}/`) are unchanged.
The game side needs a v9 content builder (`-contentMode assets|data`, `-contentEmbed`,
`assets-build.json`, `asset-types.json`) and a hub that reads `live.json` schema 4.
Versions published by v8 stay on the storages; v9 neither reads nor deletes them.
