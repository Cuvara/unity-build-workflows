# Build environment variables (`build-env`)

Pass extra environment variables from the caller workflow to the Unity player
build, for a game's own build script that reads them (a backend profile, a
feature switch, a store flavour).

```yaml
jobs:
  pipeline:
    uses: Cuvara/unity-build-workflows/.github/workflows/unity-pipeline.yml@v7
    with:
      build-env: |
        # Which backend the player talks to.
        BUILD_BACKEND_PROFILE=development
        FEATURE_CLOUD_TESTS=on
    secrets: inherit
```

Without `build-env` (the default, an empty string) nothing changes: no step runs,
no file is written, every existing caller behaves as before. For values that
come from GitHub secrets, use `build-env-secrets` instead:
[Secrets in the build env](#secrets-in-the-build-env).

## Format

One `NAME=VALUE` per line.

- Blank lines, and lines whose first non-blank character is `#`, are ignored.
- Surrounding whitespace on a line is trimmed. The value is everything after the
  first `=`, so it may contain `=` and spaces. An empty value (`NAME=`) is allowed.
- `NAME` matches `^[A-Za-z_][A-Za-z0-9_]*$`.
- **No whitespace around the first `=`.** `FOO = bar`, `FOO =bar` and `FOO= bar`
  are rejected, not trimmed: write `NAME=VALUE`. (Spaces inside the value, such as
  `FOO=a b`, are fine.)
- **One line per value.** There are no multiline values and no quoting; quotes
  are part of the value. Encode structured data on one line (JSON, base64).
- A name may appear once (case-insensitively, because Windows treats names that way).

The input is validated before anything is exported. If any line is bad, the
step fails and exports nothing. Each bad line is reported as an
`::error::` annotation with its line number and the reason. **The error output
never shows a value**, and never shows a name that is not a valid identifier,
because a malformed line can be a pasted secret.

## Reserved names

These are rejected (case-insensitively). The toolkit or game-ci sets them, or
they are credentials:

| Rule | Names |
|---|---|
| Prefix | `GITHUB_*`, `RUNNER_*`, `ACTIONS_*`, `INPUT_*` |
| Process | `PATH`, `HOME`, `NODE_OPTIONS` (it injects code into every node-based action or tool a later step starts) |
| Unity activation | `UNITY_LICENSE`, `UNITY_EMAIL`, `UNITY_PASSWORD`, `UNITY_SERIAL`, `UNITY_EDITOR` |
| Set by the toolkit for the build | `BUILD_NUMBER`, `APP_VERSION`, `BUILD_PROFILE`, `BUILD_METHOD`, `BUILD_TARGET`, `BUILD_PATH`, `BUILD_NAME`, `BUILD_OUTPUT_DIR`, `PLATFORM`, `CUSTOM_PARAMETERS`, `PROJECT_PATH`, `ANDROID_EXPORT_TYPE`, `ANDROID_APP_BUNDLE`, `TOOLKIT_BUILD_ENV_FILE` |
| Android signing | `ANDROID_KEYSTORE_PASS`, `ANDROID_KEY_PASS`, `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYALIAS_PASS` |

The list is one constant, `RESERVED_NAMES` / `RESERVED_PREFIXES` in
`scripts/build/export_build_env.py`.

## Not for secrets

`build-env` values are **not secret**. They sit in the caller's workflow file,
appear in the workflow run's inputs and logs, and are written to a plain-text
file in the runner workspace for the length of the job. Do not put a secret
value in `build-env`. To give the build a GitHub secret, use the separate
`build-env-secrets` input: see [Secrets in the build env](#secrets-in-the-build-env).
The reserved list above rejects the credentials the toolkit knows about; it
cannot recognise yours.

## Secrets in the build env

`build-env-secrets` passes a GitHub secret of the caller into the Unity build
environment, by **name**. The caller's workflow file holds the secret's name,
never its value. `unity-pipeline.yml` and `reusable-build-platform.yml` both
take it as an optional string input. Its default is empty, and then nothing
changes: no secret is read and no extra variable is exported.

```yaml
jobs:
  build:
    uses: Cuvara/unity-build-workflows/.github/workflows/unity-pipeline.yml@v7
    with:
      build-env-secrets: |
        CUVARA_BUILD_NAKAMA_KEY=CLOUD_TEST_NAKAMA_SERVER_KEY
    secrets: inherit
```

Here the Unity build sees `CUVARA_BUILD_NAKAMA_KEY` with the value of the
secret `CLOUD_TEST_NAKAMA_SERVER_KEY`. `build-env` and `build-env-secrets` can be
used together.

### Format

One `NAME=SECRET_NAME` per line.

- `NAME` is the environment variable the build sees. `SECRET_NAME` is the name
  of a secret that is visible to the workflow. **Names only: never write a
  value.**
- Blank lines, and lines whose first non-blank character is `#`, are ignored.
  Surrounding whitespace on a line is trimmed.
- `NAME` follows the `build-env` name rules: it matches
  `^[A-Za-z_][A-Za-z0-9_]*$`, is not reserved (see [Reserved names](#reserved-names):
  `GITHUB_*`, `RUNNER_*`, `ACTIONS_*`, `INPUT_*`, and the toolkit and credential
  names), and appears once, case-insensitively.
- `NAME` must not also be a `build-env` name. One variable has one source.
- A secret value that spans several lines is rejected. Encode it on one line
  (for example base64).

The input is validated before anything is exported. If any line is bad, the
step fails and exports nothing. The error output shows the line number and the
reason, and never a value.

### Callers must use `secrets: inherit`

The toolkit reads the secret by name from the secrets the workflow receives.
The caller's job must therefore pass its secrets on with `secrets: inherit`, as
in the example. `unity-pipeline.yml` itself passes `secrets: inherit` to its
`reusable-build-platform.yml` calls, so the secret reaches the build job. A
caller that passes an explicit `secrets:` list does not make `SECRET_NAME`
visible: add `secrets: inherit` instead.

GitHub Actions does not allow the `secrets` context in `jobs.<id>.with`. This
is why the input takes the secret's name and not an expression such as
`${{ secrets.X }}`.

### What happens at build time

The `Export build env` step resolves the lines in
`scripts/build/export_build_env.py`. It reads the lines from
`BUILD_ENV_SECRETS_MAP` and the secret values from `BUILD_ENV_SECRET_VALUES` in
that step's environment (`toJSON(secrets)`), never from the command line.

1. Every non-empty secret value is masked with `::add-mask::` **before any other
   output**, so the value is hidden in every later log line of the job.
2. A secret that is not set, or is empty, is **not an error**. The variable
   `NAME` is exported empty. Empty means "not supplied", and the build must
   treat it that way.
3. The variables are delivered exactly like `build-env`: `$GITHUB_ENV`,
   `docker run --env-file`, and the `.toolkit-build-env` file that
   `BuildEnvironmentLoader` reads on the game-ci lanes (see
   [How each lane receives the variables](#how-each-lane-receives-the-variables)).
   The `Remove build env file` step deletes the file when the job ends, whatever
   the outcome.
4. The log shows variable names and `supplied` or `not supplied`, never a value.

### Security

- The values reach the Unity process environment, and they sit in a plain-text
  file in the runner workspace for the length of the job. Masking only hides
  them in the job log.
- On a self-hosted runner, the operator of that machine can read them.
- Never use this input for a secret that your own build code can print or
  write to a build log, an artifact or the player. A masked value that is
  transformed (split, encoded, hashed) is no longer masked.
- A value that ends up in the player build is not a secret any more. Use the
  input only for values that the build needs and that you accept in that
  environment, for example a server key for a cloud test build.

### Artifact retention for builds with secrets

A build that carries secrets, such as a cloud test build, should keep its
artifacts for **7 days or less**. The toolkit does not change any default for
this. Set the existing repository variable `ARTIFACT_RETENTION_DAYS` (a positive
integer, per [REPOSITORY_VARIABLES.md](REPOSITORY_VARIABLES.md)):

```bash
gh variable set ARTIFACT_RETENTION_DAYS --repo <owner>/<repo> --body "7"
```

Unset, the pipeline tiers retention by build type: release 90 days, staging 14
days, development 7 days. A set value overrides every tier, so it applies to
all builds of the repository. The variable is resolved by the branch flow and
passed to the build jobs as `artifact-retention-days`
([BRANCH_FLOW_CONTRACT.md](BRANCH_FLOW_CONTRACT.md)); there is no `workflow_dispatch`
input for it. Logs and reports always keep 7 days.

## How each lane receives the variables

The `Export build env` step (`reusable-build-platform.yml`) runs once per build
job, after the toolkit build package is installed and Python is available. On a
Windows or macOS self-hosted runner `Ensure Python (self-hosted)` runs whenever
`build-env` is set, whatever the build engine, so the Windows docker lane does
not depend on the Microsoft Store `python3` placeholder. Linux runners ship
`python3`. The step
reads the input from its environment (never from the command line), validates
it, and delivers the variables like this:

| Lane | Delivery | Visible to Unity from |
|---|---|---|
| Self-hosted native (`build-engine=local`, Windows / macOS) | Appended to `$GITHUB_ENV`; the Unity process inherits them | process start |
| Docker on a Windows runner (`Build with Docker (Windows, native docker run)`) | `docker run --env-file <file>`; the file holds only validated `NAME=VALUE` lines, so no value is on the command line | process start |
| game-ci (`Build with GameCI (docker)`, `Build Addressables only (docker)`, the Addressables pre-step) | `game-ci/unity-builder` forwards a fixed list of names to its container and cannot pass others. The toolkit writes the file `.toolkit-build-env` into the workspace, which is mounted into the container, and `BuildEnvironmentLoader` (in `com.company.build-pipeline`, an `[InitializeOnLoad]` class) reads it at editor load, in batch mode only | editor load |

On the game-ci lane the variables are therefore visible to `[InitializeOnLoad]`
code, `-executeMethod` build methods and everything after them, but **not**
earlier: not to Unity package resolution, to `manifest.json` handling or to
anything that runs before the editor loads your scripts. `BuildEnvironmentLoader`
sets a variable only when it is not already set, so it never overrides a value
delivered by another lane, and it logs names only, with a `[BuildEnv]` prefix.
It reads `TOOLKIT_BUILD_ENV_FILE` when that file exists. That path is on the
runner host, so inside the game-ci container it usually does not exist; the
loader then falls back to `${GITHUB_WORKSPACE}/.toolkit-build-env` (the mounted
workspace) and logs which source it used, by name.
It needs the toolkit's Unity package in the project; the workflow installs it
for every build (`docs/TOOLKIT_BUILD_PACKAGE.md`).

The variables also land in `$GITHUB_ENV`, so the later steps of the same job
(manifest, upload, logs) see them too. They do not cross to other jobs.

The export step also writes `TOOLKIT_BUILD_ENV_FILE=<path>` to `$GITHUB_ENV`, and
outputs `count` and `env-file`. The `Remove build env file` step deletes the file
when the job ends, whatever the outcome.

## Reading a variable in the game

```csharp
var profile = Environment.GetEnvironmentVariable("BUILD_BACKEND_PROFILE") ?? "production";
```

## Troubleshooting

| Symptom | Cause |
|---|---|
| `line N: 'X' is reserved` | The name is on the reserved list. Pick another name. |
| `line N: expected NAME=VALUE (a multiline value…)` | A value spans lines, or a line has no `=`. Put the value on one line. |
| `line N: invalid variable name` | The name has a character outside `A-Za-z0-9_`, or starts with a digit. |
| `line N: whitespace around '='; write NAME=VALUE without spaces around '='` | The line has a space or tab before or after the first `=` (`FOO = bar`). Remove it. The name is shown only when it is a valid identifier; the value is never shown. |
| `line N: 'X' is already defined on line M` | The same name appears twice. |
| Variable missing in a game-ci build | It is read before the editor loads scripts (package resolution, a pre-compile step), or the project does not contain the toolkit's Unity package. |
| Variable missing from `--env-file` on a Windows runner | `Export build env` did not run: check that `build-env` or `build-env-secrets` is non-empty and the platform was not blocked by the iOS guard. |
| A `build-env-secrets` variable is empty in the build | The secret named on the right of `=` is not set or is empty (this is "not supplied", not an error), or the caller did not use `secrets: inherit`, or the secret name has a typo. |
