"""
Every plain `docker run` of a Unity editor container passes --shm-size.

Unity 6.6+ editors request 1 GiB of /dev/shm. Docker's default is 64 MB, and
the failure does not say "shm": it surfaces as a license activation error. The
size comes from ONE shared default, `dockerShmSize` in
config/unity-build-defaults.json; a workflow or script reads that key instead
of carrying its own copy of the literal.

The scan is default-deny: every `docker run` in .github/workflows/*.yml,
.github/actions/**, scripts/**/*.sh and docker/**/*.sh must pass the flag,
unless ALLOWED_WITHOUT_SHM names it with the reason it never starts the
editor. The game-ci action steps (unity-builder@v5, unity-test-runner@v4.3.2)
are `uses:` steps, not `docker run`, and pass --shm-size themselves.
scripts/docker/run_unity_container.py builds its command as a list and is
pinned by its own tests.
"""

import json
import re
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Tuple

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULTS_FILE = REPO_ROOT / "config" / "unity-build-defaults.json"
CONFIG_KEY = "dockerShmSize"

# (repo-relative file, substring of the joined docker run command, reason).
# Only runs that never start the Unity editor belong here.
ALLOWED_WITHOUT_SHM: List[Tuple[str, str, str]] = [
    (".github/workflows/build-unity-image.yml",
     "test -x /usr/local/bin/entrypoint.sh",
     "checks that the entrypoint file is executable; bash only, no editor"),
    (".github/workflows/scan-unity-image.yml",
     "ghcr.io/regclient/regctl",
     "regctl lists registry tags; not a Unity image"),
    (".github/workflows/scan-unity-image.yml",
     "aquasec/trivy",
     "trivy scans the image from outside; the editor never starts"),
]

# `docker run` in command position: start of line, after a shell operator or
# `$(`, or after a keyword. A mention inside a string or comment does not count.
DOCKER_RUN = re.compile(
    r"(?:^|[;&|(]|\$\(|\b(?:if|then|do|else|exec|time)\s)\s*docker\s+(?:container\s+)?run\b"
)
# The flag's value must be a variable read from the shared key, never a literal.
SHM_FROM_VARIABLE = re.compile(r"""--shm-size(?:=|\s+)["']?\$""")
SHM_ANY = re.compile(r"--shm-size\b")


class DockerRun(NamedTuple):
    path: str       # repo-relative
    where: str      # step name or "file"
    line: int       # 1-based line within the block
    command: str    # joined continuation lines
    block: str      # the whole step run / script text


def _join_command(lines: List[str], start: int) -> str:
    """Join a command's continuation lines (bash `\\`, PowerShell backtick)."""
    parts = []
    i = start
    while i < len(lines):
        text = lines[i].rstrip()
        parts.append(text)
        if not (text.endswith("\\") or text.endswith("`")):
            break
        i += 1
    return "\n".join(parts)


def find_docker_runs(text: str, path: str, where: str) -> List[DockerRun]:
    lines = text.splitlines()
    found = []
    for n, raw in enumerate(lines):
        stripped = raw.strip()
        if stripped.startswith("#"):
            continue
        if DOCKER_RUN.search(stripped):
            found.append(DockerRun(path, where, n + 1, _join_command(lines, n), text))
    return found


def _steps(doc) -> Iterable[dict]:
    if not isinstance(doc, dict):
        return
    for job in (doc.get("jobs") or {}).values():
        for step in (job or {}).get("steps") or []:
            yield step
    for step in ((doc.get("runs") or {}).get("steps") or []):
        yield step


def docker_runs_in_yaml(text: str, path: str) -> List[DockerRun]:
    doc = yaml.safe_load(text) or {}
    found = []
    for step in _steps(doc):
        run = step.get("run")
        if isinstance(run, str):
            found += find_docker_runs(run, path, str(step.get("name") or step.get("id") or "?"))
    return found


def is_allowed(run: DockerRun) -> bool:
    return any(run.path == p and marker in run.command for p, marker, _ in ALLOWED_WITHOUT_SHM)


def violations(runs: Iterable[DockerRun]) -> List[str]:
    """Each docker run that is not allowlisted and does not take its shm size
    from the shared key."""
    out = []
    for run in runs:
        if is_allowed(run):
            continue
        label = f"{run.path} [{run.where}] line {run.line}"
        if not SHM_ANY.search(run.command):
            out.append(f"{label}: docker run without --shm-size")
        elif not SHM_FROM_VARIABLE.search(run.command):
            out.append(f"{label}: --shm-size is a literal; read {CONFIG_KEY} from config/unity-build-defaults.json")
        elif CONFIG_KEY not in run.block:
            out.append(f"{label}: --shm-size is not read from {CONFIG_KEY} in the same step/script")
    return out


def _scanned_files() -> List[Path]:
    files = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
    files += sorted((REPO_ROOT / ".github" / "actions").rglob("*.yml"))
    files += sorted((REPO_ROOT / ".github" / "actions").rglob("*.yaml"))
    files += sorted((REPO_ROOT / ".github" / "actions").rglob("*.sh"))
    files += sorted((REPO_ROOT / "scripts").rglob("*.sh"))
    files += sorted((REPO_ROOT / "docker").rglob("*.sh"))
    return files


def all_docker_runs() -> List[DockerRun]:
    runs = []
    for path in _scanned_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        if path.suffix in (".yml", ".yaml"):
            runs += docker_runs_in_yaml(text, rel)
        else:
            runs += find_docker_runs(text, rel, "file")
    return runs


# ── The shared default ────────────────────────────────────────────────────


def _size_in_bytes(value: str) -> int:
    m = re.fullmatch(r"(\d+)([bkmg]?)", value.strip().lower())
    assert m, f"{CONFIG_KEY} must be a docker size like 1025m, got {value!r}"
    return int(m.group(1)) * {"": 1, "b": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}[m.group(2)]


def test_shared_default_exists_and_covers_unity_6_6():
    defaults = json.loads(DEFAULTS_FILE.read_text(encoding="utf-8"))
    assert CONFIG_KEY in defaults, f"{CONFIG_KEY} missing from config/unity-build-defaults.json"
    assert defaults[CONFIG_KEY] == "1025m"
    # Unity 6.6+ requests exactly 1 GiB; the default must be above it.
    assert _size_in_bytes(defaults[CONFIG_KEY]) > 1024 ** 3


# ── The repository ────────────────────────────────────────────────────────


def test_scan_finds_the_known_editor_runs():
    """The scanner sees the sites this guard exists for; an empty scan would
    pass vacuously."""
    runs = all_docker_runs()
    by_file: Dict[str, int] = {}
    for run in runs:
        by_file[run.path] = by_file.get(run.path, 0) + 1
    assert by_file.get(".github/workflows/reusable-build-platform.yml", 0) >= 1
    assert by_file.get(".github/workflows/unity-generate-license.yml", 0) >= 1
    assert by_file.get(".github/workflows/build-unity-image.yml", 0) >= 4


def test_every_editor_docker_run_passes_shm_size_from_the_shared_key():
    bad = violations(all_docker_runs())
    assert not bad, (
        "Unity 6.6+ needs --shm-size (Docker's 64 MB default fails as a license "
        "activation error). Pass it from config/unity-build-defaults.json "
        f"{CONFIG_KEY}, or allowlist a run that never starts the editor:\n"
        + "\n".join(bad)
    )


@pytest.mark.parametrize("path,marker,reason", ALLOWED_WITHOUT_SHM,
                         ids=[f"{p}:{m}" for p, m, _ in ALLOWED_WITHOUT_SHM])
def test_allowlist_entries_are_live_and_never_start_the_editor(path, marker, reason):
    assert reason.strip(), "every allowlist entry says why"
    matches = [r for r in all_docker_runs() if r.path == path and marker in r.command]
    assert matches, f"stale allowlist entry: no docker run in {path} contains {marker!r}"
    for run in matches:
        assert "unity-editor" not in run.command and "unityci/editor" not in run.command, (
            f"allowlisted run in {path} starts the Unity editor:\n{run.command}"
        )


def test_windows_docker_lane_reads_the_key_and_fails_without_it():
    text = (REPO_ROOT / ".github/workflows/reusable-build-platform.yml").read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    step = next(s for s in _steps(doc) if s.get("name") == "Build with Docker (Windows, native docker run)")
    run = step["run"]
    assert ".toolkit/config/unity-build-defaults.json" in run
    assert "ConvertFrom-Json" in run and f".{CONFIG_KEY}" in run
    before_run = run.split("docker run")[0]
    assert "::error::dockerShmSize is missing" in before_run and "exit 1" in before_run
    assert '"--shm-size=$shmSize"' in run


def test_license_workflow_checks_out_the_toolkit_config():
    text = (REPO_ROOT / ".github/workflows/unity-generate-license.yml").read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    triggers = doc.get("on", doc.get(True))
    for trigger in ("workflow_call", "workflow_dispatch"):
        inputs = triggers[trigger]["inputs"]
        for name in ("toolkit-repo", "toolkit-ref"):
            assert name in inputs, f"{trigger} lacks input {name}"
            assert inputs[name].get("description"), f"{trigger}.{name} needs a description"
            assert inputs[name].get("required") is False, f"{trigger}.{name} must stay optional"
    checkout = next(s for s in _steps(doc) if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert checkout["with"]["path"] == ".toolkit"
    assert "config" in str(checkout["with"].get("sparse-checkout", ""))
    run = next(s for s in _steps(doc) if s.get("id") == "activate")["run"]
    assert ".toolkit/config/unity-build-defaults.json" in run


# ── The guard itself ──────────────────────────────────────────────────────

_SYNTHETIC_WORKFLOW = """
name: synthetic
on: workflow_dispatch
jobs:
  j:
    runs-on: ubuntu-latest
    steps:
      - name: {name}
        run: |
{body}
"""


def _synthetic(name: str, body: str) -> List[DockerRun]:
    indented = "\n".join("          " + line for line in body.strip("\n").splitlines())
    text = _SYNTHETIC_WORKFLOW.format(name=name, body=indented)
    return docker_runs_in_yaml(text, ".github/workflows/synthetic.yml")


def test_guard_catches_an_editor_run_without_the_flag():
    runs = _synthetic("no shm", """
docker run --rm \\
  -v "$(pwd):/project" \\
  unityci/editor:ubuntu-6000.6.0f1-android-3 \\
  unity-editor -batchmode -quit
""")
    assert len(runs) == 1
    bad = violations(runs)
    assert len(bad) == 1 and "without --shm-size" in bad[0]


def test_guard_catches_a_hardcoded_literal():
    runs = _synthetic("literal", """
docker run --rm --shm-size=1025m unityci/editor:ubuntu-6000.6.0f1-android-3 unity-editor -version
""")
    bad = violations(runs)
    assert len(bad) == 1 and "literal" in bad[0]


def test_guard_catches_a_variable_not_read_from_the_shared_key():
    runs = _synthetic("unrelated variable", """
SHM_SIZE=2g
docker run --rm --shm-size="${SHM_SIZE}" unityci/editor:ubuntu-6000.6.0f1-android-3 unity-editor -version
""")
    bad = violations(runs)
    assert len(bad) == 1 and CONFIG_KEY in bad[0]


def test_guard_catches_a_powershell_run_without_the_flag():
    runs = find_docker_runs(
        'docker run --rm `\n  -v "${hostProject}:/project" `\n  $image `\n  bash build.sh\n',
        ".github/workflows/synthetic.yml", "ps")
    assert len(runs) == 1
    assert violations(runs)


def test_guard_accepts_the_shared_key_and_ignores_comments_and_strings():
    runs = _synthetic("ok", """
# docker run in a comment does not count
echo "a docker run mention in a string does not count"
SHM_SIZE="$(jq -r '.dockerShmSize // empty' config/unity-build-defaults.json)"
docker run --rm \\
  --shm-size="${SHM_SIZE}" \\
  unityci/editor:ubuntu-6000.6.0f1-android-3 \\
  unity-editor -version
""")
    assert len(runs) == 1
    assert violations(runs) == []
