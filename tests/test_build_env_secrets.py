"""Tests for resolving and masking the optional build-env-secrets mapping."""
import json
import os
import stat
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "build"))
try:
    import export_build_env
finally:
    sys.path.pop(0)

SECRET_VALUE = "referenced-secret-sentinel-4f98"
SECOND_VALUE = "second-secret-sentinel-37af"
UNREFERENCED_VALUE = "unreferenced-secret-sentinel-5e72"


def read_lines(path):
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def outputs(path):
    return dict(line.split("=", 1) for line in read_lines(path))


def assert_no_exports(paths):
    assert not paths["env_file"].exists()
    assert read_lines(paths["github_env"]) == []
    assert outputs(paths["github_output"]) == {"count": "0", "env-file": ""}


def assert_values_only_in_masks(captured, *values):
    for stream in (captured.out, captured.err):
        for line in stream.splitlines():
            if not line.startswith("::add-mask::"):
                for value in values:
                    assert value not in line, "a secret value appeared outside a mask command"


@pytest.fixture
def run_main(monkeypatch, tmp_path, capsys):
    """Run main with isolated workflow env and capture both output streams."""
    paths = {
        "github_env": tmp_path / "github_env",
        "github_output": tmp_path / "github_output",
        "env_file": tmp_path / "workspace" / ".toolkit-build-env",
    }
    monkeypatch.setenv("GITHUB_ENV", str(paths["github_env"]))
    monkeypatch.setenv("GITHUB_OUTPUT", str(paths["github_output"]))
    monkeypatch.setenv("GITHUB_WORKSPACE", str(paths["env_file"].parent))

    def run(map_text="", secret_values=None, build_text="", raw_values=None,
            with_github_env=True, extra_args=()):
        monkeypatch.setenv("BUILD_ENV_INPUT", build_text)
        monkeypatch.setenv("BUILD_ENV_SECRETS_MAP", map_text)
        if raw_values is not None:
            monkeypatch.setenv("BUILD_ENV_SECRET_VALUES", raw_values)
        elif secret_values is not None:
            monkeypatch.setenv("BUILD_ENV_SECRET_VALUES", json.dumps(secret_values))
        else:
            monkeypatch.delenv("BUILD_ENV_SECRET_VALUES", raising=False)
        if not with_github_env:
            monkeypatch.delenv("GITHUB_ENV")
        result = export_build_env.main(list(extra_args))
        return result, capsys.readouterr(), paths

    return run


class TestParser:

    def test_comments_blank_lines_crlf_and_order(self):
        entries, errors = export_build_env.parse_secret_map(
            "# comment\r\n\r\n  # indented\r\n  CLIENT_KEY=SERVER_KEY  \r\n"
            " \r\n_OTHER2=_SECOND2\r\n")
        assert errors == []
        assert entries == [(4, "CLIENT_KEY", "SERVER_KEY"), (6, "_OTHER2", "_SECOND2")]

    @pytest.mark.parametrize("text", ["", "\n \r\n", " # only a comment\n"])
    def test_empty_map(self, text):
        assert export_build_env.parse_secret_map(text) == ([], [])

    def test_missing_equals_never_echoes_the_line(self):
        entries, errors = export_build_env.parse_secret_map("\n%s" % SECRET_VALUE)
        assert entries == []
        assert errors[0][0] == 2
        assert "expected NAME=SECRET_NAME" in errors[0][1]
        assert SECRET_VALUE not in errors[0][1]

    @pytest.mark.parametrize("name", ["1BAD", "BAD-NAME", "BAD NAME", "BAD.NAME", "B\u00c4D", ""])
    def test_invalid_name_is_never_echoed(self, name):
        entries, errors = export_build_env.parse_secret_map("%s=%s" % (name, SECRET_VALUE))
        assert entries == []
        assert len(errors) == 1 and errors[0][0] == 1
        assert "invalid variable name" in errors[0][1]
        if name:
            assert name not in errors[0][1]
        assert SECRET_VALUE not in errors[0][1]

    @pytest.mark.parametrize("secret_name", [
        "", "1BAD", "BAD-NAME", "BAD NAME", "BAD.NAME", "B\u00c4D", "TOKEN=VALUE",
        "TOKEN\rVALUE", "TOKEN\x00VALUE", " pasted-value!",
    ])
    def test_invalid_secret_name_is_never_echoed(self, secret_name):
        entries, errors = export_build_env.parse_secret_map("CLIENT_KEY=%s" % secret_name)
        assert entries == []
        assert len(errors) == 1 and errors[0][0] == 1
        assert "'CLIENT_KEY'" in errors[0][1]
        assert "invalid secret name" in errors[0][1]
        if secret_name:
            assert secret_name not in errors[0][1]

    @pytest.mark.parametrize("secret_name", [
        "GITHUB_TOKEN", "github_token", "GiThUb_ToKeN", "GITHUB_OTHER_SECRET",
    ])
    def test_reserved_github_secret_name_is_never_echoed(self, secret_name):
        entries, errors = export_build_env.parse_secret_map("\nCLIENT_KEY=%s" % secret_name)
        assert entries == []
        assert errors == [(2, "'CLIENT_KEY' references a reserved GitHub secret")]
        assert secret_name not in errors[0][1]

    @pytest.mark.parametrize("name", sorted(export_build_env.RESERVED_NAMES) + [
        "GITHUB_X", "RUNNER_X", "ACTIONS_X", "INPUT_X", "unity_password", "github_x",
    ])
    def test_same_reserved_names_as_build_env(self, name):
        entries, errors = export_build_env.parse_secret_map("%s=SERVER_KEY" % name)
        assert entries == []
        assert errors[0][0] == 1
        assert "'%s' is reserved" % name in errors[0][1]
        assert "SERVER_KEY" not in errors[0][1]

    @pytest.mark.parametrize("second_name", ["Client_Key", "CLIENT_KEY", "client_key"])
    def test_duplicates_are_case_insensitive(self, second_name):
        entries, errors = export_build_env.parse_secret_map(
            "Client_Key=FIRST_KEY\n%s=SECOND_KEY" % second_name)
        assert entries == [(1, "Client_Key", "FIRST_KEY")]
        assert errors == [(2, "'%s' is already defined on line 1" % second_name)]

    @pytest.mark.parametrize("map_name", ["Client_Key", "CLIENT_KEY", "client_key"])
    def test_name_also_in_build_env_is_rejected(self, map_name):
        pairs, errors = export_build_env.parse("Client_Key=plain")
        assert errors == []
        entries, errors = export_build_env.parse_secret_map("%s=SERVER_KEY" % map_name, pairs)
        assert entries == []
        assert errors[0][0] == 1
        assert "'%s' is defined in both" % map_name in errors[0][1]


class TestExports:

    def test_combined_export_file_count_and_statuses(self, run_main):
        result, captured, paths = run_main(
            "CLIENT_KEY=SERVER_KEY\nOPTIONAL_KEY=MISSING_KEY",
            {"SERVER_KEY": SECRET_VALUE, "UNUSED_KEY": UNREFERENCED_VALUE},
            build_text="BACKEND_PROFILE=testing\nFEATURE_X=on")
        assert result == 0
        expected = ["BACKEND_PROFILE=testing", "FEATURE_X=on",
                    "CLIENT_KEY=%s" % SECRET_VALUE, "OPTIONAL_KEY="]
        assert read_lines(paths["env_file"]) == expected
        assert read_lines(paths["github_env"]) == expected + [
            "TOOLKIT_BUILD_ENV_FILE=%s" % paths["env_file"],
        ]
        assert outputs(paths["github_output"]) == {"count": "4", "env-file": str(paths["env_file"])}
        assert captured.out.splitlines() == [
            "::add-mask::%s" % SECRET_VALUE,
            "Exported 2 build env variable(s): BACKEND_PROFILE, FEATURE_X",
            "CLIENT_KEY: supplied",
            "OPTIONAL_KEY: not supplied",
            "Env file: %s" % paths["env_file"],
        ]
        assert captured.err == ""
        assert_values_only_in_masks(captured, SECRET_VALUE)
        assert UNREFERENCED_VALUE not in captured.out + captured.err
        if os.name != "nt":
            assert stat.S_IMODE(paths["env_file"].stat().st_mode) == 0o600

    def test_existing_github_env_is_appended(self, run_main, tmp_path):
        github_env = tmp_path / "github_env"
        github_env.write_text("PREVIOUS=keep\n", encoding="utf-8")
        result, _, paths = run_main("CLIENT_KEY=SERVER_KEY", {"SERVER_KEY": SECRET_VALUE})
        assert result == 0
        assert read_lines(paths["github_env"]) == [
            "PREVIOUS=keep", "CLIENT_KEY=%s" % SECRET_VALUE,
            "TOOLKIT_BUILD_ENV_FILE=%s" % paths["env_file"],
        ]
        assert read_lines(paths["env_file"]) == ["CLIENT_KEY=%s" % SECRET_VALUE]

    @pytest.mark.parametrize("map_name,stored_name", [
        ("server_key", "SERVER_KEY"), ("SERVER_KEY", "server_key"), ("sErVeR_kEy", "SeRvEr_KeY"),
    ])
    def test_secret_lookup_is_case_insensitive(self, run_main, map_name, stored_name):
        result, captured, paths = run_main("CLIENT_KEY=%s" % map_name, {stored_name: SECRET_VALUE})
        assert result == 0
        assert read_lines(paths["env_file"]) == ["CLIENT_KEY=%s" % SECRET_VALUE]
        assert captured.out.splitlines()[0] == "::add-mask::%s" % SECRET_VALUE
        assert "CLIENT_KEY: supplied" in captured.out

    @pytest.mark.parametrize("value", ["", None, False, 0, 7, [], {}, ["not a string"]])
    def test_empty_or_non_string_value_is_not_supplied(self, run_main, value):
        result, captured, paths = run_main("CLIENT_KEY=SERVER_KEY", {"SERVER_KEY": value})
        assert result == 0
        assert read_lines(paths["env_file"]) == ["CLIENT_KEY="]
        assert "CLIENT_KEY=" in read_lines(paths["github_env"])
        assert "CLIENT_KEY: not supplied" in captured.out
        assert "::add-mask::" not in captured.out
        assert outputs(paths["github_output"])["count"] == "1"

    @pytest.mark.parametrize("raw_values", [None, "", "{}"])
    def test_missing_empty_or_empty_object_secret_json(self, run_main, raw_values):
        result, captured, paths = run_main("CLIENT_KEY=UNSET_KEY", raw_values=raw_values)
        assert result == 0
        assert read_lines(paths["env_file"]) == ["CLIENT_KEY="]
        assert "CLIENT_KEY: not supplied" in captured.out
        assert "::add-mask::" not in captured.out

    @pytest.mark.parametrize("value", ["  keep spaces  ", "a=b c", "100%complete", "::error::text"])
    def test_single_line_secret_values_are_preserved(self, run_main, value):
        result, captured, paths = run_main("CLIENT_KEY=SERVER_KEY", {"SERVER_KEY": value})
        assert result == 0
        assert paths["env_file"].read_text(encoding="utf-8") == "CLIENT_KEY=%s\n" % value
        assert_values_only_in_masks(captured, value)

    @pytest.mark.parametrize("map_text", ["", "\n \r\n", "# only a comment\n"])
    def test_empty_inputs_keep_the_existing_nothing_to_export_path(self, run_main, map_text):
        result, captured, paths = run_main(map_text, {"UNUSED_KEY": UNREFERENCED_VALUE},
                                           with_github_env=False)
        assert result == 0
        assert captured.out == "build-env is empty: nothing to export.\n"
        assert captured.err == ""
        assert_no_exports(paths)

    def test_empty_map_keeps_build_env_output_unchanged(self, run_main):
        result, captured, paths = run_main(build_text="A=1\nB=2", raw_values="not JSON")
        assert result == 0
        assert read_lines(paths["env_file"]) == ["A=1", "B=2"]
        assert captured.out == ("Exported 2 build env variable(s): A, B\n"
                                "Env file: %s\n" % paths["env_file"])
        assert captured.err == ""


class TestErrorsAndMasking:

    @pytest.mark.parametrize("secret_name", [
        "GITHUB_TOKEN", "github_token", "GiThUb_Other_Secret",
    ])
    def test_github_secrets_are_masked_then_rejected_without_exports(self, run_main, secret_name):
        result, captured, paths = run_main(
            "ALLOWED=SERVER_KEY\nCLIENT_KEY=%s" % secret_name,
            {"SERVER_KEY": SECRET_VALUE, secret_name.lower(): SECOND_VALUE})
        assert result == 1
        lines = captured.out.splitlines()
        assert lines[:2] == ["::add-mask::%s" % SECRET_VALUE, "::add-mask::%s" % SECOND_VALUE]
        assert lines[2] == ("::error title=Invalid build-env-secrets::line 2: "
                            "'CLIENT_KEY' references a reserved GitHub secret")
        assert not any(line.startswith("::add-mask::") for line in lines[2:])
        assert secret_name not in captured.out + captured.err
        assert_values_only_in_masks(captured, SECRET_VALUE, SECOND_VALUE)
        assert_no_exports(paths)

    def test_all_masks_precede_success_output(self, run_main):
        result, captured, _ = run_main(
            "FIRST=FIRST_KEY\nEMPTY=EMPTY_KEY\nSECOND=SECOND_KEY",
            {"FIRST_KEY": SECRET_VALUE, "SECOND_KEY": SECOND_VALUE,
             "EMPTY_KEY": "", "UNUSED_KEY": UNREFERENCED_VALUE})
        assert result == 0
        lines = captured.out.splitlines()
        assert lines[:2] == ["::add-mask::%s" % SECRET_VALUE, "::add-mask::%s" % SECOND_VALUE]
        assert not any(line.startswith("::add-mask::") for line in lines[2:])
        assert_values_only_in_masks(captured, SECRET_VALUE, SECOND_VALUE)
        assert UNREFERENCED_VALUE not in captured.out + captured.err

    def test_all_validation_errors_are_reported_after_masks(self, run_main):
        result, captured, paths = run_main(
            "CLIENT_KEY=SERVER_KEY\nUNITY_PASSWORD=OTHER_KEY\n"
            "INVALID-RHS=pasted-value!\nNO_SEPARATOR\nOTHER_KEY=bad-value!\n"
            "CLIENT_KEY=ANOTHER_KEY\nBACKEND_PROFILE=PROFILE_KEY",
            {"SERVER_KEY": SECRET_VALUE, "OTHER_KEY": SECOND_VALUE,
             "ANOTHER_KEY": "another-mask-sentinel", "PROFILE_KEY": "profile-mask-sentinel",
             "UNUSED_KEY": UNREFERENCED_VALUE},
            build_text="BACKEND_PROFILE=testing\nPATH=hidden\nNO_EQUALS")
        assert result == 1
        lines = captured.out.splitlines()
        assert lines[:4] == ["::add-mask::%s" % SECRET_VALUE, "::add-mask::%s" % SECOND_VALUE,
                             "::add-mask::another-mask-sentinel", "::add-mask::profile-mask-sentinel"]
        assert "::error title=Invalid build-env::line 2:" in captured.out
        assert "::error title=Invalid build-env::line 3:" in captured.out
        for number in (2, 3, 4, 5, 6, 7):
            assert "::error title=Invalid build-env-secrets::line %d:" % number in captured.out
        assert "defined in both" in captured.out
        for pasted in ("pasted-value!", "bad-value!", "INVALID-RHS"):
            assert pasted not in captured.out + captured.err
        assert_values_only_in_masks(captured, SECRET_VALUE, SECOND_VALUE,
                                   "another-mask-sentinel", "profile-mask-sentinel")
        assert UNREFERENCED_VALUE not in captured.out + captured.err
        assert_no_exports(paths)

    @pytest.mark.parametrize("bad_name", ["BAD-NAME", "UNITY_PASSWORD", "GITHUB_X"])
    def test_reference_on_invalid_name_line_is_still_masked(self, run_main, bad_name):
        result, captured, paths = run_main("%s=SERVER_KEY" % bad_name, {"SERVER_KEY": SECRET_VALUE})
        assert result == 1
        assert captured.out.splitlines()[0] == "::add-mask::%s" % SECRET_VALUE
        assert_values_only_in_masks(captured, SECRET_VALUE)
        assert_no_exports(paths)

    def test_multiline_values_are_masked_whole_and_by_line_before_errors(self, run_main):
        value = "%s\r\n\n%s\n" % (SECRET_VALUE, SECOND_VALUE)
        result, captured, paths = run_main("CLIENT_KEY=SERVER_KEY", {"SERVER_KEY": value})
        assert result == 1
        lines = captured.out.splitlines()
        assert lines[:3] == [
            "::add-mask::%s%%0D%%0A%%0A%s%%0A" % (SECRET_VALUE, SECOND_VALUE),
            "::add-mask::%s" % SECRET_VALUE,
            "::add-mask::%s" % SECOND_VALUE,
        ]
        assert lines[3].startswith("::error title=Invalid build-env-secrets::line 1: 'CLIENT_KEY'")
        assert "single line" in captured.out
        assert not any(line.startswith("::add-mask::") for line in lines[3:])
        assert_values_only_in_masks(captured, SECRET_VALUE, SECOND_VALUE)
        assert_no_exports(paths)

    @pytest.mark.parametrize("control,escaped", [("\r", "%0D"), ("\x00", "\x00")])
    def test_carriage_return_and_nul_values_are_masked_then_rejected(self, run_main, control, escaped):
        value = SECRET_VALUE + control + SECOND_VALUE
        result, captured, paths = run_main("CLIENT_KEY=SERVER_KEY", {"SERVER_KEY": value})
        assert result == 1
        assert captured.out.splitlines()[0] == "::add-mask::%s%s%s" % (SECRET_VALUE, escaped, SECOND_VALUE)
        assert "line 1: 'CLIENT_KEY'" in captured.out
        assert_values_only_in_masks(captured, SECRET_VALUE, SECOND_VALUE)
        assert_no_exports(paths)

    def test_mask_command_data_is_escaped_before_rejecting_multiline_value(self, run_main):
        value = "%s%%\n::error::%s" % (SECRET_VALUE, SECOND_VALUE)
        result, captured, paths = run_main("CLIENT_KEY=SERVER_KEY", {"SERVER_KEY": value})
        assert result == 1
        assert captured.out.splitlines()[:3] == [
            "::add-mask::%s%%25%%0A::error::%s" % (SECRET_VALUE, SECOND_VALUE),
            "::add-mask::%s%%25" % SECRET_VALUE,
            "::add-mask::::error::%s" % SECOND_VALUE,
        ]
        assert_values_only_in_masks(captured, SECRET_VALUE, SECOND_VALUE)
        assert_no_exports(paths)

    @pytest.mark.parametrize("raw_values", [
        "not-json-sentinel-9a2e", '{"SERVER_KEY": "unterminated-sentinel-9a2e}',
        "[]", "null", "true", "42", '"scalar-secret-sentinel-9a2e"', "   ",
    ])
    def test_invalid_or_non_object_json_is_sanitized_environment_error(self, run_main, raw_values):
        result, captured, paths = run_main("CLIENT_KEY=SERVER_KEY", raw_values=raw_values)
        assert result == 2
        assert captured.out == ("::error title=build-env-secrets::BUILD_ENV_SECRET_VALUES must "
                                "contain a JSON object; its contents are not shown.\n")
        assert captured.err == ""
        assert "sentinel-9a2e" not in captured.out + captured.err
        assert_no_exports(paths)

    def test_masks_precede_missing_github_env_error(self, run_main):
        result, captured, paths = run_main("CLIENT_KEY=SERVER_KEY", {"SERVER_KEY": SECRET_VALUE},
                                           with_github_env=False)
        assert result == 2
        assert captured.out.splitlines()[0] == "::add-mask::%s" % SECRET_VALUE
        assert "GITHUB_ENV is not set" in captured.out
        assert_values_only_in_masks(captured, SECRET_VALUE)
        assert not paths["env_file"].exists()

    def test_masks_precede_file_write_error(self, run_main, tmp_path):
        blocked = tmp_path / "blocked"
        blocked.write_text("not a directory", encoding="utf-8")
        result, captured, paths = run_main(
            "CLIENT_KEY=SERVER_KEY", {"SERVER_KEY": SECRET_VALUE},
            extra_args=("--env-file", str(blocked / "env")))
        assert result == 2
        assert captured.out.splitlines()[0] == "::add-mask::%s" % SECRET_VALUE
        assert "cannot write the build env file" in captured.out
        assert_values_only_in_masks(captured, SECRET_VALUE)
        assert not paths["env_file"].exists()
        assert read_lines(paths["github_env"]) == []

    def test_build_env_error_does_not_prevent_masking_valid_secret_references(self, run_main):
        result, captured, paths = run_main(
            "CLIENT_KEY=SERVER_KEY", {"SERVER_KEY": SECRET_VALUE}, build_text="PATH=hidden")
        assert result == 1
        assert captured.out.splitlines()[0] == "::add-mask::%s" % SECRET_VALUE
        assert "::error title=Invalid build-env::line 1:" in captured.out
        assert_values_only_in_masks(captured, SECRET_VALUE)
        assert_no_exports(paths)
