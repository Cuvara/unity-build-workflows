"""Execute the inline NUnit parser and job verdict on representative results."""

import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest
import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/reusable-unity-tests.yml"


@pytest.fixture
def scripts():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = {
        step["name"]: step["run"]
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "run" in step
    }
    return steps["Parse test results"], steps["Set result output"]


@pytest.fixture
def bash():
    executable = shutil.which("bash")
    if executable is None:
        pytest.skip("bash is not installed")
    return executable


def run_script(bash, script, cwd, output_name):
    output = cwd / output_name
    # A relative path also works when Git Bash receives a Windows cwd.
    env = dict(os.environ, GITHUB_OUTPUT=output_name)
    completed = subprocess.run(
        [bash, "--noprofile", "--norc", "-o", "pipefail", "-c", script],
        cwd=str(cwd), env=env, capture_output=True, text=True, timeout=30,
    )
    outputs = dict(
        line.split("=", 1) for line in output.read_text().splitlines()
    ) if output.exists() else {}
    return completed, outputs


def write_xml(tmp_path, name, contents):
    directory = tmp_path / "test-results"
    directory.mkdir(exist_ok=True)
    path = directory / name
    path.write_bytes(contents.encode("utf-8"))
    return path


def xml(passed, failed, nested=""):
    return (
        '<?xml version="1.0"?>\n'
        '<test-run id="2" testcasecount="3898" result="Failed(Child)" '
        'total="{total}" passed="{passed}" failed="{failed}" '
        'inconclusive="0" skipped="1">\n{nested}</test-run>\n'
    ).format(total=passed + failed + 1, passed=passed, failed=failed, nested=nested)


@pytest.fixture
def large_xml(tmp_path):
    nested = (
        '<test-suite passed="1" failed="0"><test-case name="example" '
        'result="Passed" passed="1" failed="0" /></test-suite>\n'
    ) * 12000
    # Match the reported root counts, including the skipped case.
    contents = xml(3893, 4, nested)
    return write_xml(tmp_path, "EditMode.xml", contents)


def verdict(bash, scripts, tmp_path, outputs):
    script = scripts[1]
    for name in ("tests-failed", "results-found", "parse-error"):
        script = script.replace(
            "${{ steps.parse-results.outputs." + name + " }}", outputs.get(name, "")
        )
    script = script.replace("${{ inputs.test-mode }}", "All")
    assert "${{" not in script
    return run_script(bash, script, tmp_path, "verdict-output")


def assert_verdict(bash, scripts, tmp_path, outputs, expected):
    completed, result = verdict(bash, scripts, tmp_path, outputs)
    assert result == {"result": expected, "artifact-name": "unity-tests-All"}
    assert (completed.returncode == 0) == (expected == "success"), completed.stderr


def test_large_failing_results(bash, scripts, tmp_path, large_xml):
    write_xml(tmp_path, "PlayMode.xml", xml(549, 0))
    completed, outputs = run_script(bash, scripts[0], tmp_path, "parse-output")
    assert completed.returncode != 0
    assert outputs == {
        "tests-passed": "4442", "tests-failed": "4",
        "results-found": "true", "parse-error": "false",
    }
    assert "total=3898 passed=3893 failed=4" in completed.stdout
    assert "Total" in completed.stdout
    assert_verdict(bash, scripts, tmp_path, outputs, "failure")


def test_old_pipeline_reproduces_sigpipe(bash, tmp_path, large_xml):
    script = (
        "p=$(grep -oE 'passed=\"[0-9]+\"' test-results/EditMode.xml "
        "| head -1 | grep -oE '[0-9]+' || echo 0)\n"
        'printf "%s" "$p"'
    )
    completed, _ = run_script(bash, script, tmp_path, "unused-output")
    assert completed.returncode == 0, completed.stderr
    if re.fullmatch(r"[0-9]+", completed.stdout):
        pytest.skip("platform does not reproduce grep SIGPIPE")
    assert completed.stdout == "3893\n0"


@pytest.mark.parametrize("contents", [
    xml(12, 0),
    xml(12, 0).replace("\n", "\r\n"),
    '<test-run failed="0" total="12" passed="12"></test-run>\n',
])
def test_passing_results(bash, scripts, tmp_path, contents):
    write_xml(tmp_path, "EditMode.xml", contents)
    write_xml(tmp_path, "PlayMode.xml", xml(7, 0))
    completed, outputs = run_script(bash, scripts[0], tmp_path, "parse-output")
    assert completed.returncode == 0, completed.stderr
    assert outputs == {
        "tests-passed": "19", "tests-failed": "0",
        "results-found": "true", "parse-error": "false",
    }
    assert_verdict(bash, scripts, tmp_path, outputs, "success")


def test_missing_results(bash, scripts, tmp_path):
    completed, outputs = run_script(bash, scripts[0], tmp_path, "parse-output")
    assert completed.returncode != 0
    assert outputs == {
        "tests-passed": "0", "tests-failed": "0",
        "results-found": "false", "parse-error": "false",
    }
    assert "::error::" in completed.stdout
    assert_verdict(bash, scripts, tmp_path, outputs, "failure")


@pytest.mark.parametrize("contents", [
    '<test-suite passed="5" failed="0" />',
    '<test-run passed="5" failed="0"',
    '<test-run total="5" passed="5"></test-run>',
    '<test-run total="5" passed="5" childfailed="0"></test-run>',
    '<test-run total="5" failed="0"></test-run>',
    '<test-run total="5" passed="5" failed="invalid"></test-run>',
])
def test_invalid_root(bash, scripts, tmp_path, contents):
    write_xml(tmp_path, "broken.xml", contents)
    # Valid files still contribute counts after a parse error.
    write_xml(tmp_path, "valid.xml", xml(7, 0))
    completed, outputs = run_script(bash, scripts[0], tmp_path, "parse-output")
    assert completed.returncode != 0
    assert outputs == {
        "tests-passed": "7", "tests-failed": "0",
        "results-found": "true", "parse-error": "true",
    }
    assert "::error::test-results/broken.xml:" in completed.stdout
    assert_verdict(bash, scripts, tmp_path, outputs, "failure")


@pytest.mark.parametrize("failed", ["", "4\n0", "invalid"])
def test_invalid_failed_output(bash, scripts, tmp_path, failed):
    outputs = {"tests-failed": failed, "results-found": "true", "parse-error": "false"}
    completed, result = verdict(bash, scripts, tmp_path, outputs)
    assert completed.returncode != 0
    assert result["result"] == "failure"
    assert "::error::Invalid failed test count:" in completed.stdout
