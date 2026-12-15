"""iOS builds register the Firebase testers' devices and sign with a profile that lists them.

ios-sync-firebase-devices: scripts/ios/sync_firebase_devices.sh (+ profile_info.py) and the
`ios sync_firebase_devices` lane run before "iOS — Configure Xcode signing"; both signing steps
then take the regenerated profile, else the secret one. docs/IOS_SIGNING.md "Firebase tester devices".
"""
import base64
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
IOS = REPO_ROOT / "scripts" / "ios"
SCRIPT = IOS / "sync_firebase_devices.sh"
FASTFILE = REPO_ROOT / "fastlane" / "Fastfile"
REUSABLE = REPO_ROOT / ".github" / "workflows" / "reusable-build-platform.yml"
PIPELINE = REPO_ROOT / ".github" / "workflows" / "unity-pipeline.yml"

sys.path.insert(0, str(IOS))
import profile_info  # noqa: E402

CERT = b"\x30\x82fake-der-certificate"
TEAM = "TEAM123456"


def _profile(**over):
    data = {
        "Name": "Game AdHoc",
        "UUID": "11111111-2222-3333-4444-555555555555",
        "TeamIdentifier": [TEAM],
        "Entitlements": {"application-identifier": TEAM + ".com.example.game", "get-task-allow": False},
        "ProvisionedDevices": ["00008030-000A", "00008030-000B"],
        "DeveloperCertificates": [CERT],
    }
    data.update(over)
    return {k: v for k, v in data.items() if v is not None}


# ── profile_info.py ─────────────────────────────────────────────────────────

def test_profile_info_reads_the_template():
    info = profile_info.summarize(_profile())
    assert info["type"] == "ad-hoc"
    assert info["name"] == "Game AdHoc"
    assert info["bundle_id"] == "com.example.game"
    assert info["team_id"] == TEAM
    assert info["devices"] == ["00008030-000A", "00008030-000B"]
    assert info["certificate_sha1"] == [hashlib.sha1(CERT).hexdigest()]


@pytest.mark.parametrize("over, expected", [
    ({"Entitlements": {"application-identifier": TEAM + ".x", "get-task-allow": True}}, "development"),
    ({"ProvisionedDevices": None, "ProvisionsAllDevices": True}, "enterprise"),
    ({"ProvisionedDevices": None}, "app-store"),
])
def test_profile_type(over, expected):
    assert profile_info.summarize(_profile(**over))["type"] == expected


def test_profile_info_cli(tmp_path):
    plist = tmp_path / "p.plist"
    plist.write_bytes(plistlib.dumps(_profile()))
    r = subprocess.run([sys.executable, str(IOS / "profile_info.py"), "--plist", str(plist)],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["type"] == "ad-hoc"


# ── workflow wiring ─────────────────────────────────────────────────────────

def _steps():
    wf = yaml.safe_load(REUSABLE.read_text(encoding="utf-8"))
    job = next(j for j in wf["jobs"].values() if "steps" in j)
    return wf, job["steps"]


def test_input_is_optional_and_off_by_default():
    for path in (REUSABLE, PIPELINE):
        wf = yaml.safe_load(path.read_text(encoding="utf-8"))
        spec = wf[True]["workflow_call"]["inputs"]["ios-sync-firebase-devices"]
        assert spec["type"] == "boolean" and spec["default"] is False and not spec.get("required")


def test_pipeline_passes_it_to_ios_rows_only():
    text = PIPELINE.read_text(encoding="utf-8")
    assert "ios-sync-firebase-devices: ${{ inputs.ios-sync-firebase-devices && matrix.platform == 'iOS' }}" in text


def test_sync_runs_before_signing_and_never_fails_the_build():
    _, steps = _steps()
    names = [s.get("name", "") for s in steps]
    sync = names.index("iOS — Sync Firebase tester devices")
    assert names.index("iOS — Setup Fastlane (devices)") < sync < names.index("iOS — Configure Xcode signing")
    step = steps[sync]
    assert step["continue-on-error"] is True
    cond = step["if"]
    for part in ("inputs.ios-sync-firebase-devices", "inputs.sign-ios", "inputs.platform == 'iOS'",
                 "inputs.build-delivery == 'firebase'", "steps.ios-guard.outputs.blocked != 'true'"):
        assert part in cond
    assert "secrets." not in step["run"], "secrets go through env: only"
    assert step["env"]["FIREBASE_APP_ID"] == "${{ vars.FIREBASE_APP_ID_IOS }}"
    for key in ("IOS_PROVISIONING_PROFILE_BASE64", "FIREBASE_SERVICE_ACCOUNT_JSON",
                "APP_STORE_CONNECT_KEY_ID", "APP_STORE_CONNECT_PRIVATE_KEY"):
        assert step["env"][key] == "${{ secrets.%s }}" % key


def test_both_signing_steps_take_the_synced_profile_else_the_secret():
    _, steps = _steps()
    by_name = {s.get("name"): s for s in steps}
    fallback = "${{ env.IOS_SYNCED_PROFILE_BASE64 || secrets.IOS_PROVISIONING_PROFILE_BASE64 }}"
    assert by_name["iOS — Configure Xcode signing"]["env"]["IOS_PROVISIONING_PROFILE_BASE64"] == fallback
    assert by_name["iOS — Setup signing"]["with"]["ios-provisioning-profile-base64"] == fallback
    # The export method follows the synced profile (ad-hoc for an app-store secret).
    assert by_name["iOS — Configure Xcode signing"]["env"]["EXPORT_METHOD"].startswith(
        "${{ env.IOS_SYNCED_EXPORT_METHOD ||")
    assert by_name["iOS — Setup signing"]["with"]["export-method"].startswith(
        "${{ env.IOS_SYNCED_EXPORT_METHOD ||")


def test_fastfile_lane():
    text = FASTFILE.read_text(encoding="utf-8")
    lane = text[text.index("lane :sync_firebase_devices"):]
    lane = lane[:lane.index("\n  end\n")]
    for call in ("firebase_app_distribution_get_udids(", "configure_asc_api_key",
                 "register_devices(", "get_provisioning_profile(", "force:", "cert_id:",
                 "provisioning_name:", "ignore_profiles_with_different_name: true"):
        assert call in lane, call
    # fastlane rejects "adhoc: ..., development: false" ("You can't enable both"): only one key is passed.
    assert "development:" not in lane.replace("{ development: true }", "")
    assert "adhoc:" not in lane.replace("{ adhoc: true }", "")
    # The action returns a UUID, not the file: the path comes from lane_context (run #139 got "None").
    assert "lane_context[SharedValues::SIGH_PROFILE_PATH]" in lane
    # Nothing to register: no ASC call at all.
    assert lane.index("if from_template && missing.empty?") < lane.index("configure_asc_api_key")
    # Another profile than the template (app-store secret): downloaded, regenerated only when a device is missing.
    assert "fetch.call(false)" in lane and "path = fetch.call(true) unless missing.empty?" in lane


# ── the script, with stubbed security / bundle ──────────────────────────────

needs_posix = pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"),
                                 reason="runs the bash script with POSIX stubs")

STUB_BUNDLE = r"""#!/usr/bin/env bash
set -euo pipefail
[[ "$1" == "exec" ]] || exit 0
printf '%s\n' "$@" > "${STUB_ARGS}"
[[ "${STUB_FASTLANE:-ok}" == "fail" ]] && { echo "fastlane boom" >&2; exit 1; }
for a in "$@"; do
  case "$a" in result:*) RES="${a#result:}";; output_dir:*) OUT="${a#output_dir:}";; esac
done
if [[ "${STUB_FASTLANE:-ok}" == "regen" ]]; then
  printf 'NEWPROFILE' > "${OUT}/synced.mobileprovision"
  P="${OUT}/synced.mobileprovision"; P="${P//\\/\\\\}"
  printf '{"firebase_devices": 3, "missing_devices": 1, "regenerated": true, "profile_path": "%s"}' "${P}" > "${RES}"
else
  printf '{"firebase_devices": 2, "missing_devices": 0, "regenerated": false, "profile_path": ""}' > "${RES}"
fi
"""


def _run(tmp_path, profile, mode="ok", env_over=None):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    plist = tmp_path / "template.plist"
    plist.write_bytes(plistlib.dumps(profile))
    (bin_dir / "security").write_text('#!/usr/bin/env bash\ncat "$FIXTURE_PLIST"\n')
    (bin_dir / "bundle").write_text(STUB_BUNDLE)
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    out, genv, summ = tmp_path / "out", tmp_path / "env", tmp_path / "summary"
    for f in (out, genv, summ):
        f.write_text("")
    (tmp_path / "toolkit").mkdir(exist_ok=True)
    env = {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(tmp_path), "RUNNER_TEMP": str(tmp_path),
        "FIXTURE_PLIST": str(plist), "STUB_FASTLANE": mode, "TOOLKIT_DIR": str(tmp_path / "toolkit"),
        "IOS_PROVISIONING_PROFILE_BASE64": base64.b64encode(b"opaque-cms").decode(),
        "FIREBASE_APP_ID": "1:1:ios:1", "FIREBASE_SERVICE_ACCOUNT_JSON": "{}",
        "APP_STORE_CONNECT_KEY_ID": "K", "APP_STORE_CONNECT_PRIVATE_KEY": "P",
        "GITHUB_OUTPUT": str(out), "GITHUB_ENV": str(genv), "GITHUB_STEP_SUMMARY": str(summ),
        "PYTHON": sys.executable, "STUB_ARGS": str(tmp_path / "args"),
    }
    env.update(env_over or {})
    r = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=60)
    return r, out.read_text(), genv.read_text()


@needs_posix
def test_regenerated_profile_goes_to_github_env_masked(tmp_path):
    r, out, genv = _run(tmp_path, _profile(), mode="regen")
    assert r.returncode == 0, r.stderr
    b64 = base64.b64encode(b"NEWPROFILE").decode()
    assert f"IOS_SYNCED_PROFILE_BASE64<<__IOS_SYNCED_PROFILE__\n{b64}\n__IOS_SYNCED_PROFILE__" in genv
    assert f"::add-mask::{b64}" in r.stdout
    assert "regenerated=True" in out or "regenerated=true" in out
    assert "missing-devices=1" in out


@needs_posix
def test_nothing_missing_keeps_the_secret_profile(tmp_path):
    r, out, genv = _run(tmp_path, _profile(), mode="ok")
    assert r.returncode == 0, r.stderr
    assert "IOS_SYNCED_PROFILE_BASE64" not in genv
    assert "missing-devices=0" in out


@needs_posix
def test_enterprise_profile_is_skipped_without_fastlane(tmp_path):
    r, out, genv = _run(tmp_path, _profile(ProvisionedDevices=None, ProvisionsAllDevices=True), mode="fail")
    assert r.returncode == 0, r.stderr
    assert "nothing to register" in r.stdout
    assert "IOS_SYNCED_PROFILE_BASE64" not in genv


@needs_posix
def test_app_store_profile_signs_with_an_ad_hoc_profile_of_its_own(tmp_path):
    # An App Store profile installs on no device: the build signs and exports ad-hoc.
    r, out, genv = _run(tmp_path, _profile(Name="Game", ProvisionedDevices=None), mode="regen")
    assert r.returncode == 0, r.stderr
    args = (tmp_path / "args").read_text().splitlines()
    assert "target_type:ad-hoc" in args and "target_name:Game AdHoc" in args
    assert "IOS_SYNCED_PROFILE_BASE64<<" in genv
    assert "IOS_SYNCED_EXPORT_METHOD=ad-hoc" in genv


@needs_posix
def test_fastlane_failure_warns_and_exits_non_zero(tmp_path):
    r, _, genv = _run(tmp_path, _profile(), mode="fail")
    assert r.returncode != 0
    assert "::warning title=iOS devices not synced::" in r.stderr
    assert "IOS_SYNCED_PROFILE_BASE64" not in genv


@needs_posix
def test_missing_credentials_fail_before_anything_runs(tmp_path):
    r, _, _ = _run(tmp_path, _profile(), env_over={"APP_STORE_CONNECT_KEY_ID": ""})
    assert r.returncode != 0
    assert "APP_STORE_CONNECT_KEY_ID" in r.stderr
