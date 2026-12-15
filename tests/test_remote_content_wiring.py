"""
Remote content wiring (docs/REMOTE_CONTENT.md), toolkit v9: Assets and Data.

Pins how `remote-content` and `embed-assets` flow from unity-pipeline.yml into
reusable-build-platform.yml (the job env, the "Prepare remote content" step,
the Addressables steps of every lane, the "Upload remote content" artifact),
how publish-content.yml reads that artifact back and handles its secrets, and
that the templates only use names the workflows declare. v8's full, update and
pack modes are refused on every lane.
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
TEMPLATES = REPO_ROOT / "templates"
TEMPLATE = TEMPLATES / "consumer-12-content-release.yml"
BUILD_TEMPLATES = (TEMPLATES / "consumer-10-build-development.yml", TEMPLATES / "consumer-11-build-release.yml")
RUN_UNITY_PLAYER = REPO_ROOT / "scripts" / "build" / "run_unity_player.sh"
DOCKER_WINDOWS = REPO_ROOT / "scripts" / "build" / "docker_windows_container.sh"

CONTENT_INPUTS = ("content-mode", "content-target-platform", "content-release-id", "content-data-version")
PIPELINE_INPUTS = ("remote-content", "content-platform", "content-release-id", "content-data-version")
REMOVED_PLATFORM_INPUTS = ("content-baseline", "content-state-url", "content-pack-id")
OLD_MODES = ("full", "update", "pack")
ASSETS_ID = "a-20261208-120000-abcdef"
DATA_ID = "d-20261208-120000-abcdef"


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


# The workflows' bash, run for real (POSIX hosts like CI; Windows skips these).
def _bash():
    return None if os.name == "nt" else shutil.which("bash")


needs_bash = pytest.mark.skipif(_bash() is None, reason="runs the workflow's bash")


# ── reusable-build-platform.yml: inputs and job env ─────────────────────────

@pytest.mark.parametrize("name", CONTENT_INPUTS)
def test_platform_content_inputs_are_optional_strings_defaulting_off(platform_wf, name):
    spec = triggers(platform_wf)["workflow_call"]["inputs"][name]
    assert spec["type"] == "string" and spec["required"] is False and spec["default"] == ""
    assert spec.get("description"), f"{name} has no description"


def test_embed_assets_is_an_optional_boolean_defaulting_off(platform_wf, pipeline_wf):
    for wf in (platform_wf, pipeline_wf):
        spec = triggers(wf)["workflow_call"]["inputs"]["embed-assets"]
        assert spec["type"] == "boolean" and spec["required"] is False and spec["default"] is False
        assert "-contentEmbed" in spec["description"] or "embed" in spec["description"]


@pytest.mark.parametrize("name", REMOVED_PLATFORM_INPUTS)
def test_v8_content_inputs_are_gone(platform_wf, pipeline_wf, name):
    assert name not in triggers(platform_wf)["workflow_call"]["inputs"]
    assert name not in triggers(pipeline_wf)["workflow_call"]["inputs"]


def test_content_env_is_assets_for_an_embedding_player_and_the_input_for_addressables(build_job):
    env = build_job["env"]
    mode = env["CONTENT_MODE"]
    assert mode.startswith("${{ inputs.platform == 'Addressables' && inputs.content-mode ||")
    assert "inputs.embed-assets" in mode and "inputs.platform != 'LinuxServer'" in mode and "'assets'" in mode
    assert "inputs.platform != 'Addressables'" in env["CONTENT_EMBED"] and "'true'" in env["CONTENT_EMBED"]
    assert "inputs.platform != 'LinuxServer'" in env["CONTENT_EMBED"]
    target = env["CONTENT_BUILD_TARGET"]
    assert "inputs.content-target-platform" in target and "inputs.embed-assets && inputs.platform" in target
    assert "CONTENT_RELEASE_ID" not in env, "set by Prepare remote content (made there for Assets)"
    for removed in ("CONTENT_BASELINE", "CONTENT_PACK_ID", "CONTENT_STATE"):
        assert removed not in env


def test_prepare_runs_with_content_and_before_every_addressables_build(build_job):
    prep = step_named(build_job, "Prepare remote content")
    assert prep["id"] == "content-prep"
    assert "env.CONTENT_MODE != ''" in prep["if"] and "inputs.content-mode != ''" in prep["if"]
    at = step_index(build_job, "content-prep")
    for later in ("addressables-pre-docker", "addressables-pre-selfhosted", "build-addressables-docker"):
        assert step_index(build_job, later) > at, f"{later} runs before content-prep"


def test_prepare_uses_no_secret_and_reads_inputs_through_env(build_job):
    prep = step_named(build_job, "Prepare remote content")
    assert "secrets." not in str(prep)
    assert "${{" not in prep["run"], "inputs reach the script through env, not inline expressions"
    assert prep["env"]["RELEASE_ID"] == "${{ inputs.content-release-id }}"


@pytest.mark.parametrize("step_id", ["addressables-pre-selfhosted", "addressables-pre-docker"])
def test_the_addressables_pre_step_runs_for_embedded_assets(build_job, step_id):
    cond = next(s for s in steps_of(build_job) if s.get("id") == step_id)["if"]
    assert "(inputs.build-addressables == true || env.CONTENT_EMBED == 'true')" in cond
    assert "inputs.platform != 'Addressables'" in cond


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
    assert "env.CONTENT_MODE != ''" in cond
    assert "always()" not in cond, "a failed build must not publish half a ServerData/"
    w = step["with"]
    assert w["path"] == "${{ inputs.project-path }}/ServerData/"
    assert w["if-no-files-found"] == "error"
    assert w["name"] == "remote-content-${{ env.CONTENT_BUILD_TARGET }}${{ env.CONTENT_MODE == 'data' && '-data' || '' }}"
    pattern = triggers(publish_wf)["workflow_call"]["inputs"]["artifact-pattern"]["default"]
    assert pattern == "remote-content-*"
    assert step_index(build_job, "content-prep") < steps_of(build_job).index(step)


# ── "Prepare remote content", run for real ──────────────────────────────────

def run_prep(build_job, tmp_path, **env):
    script = step_named(build_job, "Prepare remote content")["run"]
    out = tmp_path / "github_output"
    out.write_text("")
    github_env = tmp_path / "github_env"
    github_env.write_text("")
    full = dict(os.environ, GITHUB_OUTPUT=str(out), GITHUB_ENV=str(github_env), PROJECT="proj",
                PLATFORM="Addressables", INPUT_MODE="", RELEASE_ID="", CONTENT_MODE="", CONTENT_EMBED="",
                CONTENT_BUILD_TARGET="", CONTENT_DATA_VERSION="")
    full.update(env)
    if full["PLATFORM"] == "Addressables" and "INPUT_MODE" not in env:
        full["INPUT_MODE"] = full["CONTENT_MODE"]
    r = subprocess.run([_bash(), "-c", script], cwd=tmp_path, capture_output=True, text=True, env=full)
    outputs = dict(l.split("=", 1) for l in out.read_text().splitlines() if "=" in l)
    exported = dict(l.split("=", 1) for l in github_env.read_text().splitlines() if "=" in l)
    return r, outputs, exported


@needs_bash
@pytest.mark.parametrize("platform,target", [
    ("Android", "Android"), ("iOS", "iOS"), ("WebGL", "WebGL"),
    ("Windows64", "StandaloneWindows64"), ("Linux64", "StandaloneLinux64"),
])
def test_prepare_assets_maps_every_platform(build_job, tmp_path, platform, target):
    (tmp_path / "proj" / "ServerData" / "stale").mkdir(parents=True)
    r, outputs, exported = run_prep(build_job, tmp_path, CONTENT_MODE="assets", CONTENT_BUILD_TARGET=platform,
                                    RELEASE_ID=ASSETS_ID)
    assert r.returncode == 0, r.stdout + r.stderr
    assert outputs == {"target": target, "params": f"-contentMode assets -contentReleaseId {ASSETS_ID}"}
    assert exported == {"CONTENT_RELEASE_ID": ASSETS_ID}, "the native lanes read the id from the environment"
    assert not (tmp_path / "proj" / "ServerData").exists(), "stale content would be uploaded again"


@needs_bash
def test_prepare_embedded_assets_on_a_player_row_makes_a_release_id(build_job, tmp_path):
    r, outputs, exported = run_prep(build_job, tmp_path, PLATFORM="Android", CONTENT_MODE="assets",
                                    CONTENT_EMBED="true", CONTENT_BUILD_TARGET="Android")
    assert r.returncode == 0, r.stdout + r.stderr
    made = exported["CONTENT_RELEASE_ID"]
    assert re.match(r"^a-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$", made)
    assert outputs["params"] == f"-contentMode assets -contentReleaseId {made} -contentEmbed"


@needs_bash
@pytest.mark.parametrize("version,params", [
    ("", f"-contentMode data -contentReleaseId {DATA_ID}"),
    ("0.0.2", f"-contentMode data -contentReleaseId {DATA_ID} -contentDataVersion 0.0.2"),
])
def test_prepare_data_release(build_job, tmp_path, version, params):
    r, outputs, _ = run_prep(build_job, tmp_path, CONTENT_MODE="data", CONTENT_BUILD_TARGET="Android",
                             RELEASE_ID=DATA_ID, CONTENT_DATA_VERSION=version)
    assert r.returncode == 0, r.stdout + r.stderr
    assert outputs == {"target": "Android", "params": params}


@needs_bash
@pytest.mark.parametrize("env,message", [
    *[({"CONTENT_MODE": mode, "CONTENT_BUILD_TARGET": "Android"}, "full, update and pack were removed") for mode in OLD_MODES],
    ({"CONTENT_MODE": "partial", "CONTENT_BUILD_TARGET": "Android"}, "content-mode must be"),
    ({"CONTENT_MODE": "assets", "CONTENT_BUILD_TARGET": "Android", "CONTENT_TRANSFER": "s3"}, "content-transfer must be"),
    ({"PLATFORM": "Android", "INPUT_MODE": "assets", "CONTENT_MODE": "", "CONTENT_BUILD_TARGET": "Android"},
     "content-mode is for platform=Addressables"),
    ({"CONTENT_MODE": "assets"}, "needs content-target-platform"),
    ({"CONTENT_MODE": "assets", "CONTENT_BUILD_TARGET": "LinuxServer"}, "No remote content"),
    ({"CONTENT_MODE": "assets", "CONTENT_BUILD_TARGET": "Android", "RELEASE_ID": DATA_ID}, "like a-"),
    ({"CONTENT_MODE": "assets", "CONTENT_BUILD_TARGET": "Android", "RELEASE_ID": "a-1; rm -rf /"}, "like a-"),
    ({"CONTENT_MODE": "data", "CONTENT_BUILD_TARGET": "Android"}, "like d-"),
    ({"CONTENT_MODE": "data", "CONTENT_BUILD_TARGET": "Android", "RELEASE_ID": ASSETS_ID}, "like d-"),
    ({"CONTENT_MODE": "data", "CONTENT_BUILD_TARGET": "Android", "RELEASE_ID": DATA_ID,
      "CONTENT_DATA_VERSION": "1.0 -executeMethod X"}, "content-data-version may hold"),
    ({"CONTENT_MODE": "assets", "CONTENT_BUILD_TARGET": "Android", "PROJECT": "/"}, "relative path"),
    ({"CONTENT_MODE": "assets", "CONTENT_BUILD_TARGET": "Android", "PROJECT": "../other"}, "relative path"),
    ({"CONTENT_MODE": "assets", "CONTENT_BUILD_TARGET": "Android", "PROJECT": "a/../.."}, "relative path"),
])
def test_prepare_rejects_bad_input_before_deleting_anything(build_job, tmp_path, env, message):
    keep = tmp_path / "ServerData" / "keep"
    keep.mkdir(parents=True)
    keep_proj = tmp_path / "proj" / "ServerData" / "keep"
    keep_proj.mkdir(parents=True)
    r, _, _ = run_prep(build_job, tmp_path, **env)
    assert r.returncode != 0
    assert message in r.stdout + r.stderr
    assert keep.exists() and keep_proj.exists()


@needs_bash
def test_prepare_with_an_empty_project_path_stays_in_the_workspace(build_job, tmp_path):
    (tmp_path / "ServerData").mkdir()
    r, _, _ = run_prep(build_job, tmp_path, CONTENT_MODE="assets", CONTENT_BUILD_TARGET="Android", PROJECT="")
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (tmp_path / "ServerData").exists()


# ── unity-pipeline.yml ───────────────────────────────────────────────────────

@pytest.mark.parametrize("name", PIPELINE_INPUTS)
def test_pipeline_content_inputs_are_optional_strings_defaulting_off(pipeline_wf, name):
    spec = triggers(pipeline_wf)["workflow_call"]["inputs"][name]
    assert spec["type"] == "string" and spec["required"] is False and spec["default"] == ""
    assert spec.get("description")


def test_pipeline_assets_and_data_go_to_the_addressables_job(pipeline_wf):
    w = pipeline_wf["jobs"]["build-addressables"]["with"]
    assert w["platform"] == "Addressables"
    assert w["content-mode"] == "${{ inputs.remote-content }}"
    assert w["content-target-platform"] == "${{ inputs.content-platform }}"
    assert w["content-release-id"] == "${{ inputs.content-release-id }}"
    assert w["content-data-version"] == "${{ inputs.content-data-version }}"
    assert "Data release" in w["node-label"] and "format('Assets {0}'" in w["node-label"]
    assert "embed-assets" not in w


def test_pipeline_embeds_assets_in_every_player_row_but_a_server(pipeline_wf):
    w = pipeline_wf["jobs"]["build"]["with"]
    assert w["embed-assets"] == "${{ inputs.embed-assets && matrix.platform != 'LinuxServer' }}"
    assert "content-mode" not in w, "a player row embeds Assets; content-mode is for the Addressables job"
    assert "remote-content" not in str(w.get("build-addressables", ""))


def test_content_builds_run_on_their_platforms_runner(pipeline_wf):
    text = (WORKFLOWS / "unity-pipeline.yml").read_text(encoding="utf-8")
    assert ("RS_CONTENT_PLATFORM: ${{ (inputs.remote-content == 'assets' || inputs.remote-content == 'data') "
            "&& inputs.content-platform || '' }}") in text


def test_every_content_input_the_pipeline_passes_exists(pipeline_wf, platform_wf):
    declared = triggers(platform_wf)["workflow_call"]["inputs"]
    for job in ("build-addressables", "build"):
        for key in pipeline_wf["jobs"][job]["with"]:
            assert key in declared, f"{job} passes {key}, which reusable-build-platform.yml does not take"


def _pipeline_check(pipeline_wf):
    return step_named(pipeline_wf["jobs"]["resolve-config"], "Check remote content inputs")


def test_pipeline_checks_remote_content_before_planning(pipeline_wf):
    steps = [s.get("name") for s in steps_of(pipeline_wf["jobs"]["resolve-config"])]
    at = steps.index("Check remote content inputs")
    assert at <= 2, "right after the checkout, before any resolver runs"
    assert "${{" not in _pipeline_check(pipeline_wf)["run"]


@needs_bash
@pytest.mark.parametrize("mode,ok", [("", True), ("assets", True), ("data", True),
                                     ("full", False), ("update", False), ("pack", False)])
def test_pipeline_rejects_the_v8_modes(pipeline_wf, mode, ok):
    script = _pipeline_check(pipeline_wf)["run"]
    r = subprocess.run([_bash(), "-c", script], capture_output=True, text=True,
                       env=dict(os.environ, REMOTE_CONTENT=mode, EMBED_ASSETS="false"))
    assert (r.returncode == 0) is ok, r.stdout + r.stderr
    if not ok:
        assert "embed-assets" in r.stdout


# ── Native lanes: run_unity_player.sh ────────────────────────────────────────

def _native(env, platform="Addressables"):
    base = {k: v for k, v in os.environ.items() if not k.startswith("CONTENT_")}
    base.update(UNITY_EDITOR="/bin/true", **env)
    return subprocess.run([_bash(), str(RUN_UNITY_PLAYER), "--platform", platform, "--project", "p",
                           "--host-os", "linux", "--addressables-only", "--dry-run"],
                          capture_output=True, text=True, env=base)


@needs_bash
@pytest.mark.parametrize("platform,target", [
    ("Android", "Android"), ("iOS", "iOS"), ("WebGL", "WebGL"),
    ("Windows64", "StandaloneWindows64"), ("Linux64", "StandaloneLinux64"),
])
def test_native_assets_build_gets_target_and_the_docker_parameters(platform, target):
    r = _native({"CONTENT_BUILD_TARGET": platform, "CONTENT_MODE": "assets", "CONTENT_RELEASE_ID": ASSETS_ID})
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"-buildTarget {target}" in r.stdout
    assert f"-contentMode assets -contentReleaseId {ASSETS_ID}" in r.stdout
    assert "-contentEmbed" not in r.stdout


@needs_bash
def test_native_embedded_assets_before_a_player_pass_content_embed():
    r = _native({"CONTENT_BUILD_TARGET": "Android", "CONTENT_MODE": "assets", "CONTENT_RELEASE_ID": ASSETS_ID,
                 "CONTENT_EMBED": "true", "CONTENT_DATA_VERSION": "0.0.9"}, platform="Android")
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"-contentMode assets -contentReleaseId {ASSETS_ID} -contentEmbed" in r.stdout
    assert "-contentDataVersion" not in r.stdout, "a data version is for data releases only"


@needs_bash
def test_native_data_release_passes_its_version():
    r = _native({"CONTENT_BUILD_TARGET": "iOS", "CONTENT_MODE": "data", "CONTENT_RELEASE_ID": DATA_ID,
                 "CONTENT_DATA_VERSION": "0.0.2"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"-contentMode data -contentReleaseId {DATA_ID} -contentDataVersion 0.0.2" in r.stdout


@needs_bash
@pytest.mark.parametrize("mode", OLD_MODES)
def test_native_lane_rejects_the_v8_modes(mode):
    r = _native({"CONTENT_BUILD_TARGET": "Android", "CONTENT_MODE": mode})
    assert r.returncode != 0
    assert "removed in toolkit v9" in r.stdout + r.stderr


@needs_bash
def test_native_content_build_without_content_mode_is_unchanged():
    r = _native({})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "-buildTarget" not in r.stdout and "-content" not in r.stdout


def test_native_lane_source_has_no_v8_arguments():
    text = RUN_UNITY_PLAYER.read_text(encoding="utf-8")
    for removed in ("-contentBaseline", "-contentPackId"):
        assert removed not in text


@needs_bash
def test_native_assets_build_passes_the_baseline_content_state():
    state = "ContentBaseline/addressables_content_state.bin"
    r = _native({"CONTENT_BUILD_TARGET": "Android", "CONTENT_MODE": "assets", "CONTENT_RELEASE_ID": ASSETS_ID,
                 "CONTENT_STATE": state})
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"-contentState {state}" in r.stdout


@needs_bash
def test_native_data_release_never_passes_a_content_state():
    r = _native({"CONTENT_BUILD_TARGET": "Android", "CONTENT_MODE": "data", "CONTENT_RELEASE_ID": DATA_ID,
                 "CONTENT_STATE": "x.bin"})
    assert "-contentState" not in r.stdout


def test_prepare_fetches_the_assets_baseline_for_remote_assets_only(build_job):
    prep = step_named(build_job, "Prepare remote content")
    run = prep["run"]
    assert "publish_content.py fetch-baseline" in run
    assert '"${CONTENT_MODE}" == "assets" && "${CONTENT_EMBED:-}" != "true"' in run
    assert '"${BASELINE:-latest}" != "none"' in run
    assert '--baseline "${BASELINE:-latest}"' in run
    assert "RemoteContentConfig.asset" in run and '--asset-schema "${SCHEMA}"' in run
    assert run.index('rm -rf "${PROJECT}/ServerData"') < run.index("fetch-baseline")
    assert "-contentState ContentBaseline/addressables_content_state.bin" in run
    assert "CONTENT_STATE=ContentBaseline/addressables_content_state.bin" in run
    for name in ("content-targets", "content-project", "assets-baseline", "assets-baseline-env"):
        assert f"inputs.{name}" in str(prep["env"].values())


def test_pipeline_passes_the_baseline_inputs_to_the_content_build():
    text = (WORKFLOWS / "unity-pipeline.yml").read_text(encoding="utf-8")
    for name in ("content-targets", "content-project", "assets-baseline", "assets-baseline-env"):
        assert f"{name}:" in text and f"${{{{ inputs.{name} }}}}" in text


# ── Docker on a Windows runner ───────────────────────────────────────────────

def test_windows_docker_lane_passes_the_content_environment(platform_wf):
    text = (WORKFLOWS / "reusable-build-platform.yml").read_text(encoding="utf-8")
    assert ("-e CONTENT_MODE -e CONTENT_EMBED -e CONTENT_RELEASE_ID -e CONTENT_DATA_VERSION "
            "-e CONTENT_BUILD_TARGET -e CONTENT_STATE") in text


def test_windows_docker_container_builds_embedded_assets_before_the_player():
    text = DOCKER_WINDOWS.read_text(encoding="utf-8")
    pre = text.index("--addressables-only")
    player = text.index("--build-method \"$BUILD_METHOD\"")
    assert pre < player
    assert 'if [ -n "${CONTENT_MODE:-}" ] && [ "$PLATFORM" != "Addressables" ]' in text


# ── publish-content.yml ──────────────────────────────────────────────────────

def test_publish_inputs_have_descriptions(publish_wf):
    call = triggers(publish_wf)["workflow_call"]
    for name, spec in {**call["inputs"], **call["secrets"]}.items():
        assert spec.get("description"), f"{name} has no description"
    assert call["secrets"]["CONTENT_STORAGE_CREDENTIALS"]["required"] is True
    assert call["secrets"]["HUB_TOKEN"]["required"] is False


def test_publish_v9_interface(publish_wf):
    call = triggers(publish_wf)["workflow_call"]
    inputs = call["inputs"]
    assert {"notes", "storages", "allow-schema-break"} <= set(inputs)
    assert inputs["allow-schema-break"]["type"] == "boolean" and inputs["allow-schema-break"]["default"] is False
    assert inputs["toolkit-ref"]["default"] == "v9"
    for removed in ("baseline-versions", "promote-channel", "only"):
        assert removed not in inputs
    assert "versions" in call["outputs"]
    run = step_named(publish_wf["jobs"]["publish"], "Publish")
    assert run["env"]["ALLOW_SCHEMA_BREAK"] == "${{ inputs.allow-schema-break }}"
    assert run["env"]["STORAGES"] == "${{ inputs.storages }}"
    assert '--only "$STORAGES"' in run["run"] and "--allow-schema-break" in run["run"]
    assert "--baseline-versions" not in run["run"]


@needs_bash
@pytest.mark.parametrize("allow,flag", [("true", True), ("false", False)])
def test_publish_passes_allow_schema_break_only_when_set(publish_wf, tmp_path, allow, flag):
    script = step_named(publish_wf["jobs"]["publish"], "Publish")["run"]
    stub = tmp_path / ".toolkit" / "scripts" / "content"
    stub.mkdir(parents=True)
    (stub / "publish_content.py").write_text("import sys\nprint(' '.join(sys.argv[1:]))\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text("#!/bin/sh\nexit 1\n")
    (bin_dir / "gh").chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", ALLOW_SCHEMA_BREAK=allow, STORAGES="r2",
               NOTES="n", HUB_URL="", GITHUB_OUTPUT=str(tmp_path / "out"), GITHUB_REPOSITORY="o/r", GITHUB_SHA="0")
    r = subprocess.run([_bash(), "-c", script], cwd=tmp_path, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert ("--allow-schema-break" in r.stdout) is flag
    assert "--only r2" in r.stdout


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
    # Job-level, not workflow-level: a nested job may not ask for more than the caller grants (even skipped), so
    # cleanup-artifacts takes the caller's token as granted instead of requesting actions: write.
    assert "permissions" not in publish_wf
    assert publish_wf["jobs"]["publish"]["permissions"] == {"contents": "read", "actions": "read"}
    assert publish_wf["jobs"]["publish"]["runs-on"] == "ubuntu-latest"
    assert "permissions" not in publish_wf["jobs"]["cleanup-artifacts"]
    assert publish_wf["jobs"]["notify"]["permissions"] == {"contents": "read", "actions": "read"}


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


def test_publish_numbers_versions_one_at_a_time_and_never_promotes(publish_wf):
    job = publish_wf["jobs"]["publish"]
    assert job["concurrency"]["group"] == "publish-content-${{ github.repository }}"
    assert job["concurrency"]["cancel-in-progress"] is False
    run = step_named(job, "Publish")["run"]
    assert "--github-output" in run and "--promote-channel" not in run


# ── templates ────────────────────────────────────────────────────────────────

def _check_call(job, wf, name):
    call = triggers(wf)["workflow_call"]
    for key in job.get("with", {}):
        assert key in call["inputs"], f"{name} passes unknown input {key}"
    declared = set((call.get("secrets") or {}).keys())
    for key in job.get("secrets", {}) if isinstance(job.get("secrets"), dict) else ():
        assert key in declared, f"{name} passes undeclared secret {key}"
    for input_name, spec in (call.get("inputs") or {}).items():
        if spec.get("required"):
            assert input_name in job.get("with", {}), f"{name} misses required input {input_name}"


def test_content_release_template_calls_the_workflows_with_names_they_have(pipeline_wf, publish_wf):
    template = load(TEMPLATE)
    _check_call(template["jobs"]["build"], pipeline_wf, "template build")
    _check_call(template["jobs"]["publish"], publish_wf, "template publish")


def test_content_release_template_inputs():
    inputs = triggers(load(TEMPLATE))["workflow_dispatch"]["inputs"]
    assert inputs["content"]["options"] == ["Data", "Assets", "Data + Assets"]
    assert {"platforms", "data-version", "notes", "storages", "allow-schema-break", "runner-type"} <= set(inputs)
    assert inputs["allow-schema-break"]["type"] == "boolean" and inputs["allow-schema-break"]["default"] is False
    for removed in ("app-version", "pack"):
        assert removed not in inputs, "Assets are not tied to an app version; packs were removed"


def test_content_release_template_builds_every_planned_row_and_publishes_after_them():
    template = load(TEMPLATE)
    plan, build, publish = template["jobs"]["plan"], template["jobs"]["build"], template["jobs"]["publish"]
    assert build["uses"].split("@")[0].endswith("/.github/workflows/unity-pipeline.yml")
    assert publish["uses"].split("@")[0].endswith("/.github/workflows/publish-content.yml")
    ref = build["uses"].rsplit("@", 1)[1]
    assert ref == "v9"
    assert publish["uses"].rsplit("@", 1)[1] == ref
    assert publish["with"]["toolkit-ref"] == ref, "the publish script must come from the same ref as the workflow"
    assert build["needs"] == "plan" and publish["needs"] == ["plan", "build"]
    assert publish["with"]["notes"] == "${{ inputs.notes }}"
    assert publish["with"]["storages"] == "${{ inputs.storages }}"
    assert publish["with"]["allow-schema-break"] == "${{ inputs.allow-schema-break }}"
    assert "baseline-versions" not in publish["with"]
    assert build["strategy"]["matrix"] == "${{ fromJSON(needs.plan.outputs.matrix) }}"
    assert build["strategy"]["fail-fast"] is False
    w = build["with"]
    assert w["remote-content"] == "${{ matrix.part }}"
    assert w["build-addressables"] is True and w["platform"] == "None"
    assert w["content-release-id"] == ("${{ matrix.part == 'data' && needs.plan.outputs.data-release-id "
                                       "|| needs.plan.outputs.assets-release-id }}")
    run = plan["steps"][-1]["run"]
    assert 'part: "assets"' in run and 'part: "data"' in run
    assert "resolve-baseline" not in run and "Checkout toolkit" not in [s.get("name") for s in plan["steps"]]
    assert "${{" not in run, "inputs reach the script through env, never inlined"


@needs_bash
@pytest.mark.parametrize("content,platforms,parts", [
    ("Data", "Android + iOS", ["data-Android", "data-iOS"]),
    ("Assets", "Android", ["assets-Android"]),
    ("Data + Assets", "Android + iOS", ["data-Android", "data-iOS", "assets-Android", "assets-iOS"]),
])
def test_content_release_plan_makes_one_id_per_line_for_every_platform(tmp_path, content, platforms, parts):
    import json
    if not shutil.which("jq"):
        pytest.skip("needs jq")
    run = load(TEMPLATE)["jobs"]["plan"]["steps"][-1]["run"]
    out = tmp_path / "out"
    env = dict(os.environ, CONTENT=content, PLATFORMS=platforms, DATA_VERSION="", GITHUB_OUTPUT=str(out),
               GITHUB_STEP_SUMMARY=str(tmp_path / "summary"))
    r = subprocess.run([_bash(), "-c", run], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    outputs = dict(l.split("=", 1) for l in out.read_text().splitlines())
    rows = json.loads(outputs["matrix"])["include"]
    assert [f"{row['part']}-{row['platform']}" for row in rows] == parts
    assert bool(outputs["assets-release-id"]) == ("Assets" in content)
    assert bool(outputs["data-release-id"]) == ("Data" in content)
    if outputs["assets-release-id"]:
        assert re.match(r"^a-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$", outputs["assets-release-id"])
    if outputs["data-release-id"]:
        assert re.match(r"^d-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$", outputs["data-release-id"])


@pytest.mark.parametrize("path", BUILD_TEMPLATES, ids=lambda p: p.name)
def test_build_templates_embed_assets_and_can_publish_them(path, pipeline_wf, publish_wf):
    template = load(path)
    inputs = triggers(template)["workflow_dispatch"]["inputs"]
    # One choice, not three booleans: the forms stay within the dispatch input tripwire.
    content = inputs["content"]
    assert content["type"] == "choice" and content["default"] == "None"
    assert content["options"] == ["None", "Addressables", "Embed Assets", "Embed Assets + publish"]
    assert "build-addressables" not in inputs and "embed-assets" not in inputs
    build = template["jobs"]["build"]
    assert build["with"]["build-addressables"] == "${{ inputs.content == 'Addressables' }}"
    assert build["with"]["embed-assets"] == "${{ startsWith(inputs.content, 'Embed Assets') }}"
    publish = template["jobs"]["publish-assets"]
    assert publish["needs"] == "build"
    assert publish["if"] == "${{ inputs.content == 'Embed Assets + publish' }}"
    assert publish["uses"].rsplit("@", 1)[1] == build["uses"].rsplit("@", 1)[1] == "v9"
    assert publish["with"]["toolkit-ref"] == "v9"
    assert publish["with"]["toolkit-repo"] == build["uses"].split("/.github/")[0]
    _check_call(publish, publish_wf, f"{path.name} publish-assets")


# ── Transfer: artifact | direct, content-publish, and never failing the build ─

def test_transfer_inputs_on_the_platform_and_the_pipeline(platform_wf, pipeline_wf):
    for wf in (platform_wf, pipeline_wf):
        inputs = triggers(wf)["workflow_call"]["inputs"]
        assert inputs["content-publish"]["type"] == "boolean" and inputs["content-publish"]["default"] is True
        assert inputs["content-transfer"]["type"] == "string" and inputs["content-transfer"]["default"] == "artifact"
        assert inputs["content-storages"]["default"] == ""
        secrets = triggers(wf)["workflow_call"]["secrets"]
        assert secrets["CONTENT_STORAGE_CREDENTIALS"]["required"] is False


def test_upload_remote_content_never_fails_the_build_and_honours_publish_and_transfer(build_job):
    step = step_named(build_job, "Upload remote content")
    assert step["continue-on-error"] is True
    assert "inputs.content-publish" in step["if"]
    assert "inputs.content-transfer == 'artifact'" in step["if"]


def test_stage_remote_content_runs_for_direct_and_keeps_the_secret_in_env(build_job):
    step = step_named(build_job, "Stage remote content")
    assert step["id"] == "content-stage" and step["continue-on-error"] is True
    cond = step["if"]
    assert "env.CONTENT_MODE != ''" in cond and "inputs.content-publish" in cond
    assert "inputs.content-transfer == 'direct'" in cond and "always()" not in cond
    assert step["env"]["CONTENT_STORAGE_CREDENTIALS"] == "${{ secrets.CONTENT_STORAGE_CREDENTIALS }}"
    assert "secrets." not in step["run"]
    assert "publish_content.py stage" in step["run"] and "CONTENT_RELEASE_ID" in step["run"]
    steps = steps_of(build_job)
    assert step_index(build_job, "content-prep") < steps.index(step) < step_index(build_job, "ios-find-project")


def test_a_failed_content_upload_is_reported_before_signing(build_job):
    step = step_named(build_job, "Report remote content upload")
    assert "steps.content-upload.outcome == 'failure'" in step["if"]
    assert "steps.content-stage.outcome == 'failure'" in step["if"]
    assert steps_of(build_job).index(step) < step_index(build_job, "ios-find-project")


def test_pipeline_passes_transfer_inputs_and_the_secret_to_both_callees(pipeline_wf):
    callees = [job for job in pipeline_wf["jobs"].values()
               if job.get("uses") == "./.github/workflows/reusable-build-platform.yml"]
    passing = [job for job in callees if "content-transfer" in (job.get("with") or {})]
    assert len(passing) == 2, "the Addressables job and the player matrix"
    for job in passing:
        w = job["with"]
        assert w["content-publish"] == "${{ inputs.content-publish }}"
        assert w["content-transfer"] == "${{ inputs.content-transfer }}"
        assert w["content-storages"] == "${{ inputs.content-storages }}"
        assert w["content-targets"] == "${{ inputs.content-targets }}"
        assert job["secrets"]["CONTENT_STORAGE_CREDENTIALS"] == "${{ secrets.CONTENT_STORAGE_CREDENTIALS }}"


def test_publish_direct_fetches_publishes_cleans_and_reports_missing(publish_wf):
    inputs = triggers(publish_wf)["workflow_call"]["inputs"]
    assert inputs["transfer"]["default"] == "artifact"
    assert inputs["delete-artifacts"]["default"] is False
    assert inputs["staged-platforms"]["default"] == ""
    job = publish_wf["jobs"]["publish"]
    assert step_named(job, "Download content")["if"] == "${{ inputs.transfer == 'artifact' }}"
    fetch = step_named(job, "Fetch staged content")
    assert "fetch-staged" in fetch["run"] and "secrets." not in str(fetch)
    assert "steps.fetch.outputs.found != ''" in step_named(job, "Publish")["if"]
    clean = step_named(job, "Clean staging")
    assert "steps.publish.outcome == 'success'" in clean["if"]
    assert clean["env"]["CONTENT_STORAGE_CREDENTIALS"] == "${{ secrets.CONTENT_STORAGE_CREDENTIALS }}"
    missing = step_named(job, "Missing platforms")
    assert "!cancelled()" in missing["if"] and "exit 1" in missing["run"]
    cleanup = publish_wf["jobs"]["cleanup-artifacts"]
    assert "inputs.delete-artifacts" in cleanup["if"] and "needs.publish.result == 'success'" in cleanup["if"]



def test_player_rows_build_embedded_assets_under_the_callers_release_id(pipeline_wf):
    # CartRougelike run #134: the iOS row made its own a-... id, staged under it, and publish-content
    # (transfer: direct) looked for the caller's id: "No staged content for iOS".
    rows = [job for job in pipeline_wf["jobs"].values()
            if job.get("uses") == "./.github/workflows/reusable-build-platform.yml"
            and "embed-assets" in (job.get("with") or {})]
    assert len(rows) == 1
    rid = rows[0]["with"]["content-release-id"]
    assert "inputs.content-release-id" in rid and "inputs.embed-assets" in rid
    assert "inputs.remote-content != 'data'" in rid, "a d-... data id is not an Assets id"
