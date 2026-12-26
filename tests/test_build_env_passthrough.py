"""
Tests for the `build-env` passthrough: scripts/build/export_build_env.py and the
workflow wiring that delivers its output to the Unity build.

Covers:
- the script's parsing, validation and rejection classes
- values never appear in error output
- GITHUB_ENV / env file / GITHUB_OUTPUT content
- the workflow contract: input declared on both workflows (type string,
  default ''), forwarded to every player/Addressables build call, passed to the
  script through env: (never inline), cleanup runs always(), the Windows docker
  lane passes --env-file
- the Unity package loader exists and never logs values
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
SCRIPT = REPO_ROOT / "scripts" / "build" / "export_build_env.py"
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
LOADER = (REPO_ROOT / "unity-package" / "Packages" / "com.company.build-pipeline"
          / "Editor" / "BuildEnvironmentLoader.cs")

SECRET_VALUE = "s3cr3t-value-should-never-print"


def run_script(tmp_path, text, extra_args=(), env_file=None, with_github_env=True):
    """Run the script the way a workflow step does; return (result, paths)."""
    github_env = tmp_path / "github_env"
    github_output = tmp_path / "github_output"
    env_file = env_file or (tmp_path / "workspace" / ".toolkit-build-env")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("GITHUB_", "BUILD_ENV_"))}
    env["BUILD_ENV_INPUT"] = text
    env["GITHUB_OUTPUT"] = str(github_output)
    env["GITHUB_WORKSPACE"] = str(tmp_path / "workspace")
    if with_github_env:
        env["GITHUB_ENV"] = str(github_env)
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--env-file", str(env_file), *extra_args],
        env=env, capture_output=True, text=True,
    )
    return result, {"github_env": github_env, "github_output": github_output,
                    "env_file": Path(env_file)}


def read_lines(path):
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def outputs(path):
    return dict(line.split("=", 1) for line in read_lines(path))


# ---------------------------------------------------------------------------
# Script: accepted input
# ---------------------------------------------------------------------------

class TestAccepted:

    def test_valid_lines_are_exported_in_order(self, tmp_path):
        result, p = run_script(tmp_path, "BUILD_BACKEND_PROFILE=development\nFEATURE_X=on\n")
        assert result.returncode == 0, result.stdout + result.stderr
        assert read_lines(p["env_file"]) == ["BUILD_BACKEND_PROFILE=development", "FEATURE_X=on"]
        assert read_lines(p["github_env"]) == [
            "BUILD_BACKEND_PROFILE=development",
            "FEATURE_X=on",
            "TOOLKIT_BUILD_ENV_FILE=%s" % p["env_file"],
        ]

    def test_github_output_reports_count_and_file(self, tmp_path):
        result, p = run_script(tmp_path, "A=1\nB=2")
        assert result.returncode == 0
        out = outputs(p["github_output"])
        assert out["count"] == "2"
        assert out["env-file"] == str(p["env_file"])

    def test_only_names_are_printed(self, tmp_path):
        result, _ = run_script(tmp_path, "TOKEN_NAME=%s\nOTHER=x" % SECRET_VALUE)
        assert result.returncode == 0
        assert "TOKEN_NAME" in result.stdout and "OTHER" in result.stdout
        assert SECRET_VALUE not in result.stdout + result.stderr

    def test_comments_and_blank_lines_are_ignored(self, tmp_path):
        text = "# a comment\n\n   \n  # indented comment\nA=1\n\n"
        result, p = run_script(tmp_path, text)
        assert result.returncode == 0
        assert read_lines(p["env_file"]) == ["A=1"]
        assert outputs(p["github_output"])["count"] == "1"

    def test_crlf_input_is_accepted(self, tmp_path):
        result, p = run_script(tmp_path, "A=1\r\nB=2\r\n")
        assert result.returncode == 0
        assert read_lines(p["env_file"]) == ["A=1", "B=2"]

    def test_value_may_contain_equals_and_spaces(self, tmp_path):
        result, p = run_script(tmp_path, "URL=https://x.example/?a=b c")
        assert result.returncode == 0
        assert read_lines(p["env_file"]) == ["URL=https://x.example/?a=b c"]

    def test_empty_value_is_allowed(self, tmp_path):
        result, p = run_script(tmp_path, "EMPTY=")
        assert result.returncode == 0
        assert read_lines(p["env_file"]) == ["EMPTY="]

    def test_default_env_file_is_in_the_workspace(self, tmp_path):
        github_output = tmp_path / "out"
        env = {k: v for k, v in os.environ.items() if not k.startswith("GITHUB_")}
        env.update(BUILD_ENV_INPUT="A=1", GITHUB_OUTPUT=str(github_output),
                   GITHUB_ENV=str(tmp_path / "ghenv"), GITHUB_WORKSPACE=str(tmp_path))
        result = subprocess.run([sys.executable, "-I", str(SCRIPT)],
                                env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr
        assert (tmp_path / ".toolkit-build-env").read_text() == "A=1\n"
        assert outputs(github_output)["env-file"] == str(tmp_path / ".toolkit-build-env")


class TestEmpty:

    @pytest.mark.parametrize("text", ["", "\n\n", "# only a comment\n", "  \n# x\n\n"])
    def test_empty_input_exports_nothing(self, tmp_path, text):
        result, p = run_script(tmp_path, text)
        assert result.returncode == 0, result.stdout + result.stderr
        assert not p["env_file"].exists()
        assert read_lines(p["github_env"]) == []
        out = outputs(p["github_output"])
        assert out["count"] == "0"
        assert out["env-file"] == ""

    def test_empty_input_does_not_need_github_env(self, tmp_path):
        result, _ = run_script(tmp_path, "", with_github_env=False)
        assert result.returncode == 0


# ---------------------------------------------------------------------------
# Script: rejected input
# ---------------------------------------------------------------------------

class TestRejected:

    def assert_rejected(self, tmp_path, text, line_number, *needles):
        result, p = run_script(tmp_path, text)
        assert result.returncode == 1, result.stdout + result.stderr
        combined = result.stdout + result.stderr
        assert "::error" in combined
        assert "line %d" % line_number in combined
        for needle in needles:
            assert needle in combined
        assert SECRET_VALUE not in combined, "a value leaked into the error output"
        # Nothing may be exported when any line is bad.
        assert not p["env_file"].exists()
        assert read_lines(p["github_env"]) == []
        assert outputs(p["github_output"])["count"] == "0"
        return combined

    def test_line_without_equals(self, tmp_path):
        self.assert_rejected(tmp_path, "A=1\n%s\n" % SECRET_VALUE, 2)

    def test_multiline_value_continuation(self, tmp_path):
        # The second physical line of a "multiline value" is not KEY=VALUE.
        self.assert_rejected(tmp_path, "KEY=first\n%s\n" % SECRET_VALUE, 2)

    @pytest.mark.parametrize("name", ["1BAD", "BAD-NAME", "BAD NAME", "BAD.NAME", "=x", "BÄD"])
    def test_invalid_name(self, tmp_path, name):
        combined = self.assert_rejected(tmp_path, "%s=%s\n" % (name, SECRET_VALUE), 1)
        assert name not in combined or name == "=x", "an invalid name must not be echoed"

    def test_duplicate_name(self, tmp_path):
        self.assert_rejected(tmp_path, "A=1\nB=2\nA=%s\n" % SECRET_VALUE, 3, "'A'", "line 1")

    def test_duplicate_name_differing_only_in_case(self, tmp_path):
        self.assert_rejected(tmp_path, "Foo=1\nFOO=%s\n" % SECRET_VALUE, 2)

    def test_carriage_return_inside_a_line(self, tmp_path):
        self.assert_rejected(tmp_path, "A=x\ry=%s\n" % SECRET_VALUE, 1)

    @pytest.mark.parametrize("name", [
        "GITHUB_TOKEN", "GITHUB_ENV", "RUNNER_OS", "ACTIONS_RUNTIME_TOKEN", "INPUT_FOO",
        "PATH", "HOME", "UNITY_LICENSE", "UNITY_EMAIL", "UNITY_PASSWORD", "UNITY_SERIAL",
        "UNITY_EDITOR", "BUILD_NUMBER", "APP_VERSION", "BUILD_PROFILE", "BUILD_METHOD",
        "BUILD_TARGET", "BUILD_PATH", "BUILD_NAME", "BUILD_OUTPUT_DIR", "PLATFORM",
        "CUSTOM_PARAMETERS", "PROJECT_PATH", "ANDROID_EXPORT_TYPE", "ANDROID_APP_BUNDLE",
        "ANDROID_KEYSTORE_PASS", "ANDROID_KEY_PASS", "ANDROID_KEYSTORE_BASE64",
        "ANDROID_KEYALIAS_PASS", "TOOLKIT_BUILD_ENV_FILE", "NODE_OPTIONS",
        "github_token", "Path", "node_options",
    ])
    def test_reserved_name(self, tmp_path, name):
        self.assert_rejected(tmp_path, "OK=1\n%s=%s\n" % (name, SECRET_VALUE), 2, "reserved")

    @pytest.mark.parametrize("template", [
        "FOO = %s",
        "FOO =%s",
        "FOO= %s",
        "FOO\t=\t%s",
    ])
    def test_whitespace_around_equals_names_the_fix(self, tmp_path, template):
        combined = self.assert_rejected(
            tmp_path, "OK=1\n" + template % SECRET_VALUE + "\n", 2,
            "whitespace around '='", "NAME=VALUE", "without spaces")
        # The name is a valid identifier once stripped, so it may be shown.
        assert "'FOO'" in combined
        assert "invalid variable name" not in combined

    def test_whitespace_around_equals_hides_a_name_that_is_not_an_identifier(self, tmp_path):
        combined = self.assert_rejected(
            tmp_path, "%s = x\n" % SECRET_VALUE, 1, "whitespace around '='", "without spaces")
        assert SECRET_VALUE not in combined

    def test_whitespace_inside_the_value_is_still_accepted(self, tmp_path):
        result, p = run_script(tmp_path, "FOO=a b =c\n")
        assert result.returncode == 0, result.stdout + result.stderr
        assert read_lines(p["env_file"]) == ["FOO=a b =c"]

    def test_every_bad_line_is_reported(self, tmp_path):
        result, _ = run_script(tmp_path, "PATH=x\nGOOD=1\n1BAD=y\nnoequals\n")
        assert result.returncode == 1
        for number in (1, 3, 4):
            assert "line %d" % number in result.stdout
        assert "line 2" not in result.stdout

    def test_missing_github_env_is_an_environment_error(self, tmp_path):
        result, p = run_script(tmp_path, "A=1", with_github_env=False)
        assert result.returncode == 2
        assert "GITHUB_ENV" in result.stdout
        assert not p["env_file"].exists()


class TestReservedList:

    def test_reserved_names_are_one_constant(self):
        sys.path.insert(0, str(REPO_ROOT / "scripts" / "build"))
        try:
            import export_build_env
        finally:
            sys.path.pop(0)
        assert export_build_env.is_reserved("GITHUB_SHA")
        assert export_build_env.is_reserved("unity_password")
        assert not export_build_env.is_reserved("BUILD_BACKEND_PROFILE")
        assert not export_build_env.is_reserved("MY_GITHUB_THING")


# ---------------------------------------------------------------------------
# Workflow contract
# ---------------------------------------------------------------------------

def load(name):
    with (WORKFLOWS / name).open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def triggers(doc):
    return doc.get("on") or doc.get(True) or {}


def steps_of(doc):
    for job in (doc.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            yield step


def step_named(doc, name):
    matches = [s for s in steps_of(doc) if s.get("name") == name]
    assert len(matches) == 1, "expected exactly one step named %r, found %d" % (name, len(matches))
    return matches[0]


class TestWorkflowContract:

    @pytest.mark.parametrize("name", ["unity-pipeline.yml", "reusable-build-platform.yml"])
    def test_input_is_an_optional_string_defaulting_to_empty(self, name):
        spec = triggers(load(name))["workflow_call"]["inputs"]["build-env"]
        assert spec["type"] == "string"
        assert spec["required"] is False
        assert spec["default"] == ""
        description = spec["description"].lower()
        assert "not secret" in description
        assert "secrets" in description

    def test_pipeline_forwards_it_to_every_build_call(self):
        pipeline = load("unity-pipeline.yml")
        calls = {job_id: job for job_id, job in pipeline["jobs"].items()
                 if str(job.get("uses", "")).endswith("reusable-build-platform.yml")}
        assert set(calls) == {"build-addressables", "build"}, (
            "a new reusable-build-platform.yml call must forward build-env too: %s" % sorted(calls))
        for job_id, job in calls.items():
            assert job["with"].get("build-env") == "${{ inputs.build-env }}", job_id

    def test_unit_tests_workflow_is_untouched(self):
        inputs = triggers(load("reusable-unity-tests.yml"))["workflow_call"]["inputs"]
        assert "build-env" not in inputs

    def test_export_step_uses_env_not_inline_expansion(self):
        step = step_named(load("reusable-build-platform.yml"), "Export build env")
        assert step["id"] == "build-env"
        assert step["env"]["BUILD_ENV_INPUT"] == "${{ inputs.build-env }}"
        assert "inputs.build-env" not in step["run"]
        assert "${{" not in step["run"]
        assert "export_build_env.py" in step["run"]
        condition = step["if"]
        assert "inputs.build-env != ''" in condition
        assert "ios-guard.outputs.blocked != 'true'" in condition

    def test_export_step_runs_after_python_is_ensured_and_before_any_build(self):
        order = [s.get("name") for s in steps_of(load("reusable-build-platform.yml"))]
        export = order.index("Export build env")
        assert order.index("Install toolkit build package") < export
        assert order.index("Ensure Python (self-hosted)") < export
        for build in ("Build Addressables pre-step (docker)",
                      "Build Addressables pre-step (self-hosted)",
                      "Build with GameCI (docker)",
                      "Build Addressables only (docker)",
                      "Build with Docker (Windows, native docker run)",
                      "Build with local Unity (Windows)",
                      "Build with local Unity (macOS)"):
            assert export < order.index(build), build

    def test_python_is_ensured_for_any_engine_when_build_env_is_set(self):
        # The Windows docker lane (build-engine docker, self-hosted Windows) runs
        # export_build_env.py with no other python3: the Microsoft Store placeholder.
        doc = load("reusable-build-platform.yml")
        condition = step_named(doc, "Ensure Python (self-hosted)")["if"]
        assert "inputs.build-engine == 'local'" in condition, "the local lane keeps its behaviour"
        assert "inputs.build-env != ''" in condition
        assert "runner.os == 'Windows'" in condition
        assert "runner.os == 'macOS'" in condition
        assert "ios-guard.outputs.blocked != 'true'" in condition
        # The engine and env terms are alternatives, not all required.
        assert "(inputs.build-engine == 'local' || inputs.build-env != '' || inputs.build-env-secrets != '')" in condition

    def test_export_step_comment_matches_the_python_step(self):
        text = (WORKFLOWS / "reusable-build-platform.yml").read_text(encoding="utf-8")
        anchor = text.index("- name: Export build env")
        comment = text[text.rindex("# The caller's `build-env`", 0, anchor):anchor]
        assert "whatever the" in comment and "engine" in comment
        assert "only has from that step on" not in comment

    def test_cleanup_step_always_runs_and_deletes_the_file(self):
        doc = load("reusable-build-platform.yml")
        step = step_named(doc, "Remove build env file")
        assert "always()" in step["if"]
        assert "rm -f" in step["run"]
        assert ".toolkit-build-env" in step["run"]
        order = [s.get("name") for s in steps_of(doc)]
        assert order.index("Remove build env file") > order.index("Build with local Unity (macOS)")

    def test_windows_docker_lane_passes_an_env_file(self):
        step = step_named(load("reusable-build-platform.yml"),
                          "Build with Docker (Windows, native docker run)")
        assert "--env-file" in step["run"]
        assert "@envFileArgs" in step["run"]
        assert step["env"]["BUILD_ENV_COUNT"] == "${{ steps.build-env.outputs.count }}"
        assert step["env"]["BUILD_ENV_HOST_FILE"] == "${{ steps.build-env.outputs.env-file }}"
        # The file path must not be spliced into the script text.
        assert "steps.build-env" not in step["run"]

    def test_script_and_loader_agree_on_the_default_file_name(self):
        assert ".toolkit-build-env" in SCRIPT.read_text(encoding="utf-8")
        assert ".toolkit-build-env" in LOADER.read_text(encoding="utf-8")
        assert "TOOLKIT_BUILD_ENV_FILE" in LOADER.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Unity package loader
# ---------------------------------------------------------------------------

class TestLoader:

    def test_loader_and_meta_exist_with_a_unique_guid(self):
        meta = LOADER.with_name(LOADER.name + ".meta")
        assert LOADER.exists() and meta.exists()
        guid = [l for l in meta.read_text().splitlines() if l.startswith("guid:")][0].split()[1]
        assert len(guid) == 32
        clashes = [m for m in (REPO_ROOT / "unity-package").rglob("*.meta")
                   if m != meta and ("guid: " + guid) in m.read_text(errors="ignore")]
        assert not clashes, "duplicate guid: %s" % clashes

    def test_loader_is_batch_mode_only_and_never_logs_values(self):
        source = LOADER.read_text(encoding="utf-8")
        assert "[InitializeOnLoad]" in source
        assert "Application.isBatchMode" in source
        assert "namespace Company.BuildPipeline.Editor" in source
        assert "[BuildEnv]" in source
        # Log statements may interpolate names, never `value`.
        for line in source.splitlines():
            if "Debug.Log" in line:
                assert "value" not in line, line

    def test_loader_falls_back_to_the_workspace_file_when_the_pointer_is_missing(self):
        # TOOLKIT_BUILD_ENV_FILE is a host path; inside a game-ci container it
        # does not exist, and the file is only reachable through the workspace.
        source = LOADER.read_text(encoding="utf-8")
        body = source[source.index("static string ResolvePath"):]
        assert "File.Exists(explicitPath)" in body, "the pointer must be checked before use"
        assert "Path.Combine(workspace, DefaultFileName)" in body
        assert body.index("File.Exists(explicitPath)") < body.index("Path.Combine(workspace, DefaultFileName)")
        # The fallback is chosen only when the pointer file is absent, and it is
        # reported by source name.
        assert "out string source" in body
        assert "source =" in body
        # Never throws, batch mode only: unchanged by the fallback.
        assert "catch (Exception" in source
        assert "Application.isBatchMode" in source
