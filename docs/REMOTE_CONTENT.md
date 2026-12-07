# Remote content

Ship Addressables content (asset bundles, game data) without a store update:
CI builds it per platform, uploads it to one or more storages, and the game
downloads it at start-up. The toolkit does the CI half. The game half (the
content builder, the runtime that finds and downloads content) is the
project's, e.g. the GameFoundation `RemoteContent` module, which writes the
`content-build.json` reports described below.

## Storage layout

Every storage holds the same files:

```
{project}/{platform}/bundles/{bundle}                     immutable, content-hashed names shared by every build
{project}/{platform}/builds/{buildId}/catalog_content.*   the catalog of one build
{project}/{platform}/builds/{buildId}/content-build.json  what the build produced (written last: present = complete)
{project}/{platform}/builds/{buildId}/addressables_content_state.bin   full builds: the state a content update needs
{project}/{platform}/channels/{channel}/{baseline}.json   the release manifest a channel serves to one player baseline
```

- **baseline**: the build id of the full content build a player was built with.
  A player only reads manifests of its own baseline; content updates are built
  against that baseline's content state.
- **channel**: dev, staging, prod... A manifest names the build the channel
  serves and the storages to read it from, in priority order. Promote and
  rollback rewrite it (with `--promote-channel` here, or from a hub).
- Bundles and build folders are uploaded with
  `Cache-Control: public, max-age=31536000, immutable`; manifests with
  `max-age=60`, so a promote reaches players within a minute while bundles stay
  in the CDN cache.

## Pipeline

| Run | Inputs of `unity-pipeline.yml` | What happens |
|---|---|---|
| Player + new baseline | `remote-content: full` (leave `build-addressables` off) | each platform job builds its content for its own target, stamps the baseline, builds the player, uploads `ServerData/` as `remote-content-<platform>` |
| Content update | `remote-content: update`, `build-addressables: true`, platform `None`, `content-platform`, `content-baseline`, `content-state-url` | the Addressables job downloads the baseline's state, builds an update for `content-platform`, uploads `remote-content-<platform>` |

Then the caller runs `publish-content.yml` (see
`templates/consumer-12-remote-content.yml`), which downloads every
`remote-content-*` artifact of the run and publishes it.

With `content-mode` set, the Addressables build gets `-buildTarget` for the
platform (never the `StandaloneLinux64` default of a content-only build) and,
on every lane, the command-line arguments `-contentMode full|update` and, for an
update, `-contentBaseline <id> -contentState <path>` (the docker lane passes
them as game-ci `customParameters`). The native lanes also export
`CONTENT_MODE`, `CONTENT_BASELINE` and `CONTENT_STATE`; game-ci does not forward
the environment into its container, so a content builder that must run on both
should read the arguments. `-contentState` is relative to the project folder,
the editor's working directory.

Before the build, `ServerData/` of the project is deleted (a self-hosted runner
would otherwise upload an earlier run's content again); `project-path` must
therefore be a relative path inside the workspace. A `LinuxServer` row of a
`full` run builds as before, without content. The content target platforms are
Android, iOS, WebGL, Windows64 and Linux64.

Tip: with remote content on, set `ADDRESSABLES_*_ENABLED=false`, or the
standalone Addressables job also builds (for Linux) on every push.

## Storages: `CONTENT_TARGETS`

A repository variable, a JSON list. `kind` is `r2`, `s3` or `ccd`;
`public_base_url` is where players read the files (a prefix, or a template with
`{path}`); `priority` orders the storages in a promoted manifest (lowest first).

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
Bundles already present (same hashed name) are skipped on every storage.

## Hub

`hub-url` + secret `HUB_TOKEN`: after publishing, the script POSTs
`{"report": <content-build.json>, "storages": [{"id", "ok", "uploaded", "skipped"}]}`
with `Authorization: Bearer <HUB_TOKEN>`. A failed registration is a warning;
the content is published either way.

## Script

```bash
python3 scripts/content/publish_content.py publish --root ServerData \
  [--targets '<json>'] [--only r2,ccd] [--promote-channel dev] [--hub-url URL] [--dry-run]
python3 scripts/content/publish_content.py fetch-state --url <state url> --out <file>
```

Exit 1 when any storage failed; the other storages are still published.

- With `--promote-channel`, the manifests are written only after every storage
  has received the build, only to the storages that did, and they list every
  configured storage except the ones that failed in this run.
- `--only` re-publishes to some storages (e.g. one that failed); the manifest
  still lists every storage of `CONTENT_TARGETS`. An id that is not in the list
  is an error.
- `publish-content.yml` takes `toolkit-ref` (default `v7`): pass the same ref as
  its `uses:` so the workflow and the script come from one release.
