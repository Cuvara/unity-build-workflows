"""Crashlytics symbols: an Android build uploads the *.symbols.zip Unity wrote
next to the APK/AAB, on the build runner, and never fails the build."""
import os
import sys
import time
import zipfile
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "android"))

import upload_crashlytics_symbols as ucs  # noqa: E402

WORKFLOWS = REPO_ROOT / ".github" / "workflows"


def _zip(path, members=("arm64-v8a/libil2cpp.sym.so",)):
    with zipfile.ZipFile(path, "w") as zf:
        for m in members:
            zf.writestr(m, b"\0")
    return path


def _outputs(path):
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if "=" in line)


# ── Finding the zip ─────────────────────────────────────────────────────────

def test_prefers_the_zip_named_after_the_artifact(tmp_path):
    apk = tmp_path / "Game.apk"
    apk.write_bytes(b"apk")
    other = _zip(tmp_path / "Other-1.0-v1.symbols.zip")
    own = _zip(tmp_path / "Game-0.0.1-v122.symbols.zip")
    os.utime(other, (time.time() + 5, time.time() + 5))  # newer, but not ours
    assert ucs.find_symbols_zip(apk) == own


def test_falls_back_to_the_newest_zip(tmp_path):
    apk = tmp_path / "CartRougelike.apk"
    apk.write_bytes(b"apk")
    old = _zip(tmp_path / "a.symbols.zip")
    new = _zip(tmp_path / "b.symbols.zip")
    os.utime(old, (time.time() - 60, time.time() - 60))
    assert ucs.find_symbols_zip(apk) == new


def test_a_zip_from_an_older_build_is_ignored(tmp_path):
    apk = tmp_path / "Game.apk"
    apk.write_bytes(b"apk")
    stale = _zip(tmp_path / "Game.symbols.zip")
    hours_ago = time.time() - 3 * 3600
    os.utime(stale, (hours_ago, hours_ago))
    assert ucs.find_symbols_zip(apk) is None


def test_no_zip(tmp_path):
    apk = tmp_path / "Game.apk"
    apk.write_bytes(b"apk")
    assert ucs.find_symbols_zip(apk) is None


# ── Never failing the build ─────────────────────────────────────────────────

def test_missing_credentials_warns_and_exits_zero(tmp_path, monkeypatch, capsys):
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("FIREBASE_APP_ID", "1:1:android:a")
    monkeypatch.delenv("FIREBASE_SERVICE_ACCOUNT_JSON", raising=False)
    assert ucs.main(["--artifact", str(tmp_path / "Game.apk")]) == 0
    assert "::warning title=Crashlytics symbols not uploaded::" in capsys.readouterr().out
    assert _outputs(out)["symbols-uploaded"] == "false"


def test_missing_app_id_warns_and_exits_zero(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("FIREBASE_APP_ID", raising=False)
    monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", "{}")
    assert ucs.main(["--artifact", str(tmp_path / "Game.apk")]) == 0
    assert "FIREBASE_APP_ID_ANDROID" in capsys.readouterr().out


def test_no_cli_warns_and_exits_zero(tmp_path, monkeypatch, capsys):
    apk = tmp_path / "Game.apk"
    apk.write_bytes(b"apk")
    _zip(tmp_path / "Game.symbols.zip")
    monkeypatch.setenv("FIREBASE_APP_ID", "1:1:android:a")
    monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", "{}")
    monkeypatch.setattr(ucs, "firebase_command", lambda version: None)
    assert ucs.main(["--artifact", str(apk)]) == 0
    assert "npx" in capsys.readouterr().out


# ── The upload itself, with a fake CLI ──────────────────────────────────────

def test_uploads_the_extracted_folder_with_credentials_in_a_file(tmp_path, monkeypatch):
    apk = tmp_path / "Game.apk"
    apk.write_bytes(b"apk")
    _zip(tmp_path / "Game.symbols.zip")
    record = tmp_path / "record.txt"
    fake = tmp_path / "fake_firebase.py"
    fake.write_text(
        "import os, sys, pathlib\n"
        "folder = pathlib.Path(sys.argv[-1])\n"
        "creds = open(os.environ['GOOGLE_APPLICATION_CREDENTIALS']).read()\n"
        f"open(r'{record}', 'w').write('|'.join(sys.argv[1:-1]) + '\\n' + creds + '\\n' + "
        "str((folder / 'arm64-v8a' / 'libil2cpp.sym.so').exists()) + '\\n' + "
        "str('FIREBASE_SERVICE_ACCOUNT_JSON' in os.environ))\n",
        encoding="utf-8")
    monkeypatch.setattr(ucs, "firebase_command", lambda version: [sys.executable, str(fake)])
    monkeypatch.setenv("FIREBASE_APP_ID", "1:1:android:a")
    monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", '{"secret": 1}')
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))

    assert ucs.main(["--artifact", str(apk)]) == 0
    args, creds, extracted, leaked = record.read_text(encoding="utf-8").splitlines()
    assert args == "crashlytics:symbols:upload|--app=1:1:android:a|--non-interactive"
    assert creds == '{"secret": 1}'
    assert extracted == "True"
    assert leaked == "False", "the key JSON must not reach the CLI's environment"
    assert _outputs(out)["symbols-uploaded"] == "true"
    assert _outputs(out)["symbols-zip"] == "Game.symbols.zip"


def test_cli_failure_warns_and_exits_zero(tmp_path, monkeypatch, capsys):
    apk = tmp_path / "Game.apk"
    apk.write_bytes(b"apk")
    _zip(tmp_path / "Game.symbols.zip")
    monkeypatch.setattr(ucs, "firebase_command", lambda version: [sys.executable, "-c", "import sys; sys.exit(2)"])
    monkeypatch.setenv("FIREBASE_APP_ID", "1:1:android:a")
    monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", "{}")
    assert ucs.main(["--artifact", str(apk)]) == 0
    assert "Firebase Crash Symbol Uploader" in capsys.readouterr().out


def test_rejects_paths_that_leave_the_temp_folder(tmp_path):
    bad = _zip(tmp_path / "bad.symbols.zip", members=("../escape.so",))
    try:
        ucs.extract(bad, tmp_path / "into")
    except ValueError:
        return
    raise AssertionError("a ../ member must be refused")


# ── Workflow wiring ─────────────────────────────────────────────────────────

def _load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _call_inputs(wf):
    on = wf.get("on", wf.get(True))
    return on["workflow_call"]["inputs"]


def test_input_is_opt_in_in_both_workflows():
    for name in ("unity-pipeline.yml", "reusable-build-platform.yml"):
        spec = _call_inputs(_load(name))["crashlytics-symbols"]
        assert spec["type"] == "boolean" and spec["default"] is False, name


def test_pipeline_passes_it_to_android_platform_builds_only():
    text = (WORKFLOWS / "unity-pipeline.yml").read_text(encoding="utf-8")
    assert "crashlytics-symbols: ${{ inputs.crashlytics-symbols && matrix.platform == 'Android' }}" in text


def test_upload_step_runs_after_delivery_and_never_fails_the_build():
    steps = _load("reusable-build-platform.yml")["jobs"]["build"]["steps"]
    names = [s.get("name") for s in steps]
    deliver = names.index("Deliver the build")
    upload = names.index("Upload Crashlytics symbols")
    assert upload > deliver
    step = steps[upload]
    assert step["continue-on-error"] is True
    assert "inputs.crashlytics-symbols" in step["if"] and "inputs.platform == 'Android'" in step["if"]
    assert step["env"]["FIREBASE_SERVICE_ACCOUNT_JSON"] == "${{ secrets.FIREBASE_SERVICE_ACCOUNT_JSON }}"
    assert step["env"]["FIREBASE_APP_ID"] == "${{ vars.FIREBASE_APP_ID_ANDROID }}"
    assert "upload_crashlytics_symbols.py" in step["run"]


# ── Crashlytics link for the build message ─────────────────────────────────

def test_the_console_link_needs_a_project_and_a_package(tmp_path, monkeypatch):
    creds = '{"project_id": "cart-rouge"}'
    monkeypatch.setenv("ANDROID_PACKAGE_NAME", "com.example.game")
    aab = tmp_path / "Game.aab"
    aab.write_bytes(b"aab")
    assert ucs.crashlytics_url(aab, creds) == (
        "https://console.firebase.google.com/project/cart-rouge/crashlytics/app/android:com.example.game/issues")
    assert ucs.crashlytics_url(aab, "{}") == ""
    assert ucs.crashlytics_url(aab, "not json") == ""
    monkeypatch.delenv("ANDROID_PACKAGE_NAME")
    assert ucs.crashlytics_url(aab, creds) == ""


def test_an_apk_names_its_own_package(tmp_path, monkeypatch):
    monkeypatch.delenv("ANDROID_PACKAGE_NAME", raising=False)
    monkeypatch.setattr(ucs, "parse_manifest_attributes", lambda raw: {"package": "com.from.apk"})
    apk = tmp_path / "Game.apk"
    with zipfile.ZipFile(apk, "w") as zf:
        zf.writestr("AndroidManifest.xml", b"\0")
    assert ucs.package_name(apk) == "com.from.apk"


def test_the_build_result_carries_the_link_to_discord():
    rbp = yaml.safe_load((WORKFLOWS / "reusable-build-platform.yml").read_text(encoding="utf-8"))
    writer = next(s for s in rbp["jobs"]["build"]["steps"] if s.get("id") == "set-outputs")
    assert writer["env"]["CRASHLYTICS_URL"] == "${{ steps.crashlytics-symbols.outputs.crashlytics-url }}"
    assert writer["env"]["SYMBOLS_UPLOADED"] == "${{ steps.crashlytics-symbols.outputs.symbols-uploaded }}"
    pipeline = yaml.safe_load((WORKFLOWS / "unity-pipeline.yml").read_text(encoding="utf-8"))
    post = next(s for s in pipeline["jobs"]["notify-discord"]["steps"] if s.get("name") == "Post build to Discord thread")
    assert post["with"]["platform-crashlytics"] == "${{ steps.diag.outputs.platform-crashlytics }}"
