"""Workflow contract for resolving caller secrets into the Unity build env."""
from pathlib import Path

import pytest
import yaml


WORKFLOWS = Path(__file__).parent.parent / ".github" / "workflows"
WORKFLOW_NAMES = ("unity-pipeline.yml", "reusable-build-platform.yml")


def load_workflow(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def workflow_inputs(workflow):
    # PyYAML parses the bare `on:` key as True.
    triggers = workflow.get("on") or workflow.get(True) or {}
    return triggers["workflow_call"]["inputs"]


def iter_steps(workflow):
    for job_id, job in workflow["jobs"].items():
        for step in job.get("steps") or []:
            yield job_id, step


def step_named(workflow, name):
    matches = [step for _, step in iter_steps(workflow)
               if step.get("name") == name]
    assert len(matches) == 1, "expected one step named %r" % name
    return matches[0]


@pytest.mark.parametrize("name", WORKFLOW_NAMES)
def test_secret_mapping_input_is_optional_and_defaults_to_empty(name):
    inputs = workflow_inputs(load_workflow(name))
    spec = inputs["build-env-secrets"]
    assert spec["type"] == "string"
    assert spec["required"] is False
    assert spec["default"] == ""
    assert "build-env-secrets" in inputs["build-env"]["description"]
    names = list(inputs)
    assert names.index("build-env-secrets") == names.index("build-env") + 1


def test_pipeline_forwards_secret_mapping_wherever_it_forwards_build_env():
    jobs = load_workflow("unity-pipeline.yml")["jobs"]
    calls = {job_id: job for job_id, job in jobs.items()
             if "build-env" in job.get("with", {})}
    assert set(calls) == {"build-addressables", "build"}
    for job_id, job in calls.items():
        assert job["uses"].endswith("reusable-build-platform.yml"), job_id
        assert job["with"]["build-env"] == "${{ inputs.build-env }}", job_id
        assert job["with"].get("build-env-secrets") == "${{ inputs.build-env-secrets }}", job_id
        # An explicit list of toolkit secrets would discard custom caller names.
        assert job.get("secrets") == "inherit", job_id


def test_unity_tests_keep_their_existing_explicit_secrets():
    job = load_workflow("unity-pipeline.yml")["jobs"]["unity-tests"]
    assert job["secrets"] == {
        name: "${{ secrets.%s }}" % name
        for name in ("UNITY_LICENSE", "UNITY_EMAIL", "UNITY_PASSWORD", "SUBMODULE_SSH_KEY")
    }
    assert "build-env-secrets" not in job["with"]


def test_export_step_receives_inputs_and_secret_json_through_env():
    step = step_named(load_workflow("reusable-build-platform.yml"), "Export build env")
    assert step["env"] == {
        "BUILD_ENV_INPUT": "${{ inputs.build-env }}",
        "BUILD_ENV_SECRETS_MAP": "${{ inputs.build-env-secrets }}",
        "BUILD_ENV_SECRET_VALUES": "${{ toJSON(secrets) }}",
    }
    assert step["id"] == "build-env"
    assert "export_build_env.py" in step["run"]
    assert "${{" not in step["run"]
    assert step["if"] == (
        "${{ (inputs.build-env != '' || inputs.build-env-secrets != '') "
        "&& steps.ios-guard.outputs.blocked != 'true' }}"
    )


def test_cleanup_runs_always_when_either_input_is_set():
    step = step_named(load_workflow("reusable-build-platform.yml"), "Remove build env file")
    assert step["if"] == "${{ always() && (inputs.build-env != '' || inputs.build-env-secrets != '') }}"
    assert "rm -f" in step["run"]
    assert ".toolkit-build-env" in step["run"]


@pytest.mark.parametrize("name", WORKFLOW_NAMES)
def test_run_blocks_do_not_interpolate_secret_mapping_or_values(name):
    for job_id, step in iter_steps(load_workflow(name)):
        run = step.get("run", "")
        location = "%s:%s:%s" % (name, job_id, step.get("name", step.get("id")))
        assert "inputs.build-env-secrets" not in run, location
        assert "toJSON(secrets)" not in run, location
        assert "BUILD_ENV_SECRET_VALUES" not in run, location
