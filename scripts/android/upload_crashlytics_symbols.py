#!/usr/bin/env python3
"""
upload_crashlytics_symbols.py
Give Firebase Crashlytics the native symbols of an Android build.

Unity writes `<name>[-<version>-v<code>].symbols.zip` next to the APK/AAB when
the build profile's Debug Symbols are on (Public or Debugging, zip format). The
zip holds the symbol tables of libil2cpp, libunity, libmain and
lib_burst_generated per ABI. Without them a native crash in Crashlytics is a
list of addresses.

With firebase storage the build folder is never uploaded as an artifact: the
zip exists only on the runner that built it. So this runs on that runner, in
the build job, after delivery.

It never fails the build. A missing zip, missing credentials or a failed upload
is a `::warning::` and exit 0: the build is still good, its crash reports just
show addresses.

    upload_crashlytics_symbols.py --artifact build/Android/Game.apk

Environment:
    FIREBASE_APP_ID                Firebase Android app id (1:123:android:abc).
    FIREBASE_SERVICE_ACCOUNT_JSON  Service account key JSON, role Firebase
                                   Crash Symbol Uploader. Read from the env, written
                                   to a temp file, never printed or put on a
                                   command line.
    FIREBASE_TOOLS_VERSION         firebase-tools version for npx when
                                   `firebase` is not on PATH (default below).

    ANDROID_PACKAGE_NAME           Application id, used for the console link when
                                   the artifact is an AAB (an APK's own manifest
                                   is read first).

Outputs ($GITHUB_OUTPUT): symbols-uploaded (true|false), symbols-zip,
symbols-size-mb, crashlytics-url (the app's Crashlytics page in the Firebase
console, for the build notification; empty when the project or package is
unknown). A line goes to $GITHUB_STEP_SUMMARY too.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from axml import AxmlError, parse_manifest_attributes  # noqa: E402

DEFAULT_FIREBASE_TOOLS_VERSION = "15.39.0"
UPLOAD_TIMEOUT_SECONDS = 1800
# A zip written more than this long before the artifact belongs to an older
# build that a self-hosted runner kept in build/.
STALE_SECONDS = 3600


def env(name, default=""):
    return (os.environ.get(name) or default).strip()


def warn(title, message):
    print(f"::warning title={title}::{message}")


def write_output(**values):
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        for key, value in values.items():
            fh.write(f"{key}={value}\n")


def write_summary(line):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def find_symbols_zip(artifact):
    """The symbols zip Unity wrote for this artifact, or None.

    Unity names it after the output file, with or without `-<version>-v<code>`:
    prefer a zip whose name starts with the artifact's stem, then the newest one
    in the folder. A zip much older than the artifact is from another build.
    """
    artifact = Path(artifact)
    folder = artifact.parent
    if not folder.is_dir():
        return None
    candidates = sorted(folder.glob("*.symbols.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        return None
    own = [p for p in candidates if p.name.startswith(artifact.stem)]
    chosen = (own or candidates)[0]
    if artifact.exists() and artifact.stat().st_mtime - chosen.stat().st_mtime > STALE_SECONDS:
        return None
    return chosen


def package_name(artifact):
    """The application id: an APK's compiled manifest, else ANDROID_PACKAGE_NAME."""
    artifact = Path(artifact)
    if artifact.suffix.lower() == ".apk" and artifact.is_file():
        try:
            with zipfile.ZipFile(artifact) as zf:
                package = str(parse_manifest_attributes(zf.read("AndroidManifest.xml")).get("package", ""))
                if package:
                    return package
        except (OSError, KeyError, AxmlError, zipfile.BadZipFile):
            pass
    return env("ANDROID_PACKAGE_NAME")


def crashlytics_url(artifact, creds_json):
    """The app's Crashlytics issues page, or '' when the project or the package is unknown."""
    try:
        project = (json.loads(creds_json or "{}") or {}).get("project_id", "")
    except ValueError:
        project = ""
    package = package_name(artifact)
    if not project or not package:
        return ""
    return f"https://console.firebase.google.com/project/{project}/crashlytics/app/android:{package}/issues"


def firebase_command(version):
    """The Firebase CLI as an argv prefix: `firebase` on PATH, else npx."""
    firebase = shutil.which("firebase")
    if firebase:
        return [firebase]
    npx = shutil.which("npx")
    if npx:
        return [npx, "--yes", f"firebase-tools@{version}"]
    return None


def extract(zip_path, into):
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.namelist():
            # No absolute paths or parent hops out of the temp folder.
            target = (Path(into) / member).resolve()
            if not str(target).startswith(str(Path(into).resolve())):
                raise ValueError(f"unsafe path in symbols zip: {member}")
        zf.extractall(into)


def upload(artifact):
    """Returns (zip_path or None, problem or None)."""
    app_id = env("FIREBASE_APP_ID")
    creds_json = env("FIREBASE_SERVICE_ACCOUNT_JSON")
    if not app_id:
        return None, "FIREBASE_APP_ID_ANDROID is not set: Crashlytics needs the Firebase Android app id (1:123:android:abc)."
    if not creds_json:
        return None, "FIREBASE_SERVICE_ACCOUNT_JSON is not set: a service account with the Firebase Crash Symbol Uploader role uploads the symbols."

    zip_path = find_symbols_zip(artifact)
    if zip_path is None:
        return None, (
            f"No *.symbols.zip from this build next to {artifact}. Turn on Debug Symbols "
            "(Public or Debugging, zip) in the Android build profile."
        )

    cli = firebase_command(env("FIREBASE_TOOLS_VERSION", DEFAULT_FIREBASE_TOOLS_VERSION))
    if cli is None:
        return zip_path, "Neither the Firebase CLI (firebase-tools) nor npx is on PATH: install Node.js or `npm install -g firebase-tools`."

    work = tempfile.mkdtemp(prefix="crashlytics-symbols-")
    creds_path = None
    try:
        symbols_dir = Path(work) / "symbols"
        extract(zip_path, symbols_dir)

        fd, creds_path = tempfile.mkstemp(suffix=".json", prefix="firebase-sa-")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(creds_json)

        cmd = cli + ["crashlytics:symbols:upload", f"--app={app_id}", "--non-interactive", str(symbols_dir)]
        proc_env = {**os.environ, "GOOGLE_APPLICATION_CREDENTIALS": creds_path}
        proc_env.pop("FIREBASE_SERVICE_ACCOUNT_JSON", None)
        started = time.time()
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=UPLOAD_TIMEOUT_SECONDS, env=proc_env)
        output = "\n".join(p for p in (proc.stdout, proc.stderr) if p).replace(creds_path, "<credentials>")
        print(output)
        if proc.returncode != 0:
            return zip_path, (
                f"Firebase CLI failed (exit {proc.returncode}). Check FIREBASE_APP_ID_ANDROID and that the "
                f"service account has the Firebase Crash Symbol Uploader role. {output.strip()[-400:]}"
            )
        print(f"Uploaded {zip_path.name} in {time.time() - started:.0f} s.")
        return zip_path, None
    except subprocess.TimeoutExpired:
        return zip_path, f"Symbol upload timed out after {UPLOAD_TIMEOUT_SECONDS} seconds."
    except (OSError, ValueError, zipfile.BadZipFile) as e:
        return zip_path, f"Could not read {zip_path.name}: {e}"
    finally:
        if creds_path and os.path.exists(creds_path):
            os.unlink(creds_path)
        shutil.rmtree(work, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--artifact", required=True, help="Path of the APK/AAB the build wrote.")
    args = parser.parse_args(argv)

    zip_path, problem = upload(args.artifact)
    size_mb = f"{zip_path.stat().st_size / 1048576:.1f}" if zip_path and zip_path.exists() else ""
    console = crashlytics_url(args.artifact, env("FIREBASE_SERVICE_ACCOUNT_JSON"))
    write_output(
        **{"symbols-uploaded": "false" if problem else "true",
           "symbols-zip": zip_path.name if zip_path else "",
           "symbols-size-mb": size_mb,
           "crashlytics-url": console})
    if problem:
        warn("Crashlytics symbols not uploaded", problem)
        write_summary(f"- Crashlytics symbols: **not uploaded**. {problem}")
    else:
        write_summary(f"- Crashlytics symbols: uploaded `{zip_path.name}` ({size_mb} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
