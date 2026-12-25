#!/usr/bin/env python3
"""
export_build_env.py
Validate the caller's `build-env` input and export it to the Unity build step.

The `build-env` workflow input is a block of newline-separated KEY=VALUE lines.
This script is the single place that parses and validates it. It never takes
the raw text on the command line (an argv is visible in the process list and in
step logs): the workflow hands it over through the BUILD_ENV_INPUT environment
variable.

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
file not writable).

Python 3.8 compatible.
"""

import argparse
import os
import re
import sys

INPUT_VAR = "BUILD_ENV_INPUT"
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
    parser = argparse.ArgumentParser(
        description="Validate the build-env input (read from $%s) and export it "
                    "to $GITHUB_ENV and an env file." % INPUT_VAR)
    parser.add_argument(
        "--env-file", default=None,
        help="Where to write the KEY=VALUE lines "
             "(default: ${GITHUB_WORKSPACE}/%s)." % DEFAULT_ENV_FILE_NAME)
    args = parser.parse_args(argv)

    text = os.environ.get(INPUT_VAR, "")
    pairs, errors = parse(text)

    if errors:
        for number, message in errors:
            print("::error title=Invalid build-env::line %d: %s" % (number, message))
        print("::error title=Invalid build-env::build-env was not exported. "
              "Fix the %d line(s) above; the values are not shown." % len(errors))
        write_outputs(0, "")
        return 1

    if not pairs:
        print("build-env is empty: nothing to export.")
        write_outputs(0, "")
        return 0

    github_env = os.environ.get("GITHUB_ENV", "")
    if not github_env:
        print("::error title=build-env::GITHUB_ENV is not set; this script runs "
              "inside a GitHub Actions step.")
        return 2

    env_file = os.path.abspath(args.env_file or default_env_file())
    body = "".join("%s=%s\n" % (name, value) for name, value in pairs)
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

    write_outputs(len(pairs), env_file)
    print("Exported %d build env variable(s): %s" % (len(pairs), ", ".join(n for n, _ in pairs)))
    print("Env file: %s" % env_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
