#!/usr/bin/env python3
"""Summarize a decoded provisioning profile (the XML plist `security cms -D` prints) as JSON.

Used by sync_firebase_devices.sh: the profile in IOS_PROVISIONING_PROFILE_BASE64 is the template the
synced profile copies (its name, type, app id, team and certificate) and the fallback when the sync
fails. Python 3.8-compatible; reads only the standard library.

  python3 profile_info.py --plist template.plist > info.json
"""
import argparse
import hashlib
import json
import plistlib
import sys


def profile_type(data):
    """ad-hoc | development | enterprise | app-store, from what the profile allows."""
    entitlements = data.get("Entitlements") or {}
    if entitlements.get("get-task-allow"):
        return "development"
    if data.get("ProvisionsAllDevices"):
        return "enterprise"
    if data.get("ProvisionedDevices"):
        return "ad-hoc"
    return "app-store"


def summarize(data):
    teams = data.get("TeamIdentifier") or []
    team = teams[0] if teams else ""
    app_id = (data.get("Entitlements") or {}).get("application-identifier", "")
    bundle_id = app_id[len(team) + 1:] if team and app_id.startswith(team + ".") else app_id
    return {
        "name": data.get("Name", ""),
        "uuid": data.get("UUID", ""),
        "type": profile_type(data),
        "bundle_id": bundle_id,
        "team_id": team,
        "devices": [str(d) for d in (data.get("ProvisionedDevices") or [])],
        # The certificate the profile signs with: the synced profile must use the same one,
        # the one the build's keychain gets from IOS_DISTRIBUTION_CERTIFICATE_BASE64.
        "certificate_sha1": [hashlib.sha1(bytes(c)).hexdigest()
                             for c in (data.get("DeveloperCertificates") or [])],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--plist", required=True, help="the profile's decoded XML plist")
    args = parser.parse_args(argv)
    with open(args.plist, "rb") as handle:
        data = plistlib.load(handle)
    json.dump(summarize(data), sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
