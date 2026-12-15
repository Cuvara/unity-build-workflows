#!/usr/bin/env python3
"""
publish_content.py
Upload remote content (Addressables bundles + catalog) to one or more storages
under a readable version, and tell a hub about it.

Two content lines, both versioned apart from the app. Unity writes, per build,
a report listing every file to publish: `assets-build.json` (kind "assets":
every remote Addressables group, events included) or `data-build.json` (kind
"data": the game data alone). The storage holds versions only; which version
each environment serves is decided in the hub, which writes `live.json`:

    {project}/{platform}/bundles/{bundle}               immutable, content-hashed names shared by every version
    {project}/{platform}/assets/{version}/...           one Assets version: catalog, asset-types.json, assets-build.json
    {project}/{platform}/data/{version}/...             one Data version: data catalog, data-build.json
    {project}/{platform}/live.json                      written by the hub only: what each environment serves

Versions are readable and never reused, one number for every platform of a release:

    assets  {assetSchema}.{n}        1.15: the 15th Assets version of asset schema 1
    data    {blueprintVersion}.{n}   0.0.1.4: the 4th release of blueprint data 0.0.1

The number is allocated here, at publish time, as the first one free on every
storage (each version's report is its marker; the hub never deletes a report,
so there are no gaps). Unity builds into assets/{releaseId}/ and
data/{releaseId}/; the files are uploaded under the version folder and the
uploaded report gains `version`, `notes` and `commitSubject`. The release id
stays in the report for traceability.

Before an Assets version is uploaded, its asset-types.json (the serialized
types and fields the assets use) is compared with the latest published one of
the same asset schema, read from the storages' public URLs: a type or field
that was removed fails the publish (bump the asset schema in
RemoteContentConfig), unless --allow-schema-break.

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

Bundles whose name already exists on a storage with the same size are skipped
(the name carries the content hash). The report itself is uploaded last, so a
version whose report is present is complete on that storage.

Exit code: 0 when every storage got every file, 1 otherwise. One storage
failing does not stop the others.

Direct transfer (no GitHub artifact): `stage` runs in the build job and puts the
bundles in place and the rest of the build under _staging/{releaseId}/{platform}/;
`fetch-staged` reads that back (public URLs, no bundles) for `publish`, and
`clean-staged` deletes it once published.

`fetch-baseline` runs before an Assets build: it downloads a published Assets
version (by default the latest one of the asset schema) with its
addressables_content_state.bin and every bundle it lists, over the storages'
public URLs (no credentials). Unity then builds an Addressables content update
against it (-contentState), so unchanged assets keep that version's bundles even
when another OS builds them (shader and texture compiler output differ).
"""

import argparse
import base64
import datetime
import hashlib
import hmac
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ASSETS_REPORT_FILE = "assets-build.json"
DATA_REPORT_FILE = "data-build.json"
TYPES_FILE = "asset-types.json"
STATE_FILE = "addressables_content_state.bin"
LIVE_FILE = "live.json"
ASSETS_DIR = "assets"
DATA_DIR = "data"
KIND_DIRS = {"assets": ASSETS_DIR, "data": DATA_DIR}
REPORT_FILES = {"assets": ASSETS_REPORT_FILE, "data": DATA_REPORT_FILE}
# Release ids Unity builds into: a-YYYYMMDD-HHMMSS-xxxxxx (assets), d-... (data).
RELEASE_PATTERNS = {"assets": re.compile(r"^a-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$"),
                    "data": re.compile(r"^d-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")}
# A version part: letters, digits, '.', '_' and '-' (a blueprint version "0.0.1", an asset schema "1").
VERSION_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
NOTES_MAX = 2000
SCHEMA_BREAK_HINT = ("bump the asset schema in RemoteContentConfig (players of the old schema keep their Assets), "
                     "or pass --allow-schema-break (publish-content.yml: allow-schema-break) when no player can load it")

IMMUTABLE = "public, max-age=31536000, immutable"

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
    return IMMUTABLE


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

    def exists(self, key, size=None):
        try:
            with self._request("HEAD", key) as response:
                length = response.headers.get("Content-Length")
                return response.status == 200 and (size is None or length is None or int(length) == size)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False
            raise

    def put(self, key, body, ctype, cache):
        with self._request("PUT", key, body, {"content-type": ctype, "cache-control": cache}) as response:
            if response.status not in (200, 201):
                raise RuntimeError(f"unexpected status {response.status}")

    def delete(self, key):
        try:
            with self._request("DELETE", key) as response:
                if response.status not in (200, 204):
                    raise RuntimeError(f"unexpected status {response.status}")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise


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

    def exists(self, key, size=None):
        entry = self._entry(key)
        return bool(entry) and (size is None or int(entry.get("content_size", -1)) == size)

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

    def delete(self, key):
        entry = self._entry(key)
        if entry and entry.get("entryid"):
            self._call("DELETE", f"{self.base}/entries/{entry['entryid']}/")


KINDS = {"r2": S3Storage, "s3": S3Storage, "ccd": CcdStorage}


def make_storage(target, credentials, opener=None):
    kind = (target.get("kind") or "").lower()
    if kind not in KINDS:
        raise ValueError(f"storage '{target.get('id')}': unknown kind '{kind}' (r2, s3, ccd)")
    return KINDS[kind](target, credentials.get(target["id"], {}), opener)


# ── Reports ──────────────────────────────────────────────────────────────────

REQUIRED = {
    "assets": ("project", "platform", "releaseId", "files"),
    "data": ("project", "platform", "releaseId", "dataVersion", "files"),
}


def kind_of(report):
    """assets (an Assets build) or data (a Data release); anything else was removed in v9."""
    kind = report.get("kind")
    if kind in REQUIRED:
        return kind
    if kind == "pack":
        raise ValueError("content packs were removed in toolkit v9: their groups are part of Assets "
                         "(an event group downloads in the background)")
    if kind is None and "baseline" in report:
        raise ValueError("a v8 assets build (content-build.json with a baseline): toolkit v9 publishes Assets "
                         "versions (assets-build.json, kind \"assets\"); rebuild with a v9 content builder")
    raise ValueError(f"unknown report kind '{kind}' (assets, data)")


def asset_schema(report):
    """The report's assetSchema as an int >= 0."""
    value = report.get("assetSchema")
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).isdigit():
        raise ValueError(f"{report.get('platform')}: assetSchema must be a whole number, got {value!r}")
    return int(value)


def load_report(path):
    report = json.loads(Path(path).read_text(encoding="utf-8"))
    try:
        kind = kind_of(report)
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}")
    for field in REQUIRED[kind]:
        if not report.get(field):
            raise ValueError(f"{path}: '{field}' is missing")
    if not RELEASE_PATTERNS[kind].match(str(report["releaseId"])):
        prefix = "a" if kind == "assets" else "d"
        raise ValueError(f"{path}: releaseId '{report['releaseId']}' is not like {prefix}-20261208-120000-abcdef")
    if kind == "assets":
        asset_schema(report)
    return report


def platform_root(report):
    return f"{report['project']}/{report['platform']}"


def build_folder(report):
    """Where Unity wrote the build: assets/{releaseId}/ or data/{releaseId}/."""
    return f"{platform_root(report)}/{KIND_DIRS[kind_of(report)]}/{report['releaseId']}/"


def version_folder(report, version):
    """assets/{version}/ or data/{version}/."""
    return f"{platform_root(report)}/{KIND_DIRS[kind_of(report)]}/{version}/"


def version_key(report, version):
    """The storage key of a version's report: its marker (present = the version exists and is complete)."""
    return version_folder(report, version) + REPORT_FILES[kind_of(report)]


def stem_of(report):
    """The part before ".{n}": the asset schema (assets) or the blueprint version (data)."""
    if kind_of(report) == "assets":
        return str(asset_schema(report))
    stem = str(report.get("dataVersion") or "")
    if not VERSION_PATTERN.match(stem):
        raise ValueError(f"{report['platform']}: dataVersion may hold letters, digits, '.', '_' and '-' only, got '{stem}'")
    return stem


# ── Versions ─────────────────────────────────────────────────────────────────

def first_free(exists):
    """The first n >= 1 with exists(n) False, for numbers used without gaps (doubling, then a binary search)."""
    if not exists(1):
        return 1
    low = 1
    while exists(low * 2):
        low *= 2
    high = low * 2
    while high - low > 1:
        middle = (low + high) // 2
        if exists(middle):
            low = middle
        else:
            high = middle
    return high


def allocate(storages, reports, stem):
    """The next free number for these reports (every platform of one release) on every storage."""
    number = 1
    for storage in storages:
        for report in reports:
            number = max(number, first_free(lambda n: storage.exists(version_key(report, f"{stem}.{n}"))))
    return number


def versioned(report, version, notes, commit_subject):
    """The report as uploaded: files moved under the version folder, plus the version fields."""
    source = build_folder(report)
    target = version_folder(report, version)
    out = dict(report)
    out["version"] = version
    if notes:
        out["notes"] = notes[:NOTES_MAX]
    if commit_subject:
        out["commitSubject"] = commit_subject[:200]
    out["files"] = [dict(f, path=target + f["path"][len(source):]) if f["path"].startswith(source) else dict(f)
                    for f in report["files"]]
    return out


# ── Asset schema check ───────────────────────────────────────────────────────

# Cloudflare's Browser Integrity Check refuses urllib's default "Python-urllib/x.y" (error 1010, HTTP 403) on a custom
# domain such as an R2 public bucket's, so public reads name this client instead.
PUBLIC_USER_AGENT = "unity-build-workflows-content"


def public_request(url):
    """A GET request for a public storage URL, with a user agent CDNs accept."""
    return urllib.request.Request(url, headers={"User-Agent": PUBLIC_USER_AGENT})


def read_public_json(url, opener=None):
    """A JSON file from a public storage URL, or None when it does not exist (404)."""
    try:
        with (opener or urllib.request.urlopen)(public_request(url), timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def public_url(base, key):
    """A storage's public URL of a key: a base URL, or a template with {path} (Unity CCD's entry_by_path)."""
    if "{path}" in base:
        return base.replace("{path}", urllib.parse.quote(key, safe="/"))
    return f"{base.rstrip('/')}/{urllib.parse.quote(key, safe='/')}"


def local_types(report, root):
    """The asset-types.json Unity wrote next to the report, or None."""
    path = Path(root) / build_folder(report) / TYPES_FILE
    if not path.is_file():
        return None
    types = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(types, dict) or not isinstance(types.get("types"), list):
        raise ValueError(f"{path}: not an asset-types.json ({{\"types\": [{{\"type\", \"fields\"}}]}})")
    if "assetSchema" in types and str(types["assetSchema"]) != str(asset_schema(report)):
        raise ValueError(f"{path}: assetSchema {types['assetSchema']} differs from the report's {asset_schema(report)}")
    return types


def type_map(types):
    return {str(t.get("type")): set(t.get("fields") or []) for t in types.get("types", []) if isinstance(t, dict)}


def schema_breaks(previous, current):
    """What `current` lost against `previous`: removed types, and removed fields of the types both have."""
    old, new = type_map(previous), type_map(current)
    breaks = [f"type {name} removed" for name in sorted(set(old) - set(new))]
    for name in sorted(set(old) & set(new)):
        lost = sorted(old[name] - new[name])
        if lost:
            breaks.append(f"{name}: field(s) {', '.join(lost)} removed")
    return breaks


def latest_published_types(report, stem, number, targets, opener=None):
    """(version, asset-types.json) of the latest version of this platform and schema below `number`, read from the
    storages' public URLs in priority order; (None, None) when there is none. Raises when one could not be read."""
    readable = sorted((t for t in targets if t.get("public_base_url")), key=lambda t: t.get("priority", 0))
    if not readable:
        raise RuntimeError("no storage has a public_base_url to read the previous asset-types.json from")
    for n in range(number - 1, 0, -1):
        version = f"{stem}.{n}"
        key = version_folder(report, version) + TYPES_FILE
        failures = []
        for target in readable:
            try:
                types = read_public_json(public_url(target["public_base_url"], key), opener)
            except Exception as exc:
                failures.append(f"{target['id']}: {exc}")
                continue
            if types is not None:
                return version, types
        if failures:
            raise RuntimeError(f"could not read {key} ({'; '.join(failures)})")
    return None, None


def check_asset_schema(report, root, stem, number, targets, allow_break, opener=None):
    """True when this Assets build may be published as {stem}.{number} (see the module doc)."""
    platform = report["platform"]
    try:
        current = local_types(report, root)
        if current is None:
            raise RuntimeError(f"{build_folder(report)}{TYPES_FILE} is missing: the content builder writes it next to "
                               f"{ASSETS_REPORT_FILE}")
        previous_version, previous = latest_published_types(report, stem, number, targets, opener)
    except Exception as exc:
        if allow_break:
            warn(f"{platform}: asset schema not checked ({exc}); --allow-schema-break is set.")
            return True
        error(f"{platform}: the asset schema cannot be checked: {exc}")
        return False
    if previous is None:
        log(f"{platform}: no earlier Assets version of asset schema {stem}: nothing to compare.")
        return True
    breaks = schema_breaks(previous, current)
    if not breaks:
        log(f"{platform}: asset types are compatible with Assets {previous_version}.")
        return True
    listed = "; ".join(breaks[:20]) + (f"; and {len(breaks) - 20} more" if len(breaks) > 20 else "")
    if allow_break:
        warn(f"{platform}: Assets {stem}.{number} breaks asset schema {stem} against {previous_version} ({listed}); "
             "published anyway (--allow-schema-break).")
        return True
    error(f"{platform}: these Assets break asset schema {stem} against Assets {previous_version}: {listed}. "
          f"Players of schema {stem} would fail to load them: {SCHEMA_BREAK_HINT}.")
    return False


# ── Publishing ───────────────────────────────────────────────────────────────

def publish_to(storage, report, uploaded_report, uploaded_types, root, dry_run=False):
    """Uploads one version to one storage: bundles, the other files, asset-types.json, the report last.
    Returns (uploaded, skipped)."""
    uploaded = skipped = 0
    moved = {f["path"]: g["path"] for f, g in zip(report["files"], uploaded_report["files"])}
    own = (REPORT_FILES[kind_of(report)], TYPES_FILE)
    items = [f for f in report["files"] if not f["path"].endswith(tuple("/" + name for name in own))]
    items.sort(key=lambda f: (0 if "/bundles/" in f["path"] else 1, f["path"]))
    for item in items:
        local = Path(root) / item["path"]
        key = moved[item["path"]]
        if "/bundles/" in key:
            # A staged build (`stage`) uploaded its bundles from the build machine: they are on the storage, not here.
            size = local.stat().st_size if local.is_file() else item.get("size")
            if storage.exists(key, size):
                skipped += 1
                continue
            if not local.is_file():
                raise FileNotFoundError(f"{key} is neither on the storage nor in {root} (was it staged?)")
        if not local.is_file():
            raise FileNotFoundError(f"{local} (listed in the report) does not exist")
        if not dry_run:
            storage.put(key, local.read_bytes(), content_type(key), cache_control(key))
        uploaded += 1
    folder = version_folder(report, uploaded_report["version"])
    if uploaded_types is not None:
        if not dry_run:
            storage.put(folder + TYPES_FILE, json.dumps(uploaded_types, indent=2).encode(), "application/json", IMMUTABLE)
        uploaded += 1
    if not dry_run:
        storage.put(version_key(report, uploaded_report["version"]), json.dumps(uploaded_report, indent=2).encode(),
                    "application/json", IMMUTABLE)
    uploaded += 1
    return uploaded, skipped


def describe(report):
    if kind_of(report) == "data":
        return (f"Data {report['version']} ({report['platform']}, blueprint {report['dataVersion']}, "
                f"schema {report.get('dataSchema', '?')}, release {report['releaseId']})")
    embedded = ", embedded in the app" if report.get("embedded") else ""
    return (f"Assets {report['version']} ({report['platform']}, asset schema {asset_schema(report)}, "
            f"release {report['releaseId']}{embedded})")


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


def find_reports(root):
    root = Path(root)
    old = sorted(root.glob("*/*/builds/*/content-build.json")) + sorted(root.glob("*/*/packs/*/*/pack-build.json"))
    if old:
        raise ValueError(f"{old[0]}: v8 content (assets updates and content packs) was removed in toolkit v9; "
                         "rebuild it as Assets (assets-build.json) with a v9 content builder")
    return (sorted(root.glob(f"*/*/{ASSETS_DIR}/*/{ASSETS_REPORT_FILE}"))
            + sorted(root.glob(f"*/*/{DATA_DIR}/*/{DATA_REPORT_FILE}")))


def run_publish(args, opener=None):
    targets = json.loads(args.targets) if args.targets else parse_json_env("CONTENT_TARGETS", [])
    if not targets:
        error("No storage: set CONTENT_TARGETS (a JSON list) or pass --targets.")
        return 1
    for target in targets:
        if not isinstance(target, dict) or not target.get("id"):
            raise ValueError("every CONTENT_TARGETS entry needs an 'id'")
    all_targets = list(targets)
    only = {s.strip() for s in (args.only or "").split(",") if s.strip()}
    if only:
        unknown = sorted(only - {t["id"] for t in targets})
        if unknown:
            error(f"--only names storages that are not in CONTENT_TARGETS: {', '.join(unknown)}")
            return 1
        targets = [t for t in targets if t["id"] in only]
    credentials = parse_json_env(args.credentials_env, {})

    reports = [Path(args.report)] if args.report else find_reports(args.root)
    if not reports:
        error(f"No {ASSETS_REPORT_FILE} or {DATA_REPORT_FILE} under {args.root}: was remote content built?")
        return 1
    loaded = [(path, load_report(path)) for path in reports]
    storages = [(target, make_storage(target, credentials, opener)) for target in targets]

    # Versions: one number for every platform of a release, per (kind, asset schema | blueprint version). A storage
    # that cannot be read here is left out of this publish (and reported failed): the others still get the version.
    unreachable = {}

    def number_for(group, stem):
        number = 1
        for target, storage in storages:
            if target["id"] in unreachable:
                continue
            try:
                number = max(number, allocate([storage], group, stem))
            except Exception as exc:
                unreachable[target["id"]] = str(exc)
                error(f"Storage '{target['id']}' could not be read to number the version: {exc}")
        return number

    groups = {}
    for _, report in loaded:
        groups.setdefault((kind_of(report), stem_of(report)), []).append(report)
    versions = {}
    numbers = {}
    for (kind, stem), group in sorted(groups.items()):
        number = number_for(group, stem)
        for report in group:
            versions[id(report)] = f"{stem}.{number}"
            numbers[id(report)] = number
    if all(t["id"] in unreachable for t, _ in storages):
        error("No storage could be read: nothing was published.")
        return 1

    # The asset schema, for every platform, before anything is uploaded: a break publishes nothing.
    types = {}
    compatible = True
    for _, report in loaded:
        if kind_of(report) != "assets":
            continue
        stem = stem_of(report)
        if not check_asset_schema(report, args.root, stem, numbers[id(report)], all_targets, args.allow_schema_break, opener):
            compatible = False
            continue
        current = local_types(report, args.root) if (Path(args.root) / build_folder(report) / TYPES_FILE).is_file() else None
        if current is not None:
            types[id(report)] = dict(current, assetSchema=asset_schema(report), version=versions[id(report)])
    if not compatible:
        error("Nothing was published: " + SCHEMA_BREAK_HINT + ".")
        return 1

    notes = (args.notes or "").strip()
    commit_subject = (args.commit_subject or "").strip()
    failed = False
    outputs = {}
    details = []
    for report_path, report in loaded:
        uploaded_report = versioned(report, versions[id(report)], notes, commit_subject)
        outputs[f"{kind_of(report)}-{report['platform']}"] = uploaded_report["version"]
        log(f"{describe(uploaded_report)}: {len(report['files'])} file(s), {report.get('totalBytes', 0) / 1048576:.1f} MB")
        results = [{"id": t["id"], "ok": False, "error": unreachable[t["id"]]} for t, _ in storages if t["id"] in unreachable]
        failed = failed or bool(unreachable)
        for target, storage in storages:
            if target["id"] in unreachable:
                continue
            try:
                uploaded, skipped = publish_to(storage, report, uploaded_report, types.get(id(report)), args.root, args.dry_run)
                log(f"  {target['id']}: {uploaded} uploaded, {skipped} already there")
                results.append({"id": target["id"], "ok": True, "uploaded": uploaded, "skipped": skipped})
            except Exception as exc:  # one storage failing must not stop the others
                failed = True
                error(f"Storage '{target['id']}' failed for {uploaded_report['version']}: {exc}")
                results.append({"id": target["id"], "ok": False, "error": str(exc)})

        hub_url = args.hub_url or os.environ.get("HUB_CONTENT_REGISTER_URL", "")
        hub_token = os.environ.get(args.hub_token_env, "")
        if hub_url and not args.dry_run:
            if not hub_token:
                warn(f"Hub url set but {args.hub_token_env} is empty: the version is not registered.")
            else:
                try:
                    register_with_hub(hub_url, hub_token, uploaded_report, results, opener)
                    log("  registered with the hub")
                except Exception as exc:  # the content is published; the hub finds it again with Sync
                    warn(f"Hub registration failed: {exc}")

        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as handle:
                title = "Data" if kind_of(report) == "data" else "Assets"
                handle.write(f"### {title} {uploaded_report['version']} ({report['platform']})\n\n"
                             f"{notes or commit_subject}\n\n| Storage | Result |\n|---|---|\n")
                for r in results:
                    handle.write(f"| {r['id']} | {'ok, ' + str(r.get('uploaded')) + ' uploaded' if r['ok'] else 'FAILED: ' + r.get('error', '')} |\n")
                handle.write("\nServe it from the hub: Content > Releases.\n\n")

        details.append({"kind": kind_of(report), "platform": report["platform"],
                        "version": uploaded_report["version"], "files": len(report["files"]),
                        "bytes": int(report.get("totalBytes", 0) or 0),
                        "storages": [{k: r[k] for k in ("id", "ok", "uploaded", "skipped", "error") if k in r}
                                     for r in results]})

    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as handle:
            handle.write(f"versions={json.dumps(outputs, separators=(',', ':'))}\n")
            # What each version holds and where it went, for the release notification.
            handle.write(f"details={json.dumps(details, separators=(',', ':'))}\n")
    return 1 if failed else 0


# ── Direct transfer: stage on the build machine, publish from the clean one ───
#
# `stage` runs in the build job (no GitHub artifact): the bundles go straight to their final place on every storage
# (content-hashed, so they are safe there before any version exists), the other files of the build and its report
# to _staging/{releaseId}/{platform}/, and staged.json last as the marker. `fetch-staged`, in the publish job, reads
# the small files back over the public URLs into a ServerData tree without bundles; `publish` then numbers and
# uploads the version as usual (bundles already there are skipped); `clean-staged` deletes the staging keys.
# _staging/ sits outside {project}/, which is what the hub lists.

STAGING_DIR = "_staging"
STAGED_FILE = "staged.json"
NO_STORE = "no-store"


def staging_prefix(release_id, platform):
    return f"{STAGING_DIR}/{release_id}/{platform}/"


def split_list(value):
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def load_targets(args):
    """(every target, the targets --only selects); raises ValueError on a bad list."""
    targets = json.loads(args.targets) if args.targets else parse_json_env("CONTENT_TARGETS", [])
    if not targets:
        raise ValueError("No storage: set CONTENT_TARGETS (a JSON list) or pass --targets.")
    for target in targets:
        if not isinstance(target, dict) or not target.get("id"):
            raise ValueError("every CONTENT_TARGETS entry needs an 'id'")
    only = set(split_list(getattr(args, "only", "")))
    unknown = sorted(only - {t["id"] for t in targets})
    if unknown:
        raise ValueError(f"--only names storages that are not in CONTENT_TARGETS: {', '.join(unknown)}")
    return targets, [t for t in targets if not only or t["id"] in only]


def stage_to(storage, report, report_path, root):
    """Uploads one build to one storage for a later `publish`. Returns (uploaded, skipped)."""
    uploaded = skipped = 0
    prefix = staging_prefix(report["releaseId"], report["platform"])
    report_rel = Path(report_path).relative_to(root).as_posix()
    staged = []
    items = sorted(report["files"], key=lambda f: (0 if "/bundles/" in f["path"] else 1, f["path"]))
    for item in items:
        path = item["path"]
        if path == report_rel:
            continue
        local = Path(root) / path
        if not local.is_file():
            raise FileNotFoundError(f"{local} (listed in the report) does not exist")
        if "/bundles/" in path:
            if storage.exists(path, local.stat().st_size):
                skipped += 1
                continue
            storage.put(path, local.read_bytes(), content_type(path), cache_control(path))
        else:
            storage.put(prefix + path, local.read_bytes(), content_type(path), NO_STORE)
            staged.append(path)
        uploaded += 1
    storage.put(prefix + report_rel, Path(report_path).read_bytes(), "application/json", NO_STORE)
    staged.append(report_rel)
    marker = {"schema": 1, "kind": kind_of(report), "project": report["project"], "platform": report["platform"],
              "releaseId": report["releaseId"], "report": report_rel, "files": staged}
    storage.put(prefix + STAGED_FILE, json.dumps(marker, indent=2).encode(), "application/json", NO_STORE)
    return uploaded + 2, skipped


def run_stage(args, opener=None):
    _, targets = load_targets(args)
    credentials = parse_json_env(args.credentials_env, {})
    release_ids = set(split_list(args.release_id))
    platforms = set(split_list(args.platform))
    loaded = [(path, load_report(path)) for path in find_reports(args.root)]
    loaded = [(path, r) for path, r in loaded
              if (not release_ids or r["releaseId"] in release_ids) and (not platforms or r["platform"] in platforms)]
    if not loaded:
        error(f"No {ASSETS_REPORT_FILE} or {DATA_REPORT_FILE} under {args.root} for release {args.release_id or 'any'}: "
              "was remote content built?")
        return 1
    failed = False
    for path, report in loaded:
        log(f"Staging {kind_of(report)} {report['releaseId']} ({report['platform']}): {len(report['files'])} file(s), "
            f"{report.get('totalBytes', 0) / 1048576:.1f} MB")
        for target in targets:
            try:
                storage = make_storage(target, credentials, opener)
                uploaded, skipped = stage_to(storage, report, path, args.root)
                log(f"  {target['id']}: {uploaded} uploaded, {skipped} already there")
            except Exception as exc:  # one storage failing must not stop the others
                failed = True
                error(f"Storage '{target['id']}' failed to stage {report['releaseId']} ({report['platform']}): {exc}")
    return 1 if failed else 0


def read_staged(targets, release_id, platform, opener=None):
    """(target, staged.json) from the first readable storage that has this build staged, or (None, None)."""
    for target in sorted(targets, key=lambda t: t.get("priority", 0)):
        base = target.get("public_base_url")
        if not base:
            continue
        try:
            marker = read_public_json(public_url(base, staging_prefix(release_id, platform) + STAGED_FILE), opener)
        except Exception as exc:
            warn(f"{target['id']}: could not read the staged {platform} build ({exc}); trying the next storage.")
            continue
        if marker is not None:
            return target, marker
    return None, None


def run_fetch_staged(args, opener=None):
    _, targets = load_targets(args)
    release_ids = split_list(args.release_id)
    platforms = split_list(args.platforms)
    if not release_ids or not platforms:
        raise ValueError("fetch-staged needs --release-id and --platforms")
    found, missing = [], []
    for platform in platforms:
        got = False
        for release_id in release_ids:
            target, marker = read_staged(targets, release_id, platform, opener)
            if marker is None:
                continue
            prefix = staging_prefix(release_id, platform)
            for path in marker.get("files") or []:
                if ".." in Path(path).parts or Path(path).is_absolute():
                    raise ValueError(f"staged path '{path}' leaves the ServerData folder")
                data = read_public_bytes(public_url(target["public_base_url"], prefix + path), opener)
                if data is None:
                    raise FileNotFoundError(f"{prefix}{path} is listed in {STAGED_FILE} but missing on {target['id']}")
                local = Path(args.root) / path
                local.parent.mkdir(parents=True, exist_ok=True)
                local.write_bytes(data)
            log(f"Fetched the staged {marker.get('kind')} build {release_id} ({platform}) from {target['id']}.")
            got = True
        (found if got else missing).append(platform)
    for platform in missing:
        error(f"No staged content for {platform} (release {', '.join(release_ids)}): its build did not upload it; "
              "see the build job's \"Stage remote content\" step.")
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as out:
            out.write(f"found={','.join(found)}\n")
            out.write(f"missing={','.join(missing)}\n")
    return 0


def run_clean_staged(args, opener=None):
    _, targets = load_targets(args)
    credentials = parse_json_env(args.credentials_env, {})
    failed = False
    for release_id in split_list(args.release_id):
        for platform in split_list(args.platforms):
            prefix = staging_prefix(release_id, platform)
            _, marker = read_staged(targets, release_id, platform, opener)
            if marker is None:
                continue
            for target in targets:
                try:
                    storage = make_storage(target, credentials, opener)
                    for path in marker.get("files") or []:
                        storage.delete(prefix + path)
                    storage.delete(prefix + STAGED_FILE)
                except Exception as exc:  # leftovers are harmless: _staging/ is never served
                    failed = True
                    warn(f"Storage '{target['id']}': could not clean {prefix} ({exc})")
            log(f"Cleaned {prefix}")
    if failed:
        warn("Some staging keys are left; an R2 lifecycle rule on _staging/ removes them (docs/REMOTE_CONTENT.md).")
    return 0


# ── Baseline for an Assets content update ────────────────────────────────────

def read_public_bytes(url, opener=None):
    """A file from a public storage URL, or None when it does not exist (404)."""
    try:
        with (opener or urllib.request.urlopen)(public_request(url), timeout=300) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def live_assets_version(live, env, asset_schema=None, unity_version=""):
    """The Assets version live.json serves in `env` (highest asset schema unless one is given), or None."""
    envs = [e for e in (live or {}).get("envs") or [] if isinstance(e, dict)]
    chosen = next((e for e in envs if e.get("id") == env), None)
    if chosen is None:
        return None
    entries = [a for a in chosen.get("assets") or [] if isinstance(a, dict) and a.get("version")]
    if asset_schema is not None:
        entries = [a for a in entries if str(a.get("schema")) == str(asset_schema)]
    if unity_version:
        entries = [a for a in entries if not a.get("unityVersion") or a.get("unityVersion") == unity_version]
    if not entries:
        return None
    return max(entries, key=lambda a: int(a.get("schema") or 0))["version"]


def latest_assets_version(base, platform_root, asset_schema=None, opener=None):
    """The latest Assets version published on one storage: of `asset_schema`, else of the highest asset schema; None
    when there is none. Versions are numbered from 1 without gaps (see the module doc), so a galloping then binary
    search over `{schema}.{n}/assets-build.json` finds the last one in a few requests."""
    def exists(schema, n):
        folder = f"{platform_root}/{ASSETS_DIR}/{schema}.{n}/"
        return read_public_bytes(public_url(base, folder + ASSETS_REPORT_FILE), opener) is not None

    def last(present):
        if not present(1):
            return 0
        low, high = 1, 2
        while present(high):
            low, high = high, high * 2
        while high - low > 1:
            mid = (low + high) // 2
            low, high = (mid, high) if present(mid) else (low, mid)
        return low

    schema = str(asset_schema) if asset_schema not in (None, "") else None
    if schema is None:
        top = last(lambda s: exists(s, 1))
        if not top:
            return None
        schema = str(top)
    n = last(lambda k: exists(schema, k))
    return f"{schema}.{n}" if n else None


def fetch_baseline(targets, project, platform, baseline, root, state_out, env="prod", asset_schema=None,
                   unity_version="", opener=None):
    """Downloads a baseline Assets version: its bundles into {root}/{project}/{platform}/bundles/ and its
    content state to state_out. Returns the version, or None when there is no usable baseline (full build)."""
    if baseline in ("", "none"):
        log("Assets baseline: none (full build).")
        return None
    platform_root = f"{project}/{platform}"
    ordered = sorted(targets, key=lambda t: t.get("priority", 0))
    for target in ordered:
        base = target.get("public_base_url")
        if not base:
            continue
        try:
            version = baseline
            if baseline == "latest":
                version = latest_assets_version(base, platform_root, asset_schema, opener)
                if not version:
                    warn(f"Assets baseline: {target['id']} has no Assets version"
                         f"{f' of asset schema {asset_schema}' if asset_schema else ''} for {platform}; full build.")
                    return None
            elif baseline == "live":
                live = read_public_json(public_url(base, f"{platform_root}/{LIVE_FILE}"), opener)
                version = live_assets_version(live, env, asset_schema, unity_version)
                if not version:
                    warn(f"Assets baseline: {target['id']} serves no Assets version in '{env}' for {platform}; full build.")
                    return None
            if not VERSION_PATTERN.match(version):
                raise ValueError(f"assets-baseline '{version}' is not a version (latest, live, none or e.g. 1.15)")
            folder = f"{platform_root}/{ASSETS_DIR}/{version}/"
            report = read_public_json(public_url(base, folder + ASSETS_REPORT_FILE), opener)
            if report is None:
                warn(f"Assets baseline: {version} is not on {target['id']}; trying the next storage.")
                continue
            if unity_version and report.get("unityVersion") and report["unityVersion"] != unity_version:
                warn(f"Assets baseline: {version} was built with Unity {report['unityVersion']}, "
                     f"not {unity_version}; full build.")
                return None
            files = [f["path"] for f in report.get("files") or []]
            if folder + STATE_FILE not in files:
                warn(f"Assets baseline: {version} has no {STATE_FILE} (published before content updates); full build.")
                return None
            state = read_public_bytes(public_url(base, folder + STATE_FILE), opener)
            if state is None:
                raise FileNotFoundError(f"{folder}{STATE_FILE} is listed but missing on {target['id']}")
            count = size = 0
            for path in files:
                if "/bundles/" not in path:
                    continue
                local = Path(root) / path
                if not local.is_file():
                    data = read_public_bytes(public_url(base, path), opener)
                    if data is None:
                        raise FileNotFoundError(f"{path} (in Assets {version}) is missing on {target['id']}")
                    local.parent.mkdir(parents=True, exist_ok=True)
                    local.write_bytes(data)
                    size += len(data)
                count += 1
            Path(state_out).parent.mkdir(parents=True, exist_ok=True)
            Path(state_out).write_bytes(state)
            log(f"Assets baseline: {version} from {target['id']} ({count} bundles, {size // 1024} KB downloaded).")
            return version
        except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
            if isinstance(exc, ValueError) and "assets-baseline" in str(exc):
                raise
            warn(f"Assets baseline: {target['id']} failed ({exc}); trying the next storage.")
    if baseline in ("latest", "live"):
        warn("Assets baseline: no storage could be read; full build.")
        return None
    raise ValueError(f"Assets baseline {baseline} could not be downloaded from any storage")


def run_fetch_baseline(args, opener=None):
    targets = json.loads(args.targets) if args.targets else parse_json_env("CONTENT_TARGETS", [])
    if not targets:
        warn("Assets baseline: no storage (CONTENT_TARGETS); full build.")
        version = None
    else:
        version = fetch_baseline(targets, args.project, args.platform, args.baseline, args.root, args.state_out,
                                 args.env, args.asset_schema, args.unity_version, opener)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as out:
            out.write(f"version={version or ''}\n")
            out.write(f"state={args.state_out if version else ''}\n")
    return 0


def main(argv=None, opener=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    sub = parser.add_subparsers(dest="command", required=True)

    publish = sub.add_parser("publish", help="upload Assets and Data versions to the storages")
    publish.add_argument("--root", required=True, help="the ServerData folder (holds {project}/{platform}/...)")
    publish.add_argument("--report", help=f"one {ASSETS_REPORT_FILE} or {DATA_REPORT_FILE} (default: every report under --root)")
    publish.add_argument("--targets", help="storage list JSON (default: CONTENT_TARGETS)")
    publish.add_argument("--only", help="comma-separated storage ids to publish to")
    publish.add_argument("--credentials-env", default="CONTENT_STORAGE_CREDENTIALS")
    publish.add_argument("--notes", default="", help="release notes stored in each uploaded report")
    publish.add_argument("--commit-subject", default="", help="subject of the built commit, stored in each uploaded report")
    publish.add_argument("--allow-schema-break", action="store_true",
                         help="publish Assets that removed a type or field of their asset schema (warns instead of failing)")
    publish.add_argument("--github-output", default="", help="append versions={kind-platform: version} here")
    publish.add_argument("--hub-url", default="", help="hub endpoint that registers versions (default: HUB_CONTENT_REGISTER_URL)")
    publish.add_argument("--hub-token-env", default="HUB_TOKEN")
    publish.add_argument("--dry-run", action="store_true")

    fetch = sub.add_parser("fetch-baseline", help="download an Assets version to build a content update against")
    fetch.add_argument("--root", required=True, help="the ServerData folder: bundles go to {project}/{platform}/bundles/")
    fetch.add_argument("--project", required=True)
    fetch.add_argument("--platform", required=True)
    fetch.add_argument("--baseline", default="latest",
                       help="latest (the last published version of --asset-schema), live (what live.json serves in --env), "
                            "a version (1.15) or none")
    fetch.add_argument("--env", default="prod", help="the live.json environment for --baseline live")
    fetch.add_argument("--asset-schema", help="only this asset schema (default: the highest one published, or live)")
    fetch.add_argument("--unity-version", default="", help="skip a baseline built with another Unity version")
    fetch.add_argument("--state-out", required=True, help=f"where to write its {STATE_FILE}")
    fetch.add_argument("--targets", help="storage list JSON (default: CONTENT_TARGETS)")
    fetch.add_argument("--github-output", default="", help="append version= and state= here")

    stage = sub.add_parser("stage", help="upload a build from the build machine for a later publish (no artifact)")
    stage.add_argument("--root", required=True, help="the ServerData folder (holds {project}/{platform}/...)")
    stage.add_argument("--release-id", default="", help="only the builds of these release ids (comma-separated)")
    stage.add_argument("--platform", default="", help="only the builds of these platforms (comma-separated)")
    stage.add_argument("--targets", help="storage list JSON (default: CONTENT_TARGETS)")
    stage.add_argument("--only", help="comma-separated storage ids to stage to")
    stage.add_argument("--credentials-env", default="CONTENT_STORAGE_CREDENTIALS")

    fetch_staged = sub.add_parser("fetch-staged", help="download staged builds (without bundles) to publish them")
    fetch_staged.add_argument("--root", required=True, help="the ServerData folder to fill")
    fetch_staged.add_argument("--release-id", required=True, help="the release id(s) the builds used (comma-separated)")
    fetch_staged.add_argument("--platforms", required=True, help="the platforms expected (comma-separated)")
    fetch_staged.add_argument("--targets", help="storage list JSON (default: CONTENT_TARGETS)")
    fetch_staged.add_argument("--only", help="comma-separated storage ids to read from")
    fetch_staged.add_argument("--github-output", default="", help="append found= and missing= here")

    clean = sub.add_parser("clean-staged", help="delete the staging keys of published builds")
    clean.add_argument("--release-id", required=True)
    clean.add_argument("--platforms", required=True)
    clean.add_argument("--targets", help="storage list JSON (default: CONTENT_TARGETS)")
    clean.add_argument("--only", help="comma-separated storage ids to clean")
    clean.add_argument("--credentials-env", default="CONTENT_STORAGE_CREDENTIALS")

    args = parser.parse_args(argv)
    try:
        if args.command == "fetch-baseline":
            return run_fetch_baseline(args, opener)
        if args.command == "stage":
            return run_stage(args, opener)
        if args.command == "fetch-staged":
            return run_fetch_staged(args, opener)
        if args.command == "clean-staged":
            return run_clean_staged(args, opener)
        return run_publish(args, opener)
    except ValueError as exc:
        error(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
