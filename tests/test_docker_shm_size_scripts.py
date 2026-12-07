"""
Tests for the shared /dev/shm size of Unity editor containers started by the
Python docker-run builders in scripts/docker/.

Unity 6.6+ editors request 1 GiB of /dev/shm. Docker's default is 64 MB and
the failure surfaces as a licence activation error, so every `docker run`
that starts a Linux Unity editor must pass --shm-size, from ONE shared
default: the "dockerShmSize" key of config/unity-build-defaults.json.

Covers:
- the config key exists and equals 1025m (the SSOT the workflows also read)
- run_unity_container._build_docker_command always emits --shm-size=1025m
  (before the image reference), honours the --shm-size override, and keeps
  the security flags unchanged
- a missing/empty/invalid value raises instead of silently dropping the flag
- the CLI --shm-size override is validated by argparse
- validate_unity_image.py passes the same flag to the probe that starts the
  editor (Unity -version) and forwards the override; shell-only probes don't
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DOCKER = REPO_ROOT / "scripts" / "docker"
CONFIG_FILE = REPO_ROOT / "config" / "unity-build-defaults.json"
sys.path.insert(0, str(SCRIPTS_DOCKER))

import run_unity_container as ruc  # noqa: E402
import validate_unity_image as vui  # noqa: E402

EXPECTED_SHM_SIZE = "1025m"
EXPECTED_FLAG = "--shm-size=" + EXPECTED_SHM_SIZE
FAKE_IMAGE = "ghcr.io/example-namespace/unity-android@sha256:" + "a" * 64


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_args(**overrides) -> argparse.Namespace:
    """Minimal Namespace accepted by _build_docker_command (no shm_size attr)."""
    defaults = dict(
        project_path="/workspace/MyProject",
        build_config_path="BuildConfig",
        command="build",
        environment="development",
        target_platform="Android",
        unity_version="6000.6.7f1",
        cache_mode="safe",
        clean_build=False,
        test_level=None,
        build_addressables=False,
        release_mode=False,
        container_timeout=3600,
        cpus=None,
        memory=None,
    )
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _build(tmp_path: Path, **arg_overrides):
    out = tmp_path / "Builds"
    rep = tmp_path / "BuildReports"
    logs = tmp_path / "Logs"
    for d in (out, rep, logs):
        d.mkdir(exist_ok=True)
    return ruc._build_docker_command(
        docker="docker",
        image_ref=FAKE_IMAGE,
        args=_make_args(**arg_overrides),
        output_path=out,
        reports_path=rep,
        logs_path=logs,
        cache_volume="unity-lib-test-cache",
        env_vars={},
    )


def _shm_tokens(cmd):
    return [t for t in cmd if t == "--shm-size" or t.startswith("--shm-size=")]


# ---------------------------------------------------------------------------
# Shared default (config/unity-build-defaults.json)
# ---------------------------------------------------------------------------

class TestSharedDefault:

    def test_config_key_exists_and_is_1025m(self):
        config = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        assert "dockerShmSize" in config, \
            "config/unity-build-defaults.json must carry dockerShmSize (shared SSOT)"
        assert config["dockerShmSize"] == EXPECTED_SHM_SIZE

    def test_module_key_name_matches_config(self):
        assert ruc.SHM_SIZE_CONFIG_KEY == "dockerShmSize"

    def test_module_reads_config_path_of_this_repo(self):
        assert ruc.DEFAULTS_CONFIG_PATH.resolve() == CONFIG_FILE.resolve()

    def test_default_is_loaded_from_config(self):
        assert ruc.load_default_shm_size() == EXPECTED_SHM_SIZE
        assert ruc.DEFAULT_SHM_SIZE == EXPECTED_SHM_SIZE

    def test_fallback_only_when_config_unreadable(self, tmp_path):
        missing = tmp_path / "does-not-exist.json"
        assert ruc.load_default_shm_size(missing) == ruc.FALLBACK_SHM_SIZE

    def test_fallback_when_config_is_not_json(self, tmp_path):
        broken = tmp_path / "unity-build-defaults.json"
        broken.write_text("{not json", encoding="utf-8")
        assert ruc.load_default_shm_size(broken) == ruc.FALLBACK_SHM_SIZE

    def test_fallback_constant_matches_config(self):
        """The fallback is a safety net, not a second source of a different value."""
        assert ruc.FALLBACK_SHM_SIZE == EXPECTED_SHM_SIZE

    def test_readable_config_without_key_yields_empty(self, tmp_path):
        cfg = tmp_path / "unity-build-defaults.json"
        cfg.write_text(json.dumps({"unityVersion": "6000.6.7f1"}), encoding="utf-8")
        assert ruc.load_default_shm_size(cfg) == ""

    def test_config_value_is_used(self, tmp_path):
        cfg = tmp_path / "unity-build-defaults.json"
        cfg.write_text(json.dumps({"dockerShmSize": "3g"}), encoding="utf-8")
        assert ruc.load_default_shm_size(cfg) == "3g"


# ---------------------------------------------------------------------------
# run_unity_container._build_docker_command
# ---------------------------------------------------------------------------

class TestBuildDockerCommandShm:

    def test_default_flag_present(self, tmp_path):
        cmd = _build(tmp_path)
        assert EXPECTED_FLAG in cmd, \
            "docker run of a Unity editor container must pass --shm-size=1025m (Unity 6.6+)"

    def test_flag_emitted_exactly_once(self, tmp_path):
        assert _shm_tokens(_build(tmp_path)) == [EXPECTED_FLAG]

    def test_flag_precedes_image_reference(self, tmp_path):
        cmd = _build(tmp_path)
        assert cmd.index(EXPECTED_FLAG) < cmd.index(FAKE_IMAGE), \
            "--shm-size must be a docker option (before the image), not an entrypoint arg"

    def test_none_override_uses_default(self, tmp_path):
        assert _shm_tokens(_build(tmp_path, shm_size=None)) == [EXPECTED_FLAG]

    def test_override_is_honoured(self, tmp_path):
        assert _shm_tokens(_build(tmp_path, shm_size="2g")) == ["--shm-size=2g"]

    @pytest.mark.parametrize("platform", ["Android", "WebGL", "StandaloneLinux64", "LinuxServer"])
    def test_flag_present_for_every_docker_platform(self, tmp_path, platform):
        assert EXPECTED_FLAG in _build(tmp_path, target_platform=platform)

    @pytest.mark.parametrize("command", ["build", "build-addressables", "validate",
                                         "test-editmode", "test-playmode"])
    def test_flag_present_for_every_command(self, tmp_path, command):
        assert EXPECTED_FLAG in _build(tmp_path, command=command)

    def test_empty_default_fails_instead_of_dropping_flag(self, tmp_path):
        with patch.object(ruc, "DEFAULT_SHM_SIZE", ""):
            with pytest.raises(ValueError, match="shm size"):
                _build(tmp_path)

    def test_missing_config_key_fails_build(self, tmp_path):
        cfg = tmp_path / "unity-build-defaults.json"
        cfg.write_text(json.dumps({"unityVersion": "6000.6.7f1"}), encoding="utf-8")
        with patch.object(ruc, "DEFAULT_SHM_SIZE", ruc.load_default_shm_size(cfg)):
            with pytest.raises(ValueError):
                _build(tmp_path)

    def test_invalid_override_fails(self, tmp_path):
        with pytest.raises(ValueError):
            _build(tmp_path, shm_size="lots")


class TestSecurityFlagsUnchanged:

    def test_cap_drop_all(self, tmp_path):
        assert "--cap-drop=ALL" in _build(tmp_path)

    def test_no_new_privileges(self, tmp_path):
        assert "--security-opt=no-new-privileges" in _build(tmp_path)

    def test_no_privileged(self, tmp_path):
        assert not any("privileged" == t.lstrip("-") or t.startswith("--privileged")
                       for t in _build(tmp_path))

    def test_no_docker_socket_mount(self, tmp_path):
        assert "docker.sock" not in " ".join(_build(tmp_path))

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="--user is POSIX-only (no getuid)")
    def test_non_root_user_mapping(self, tmp_path):
        cmd = _build(tmp_path)
        assert "--user" in cmd
        assert cmd[cmd.index("--user") + 1] == "{}:{}".format(os.getuid(), os.getgid())

    def test_security_flags_with_override(self, tmp_path):
        cmd = _build(tmp_path, shm_size="2g")
        assert "--cap-drop=ALL" in cmd
        assert "--security-opt=no-new-privileges" in cmd
        assert "--privileged" not in cmd


# ---------------------------------------------------------------------------
# Value validation and the CLI override
# ---------------------------------------------------------------------------

class TestValidation:

    @pytest.mark.parametrize("value", ["1025m", "1g", "2G", "1.5g", "1073741824",
                                       "1024mb", "1GiB", "512k"])
    def test_valid_sizes(self, value):
        assert ruc.validate_shm_size(value) == value

    @pytest.mark.parametrize("value", [None, "", "   ", "0", "0m", "-1g", "1025 m",
                                       "lots", "1025x", "m"])
    def test_invalid_sizes(self, value):
        with pytest.raises(ValueError):
            ruc.validate_shm_size(value)

    def test_shm_size_flag_default(self):
        assert ruc.shm_size_flag() == EXPECTED_FLAG

    def test_shm_size_flag_override(self):
        assert ruc.shm_size_flag("4g") == "--shm-size=4g"


class TestCliOverride:

    BASE_ARGV = ["run_unity_container.py", "--project-path", ".",
                 "--unity-version", "6000.6.7f1", "--target-platform", "Android"]

    def test_cli_default_is_none(self):
        with patch.object(sys, "argv", self.BASE_ARGV):
            args = ruc.parse_args()
        assert args.shm_size is None

    def test_cli_override(self):
        with patch.object(sys, "argv", self.BASE_ARGV + ["--shm-size", "2g"]):
            args = ruc.parse_args()
        assert args.shm_size == "2g"

    def test_cli_override_equals_form(self):
        with patch.object(sys, "argv", self.BASE_ARGV + ["--shm-size=3g"]):
            args = ruc.parse_args()
        assert args.shm_size == "3g"

    def test_cli_invalid_override_rejected(self, capsys):
        with patch.object(sys, "argv", self.BASE_ARGV + ["--shm-size", "lots"]):
            with pytest.raises(SystemExit) as exc:
                ruc.parse_args()
        assert exc.value.code == 2

    def test_cli_help_documents_flag(self, capsys):
        with patch.object(sys, "argv", ["run_unity_container.py", "--help"]):
            with pytest.raises(SystemExit):
                ruc.parse_args()
        out = capsys.readouterr().out
        assert "--shm-size" in out
        assert "dockerShmSize" in out


# ---------------------------------------------------------------------------
# validate_unity_image.py
# ---------------------------------------------------------------------------

def _completed(stdout="", rc=0):
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=stdout, stderr="")


class TestValidateUnityImageShm:

    def test_validator_shares_the_helper(self):
        """No copy of the value: the validator uses run_unity_container's helper."""
        assert vui.shm_size_flag is ruc.shm_size_flag

    def test_run_in_image_editor_probe_gets_flag(self):
        with patch.object(vui.subprocess, "run", return_value=_completed("OK")) as run:
            vui._run_in_image("docker", FAKE_IMAGE, ["true"], starts_editor=True)
        cmd = run.call_args[0][0]
        assert EXPECTED_FLAG in cmd
        assert cmd.index(EXPECTED_FLAG) < cmd.index(FAKE_IMAGE)
        assert "--cap-drop=ALL" in cmd
        assert "--security-opt=no-new-privileges" in cmd

    def test_run_in_image_shell_probe_has_no_flag(self):
        with patch.object(vui.subprocess, "run", return_value=_completed("OK")) as run:
            vui._run_in_image("docker", FAKE_IMAGE, ["true"])
        assert _shm_tokens(run.call_args[0][0]) == []

    def test_unity_version_check_passes_flag(self):
        with patch.object(vui.subprocess, "run",
                          return_value=_completed("6000.6.7f1")) as run:
            ok, _ = vui.check_unity_version("docker", FAKE_IMAGE, "6000.6.7f1")
        assert ok
        assert _shm_tokens(run.call_args[0][0]) == [EXPECTED_FLAG]

    def test_unity_version_check_honours_override(self):
        with patch.object(vui.subprocess, "run",
                          return_value=_completed("6000.6.7f1")) as run:
            vui.check_unity_version("docker", FAKE_IMAGE, None, shm_size="2g")
        assert _shm_tokens(run.call_args[0][0]) == ["--shm-size=2g"]

    def test_empty_default_fails_editor_probe(self):
        with patch.object(ruc, "DEFAULT_SHM_SIZE", ""):
            with pytest.raises(ValueError):
                vui._run_in_image("docker", FAKE_IMAGE, ["true"], starts_editor=True)

    @pytest.mark.parametrize("platform", ["Android", "WebGL", "StandaloneLinux64"])
    def test_every_editor_invocation_in_full_validation_has_flag(self, platform):
        """
        Run the whole validator with docker mocked. Any `docker run` whose
        command starts the Unity editor binary must carry the shm flag.
        """
        calls = []

        def fake_run(cmd, *a, **kw):
            calls.append(list(cmd))
            if cmd[1:2] == ["inspect"]:
                return _completed("[]", rc=1)
            return _completed("OK 6000.6.7f1 android-34 Revision = 25")

        with patch.object(vui, "_require_docker", return_value="docker"), \
                patch.object(vui.subprocess, "run", side_effect=fake_run), \
                patch.object(vui.shutil, "which", return_value="docker"):
            vui.validate_image(FAKE_IMAGE, platform, "6000.6.7f1", strict=False)

        runs = [c for c in calls if c[1:2] == ["run"]]
        editor_runs = [c for c in runs
                       if any(vui.UNITY_EXECUTABLE_PATH + " -" in t for t in c)]
        assert editor_runs, "expected at least one docker run that starts the editor"
        for c in editor_runs:
            assert EXPECTED_FLAG in c, "editor docker run without --shm-size: {}".format(c)
        for c in runs:
            assert "--cap-drop=ALL" in c
            assert "--security-opt=no-new-privileges" in c
            assert "--privileged" not in c

    def test_validator_cli_accepts_override(self):
        argv = ["validate_unity_image.py", "--image-ref", FAKE_IMAGE,
                "--target-platform", "Android", "--shm-size", "2g"]
        with patch.object(sys, "argv", argv), \
                patch.object(vui, "validate_image", return_value=([], [])) as vi:
            with pytest.raises(SystemExit) as exc:
                vui.main()
        assert exc.value.code == 0
        assert vi.call_args[1]["shm_size"] == "2g"

    def test_run_unity_container_forwards_override_to_validator(self, tmp_path):
        validator = SCRIPTS_DOCKER / "validate_unity_image.py"
        assert validator.is_file()
        args = argparse.Namespace(target_platform="Android", shm_size="2g")
        with patch.object(ruc.subprocess, "run", return_value=_completed("")) as run:
            ruc._validate_image("docker", FAKE_IMAGE, args)
        cmd = run.call_args[0][0]
        assert cmd[cmd.index("--shm-size") + 1] == "2g"

    def test_run_unity_container_no_override_lets_validator_use_default(self):
        args = argparse.Namespace(target_platform="Android", shm_size=None)
        with patch.object(ruc.subprocess, "run", return_value=_completed("")) as run:
            ruc._validate_image("docker", FAKE_IMAGE, args)
        assert "--shm-size" not in run.call_args[0][0]
