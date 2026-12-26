#!/usr/bin/env python3
"""
export_build_env.py
Validate the caller's `build-env` input and export it to the Unity build step.

The `build-env` workflow input is a block of newline-separated KEY=VALUE lines.
This script is the single place that parses and validates it. It never takes
the raw text on the command line (an argv is visible in the process list and in
step logs): the workflow hands it over through the BUILD_ENV_INPUT environment
variable.

The optional BUILD_ENV_SECRETS_MAP contains NAME=SECRET_NAME lines, resolved
case-insensitively against the JSON object in BUILD_ENV_SECRET_VALUES. Only
referenced values are masked, before any diagnostics. Missing or empty secrets
export an empty value; secret values must be single-line strings without NUL.

On success it
  - appends every KEY=VALUE to $GITHUB_ENV, so every later step of the job (the
    native lanes' Unity process included) inherits the variables;
  - writes the same lines to an env file (default
    ${GITHUB_WORKSPACE}/.toolkit-build-env), which the Windows docker lane
    passes to `docker run --env-file` and the game-ci lanes pick up through the
    mounted workspace (BuildEnvironmentLoader in the toolkit's Unity package);
  - appends TOOLKIT_BUILD_ENV_FILE=<path> to $GITHUB_ENV;
  - prints the NAMES it exported, never the values;
  - writes `count=<n>` and `env-file=<path or empty>` to $GITHUB_OUTPUT.

An empty input exports nothing, writes no file, and reports count=0.

On a bad line it exits 1 after reporting every bad line as a
`::error::` annotation that names the line number and the reason. The error
output never contains a value, and never contains a name that is not a valid
identifier, because a malformed line may be a pasted secret.

Usage:
  BUILD_ENV_INPUT=$'A=1\\nB=2' python3 scripts/build/export_build_env.py \\
      [--env-file PATH]

Exit codes: 0 ok, 1 invalid input, 2 environment problem (GITHUB_ENV unset,
file not writable, or invalid secret-values JSON).

Python 3.8 compatible.
"""

import argparse
import json
import os
import re
import sys

INPUT_VAR = "BUILD_ENV_INPUT"
SECRETS_MAP_VAR = "BUILD_ENV_SECRETS_MAP"
SECRET_VALUES_VAR = "BUILD_ENV_SECRET_VALUES"
DEFAULT_ENV_FILE_NAME = ".toolkit-build-env"
ENV_FILE_POINTER_VAR = "TOOLKIT_BUILD_ENV_FILE"

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Names a caller may not set. They are set by the toolkit or by game-ci, or they
# are credentials. A caller-supplied value would either be overwritten, silently
# change what the toolkit builds, or put a secret into a plain-text input.
# Matching is case-insensitive: Windows treats environment names that way.
RESERVED_PREFIXES = ("GITHUB_", "RUNNER_", "ACTIONS_", "INPUT_")
RESERVED_NAMES = frozenset([
    "PATH",
    "HOME",
    # Injects code into every node-based action or tool a later step starts
    # (e.g. `--require` / `--import` run before the tool's own code).
    "NODE_OPTIONS",
    "UNITY_LICENSE",
    "UNITY_EMAIL",
    "UNITY_PASSWORD",
    "UNITY_SERIAL",
    "UNITY_EDITOR",
    "BUILD_NUMBER",
    "APP_VERSION",
    "BUILD_PROFILE",
    "BUILD_METHOD",
    "BUILD_TARGET",
    "BUILD_PATH",
    "BUILD_NAME",
    "BUILD_OUTPUT_DIR",
    "PLATFORM",
    "CUSTOM_PARAMETERS",
    "PROJECT_PATH",
    "ANDROID_EXPORT_TYPE",
    "ANDROID_APP_BUNDLE",
    "ANDROID_KEYSTORE_PASS",
    "ANDROID_KEY_PASS",
    "ANDROID_KEYSTORE_BASE64",
    "ANDROID_KEYALIAS_PASS",
    ENV_FILE_POINTER_VAR,
])


def is_reserved(name):
    """True when `name` may not be set through build-env."""
    upper = name.upper()
    return upper in RESERVED_NAMES or upper.startswith(RESERVED_PREFIXES)


def parse(text):
    """Parse the input text.

    Returns (pairs, errors): `pairs` is a list of (name, value) in input order,
    `errors` a list of (line_number, message). Messages never contain a value.
    """
    pairs = []
    errors = []
    seen = {}
    lines = text.replace("\r\n", "\n").split("\n")
    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "\r" in line or "\x00" in line:
            errors.append((number, "contains a carriage return or NUL character; "
                                   "values must be a single line"))
            continue
        name, sep, value = line.partition("=")
        if not sep:
            errors.append((number, "expected NAME=VALUE (a multiline value, or a "
                                   "line without '=', is not supported)"))
            continue
        if name[-1:].isspace() or value[:1].isspace():
            # `FOO = bar`, `FOO =bar`, `FOO= bar`: a shell-style habit that would
            # otherwise surface as a confusing "invalid variable name" or end up as
            # a value with a leading space. The value is never echoed; the name is
            # shown only when it is a valid identifier once the space is removed.
            stripped = name.strip()
            shown = " (variable '%s')" % stripped if NAME_RE.match(stripped) else ""
            errors.append((number, "whitespace around '='%s; write NAME=VALUE "
                                   "without spaces around '='" % shown))
            continue
        if not NAME_RE.match(name):
            errors.append((number, "invalid variable name; use letters, digits "
                                   "and '_', not starting with a digit"))
            continue
        if is_reserved(name):
            errors.append((number, "'%s' is reserved: the toolkit, game-ci or the "
                                   "runner sets it, or it is a credential" % name))
            continue
        key = name.upper()
        if key in seen:
            errors.append((number, "'%s' is already defined on line %d" % (name, seen[key])))
            continue
        seen[key] = number
        pairs.append((name, value))
    return pairs, errors


def _secret_map_lines(text):
    lines = text.replace("\r\n", "\n").split("\n")
    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, secret_name = line.partition("=")
        yield number, name, sep, secret_name


def parse_secret_map(text, build_env_pairs=()):
    """Return (entries, errors), without including a secret name in errors.

    Entries are (line_number, name, secret_name); errors are (line_number,
    message), as in parse(). Only valid variable names may appear in messages.
    """
    entries = []
    errors = []
    seen = {}
    build_names = {name.upper() for name, _ in build_env_pairs}
    for number, name, sep, secret_name in _secret_map_lines(text):
        if not sep:
            errors.append((number, "expected NAME=SECRET_NAME (a line without "
                                   "'=' is not supported)"))
            continue
        if not NAME_RE.fullmatch(name):
            errors.append((number, "invalid variable name; use letters, digits "
                                   "and '_', not starting with a digit"))
            continue
        if is_reserved(name):
            errors.append((number, "'%s' is reserved: the toolkit, game-ci or the "
                                   "runner sets it, or it is a credential" % name))
            continue
        key = name.upper()
        if key in seen:
            errors.append((number, "'%s' is already defined on line %d" % (name, seen[key])))
            continue
        seen[key] = number
        if key in build_names:
            errors.append((number, "'%s' is defined in both build-env and "
                                   "build-env-secrets" % name))
            continue
        if not NAME_RE.fullmatch(secret_name):
            errors.append((number, "'%s' has an invalid secret name; use letters, "
                                   "digits and '_', not starting with a digit" % name))
            continue
        if secret_name.upper().startswith("GITHUB_"):
            errors.append((number, "'%s' references a reserved GitHub secret" % name))
            continue
        entries.append((number, name, secret_name))
    return entries, errors


def _mask_secret_values(text, secret_values):
    """Mask all referenced strings, including references on invalid map lines."""
    # Inspect keys for case-insensitive lookup, but read only referenced values.
    keys = {key.upper(): key for key in secret_values}
    resolved = {}
    for _, _, sep, secret_name in _secret_map_lines(text):
        if not sep or not NAME_RE.fullmatch(secret_name):
            continue
        key = secret_name.upper()
        value = secret_values[keys[key]] if key in keys else ""
        value = value if isinstance(value, str) else ""
        resolved[key] = value
        if not value:
            continue
        # Escape command data so multiline values cannot inject workflow commands
        # or appear on an unmasked physical output line.
        escaped = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print("::add-mask::%s" % escaped, flush=True)
        if "\n" in value:
            for line in value.split("\n"):
                line = line.replace("\r", "")
                if line:
                    print("::add-mask::%s" % line.replace("%", "%25"), flush=True)
    return resolved


def _append(path, text):
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def default_env_file():
    workspace = os.environ.get("GITHUB_WORKSPACE", "")
    return os.path.join(workspace, DEFAULT_ENV_FILE_NAME) if workspace else DEFAULT_ENV_FILE_NAME


def write_outputs(count, env_file):
    out = os.environ.get("GITHUB_OUTPUT", "")
    if out:
        _append(out, "count=%d\nenv-file=%s\n" % (count, env_file))


def main(argv=None):
    text = os.environ.get(INPUT_VAR, "")
    pairs, errors = parse(text)
    secret_text = os.environ.get(SECRETS_MAP_VAR, "")
    secret_entries, secret_errors = parse_secret_map(secret_text, pairs)
    resolved = {}
    if secret_text.strip():
        try:
            secret_values = json.loads(os.environ.get(SECRET_VALUES_VAR, "") or "{}")
        except ValueError:
            print("::error title=build-env-secrets::BUILD_ENV_SECRET_VALUES must "
                  "contain a JSON object; its contents are not shown.")
            write_outputs(0, "")
            return 2
        if not isinstance(secret_values, dict):
            print("::error title=build-env-secrets::BUILD_ENV_SECRET_VALUES must "
                  "contain a JSON object; its contents are not shown.")
            write_outputs(0, "")
            return 2
        resolved = _mask_secret_values(secret_text, secret_values)

    secret_pairs = []
    for number, name, secret_name in secret_entries:
        value = resolved.get(secret_name.upper(), "")
        if "\n" in value or "\r" in value or "\x00" in value:
            secret_errors.append((number, "'%s' contains a newline, carriage return "
                                          "or NUL character; secret values must "
                                          "be a single line" % name))
            continue
        secret_pairs.append((name, value))

    parser = argparse.ArgumentParser(
        description="Validate the build-env input (read from $%s) and export it "
                    "to $GITHUB_ENV and an env file." % INPUT_VAR)
    parser.add_argument(
        "--env-file", default=None,
        help="Where to write the KEY=VALUE lines "
             "(default: ${GITHUB_WORKSPACE}/%s)." % DEFAULT_ENV_FILE_NAME)
    args = parser.parse_args(argv)

    if errors:
        for number, message in errors:
            print("::error title=Invalid build-env::line %d: %s" % (number, message))
        print("::error title=Invalid build-env::build-env was not exported. "
              "Fix the %d line(s) above; the values are not shown." % len(errors))
    if secret_errors:
        for number, message in secret_errors:
            print("::error title=Invalid build-env-secrets::line %d: %s" % (number, message))
        print("::error title=Invalid build-env-secrets::build-env-secrets was not exported. "
              "Fix the %d line(s) above; the values are not shown." % len(secret_errors))
    if errors or secret_errors:
        write_outputs(0, "")
        return 1

    all_pairs = pairs + secret_pairs
    if not all_pairs:
        print("build-env is empty: nothing to export.")
        write_outputs(0, "")
        return 0

    github_env = os.environ.get("GITHUB_ENV", "")
    if not github_env:
        print("::error title=build-env::GITHUB_ENV is not set; this script runs "
              "inside a GitHub Actions step.")
        return 2

    env_file = os.path.abspath(args.env_file or default_env_file())
    body = "".join("%s=%s\n" % (name, value) for name, value in all_pairs)
    try:
        parent = os.path.dirname(env_file)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(env_file, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(body)
        try:
            os.chmod(env_file, 0o600)
        except OSError:
            pass  # best effort: not every file system supports modes
        _append(github_env, body + "%s=%s\n" % (ENV_FILE_POINTER_VAR, env_file))
    except OSError as exc:
        print("::error title=build-env::cannot write the build env file: %s" % exc.strerror)
        return 2

    write_outputs(len(all_pairs), env_file)
    if pairs:
        print("Exported %d build env variable(s): %s" % (len(pairs), ", ".join(n for n, _ in pairs)))
    for name, value in secret_pairs:
        print("%s: %s" % (name, "supplied" if value else "not supplied"))
    print("Env file: %s" % env_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
