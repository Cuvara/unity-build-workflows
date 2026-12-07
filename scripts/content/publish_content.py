#!/usr/bin/env python3
"""
publish_content.py
Upload a remote-content build (Addressables bundles + catalog) to one or more
storages, optionally point a channel at it, and tell a hub about it.

The Unity side writes, per build, a `content-build.json` report listing every
file to publish, with paths in the storage layout shared by game, CI and hub:

    {project}/{platform}/bundles/{bundle}                     immutable, hashed names
    {project}/{platform}/builds/{buildId}/...                 one build: catalog, report, state
    {project}/{platform}/channels/{channel}/{baseline}.json   the manifest a channel serves

Storages come from a JSON list (the CONTENT_TARGETS repository variable):

    [{"id": "r2",  "kind": "r2",  "account_id": "...", "bucket": "content",
      "public_base_url": "https://cdn.example.com", "priority": 0},
     {"id": "ccd", "kind": "ccd", "project_id": "...", "environment_id": "...",
      "bucket_id": "...", "public_base_url": "https://...?path={path}", "priority": 1},
     {"id": "s3",  "kind": "s3",  "endpoint": "https://s3.example.com", "bucket": "b",
      "region": "us-east-1", "public_base_url": "https://b.example.com", "priority": 2}]

Credentials never sit in that list. They come from one JSON secret
(CONTENT_STORAGE_CREDENTIALS), keyed by storage id:

    {"r2":  {"access_key_id": "...", "secret_access_key": "..."},
     "ccd": {"key_id": "...", "secret": "..."}}

so a new storage needs no workflow change. Secrets are read from the
environment and never printed or put on a command line. SigV4 is signed here
with hmac/hashlib (no aws-cli on most self-hosted runners), like
scripts/common/publish_build.py.

Bundles whose name already exists on a storage are skipped (the name carries
the content hash). The report itself is uploaded last, so a build whose
report is present is complete on that storage.

Exit code: 0 when every storage got every file, 1 otherwise. One storage
failing does not stop the others.
"""

import argparse
import base64
import datetime
import hashlib
import hmac
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPORT_FILE = "content-build.json"
MANIFEST_SCHEMA = 1

IMMUTABLE = "public, max-age=31536000, immutable"
SHORT = "public, max-age=60"

CONTENT_TYPES = {
    ".json": "application/json",
    ".hash": "text/plain",
    ".bin": "application/octet-stream",
    ".bundle": "application/octet-stream",
}

CCD_API = "https://services.api.unity.com/ccd/management/v1"


def log(message):
    print(f"[publish-content] {message}", flush=True)


def warn(message):
    print(f"::warning::{message}", flush=True)


def error(message):
    print(f"::error::{message}", file=sys.stderr, flush=True)


def content_type(path):
    return CONTENT_TYPES.get(Path(path).suffix.lower(), "application/octet-stream")


def cache_control(storage_path):
    return SHORT if "/channels/" in storage_path else IMMUTABLE


# ── S3 / R2 ──────────────────────────────────────────────────────────────────

def _sign_key(secret, date_stamp, region, service):
    key = ("AWS4" + secret).encode()
    for part in (date_stamp, region, service, "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    return key


class S3Storage:
    """Any S3-compatible bucket; Cloudflare R2 is kind "r2" (endpoint from the account id)."""

    def __init__(self, target, credentials, opener=None):
        self.id = target["id"]
        if target.get("kind") == "r2" and not target.get("endpoint"):
            target = dict(target, endpoint=f"https://{target['account_id']}.r2.cloudflarestorage.com")
        self.endpoint = target["endpoint"].rstrip("/")
        self.bucket = target["bucket"]
        self.region = target.get("region") or "auto"
        self.access_key = credentials.get("access_key_id", "")
        self.secret_key = credentials.get("secret_access_key", "")
        if not self.access_key or not self.secret_key:
            raise ValueError(f"storage '{self.id}': credentials need access_key_id and secret_access_key")
        self.opener = opener or urllib.request.urlopen

    def _request(self, method, key, body=b"", headers=None):
        parsed = urllib.parse.urlparse(self.endpoint)
        host = parsed.netloc
        canonical_uri = "/" + urllib.parse.quote(f"{self.bucket}/{key}", safe="/-_.~")
        payload_hash = hashlib.sha256(body).hexdigest()
        now = datetime.datetime.now(datetime.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")

        signed = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
        for name, value in (headers or {}).items():
            signed[name.lower()] = value
        names = sorted(signed)
        canonical_headers = "".join(f"{n}:{signed[n]}\n" for n in names)
        signed_headers = ";".join(names)
        canonical_request = "\n".join([method, canonical_uri, "", canonical_headers, signed_headers, payload_hash])
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                                    hashlib.sha256(canonical_request.encode()).hexdigest()])
        signature = hmac.new(_sign_key(self.secret_key, date_stamp, self.region, "s3"),
                             string_to_sign.encode(), hashlib.sha256).hexdigest()
        request_headers = {n: signed[n] for n in names if n != "host"}
        request_headers["Authorization"] = (f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, "
                                            f"SignedHeaders={signed_headers}, Signature={signature}")
        request = urllib.request.Request(f"{parsed.scheme}://{host}{canonical_uri}",
                                         data=body if method == "PUT" else None,
                                         method=method, headers=request_headers)
        return self.opener(request, timeout=600)

    def exists(self, key, size):
        try:
            with self._request("HEAD", key) as response:
                length = response.headers.get("Content-Length")
                return response.status == 200 and (length is None or int(length) == size)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False
            raise

    def put(self, key, body, ctype, cache):
        with self._request("PUT", key, body, {"content-type": ctype, "cache-control": cache}) as response:
            if response.status not in (200, 201):
                raise RuntimeError(f"unexpected status {response.status}")


# ── Unity Cloud Content Delivery ─────────────────────────────────────────────

class CcdStorage:
    """Unity CCD bucket entries, addressed by path (the game reads entry_by_path/content)."""

    def __init__(self, target, credentials, opener=None):
        self.id = target["id"]
        key_id = credentials.get("key_id", "")
        secret = credentials.get("secret", "")
        if not key_id or not secret:
            raise ValueError(f"storage '{self.id}': credentials need key_id and secret (a UGS service account)")
        self.auth = "Basic " + base64.b64encode(f"{key_id}:{secret}".encode()).decode()
        self.base = (f"{CCD_API}/projects/{target['project_id']}/environments/{target['environment_id']}"
                     f"/buckets/{target['bucket_id']}")
        self.opener = opener or urllib.request.urlopen

    def _call(self, method, url, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": self.auth, "Content-Type": "application/json", "Accept": "application/json"})
        with self.opener(request, timeout=120) as response:
            raw = response.read()
            return json.loads(raw.decode()) if raw else {}

    def _entry(self, key):
        try:
            return self._call("GET", f"{self.base}/entry_by_path/?path={urllib.parse.quote(key, safe='')}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    def exists(self, key, size):
        entry = self._entry(key)
        return bool(entry) and int(entry.get("content_size", -1)) == size

    def put(self, key, body, ctype, cache):
        payload = {"content_hash": hashlib.md5(body).hexdigest(),
                   "content_size": len(body), "content_type": ctype, "signed_url": True}
        entry = self._entry(key)
        if entry is None:
            created = self._call("POST", f"{self.base}/entries/", {"path": key, **payload})
        else:
            # Updating by path: CCD refuses a `path` field in the body (400 "found unknown field: path").
            created = self._call("PUT", f"{self.base}/entry_by_path/?path={urllib.parse.quote(key, safe='')}", payload)
        signed_url = created.get("signed_url")
        if not signed_url:
            raise RuntimeError("CCD returned no signed upload url")
        request = urllib.request.Request(signed_url, data=body, method="PUT", headers={"Content-Type": ctype})
        with self.opener(request, timeout=600) as response:
            if response.status not in (200, 201, 204):
                raise RuntimeError(f"unexpected status {response.status}")


KINDS = {"r2": S3Storage, "s3": S3Storage, "ccd": CcdStorage}


def make_storage(target, credentials, opener=None):
    kind = (target.get("kind") or "").lower()
    if kind not in KINDS:
        raise ValueError(f"storage '{target.get('id')}': unknown kind '{kind}' (r2, s3, ccd)")
    return KINDS[kind](target, credentials.get(target["id"], {}), opener)


# ── Publishing ───────────────────────────────────────────────────────────────

def load_report(path):
    report = json.loads(Path(path).read_text(encoding="utf-8"))
    for field in ("project", "platform", "buildId", "baseline", "files"):
        if not report.get(field):
            raise ValueError(f"{path}: '{field}' is missing")
    return report


def ordered_files(report):
    """Bundles first, then the build folder; the report itself is appended by the caller (last)."""
    files = [f for f in report["files"] if not f["path"].endswith("/" + REPORT_FILE)]
    return sorted(files, key=lambda f: (0 if "/bundles/" in f["path"] else 1, f["path"]))


def report_key(report):
    return f"{report['project']}/{report['platform']}/builds/{report['buildId']}/{REPORT_FILE}"


def publish_to(storage, report, root, report_path, dry_run=False):
    """Uploads the build to one storage. Returns (uploaded, skipped)."""
    uploaded = skipped = 0
    for item in ordered_files(report):
        key = item["path"]
        local = Path(root) / key
        if not local.is_file():
            raise FileNotFoundError(f"{local} (listed in the report) does not exist")
        immutable_bundle = "/bundles/" in key
        if immutable_bundle and storage.exists(key, local.stat().st_size):
            skipped += 1
            continue
        if not dry_run:
            storage.put(key, local.read_bytes(), content_type(key), cache_control(key))
        uploaded += 1
    if not dry_run:
        storage.put(report_key(report), Path(report_path).read_bytes(), "application/json", IMMUTABLE)
    uploaded += 1
    return uploaded, skipped


def build_manifest(report, channel, targets):
    serving = sorted((t for t in targets if t.get("public_base_url")), key=lambda t: (t.get("priority", 0), t["id"]))
    return {
        "schema": MANIFEST_SCHEMA,
        "project": report["project"],
        "platform": report["platform"],
        "channel": channel,
        "baseline": report["baseline"],
        "buildId": report["buildId"],
        "blueprintVersion": report.get("blueprintVersion", ""),
        "createdAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "storages": [{"id": t["id"], "kind": t.get("kind", ""), "baseUrl": t["public_base_url"],
                      "priority": t.get("priority", 0)} for t in serving],
    }


def manifest_key(report, channel):
    return f"{report['project']}/{report['platform']}/channels/{channel}/{report['baseline']}.json"


def register_with_hub(url, token, report, results, opener=None):
    body = json.dumps({"report": report, "storages": results}).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with (opener or urllib.request.urlopen)(request, timeout=60) as response:
        if response.status >= 300:
            raise RuntimeError(f"hub answered {response.status}")


def parse_json_env(name, default):
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} is not valid JSON ({exc.msg})")


def run_publish(args, opener=None):
    targets = json.loads(args.targets) if args.targets else parse_json_env("CONTENT_TARGETS", [])
    if not targets:
        error("No storage: set CONTENT_TARGETS (a JSON list) or pass --targets.")
        return 1
    for target in targets:
        if not isinstance(target, dict) or not target.get("id"):
            raise ValueError("every CONTENT_TARGETS entry needs an 'id'")
    # Every configured storage serves the build, even when --only re-publishes to some of them.
    all_targets = targets
    only = {s.strip() for s in (args.only or "").split(",") if s.strip()}
    if only:
        unknown = sorted(only - {t["id"] for t in targets})
        if unknown:
            error(f"--only names storages that are not in CONTENT_TARGETS: {', '.join(unknown)}")
            return 1
        targets = [t for t in targets if t["id"] in only]
    credentials = parse_json_env(args.credentials_env, {})

    reports = sorted(Path(args.root).glob(f"*/*/builds/*/{REPORT_FILE}")) if not args.report else [Path(args.report)]
    if not reports:
        error(f"No {REPORT_FILE} under {args.root}: was remote content built (Remote delivery)?")
        return 1

    failed = False
    for report_path in reports:
        report = load_report(report_path)
        log(f"Build {report['buildId']} ({report['platform']}, {report.get('mode', '?')}, baseline {report['baseline']}): "
            f"{len(report['files'])} file(s), {report.get('totalBytes', 0) / 1048576:.1f} MB")
        results = []
        published = []
        for target in targets:
            try:
                storage = make_storage(target, credentials, opener)
                uploaded, skipped = publish_to(storage, report, args.root, report_path, args.dry_run)
                log(f"  {target['id']}: {uploaded} uploaded, {skipped} already there")
                results.append({"id": target["id"], "ok": True, "uploaded": uploaded, "skipped": skipped})
                published.append((target, storage))
            except Exception as exc:  # one storage failing must not stop the others
                failed = True
                error(f"Storage '{target['id']}' failed for build {report['buildId']}: {exc}")
                results.append({"id": target["id"], "ok": False, "error": str(exc)})

        # Promote only once every upload is done, and never send players to a
        # storage that just failed to receive the build.
        if args.promote_channel and published:
            broken = {r["id"] for r in results if not r["ok"]}
            manifest = build_manifest(report, args.promote_channel,
                                      [t for t in all_targets if t["id"] not in broken])
            body = json.dumps(manifest, indent=2).encode()
            for target, storage in published:
                try:
                    if not args.dry_run:
                        storage.put(manifest_key(report, args.promote_channel), body, "application/json", SHORT)
                    log(f"  {target['id']}: channel '{args.promote_channel}' -> {report['buildId']}")
                except Exception as exc:
                    failed = True
                    error(f"Storage '{target['id']}' could not promote '{args.promote_channel}': {exc}")
                    for r in results:
                        if r["id"] == target["id"]:
                            r.update(ok=False, error=f"promote failed: {exc}")

        hub_url = args.hub_url or os.environ.get("HUB_CONTENT_REGISTER_URL", "")
        hub_token = os.environ.get(args.hub_token_env, "")
        if hub_url and not args.dry_run:
            if not hub_token:
                warn(f"Hub url set but {args.hub_token_env} is empty: the build is not registered.")
            else:
                try:
                    register_with_hub(hub_url, hub_token, report, results, opener)
                    log("  registered with the hub")
                except Exception as exc:  # the content is published; registering can be redone from the hub (sync)
                    warn(f"Hub registration failed: {exc}")

        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as handle:
                handle.write(f"### Remote content {report['buildId']} ({report['platform']})\n\n"
                             "| Storage | Result |\n|---|---|\n")
                for r in results:
                    handle.write(f"| {r['id']} | {'ok, ' + str(r.get('uploaded')) + ' uploaded' if r['ok'] else 'FAILED: ' + r.get('error', '')} |\n")
                handle.write("\n")
    return 1 if failed else 0


def run_fetch_state(args, opener=None):
    """Downloads a baseline's addressables_content_state.bin from a public storage URL (needs no secret)."""
    url = args.url
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with (opener or urllib.request.urlopen)(urllib.request.Request(url), timeout=120) as response:
            out.write_bytes(response.read())
    except Exception as exc:
        error(f"Could not download the content state from {url}: {exc}")
        return 1
    log(f"Content state -> {out} ({out.stat().st_size} bytes)")
    return 0


def main(argv=None, opener=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    sub = parser.add_subparsers(dest="command", required=True)

    publish = sub.add_parser("publish", help="upload content builds to the storages")
    publish.add_argument("--root", required=True, help="the ServerData folder (holds {project}/{platform}/...)")
    publish.add_argument("--report", help="one content-build.json (default: every report under --root)")
    publish.add_argument("--targets", help="storage list JSON (default: CONTENT_TARGETS)")
    publish.add_argument("--only", help="comma-separated storage ids to publish to")
    publish.add_argument("--credentials-env", default="CONTENT_STORAGE_CREDENTIALS")
    publish.add_argument("--promote-channel", default="", help="also point this channel at the build")
    publish.add_argument("--hub-url", default="", help="hub endpoint that registers builds (default: HUB_CONTENT_REGISTER_URL)")
    publish.add_argument("--hub-token-env", default="HUB_TOKEN")
    publish.add_argument("--dry-run", action="store_true")

    fetch = sub.add_parser("fetch-state", help="download a baseline's content state file")
    fetch.add_argument("--url", required=True)
    fetch.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "publish":
            return run_publish(args, opener)
        return run_fetch_state(args, opener)
    except ValueError as exc:
        error(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
