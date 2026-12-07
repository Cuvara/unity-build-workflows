"""
Remote content wiring (docs/REMOTE_CONTENT.md).

Pins how `remote-content` flows from unity-pipeline.yml into
reusable-build-platform.yml (the "Prepare remote content" step, the docker
Addressables steps, the "Upload remote content" artifact), how
publish-content.yml reads that artifact back and handles its secrets, and that
the caller template only uses names the workflows declare.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
TEMPLATE = REPO_ROOT / "templates" / "consumer-12-remote-content.yml"
RUN_UNITY_PLAYER = REPO_ROOT / "scripts" / "build" / "run_unity_player.sh"

CONTENT_INPUTS = ("content-mode", "content-baseline", "content-state-url", "content-target-platform")
PIPELINE_INPUTS = ("remote-content", "content-platform", "content-baseline", "content-state-url")


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def triggers(doc):
    return doc.get("on") or doc.get(True) or {}


def steps_of(job):
    return job.get("steps") or []


def step_named(job, name):
    matches = [s for s in steps_of(job) if s.get("name") == name]
    assert len(matches) == 1, f"expected one step named {name!r}, found {len(matches)}"
    return matches[0]


def step_index(job, step_id):
    for i, step in enumerate(steps_of(job)):
        if step.get("id") == step_id:
            return i
    raise AssertionError(f"no step with id {step_id!r}")


@pytest.fixture(scope="module")
def platform_wf():
    return load(WORKFLOWS / "reusable-build-platform.yml")


@pytest.fixture(scope="module")
def build_job(platform_wf):
    jobs = platform_wf["jobs"]
    return next(j for j in jobs.values() if any(s.get("id") == "content-prep" for s in steps_of(j)))


@pytest.fixture(scope="module")
def pipeline_wf():
    return load(WORKFLOWS / "unity-pipeline.yml")


@pytest.fixture(scope="module")
def publish_wf():
    return load(WORKFLOWS / "publish-content.yml")


# ── reusable-build-platform.yml ──────────────────────────────────────────────

@pytest.mark.parametrize("name", CONTENT_INPUTS)
def test_platform_content_inputs_are_optional_strings_defaulting_off(platform_wf, name):
    spec = triggers(platform_wf)["workflow_call"]["inputs"][name]
    assert spec["type"] == "string" and spec["required"] is False and spec["default"] == ""
    assert spec.get("description"), f"{name} has no description"


def test_content_env_is_job_level_and_off_without_content_mode(build_job):
    env = build_job["env"]
    assert env["CONTENT_MODE"] == "${{ inputs.content-mode }}"
    assert env["CONTENT_BASELINE"] == "${{ inputs.content-baseline }}"
    target = env["CONTENT_BUILD_TARGET"]
    assert target.startswith("${{ inputs.content-mode != '' &&"), "an ordinary build must get no -buildTarget"
    assert "inputs.content-target-platform" in target and "inputs.platform" in target


def test_prepare_runs_only_with_content_mode_and_before_every_addressables_build(build_job):
    prep = step_named(build_job, "Prepare remote content")
    assert prep["id"] == "content-prep"
    assert "inputs.content-mode != ''" in prep["if"]
    at = step_index(build_job, "content-prep")
    for later in ("addressables-pre-docker", "addressables-pre-selfhosted", "build-addressables-docker"):
        assert step_index(build_job, later) > at, f"{later} runs before content-prep"


def test_prepare_uses_no_secret_and_reads_inputs_through_env(build_job):
    prep = step_named(build_job, "Prepare remote content")
    assert "secrets." not in str(prep)
    assert "${{" not in prep["run"], "inputs reach the script through env, not inline expressions"


@pytest.mark.parametrize("step_id", ["addressables-pre-docker", "build-addressables-docker"])
def test_docker_addressables_steps_take_target_and_parameters_from_prep(build_job, step_id):
    step = next(s for s in steps_of(build_job) if s.get("id") == step_id)
    assert step["uses"].startswith("game-ci/unity-builder@")
    w = step["with"]
    # Without content-prep (an ordinary build) the target is the old default and
    # customParameters is empty, which is game-ci's own default.
    assert w["targetPlatform"] == "${{ steps.content-prep.outputs.target || 'StandaloneLinux64' }}"
    assert w["customParameters"] == "${{ steps.content-prep.outputs.params }}"


def test_upload_remote_content_only_on_success_and_matches_publish(build_job, publish_wf):
    step = step_named(build_job, "Upload remote content")
    cond = step["if"]
    assert "inputs.content-mode != ''" in cond
    assert "always()" not in cond, "a failed build must not publish half a ServerData/"
    w = step["with"]
    assert w["path"] == "${{ inputs.project-path }}/ServerData/"
    assert w["if-no-files-found"] == "error"
    assert w["name"].startswith("remote-content-")
    pattern = triggers(publish_wf)["workflow_call"]["inputs"]["artifact-pattern"]["default"]
    assert pattern == "remote-content-*"
    assert step_index(build_job, "content-prep") < steps_of(build_job).index(step)


# The step's script, run for real (bash; POSIX hosts like CI).
def _bash():
    return None if os.name == "nt" else shutil.which("bash")


needs_bash = pytest.mark.skipif(_bash() is None, reason="runs the step's bash script")


def run_prep(build_job, tmp_path, **env):
    script = step_named(build_job, "Prepare remote content")["run"]
    out = tmp_path / "github_output"
    out.write_text("")
    full = dict(os.environ, GITHUB_OUTPUT=str(out), GITHUB_ENV=str(tmp_path / "github_env"),
                CONTENT_MODE="", CONTENT_BASELINE="", CONTENT_BUILD_TARGET="", STATE_URL="", PROJECT="proj")
    full.update(env)
    r = subprocess.run([_bash(), "-c", script], cwd=tmp_path, capture_output=True, text=True, env=full)
    outputs = dict(l.split("=", 1) for l in out.read_text().splitlines() if "=" in l)
    return r, outputs


@needs_bash
@pytest.mark.parametrize("platform,target", [
    ("Android", "Android"), ("iOS", "iOS"), ("WebGL", "WebGL"),
    ("Windows64", "StandaloneWindows64"), ("Linux64", "StandaloneLinux64"),
])
def test_prepare_maps_every_platform(build_job, tmp_path, platform, target):
    (tmp_path / "proj" / "ServerData" / "stale").mkdir(parents=True)
    r, outputs = run_prep(build_job, tmp_path, CONTENT_MODE="full", CONTENT_BUILD_TARGET=platform)
    assert r.returncode == 0, r.stdout + r.stderr
    assert outputs == {"target": target, "params": "-contentMode full"}
    assert not (tmp_path / "proj" / "ServerData").exists(), "stale content would be uploaded again"


@needs_bash
@pytest.mark.parametrize("env,message", [
    ({"CONTENT_MODE": "partial", "CONTENT_BUILD_TARGET": "Android"}, "content-mode must be"),
    ({"CONTENT_MODE": "full"}, "needs content-target-platform"),
    ({"CONTENT_MODE": "full", "CONTENT_BUILD_TARGET": "LinuxServer"}, "No remote content"),
    ({"CONTENT_MODE": "update", "CONTENT_BUILD_TARGET": "Android"}, "needs content-baseline"),
    ({"CONTENT_MODE": "full", "CONTENT_BUILD_TARGET": "Android", "PROJECT": "/"}, "relative path"),
    ({"CONTENT_MODE": "full", "CONTENT_BUILD_TARGET": "Android", "PROJECT": "../other"}, "relative path"),
    ({"CONTENT_MODE": "full", "CONTENT_BUILD_TARGET": "Android", "PROJECT": "a/../.."}, "relative path"),
])
def test_prepare_rejects_bad_input_before_deleting_anything(build_job, tmp_path, env, message):
    keep = tmp_path / "ServerData" / "keep"
    keep.mkdir(parents=True)
    r, _ = run_prep(build_job, tmp_path, **env)
    assert r.returncode != 0
    assert message in r.stdout + r.stderr
    assert keep.exists()


@needs_bash
def test_prepare_with_an_empty_project_path_stays_in_the_workspace(build_job, tmp_path):
    (tmp_path / "ServerData").mkdir()
    r, _ = run_prep(build_job, tmp_path, CONTENT_MODE="full", CONTENT_BUILD_TARGET="Android", PROJECT="")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (tmp_path / "ServerData").exists()


# ── unity-pipeline.yml ───────────────────────────────────────────────────────

@pytest.mark.parametrize("name", PIPELINE_INPUTS)
def test_pipeline_content_inputs_are_optional_strings_defaulting_off(pipeline_wf, name):
    spec = triggers(pipeline_wf)["workflow_call"]["inputs"][name]
    assert spec["type"] == "string" and spec["required"] is False and spec["default"] == ""
    assert spec.get("description")


def test_pipeline_update_goes_to_the_addressables_job(pipeline_wf):
    w = pipeline_wf["jobs"]["build-addressables"]["with"]
    assert w["platform"] == "Addressables"
    assert w["content-mode"] == "${{ inputs.remote-content == 'update' && 'update' || '' }}"
    assert w["content-baseline"] == "${{ inputs.content-baseline }}"
    assert w["content-state-url"] == "${{ inputs.content-state-url }}"
    assert w["content-target-platform"] == "${{ inputs.content-platform }}"


def test_pipeline_full_goes_to_every_player_row_but_a_server(pipeline_wf):
    w = pipeline_wf["jobs"]["build"]["with"]
    for key in ("build-addressables", "content-mode"):
        assert "inputs.remote-content == 'full'" in w[key]
        assert "matrix.platform != 'LinuxServer'" in w[key]
    assert w["content-mode"].endswith("&& 'full' || '' }}")


def test_every_content_input_the_pipeline_passes_exists(pipeline_wf, platform_wf):
    declared = triggers(platform_wf)["workflow_call"]["inputs"]
    for job in ("build-addressables", "build"):
        for key in pipeline_wf["jobs"][job]["with"]:
            assert key in declared, f"{job} passes {key}, which reusable-build-platform.yml does not take"


# ── run_unity_player.sh (native lanes) ───────────────────────────────────────

@needs_bash
@pytest.mark.parametrize("platform,target", [
    ("Android", "Android"), ("iOS", "iOS"), ("WebGL", "WebGL"),
    ("Windows64", "StandaloneWindows64"), ("Linux64", "StandaloneLinux64"),
])
def test_native_content_build_gets_target_and_the_docker_parameters(tmp_path, platform, target):
    env = dict(os.environ, UNITY_EDITOR="/bin/true", CONTENT_BUILD_TARGET=platform,
               CONTENT_MODE="update", CONTENT_BASELINE="b1", CONTENT_STATE="RemoteContentState/s.bin")
    r = subprocess.run([_bash(), str(RUN_UNITY_PLAYER), "--platform", "Addressables", "--project", "p",
                        "--host-os", "linux", "--dry-run"], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    out = r.stdout
    assert f"-buildTarget {target}" in out
    assert "-contentMode update -contentBaseline b1 -contentState RemoteContentState/s.bin" in out


@needs_bash
def test_native_content_build_without_content_mode_is_unchanged(tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CONTENT_")}
    env["UNITY_EDITOR"] = "/bin/true"
    r = subprocess.run([_bash(), str(RUN_UNITY_PLAYER), "--platform", "Addressables", "--project", "p",
                        "--host-os", "linux", "--dry-run"], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "-buildTarget" not in r.stdout and "-content" not in r.stdout


# ── publish-content.yml ──────────────────────────────────────────────────────

def test_publish_inputs_have_descriptions(publish_wf):
    call = triggers(publish_wf)["workflow_call"]
    for name, spec in {**call["inputs"], **call["secrets"]}.items():
        assert spec.get("description"), f"{name} has no description"
    assert call["secrets"]["CONTENT_STORAGE_CREDENTIALS"]["required"] is True
    assert call["secrets"]["HUB_TOKEN"]["required"] is False


def test_publish_reads_secrets_only_through_env(publish_wf):
    job = publish_wf["jobs"]["publish"]
    for step in steps_of(job):
        assert "secrets." not in str(step.get("run", "")), f"{step.get('name')}: secret inline in run"
        assert "secrets." not in str(step.get("with", "")), f"{step.get('name')}: secret passed to an action"
    publish = step_named(job, "Publish")
    assert publish["env"]["CONTENT_STORAGE_CREDENTIALS"] == "${{ secrets.CONTENT_STORAGE_CREDENTIALS }}"
    assert publish["env"]["HUB_TOKEN"] == "${{ secrets.HUB_TOKEN }}"
    assert "--credentials-env" not in publish["run"] and "--hub-token-env" not in publish["run"]


def test_publish_runs_on_a_hosted_runner_with_read_only_permissions(publish_wf):
    assert publish_wf["permissions"] == {"contents": "read", "actions": "read"}
    assert publish_wf["jobs"]["publish"]["runs-on"] == "ubuntu-latest"


def test_publish_merges_every_platform_into_one_server_data(publish_wf):
    job = publish_wf["jobs"]["publish"]
    download = step_named(job, "Download content")
    assert download["uses"].startswith("actions/download-artifact@")
    assert download["with"]["merge-multiple"] is True
    assert download["with"]["path"] == "ServerData"
    assert "${{ inputs.artifact-pattern }}" == download["with"]["pattern"]
    assert "--root ServerData" in step_named(job, "Publish")["run"]


def test_publish_checks_out_the_script_without_credentials(publish_wf):
    checkout = step_named(publish_wf["jobs"]["publish"], "Checkout toolkit")
    assert checkout["with"]["persist-credentials"] is False
    assert "scripts/content" in str(checkout["with"]["sparse-checkout"])
    assert "scripts/content/publish_content.py" in step_named(publish_wf["jobs"]["publish"], "Publish")["run"]


# ── templates/consumer-12-remote-content.yml ─────────────────────────────────

def test_template_calls_the_workflows_with_names_they_have(pipeline_wf, publish_wf):
    template = load(TEMPLATE)
    for job_name, wf in (("build", pipeline_wf), ("publish", publish_wf)):
        job = template["jobs"][job_name]
        call = triggers(wf)["workflow_call"]
        for key in job.get("with", {}):
            assert key in call["inputs"], f"template {job_name} passes unknown input {key}"
        declared = set((call.get("secrets") or {}).keys())
        for key in job.get("secrets", {}):
            assert key in declared, f"template {job_name} passes undeclared secret {key}"
        for name, spec in (call.get("inputs") or {}).items():
            if spec.get("required"):
                assert name in job.get("with", {}), f"template {job_name} misses required input {name}"


def test_template_builds_an_update_and_publishes_after_it():
    template = load(TEMPLATE)
    build, publish = template["jobs"]["build"], template["jobs"]["publish"]
    assert build["uses"].split("@")[0].endswith("/.github/workflows/unity-pipeline.yml")
    assert publish["uses"].split("@")[0].endswith("/.github/workflows/publish-content.yml")
    assert build["uses"].rsplit("@", 1)[1] == publish["uses"].rsplit("@", 1)[1]
    assert publish["with"]["toolkit-ref"] == publish["uses"].rsplit("@", 1)[1], \
        "the publish script must come from the same ref as the workflow"
    assert build["with"]["remote-content"] == "update"
    assert build["with"]["build-addressables"] is True
    assert build["with"]["platform"] == "None"
    assert publish["needs"] == "build"
    assert re.search(r"/builds/\$\{\{ inputs\.baseline \}\}/addressables_content_state\.bin$",
                     build["with"]["content-state-url"])
