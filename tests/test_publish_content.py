"""
Publishing remote content (scripts/content/publish_content.py): Assets and Data versions.

The storages are faked at the HTTP layer (an `opener` that records requests),
so these tests pin what goes over the wire: which files, in which order, with
which cache headers, which are skipped, which version number they get, when the
asset schema check refuses a publish, and that one storage failing does not
stop the others.
"""

import io
import json
import sys
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "content"))
import publish_content as pc  # noqa: E402

PROJECT, PLATFORM = "game", "Android"
ASSETS_RELEASE = "a-20261208-120000-abcdef"
DATA_RELEASE = "d-20261208-120000-abcdef"
ASSETS = f"{PROJECT}/{PLATFORM}/assets/1.1"
TYPES = {"schema": 1, "assetSchema": 1, "types": [
    {"type": "Game.Weapon, Game", "fields": ["damage", "icon"]},
    {"type": "Game.Enemy, Game", "fields": ["hp"]}]}


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status = status
        self._body = body
        self.headers = headers or {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def not_found(url):
    return urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO())


class FakeNet:
    """Records requests.

    existing     URL substring -> Content-Length for HEAD hits (S3 / R2)
    ccd_existing path fragments CCD already has an entry for
    public       URL substring -> JSON served on a public GET (asset-types.json of a published version)
    fail_host    URL substring whose requests fail (unreachable)
    """

    def __init__(self, existing=None, fail_host=None, ccd_existing=(), public=None):
        self.requests = []
        self.existing = existing or {}
        self.fail_host = fail_host
        self.ccd_existing = ccd_existing
        self.public = public or {}

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        url = request.full_url
        if self.fail_host and self.fail_host in url:
            raise urllib.error.URLError("unreachable")
        method = request.get_method()
        if method == "HEAD":
            for fragment, size in self.existing.items():
                if fragment in url:
                    return FakeResponse(200, headers={"Content-Length": str(size)})
            raise not_found(url)
        if "ccd/management" in url and method == "GET":
            if any(urllib.parse.quote(f, safe="") in url for f in self.ccd_existing):
                return FakeResponse(200, json.dumps({"entryid": "e1", "content_size": 1}).encode())
            raise not_found(url)
        if "ccd/management" in url and method == "PUT" and "path" in json.loads(request.data):
            # Like CCD: an update by path refuses a `path` field in the body.
            raise urllib.error.HTTPError(url, 400, "found unknown field: path", {}, io.BytesIO())
        if "ccd/management" in url:
            return FakeResponse(200, json.dumps({"signed_url": "https://upload.example/x"}).encode())
        if method == "GET":   # a public read
            for fragment, body in self.public.items():
                if fragment in url:
                    return FakeResponse(200, json.dumps(body).encode())
            raise not_found(url)
        return FakeResponse(200)

    def puts(self):
        return [r for r in self.requests if r.get_method() == "PUT"]

    def put_json(self, suffix):
        return [json.loads(r.data) for r in self.puts() if r.full_url.endswith(suffix)]


def make_assets(root, platform=PLATFORM, schema=1, types=TYPES, bundle="remote_abc", embedded=False):
    base = root / PROJECT / platform
    (base / "bundles").mkdir(parents=True, exist_ok=True)
    folder = base / "assets" / ASSETS_RELEASE
    folder.mkdir(parents=True)
    (base / "bundles" / f"{bundle}.bundle").write_bytes(b"B" * 10)
    (folder / "catalog_assets.bin").write_bytes(b"C" * 4)
    (folder / "catalog_assets.hash").write_bytes(b"h")
    files = [
        {"path": f"{PROJECT}/{platform}/bundles/{bundle}.bundle", "size": 10, "md5": ""},
        {"path": f"{PROJECT}/{platform}/assets/{ASSETS_RELEASE}/catalog_assets.bin", "size": 4, "md5": ""},
        {"path": f"{PROJECT}/{platform}/assets/{ASSETS_RELEASE}/catalog_assets.hash", "size": 1, "md5": ""},
    ]
    if types is not None:
        (folder / "asset-types.json").write_text(json.dumps(dict(types, assetSchema=schema)))
        files.append({"path": f"{PROJECT}/{platform}/assets/{ASSETS_RELEASE}/asset-types.json", "size": 1, "md5": ""})
    report = {"schema": 1, "kind": "assets", "project": PROJECT, "platform": platform, "releaseId": ASSETS_RELEASE,
              "assetSchema": schema, "unityVersion": "6000.6.7f1", "appVersion": "0.0.2", "catalog": "catalog_assets.bin",
              "embedded": embedded, "totalBytes": 15, "files": files}
    (folder / "assets-build.json").write_text(json.dumps(report))
    return folder / "assets-build.json"


def make_data_release(root, platform=PLATFORM, data_version="0.0.2"):
    base = root / PROJECT / platform
    (base / "bundles").mkdir(parents=True, exist_ok=True)
    folder = base / "data" / DATA_RELEASE
    folder.mkdir(parents=True)
    (base / "bundles" / f"blueprint_{platform}.bundle").write_bytes(b"D" * 8)
    (folder / "catalog_data.bin").write_bytes(b"c" * 3)
    files = [
        {"path": f"{PROJECT}/{platform}/bundles/blueprint_{platform}.bundle", "size": 8, "md5": ""},
        {"path": f"{PROJECT}/{platform}/data/{DATA_RELEASE}/catalog_data.bin", "size": 3, "md5": ""},
    ]
    report = {"schema": 1, "kind": "data", "project": PROJECT, "platform": platform, "releaseId": DATA_RELEASE,
              "dataVersion": data_version, "dataSchema": 1, "catalog": "catalog_data.bin", "totalBytes": 11, "files": files}
    (folder / "data-build.json").write_text(json.dumps(report))
    return folder / "data-build.json"


R2 = {"id": "r2", "kind": "r2", "account_id": "acc", "bucket": "content",
      "public_base_url": "https://cdn.example.com", "priority": 0}
CCD = {"id": "ccd", "kind": "ccd", "project_id": "p", "environment_id": "e", "bucket_id": "b",
       "public_base_url": "https://ccd.example/?path={path}", "priority": 1}
CREDS = {"r2": {"access_key_id": "AK", "secret_access_key": "SK"}, "ccd": {"key_id": "K", "secret": "S"}}


def run(root, monkeypatch, net, targets=(R2,), extra=()):
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    monkeypatch.delenv("HUB_CONTENT_REGISTER_URL", raising=False)
    argv = ["publish", "--root", str(root), "--targets", json.dumps(list(targets))] + list(extra)
    return pc.main(argv, opener=net)


def publish(tmp_path, monkeypatch, net, targets=(R2,), extra=()):
    root = tmp_path / "ServerData"
    make_assets(root)
    return run(root, monkeypatch, net, targets, extra)


def versions_output(tmp_path, root, monkeypatch, net, extra=()):
    out = tmp_path / "out.txt"
    code = run(root, monkeypatch, net, extra=["--github-output", str(out)] + list(extra))
    return code, (output_lines(out)["versions"] if out.exists() else None)


def output_lines(path):
    """key -> JSON value of each `key=value` line publish wrote to --github-output."""
    return {k: json.loads(v) for k, v in (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)}


# ── Upload ───────────────────────────────────────────────────────────────────

def test_uploads_bundles_first_types_then_the_report_last(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net) == 0
    urls = [r.full_url for r in net.puts()]
    assert urls[0].endswith("/bundles/remote_abc.bundle")
    assert urls[-2].endswith(f"/{ASSETS}/asset-types.json")
    assert urls[-1].endswith(f"/{ASSETS}/assets-build.json")
    assert sum(u.endswith("asset-types.json") for u in urls) == 1
    assert not any(ASSETS_RELEASE in u for u in urls), "the release-id folder is renamed to its version on upload"
    assert all(u.startswith("https://acc.r2.cloudflarestorage.com/content/game/Android/") for u in urls)


def test_the_report_and_asset_types_get_the_version_fields(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, extra=["--notes", "Halloween skins", "--commit-subject", "Add skins"]) == 0
    report = net.put_json("/assets-build.json")[0]
    assert report["version"] == "1.1" and report["releaseId"] == ASSETS_RELEASE and report["kind"] == "assets"
    assert report["notes"] == "Halloween skins" and report["commitSubject"] == "Add skins"
    assert all(f["path"].startswith(f"{ASSETS}/") or "/bundles/" in f["path"] for f in report["files"])
    types = net.put_json("/asset-types.json")[0]
    assert types["version"] == "1.1" and types["assetSchema"] == 1 and types["types"] == TYPES["types"]


def test_everything_is_immutable(tmp_path, monkeypatch):
    net = FakeNet()
    publish(tmp_path, monkeypatch, net)
    for request in net.puts():
        assert request.get_header("Cache-control") == pc.IMMUTABLE


def test_a_bundle_already_there_with_the_same_size_is_skipped(tmp_path, monkeypatch, capsys):
    net = FakeNet(existing={"remote_abc.bundle": 10})
    assert publish(tmp_path, monkeypatch, net) == 0
    assert not any(r.full_url.endswith("remote_abc.bundle") for r in net.puts())
    assert "1 already there" in capsys.readouterr().out


def test_a_bundle_with_another_size_is_uploaded_again(tmp_path, monkeypatch):
    net = FakeNet(existing={"remote_abc.bundle": 9})
    assert publish(tmp_path, monkeypatch, net) == 0
    assert any(r.full_url.endswith("remote_abc.bundle") for r in net.puts())


def test_ccd_uploads_through_signed_url(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, targets=(CCD,)) == 0
    signed = [r for r in net.puts() if r.full_url == "https://upload.example/x"]
    assert len(signed) == 5   # bundle, catalog .bin, .hash, asset-types.json, report
    creates = [r for r in net.requests if r.get_method() == "POST" and r.full_url.endswith("/entries/")]
    assert creates and creates[0].get_header("Authorization").startswith("Basic ")


def test_one_storage_failing_does_not_stop_the_other(tmp_path, monkeypatch):
    net = FakeNet(fail_host="r2.cloudflarestorage.com")
    assert publish(tmp_path, monkeypatch, net, targets=(R2, CCD)) == 1
    assert any(r.full_url == "https://upload.example/x" for r in net.puts())


def test_an_embedded_build_is_published_like_any_assets_build(tmp_path, monkeypatch, capsys):
    root = tmp_path / "ServerData"
    make_assets(root, embedded=True)
    net = FakeNet()
    assert run(root, monkeypatch, net) == 0
    assert net.put_json("/assets-build.json")[0]["embedded"] is True
    assert "embedded in the app" in capsys.readouterr().out


def test_dry_run_uploads_nothing(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, extra=["--dry-run"]) == 0
    assert net.puts() == []


# ── Numbering ────────────────────────────────────────────────────────────────

def test_first_free_finds_the_number_after_the_last_used_one():
    for used in (0, 1, 2, 3, 7, 8, 9, 100):
        calls = []
        assert pc.first_free(lambda n: calls.append(n) or n <= used) == used + 1
        assert len(calls) < 20


def test_assets_are_numbered_per_asset_schema(tmp_path, monkeypatch):
    # Schema 1 has 1.1-1.14, schema 2 nothing yet: a schema-2 build is 2.1, a schema-1 build 1.15.
    existing = {f"/assets/1.{n}/assets-build.json": 1 for n in range(1, 15)}
    public = {"/assets/1.14/asset-types.json": TYPES}
    root = tmp_path / "s1" / "ServerData"
    make_assets(root, schema=1)
    assert versions_output(tmp_path / "s1", root, monkeypatch, FakeNet(existing=existing, public=public)) == (0, {"assets-Android": "1.15"})
    root = tmp_path / "s2" / "ServerData"
    make_assets(root, schema=2)
    assert versions_output(tmp_path / "s2", root, monkeypatch, FakeNet(existing=existing, public=public)) == (0, {"assets-Android": "2.1"})


def test_the_next_free_number_on_every_storage_is_used(tmp_path, monkeypatch):
    # r2 has 1.1-1.3, ccd has 1.1-1.4: the version is 1.5 on both.
    existing = {f"/assets/1.{n}/assets-build.json": 1 for n in (1, 2, 3)}
    net = FakeNet(existing=existing, ccd_existing=tuple(f"assets/1.{n}/assets-build.json" for n in (1, 2, 3, 4)),
                  public={"/assets/1.4/asset-types.json": TYPES})
    assert publish(tmp_path, monkeypatch, net, targets=(R2, CCD)) == 0
    reports = [json.loads(r.data) for r in net.requests if r.data and b'"releaseId"' in r.data and b'"version"' in r.data
               and r.get_method() != "POST"]
    assert reports and all(r["version"] == "1.5" for r in reports)


def test_one_assets_release_gets_the_same_number_on_every_platform(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_assets(root)
    make_assets(root, platform="iOS", bundle="remote_ios")
    # iOS already has 1.1 and 1.2, Android none: both get 1.3.
    net = FakeNet(existing={f"/{PROJECT}/iOS/assets/1.{n}/assets-build.json": 1 for n in (1, 2)},
                  public={f"/{PROJECT}/iOS/assets/1.2/asset-types.json": TYPES})
    code, versions = versions_output(tmp_path, root, monkeypatch, net)
    assert code == 0 and versions == {"assets-Android": "1.3", "assets-iOS": "1.3"}
    urls = [r.full_url for r in net.puts()]
    assert any(u.endswith(f"/{PROJECT}/Android/assets/1.3/assets-build.json") for u in urls)
    assert any(u.endswith(f"/{PROJECT}/iOS/assets/1.3/assets-build.json") for u in urls)


def test_a_storage_that_cannot_be_read_is_left_out_and_the_others_get_the_version(tmp_path, monkeypatch, capsys):
    # The CCD management API is down: r2 still gets 1.1, and the run fails (ccd has not got it).
    net = FakeNet(fail_host="services.api.unity.com")
    assert publish(tmp_path, monkeypatch, net, targets=(R2, CCD)) == 1
    urls = [r.full_url for r in net.puts()]
    assert any(u.endswith(f"/{ASSETS}/assets-build.json") for u in urls)
    assert "Storage 'ccd' could not be read to number the version" in capsys.readouterr().err


def test_no_storage_readable_publishes_nothing(tmp_path, monkeypatch, capsys):
    net = FakeNet(fail_host="r2.cloudflarestorage.com")
    assert publish(tmp_path, monkeypatch, net) == 1
    assert net.puts() == []
    assert "No storage could be read" in capsys.readouterr().err


# ── Asset schema check ───────────────────────────────────────────────────────

def schema_case(tmp_path, monkeypatch, current, previous, extra=(), previous_version="1.3", targets=(R2,)):
    root = tmp_path / "ServerData"
    make_assets(root, types=current)
    n = int(previous_version.split(".")[1])
    existing = {f"/assets/1.{m}/assets-build.json": 1 for m in range(1, n + 1)}
    public = {} if previous is None else {f"/assets/{previous_version}/asset-types.json": previous}
    net = FakeNet(existing=existing, public=public)
    return run(root, monkeypatch, net, targets=targets, extra=extra), net


def test_schema_check_passes_when_types_and_fields_are_only_added(tmp_path, monkeypatch, capsys):
    current = {"types": TYPES["types"] + [{"type": "Game.Pet, Game", "fields": ["speed"]}]}
    current["types"][0] = {"type": "Game.Weapon, Game", "fields": ["damage", "icon", "rarity"]}
    code, net = schema_case(tmp_path, monkeypatch, current, TYPES)
    assert code == 0
    assert "compatible with Assets 1.3" in capsys.readouterr().out
    assert any(r.full_url == f"https://cdn.example.com/{PROJECT}/{PLATFORM}/assets/1.3/asset-types.json"
               for r in net.requests if r.get_method() == "GET"), "read over the public base URL"


def test_schema_check_fails_when_a_field_is_removed(tmp_path, monkeypatch, capsys):
    current = {"types": [{"type": "Game.Weapon, Game", "fields": ["damage"]}, TYPES["types"][1]]}
    code, net = schema_case(tmp_path, monkeypatch, current, TYPES)
    assert code == 1
    assert net.puts() == [], "a schema break publishes nothing"
    err = capsys.readouterr().err
    assert "Game.Weapon, Game: field(s) icon removed" in err
    assert "bump the asset schema in RemoteContentConfig" in err


def test_schema_check_fails_when_a_type_is_removed(tmp_path, monkeypatch, capsys):
    code, net = schema_case(tmp_path, monkeypatch, {"types": [TYPES["types"][0]]}, TYPES)
    assert code == 1 and net.puts() == []
    assert "type Game.Enemy, Game removed" in capsys.readouterr().err


def test_allow_schema_break_publishes_with_a_warning(tmp_path, monkeypatch, capsys):
    code, net = schema_case(tmp_path, monkeypatch, {"types": [TYPES["types"][0]]}, TYPES, extra=["--allow-schema-break"])
    assert code == 0
    assert net.put_json("/assets/1.4/assets-build.json")
    assert "published anyway (--allow-schema-break)" in capsys.readouterr().out


def test_schema_check_passes_without_a_previous_version(tmp_path, monkeypatch, capsys):
    code, net = schema_case(tmp_path, monkeypatch, {"types": []}, None, previous_version="1.0")
    assert code == 0
    assert "no earlier Assets version of asset schema 1" in capsys.readouterr().out
    assert not any(r.get_method() == "GET" for r in net.requests), "1.1 has nothing before it to read"


def test_schema_check_compares_with_the_latest_version_this_platform_has(tmp_path, monkeypatch):
    # 1.3 exists (another platform's) but not for Android: the check falls back to Android's 1.2.
    root = tmp_path / "ServerData"
    make_assets(root, types={"types": [TYPES["types"][0]]})
    existing = {f"/assets/1.{m}/assets-build.json": 1 for m in (1, 2, 3)}
    net = FakeNet(existing=existing, public={"/assets/1.2/asset-types.json": TYPES})
    assert run(root, monkeypatch, net) == 1
    reads = [r.full_url for r in net.requests if r.get_method() == "GET"]
    assert reads[0].endswith("/assets/1.3/asset-types.json") and reads[-1].endswith("/assets/1.2/asset-types.json")


def test_schema_check_reads_the_next_storage_when_the_first_one_fails(tmp_path, monkeypatch):
    class Net(FakeNet):
        def __call__(self, request, timeout=None):
            if request.get_method() == "GET" and request.full_url.startswith("https://cdn.example.com"):
                self.requests.append(request)
                raise urllib.error.URLError("cdn down")
            return super().__call__(request, timeout)

    root = tmp_path / "ServerData"
    make_assets(root, types={"types": [TYPES["types"][0]]})
    net = Net(existing={"/assets/1.1/assets-build.json": 1}, public={"/assets/1.1/asset-types.json": TYPES})
    assert run(root, monkeypatch, net, targets=(R2, CCD)) == 1, "read on ccd, so the break is found"


def test_schema_check_that_cannot_read_fails_unless_allowed(tmp_path, monkeypatch, capsys):
    class Net(FakeNet):
        def __call__(self, request, timeout=None):
            if request.get_method() == "GET":
                self.requests.append(request)
                raise urllib.error.HTTPError(request.full_url, 503, "busy", {}, io.BytesIO())
            return super().__call__(request, timeout)

    root = tmp_path / "ServerData"
    make_assets(root)
    existing = {"/assets/1.1/assets-build.json": 1}
    net = Net(existing=existing)
    assert run(root, monkeypatch, net) == 1 and net.puts() == []
    assert "the asset schema cannot be checked" in capsys.readouterr().err
    net = Net(existing=existing)
    assert run(root, monkeypatch, net, extra=["--allow-schema-break"]) == 0


def test_a_build_without_asset_types_is_refused(tmp_path, monkeypatch, capsys):
    root = tmp_path / "ServerData"
    make_assets(root, types=None)
    net = FakeNet()
    assert run(root, monkeypatch, net) == 1 and net.puts() == []
    assert "asset-types.json is missing" in capsys.readouterr().err


def test_asset_types_of_another_schema_are_refused(tmp_path, monkeypatch, capsys):
    root = tmp_path / "ServerData"
    path = make_assets(root)
    (path.parent / "asset-types.json").write_text(json.dumps(dict(TYPES, assetSchema=2)))
    assert run(root, monkeypatch, FakeNet()) == 1
    assert "differs from the report's 1" in capsys.readouterr().err


def test_schema_breaks_lists_removed_types_and_fields():
    old = {"types": [{"type": "A", "fields": ["x", "y"]}, {"type": "B", "fields": []}]}
    assert pc.schema_breaks(old, old) == []
    assert pc.schema_breaks(old, {"types": [{"type": "A", "fields": ["x", "y", "z"]}, {"type": "B"}, {"type": "C"}]}) == []
    assert pc.schema_breaks(old, {"types": [{"type": "A", "fields": ["x"]}]}) == ["type B removed", "A: field(s) y removed"]


# ── Data releases ────────────────────────────────────────────────────────────

def test_data_release_uploads_bundles_first_and_its_report_last(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_data_release(root)
    net = FakeNet()
    assert run(root, monkeypatch, net) == 0
    urls = [r.full_url for r in net.puts()]
    assert urls[0].endswith(f"/bundles/blueprint_{PLATFORM}.bundle")
    assert urls[-1].endswith(f"/{PROJECT}/{PLATFORM}/data/0.0.2.1/data-build.json")
    assert not any("asset-types.json" in u for u in urls)
    assert not any(r.get_method() == "GET" for r in net.requests), "data has no asset schema check"


def test_one_data_release_gets_the_same_number_on_every_platform(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_data_release(root)
    make_data_release(root, platform="iOS")
    net = FakeNet(existing={f"/{PROJECT}/iOS/data/0.0.2.{n}/data-build.json": 1 for n in (1, 2)})
    assert versions_output(tmp_path, root, monkeypatch, net) == (0, {"data-Android": "0.0.2.3", "data-iOS": "0.0.2.3"})


def test_assets_and_data_in_one_root_are_both_published(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_assets(root)
    make_data_release(root)
    code, versions = versions_output(tmp_path, root, monkeypatch, FakeNet())
    assert code == 0 and versions == {"assets-Android": "1.1", "data-Android": "0.0.2.1"}


def test_data_report_needs_its_fields(tmp_path):
    path = make_data_release(tmp_path / "ServerData")
    report = json.loads(path.read_text())
    del report["dataVersion"]
    path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="dataVersion"):
        pc.load_report(path)


# ── Reports that v9 refuses ──────────────────────────────────────────────────

@pytest.mark.parametrize("change, message", [
    ({"releaseId": "20260101-000000-abcdef"}, "is not like a-"),
    ({"releaseId": "d-20261208-120000-abcdef"}, "is not like a-"),
    ({"assetSchema": "one"}, "assetSchema must be a whole number"),
    ({"assetSchema": None}, "assetSchema must be a whole number"),
    ({"kind": "pack"}, "content packs were removed"),
    ({"kind": None, "baseline": "x"}, "v8 assets build"),
])
def test_bad_or_removed_assets_reports_are_refused(tmp_path, change, message):
    path = make_assets(tmp_path / "ServerData")
    report = dict(json.loads(path.read_text()), **change)
    path.write_text(json.dumps({k: v for k, v in report.items() if v is not None or k == "assetSchema"}))
    with pytest.raises(ValueError, match=message):
        pc.load_report(path)


def test_asset_schema_zero_is_a_schema(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_assets(root, schema=0)
    assert versions_output(tmp_path, root, monkeypatch, FakeNet()) == (0, {"assets-Android": "0.1"})


@pytest.mark.parametrize("old", ["builds/20260101-000000-abcdef/content-build.json", "packs/halloween/p-1/pack-build.json"])
def test_v8_content_left_in_the_root_is_refused(tmp_path, monkeypatch, capsys, old):
    root = tmp_path / "ServerData"
    make_assets(root)
    path = root / PROJECT / PLATFORM / old
    path.parent.mkdir(parents=True)
    path.write_text("{}")
    net = FakeNet()
    assert run(root, monkeypatch, net) == 1 and net.puts() == []
    assert "removed in toolkit v9" in capsys.readouterr().err


def test_no_report_is_an_error(tmp_path, monkeypatch):
    (tmp_path / "ServerData").mkdir()
    assert run(tmp_path / "ServerData", monkeypatch, FakeNet()) == 1


def test_the_removed_subcommands_are_gone():
    for command in ("resolve-baseline", "fetch-state"):
        with pytest.raises(SystemExit):
            pc.main([command, "--help"])
    with pytest.raises(SystemExit):
        pc.main(["publish", "--root", "x", "--baseline-versions", "{}"])


# ── Hub ──────────────────────────────────────────────────────────────────────

def test_hub_registration_sends_the_assets_report(tmp_path, monkeypatch):
    net = FakeNet()
    monkeypatch.setenv("HUB_TOKEN", "tok")
    assert publish(tmp_path, monkeypatch, net, extra=["--hub-url", "https://hub.example/api/content"]) == 0
    hub = [r for r in net.requests if r.full_url == "https://hub.example/api/content"]
    assert hub and hub[0].get_header("Authorization") == "Bearer tok"
    body = json.loads(hub[0].data)
    assert body["report"]["kind"] == "assets" and body["report"]["version"] == "1.1"
    assert body["report"]["assetSchema"] == 1 and "baselineVersion" not in body["report"]
    assert body["storages"] == [{"id": "r2", "ok": True, "uploaded": 5, "skipped": 0}]


def test_data_release_registers_with_the_hub_as_kind_data(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_data_release(root)
    net = FakeNet()
    monkeypatch.setenv("HUB_TOKEN", "tok")
    assert run(root, monkeypatch, net, extra=["--hub-url", "https://hub.example/api/content"]) == 0
    body = json.loads([r for r in net.requests if r.full_url == "https://hub.example/api/content"][0].data)
    assert body["report"]["kind"] == "data" and body["report"]["version"] == "0.0.2.1"


def test_step_summary_names_the_kind_and_version(tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    root = tmp_path / "ServerData"
    make_assets(root)
    make_data_release(root)
    assert run(root, monkeypatch, FakeNet(), extra=["--notes", "Event week"]) == 0
    text = summary.read_text(encoding="utf-8")
    assert "### Assets 1.1 (Android)" in text and "### Data 0.0.2.1 (Android)" in text and "Event week" in text


# ── Storages, --only, secrets, Python 3.8 ────────────────────────────────────

def test_missing_credentials_fail_closed(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_assets(root)
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", "{}")
    assert pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2])], opener=FakeNet()) == 1


def test_unknown_kind_is_reported(tmp_path, monkeypatch):
    assert publish(tmp_path, monkeypatch, FakeNet(), targets=(dict(R2, kind="ftp"),)) == 1


def test_only_publishes_to_the_named_storage(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, targets=(R2, CCD), extra=["--only", "r2"]) == 0
    assert not any("ccd/management" in r.full_url for r in net.requests), "--only r2 touched ccd"


def test_only_with_an_unknown_storage_is_an_error(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, extra=["--only", "r3"]) == 1
    assert net.requests == [], "a typo in --only must not publish nothing and pass"


def test_a_target_without_id_is_an_error(tmp_path, monkeypatch):
    bad = {k: v for k, v in R2.items() if k != "id"}
    assert publish(tmp_path, monkeypatch, FakeNet(), targets=(bad,)) == 1


def test_secrets_are_never_printed_even_when_storages_fail(tmp_path, monkeypatch, capsys):
    secrets = {"r2": {"access_key_id": "AKIDSENTINEL123", "secret_access_key": "SECRETSENTINEL456"},
               "ccd": {"key_id": "CCDKEYSENTINEL", "secret": "CCDSECRETSENTINEL"}}
    root = tmp_path / "ServerData"
    make_assets(root)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(secrets))
    monkeypatch.setenv("HUB_TOKEN", "HUBTOKENSENTINEL")
    for net in (FakeNet(), FakeNet(fail_host="example")):
        pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2, CCD]),
                 "--hub-url", "https://hub.example/api"], opener=net)
    out = capsys.readouterr()
    text = out.out + out.err + summary.read_text(encoding="utf-8")
    for value in ("AKIDSENTINEL123", "SECRETSENTINEL456", "CCDKEYSENTINEL", "CCDSECRETSENTINEL",
                  "HUBTOKENSENTINEL"):
        assert value not in text


def test_invalid_credentials_json_does_not_echo_it(tmp_path, monkeypatch, capsys):
    root = tmp_path / "ServerData"
    make_assets(root)
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", '{"r2": {"secret_access_key": "LEAKME"')
    assert pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2])], opener=FakeNet()) == 1
    out = capsys.readouterr()
    assert "LEAKME" not in out.out + out.err


def test_the_script_is_python_3_8():
    import ast
    source = (REPO_ROOT / "scripts" / "content" / "publish_content.py").read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 8))


# ── fetch-baseline ───────────────────────────────────────────────────────────

class BytesNet:
    """Public storage: URL path -> bytes (JSON is encoded). Everything else is a 404."""

    def __init__(self, files, fail=False):
        self.files = files
        self.fail = fail
        self.urls = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        self.urls.append(url)
        if self.fail:
            raise urllib.error.URLError("unreachable")
        path = urllib.parse.unquote(url.split("?path=", 1)[1] if "?path=" in url else url.split("cdn.example.com/", 1)[1])
        if path not in self.files:
            raise not_found(url)
        body = self.files[path]
        return FakeResponse(200, body if isinstance(body, bytes) else json.dumps(body).encode())


def published(version="1.7", state=True, unity="6000.6.7f1", bundles=("a_1", "b_2")):
    folder = f"{PROJECT}/{PLATFORM}/assets/{version}/"
    files = [{"path": f"{PROJECT}/{PLATFORM}/bundles/{b}.bundle", "size": 3, "md5": ""} for b in bundles]
    files.append({"path": folder + "catalog_assets.bin", "size": 1, "md5": ""})
    out = {f"{PROJECT}/{PLATFORM}/bundles/{b}.bundle": b.encode() for b in bundles}
    if state:
        files.append({"path": folder + pc.STATE_FILE, "size": 5, "md5": ""})
        out[folder + pc.STATE_FILE] = b"STATE"
    out[folder + pc.ASSETS_REPORT_FILE] = {"kind": "assets", "version": version, "unityVersion": unity, "files": files}
    return out


def live(version="1.7", env="prod", schema=1, unity=""):
    return {f"{PROJECT}/{PLATFORM}/live.json": {"schema": 4, "envs": [
        {"id": env, "data": "0.0.1.1", "assets": [{"schema": schema, "version": version, "unityVersion": unity}]}]}}


def fetch(tmp_path, net, baseline="live", targets=(R2,), extra=()):
    out = tmp_path / "gh.txt"
    argv = ["fetch-baseline", "--root", str(tmp_path / "ServerData"), "--project", PROJECT, "--platform", PLATFORM,
            "--baseline", baseline, "--state-out", str(tmp_path / "base" / "state.bin"),
            "--targets", json.dumps(list(targets)), "--github-output", str(out)] + list(extra)
    code = pc.main(argv, opener=net)
    lines = dict(line.split("=", 1) for line in out.read_text().splitlines())
    return code, lines


def test_baseline_live_downloads_the_state_and_every_bundle(tmp_path):
    code, out = fetch(tmp_path, BytesNet({**published(), **live()}))
    assert code == 0 and out["version"] == "1.7"
    assert (tmp_path / "base" / "state.bin").read_bytes() == b"STATE"
    assert out["state"] == str(tmp_path / "base" / "state.bin")
    bundles = tmp_path / "ServerData" / PROJECT / PLATFORM / "bundles"
    assert sorted(p.name for p in bundles.iterdir()) == ["a_1.bundle", "b_2.bundle"]


def test_baseline_explicit_version_skips_live_json(tmp_path):
    net = BytesNet(published("1.3"))
    code, out = fetch(tmp_path, net, baseline="1.3")
    assert code == 0 and out["version"] == "1.3"
    assert not any("live.json" in u for u in net.urls)


def test_baseline_none_is_a_full_build(tmp_path):
    net = BytesNet({})
    code, out = fetch(tmp_path, net, baseline="none")
    assert code == 0 and out == {"version": "", "state": ""} and net.urls == []


def test_baseline_without_state_falls_back_to_a_full_build(tmp_path, capsys):
    code, out = fetch(tmp_path, BytesNet({**published(state=False), **live()}))
    assert code == 0 and out["version"] == ""
    assert "has no addressables_content_state.bin" in capsys.readouterr().out
    assert not (tmp_path / "ServerData").exists()


def test_baseline_of_another_unity_version_falls_back(tmp_path):
    code, out = fetch(tmp_path, BytesNet({**published(unity="6000.5.0f1"), **live()}),
                      extra=["--unity-version", "6000.6.7f1"])
    assert code == 0 and out["version"] == ""


def test_baseline_live_without_the_environment_is_a_full_build(tmp_path):
    code, out = fetch(tmp_path, BytesNet({**published(), **live(env="dev")}))
    assert code == 0 and out["version"] == ""


def test_baseline_live_reads_the_named_environment(tmp_path):
    code, out = fetch(tmp_path, BytesNet({**published(), **live(env="dev")}), extra=["--env", "dev"])
    assert out["version"] == "1.7"


def test_baseline_reads_ccd_template_urls_and_the_next_storage(tmp_path):
    class Net(BytesNet):
        def __call__(self, request, timeout=None):
            if "cdn.example.com" in request.full_url:
                self.urls.append(request.full_url)
                raise urllib.error.URLError("unreachable")
            return super().__call__(request, timeout)
    net = Net({**published(), **live()})
    code, out = fetch(tmp_path, net, targets=(R2, CCD))
    assert out["version"] == "1.7"
    assert any(u.startswith("https://ccd.example/?path=") for u in net.urls)


def test_a_bundle_already_on_disk_is_not_downloaded_again(tmp_path):
    bundles = tmp_path / "ServerData" / PROJECT / PLATFORM / "bundles"
    bundles.mkdir(parents=True)
    (bundles / "a_1.bundle").write_bytes(b"a_1")
    net = BytesNet({**published(), **live()})
    fetch(tmp_path, net)
    assert not any("a_1.bundle" in u for u in net.urls)


def test_an_explicit_baseline_that_cannot_be_downloaded_fails(tmp_path):
    with pytest.raises(ValueError):
        pc.fetch_baseline([R2], PROJECT, PLATFORM, "1.9", tmp_path, tmp_path / "s.bin", opener=BytesNet({}))


def test_a_listed_bundle_missing_on_the_storage_is_never_a_silent_partial_baseline(tmp_path):
    files = {**published(), **live()}
    del files[f"{PROJECT}/{PLATFORM}/bundles/b_2.bundle"]
    code, out = fetch(tmp_path, BytesNet(files))
    assert out["version"] == "" and not (tmp_path / "base" / "state.bin").exists()


def published_versions(*versions, unity="6000.6.7f1"):
    files = {}
    for v in versions:
        files.update(published(v, unity=unity))
    return files


def test_baseline_latest_takes_the_last_version_of_the_asset_schema(tmp_path):
    net = BytesNet(published_versions(*(f"2.{n}" for n in range(1, 12)), "1.1", "1.2", "3.1"))
    code, out = fetch(tmp_path, net, baseline="latest", extra=["--asset-schema", "2"])
    assert code == 0 and out["version"] == "2.11"
    assert not any("live.json" in u for u in net.urls)
    assert sum("assets-build.json" in u for u in net.urls) < 11


def test_baseline_latest_without_a_schema_takes_the_highest_one(tmp_path):
    net = BytesNet(published_versions("1.1", "1.2", "2.1", "2.2", "2.3"))
    code, out = fetch(tmp_path, net, baseline="latest")
    assert code == 0 and out["version"] == "2.3"


def test_baseline_latest_with_nothing_published_is_a_full_build(tmp_path):
    code, out = fetch(tmp_path, BytesNet({}), baseline="latest", extra=["--asset-schema", "2"])
    assert code == 0 and out == {"version": "", "state": ""}


def test_baseline_latest_is_the_default(tmp_path):
    out = tmp_path / "gh.txt"
    argv = ["fetch-baseline", "--root", str(tmp_path / "ServerData"), "--project", PROJECT, "--platform", PLATFORM,
            "--state-out", str(tmp_path / "base" / "state.bin"), "--targets", json.dumps([R2]),
            "--github-output", str(out)]
    assert pc.main(argv, opener=BytesNet(published_versions("1.1", "1.2"))) == 0
    assert "version=1.2" in out.read_text()


def test_public_reads_send_a_user_agent_cdns_accept():
    seen = []

    class Net(BytesNet):
        def __call__(self, request, timeout=None):
            seen.append(request.get_header("User-agent"))
            return super().__call__(request, timeout)

    pc.read_public_bytes(f"https://cdn.example.com/{PROJECT}/x", opener=Net({}))
    pc.read_public_json(f"https://cdn.example.com/{PROJECT}/y.json", opener=Net({}))
    assert seen == [pc.PUBLIC_USER_AGENT, pc.PUBLIC_USER_AGENT]
    assert not pc.PUBLIC_USER_AGENT.lower().startswith("python")


# ── Release notification details ─────────────────────────────────────────────

def test_details_say_what_each_version_holds_and_where_it_went(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_assets(root)
    out = tmp_path / "out.txt"
    assert run(root, monkeypatch, FakeNet(), extra=["--github-output", str(out)]) == 0
    details = output_lines(out)["details"]
    assert len(details) == 1
    entry = details[0]
    assert entry["kind"] == "assets" and entry["platform"] == PLATFORM
    assert entry["version"] == output_lines(out)["versions"][f"assets-{PLATFORM}"]
    assert entry["files"] > 0
    assert entry["storages"] == [{"id": "r2", "ok": True, "uploaded": entry["storages"][0]["uploaded"],
                                  "skipped": entry["storages"][0]["skipped"]}]


# ── Direct transfer: stage, fetch-staged, clean-staged ───────────────────────

STAGING = f"_staging/{ASSETS_RELEASE}/{PLATFORM}/"


def stage(root, monkeypatch, net, targets=(R2,), extra=()):
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    argv = ["stage", "--root", str(root), "--targets", json.dumps(list(targets)),
            "--release-id", ASSETS_RELEASE] + list(extra)
    return pc.main(argv, opener=net)


def test_stage_puts_bundles_in_place_and_the_rest_under_staging_marker_last(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_assets(root)
    net = FakeNet()
    assert stage(root, monkeypatch, net) == 0
    urls = [r.full_url for r in net.puts()]
    base = "https://acc.r2.cloudflarestorage.com/content/"
    assert urls[0] == base + f"{PROJECT}/{PLATFORM}/bundles/remote_abc.bundle"
    assert urls[-1] == base + STAGING + "staged.json"
    staged = [u for u in urls[1:]]
    assert all(u.startswith(base + STAGING) for u in staged)
    assert base + STAGING + f"{PROJECT}/{PLATFORM}/assets/{ASSETS_RELEASE}/assets-build.json" in staged
    assert not any("/assets/1." in u for u in urls), "staging allocates no version"
    for request in net.puts()[1:]:
        assert request.get_header("Cache-control") == pc.NO_STORE
    marker = net.put_json("staged.json")[0]
    assert marker["platform"] == PLATFORM and marker["releaseId"] == ASSETS_RELEASE and marker["kind"] == "assets"
    assert marker["report"] == f"{PROJECT}/{PLATFORM}/assets/{ASSETS_RELEASE}/assets-build.json"
    assert not any("/bundles/" in f for f in marker["files"])


def test_stage_skips_a_bundle_already_on_the_storage(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_assets(root)
    net = FakeNet(existing={"remote_abc.bundle": 10})
    assert stage(root, monkeypatch, net) == 0
    assert not any(r.full_url.endswith("remote_abc.bundle") for r in net.puts())


def test_stage_with_another_release_id_finds_nothing(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_assets(root)
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    argv = ["stage", "--root", str(root), "--targets", json.dumps([R2]), "--release-id", "a-20990101-000000-000000"]
    assert pc.main(argv, opener=FakeNet()) == 1


def test_stage_one_storage_failing_still_stages_the_other(tmp_path, monkeypatch):
    root = tmp_path / "ServerData"
    make_assets(root)
    net = FakeNet(fail_host="r2.cloudflarestorage.com")
    assert stage(root, monkeypatch, net, targets=(R2, CCD)) == 1
    assert any(r.full_url == "https://upload.example/x" for r in net.puts())


class StagedNet(FakeNet):
    """Serves what a FakeNet `stage` run uploaded on the R2 public URL; the bundles exist on the storage."""

    def __init__(self, uploads, **kwargs):
        super().__init__(existing={"/bundles/": 10}, **kwargs)
        prefix = "https://acc.r2.cloudflarestorage.com/content/"
        self.files = {r.full_url[len(prefix):]: r.data for r in uploads if r.full_url.startswith(prefix)}

    def __call__(self, request, timeout=None):
        url = request.full_url
        if request.get_method() == "GET" and url.startswith("https://cdn.example.com/"):
            key = urllib.parse.unquote(url[len("https://cdn.example.com/"):])
            if key in self.files:
                self.requests.append(request)
                return FakeResponse(200, self.files[key])
        return super().__call__(request, timeout)


def staged_uploads(tmp_path, monkeypatch):
    root = tmp_path / "build" / "ServerData"
    make_assets(root)
    net = FakeNet()
    assert stage(root, monkeypatch, net) == 0
    return net.puts()


def test_fetch_staged_then_publish_needs_no_bundle_locally(tmp_path, monkeypatch):
    net = StagedNet(staged_uploads(tmp_path, monkeypatch))
    root = tmp_path / "publish" / "ServerData"
    out = tmp_path / "out.txt"
    argv = ["fetch-staged", "--root", str(root), "--targets", json.dumps([R2]), "--release-id", ASSETS_RELEASE,
            "--platforms", f"{PLATFORM},iOS", "--github-output", str(out)]
    assert pc.main(argv, opener=net) == 0
    assert f"found={PLATFORM}\nmissing=iOS\n" == out.read_text()
    assert not (root / PROJECT / PLATFORM / "bundles").exists()
    assert (root / PROJECT / PLATFORM / "assets" / ASSETS_RELEASE / "assets-build.json").is_file()

    net.requests.clear()
    assert run(root, monkeypatch, net) == 0
    urls = [r.full_url for r in net.puts()]
    assert not any(u.endswith(".bundle") for u in urls), "bundles were staged by the build job"
    assert urls[-1].endswith(f"/{ASSETS}/assets-build.json")


def test_publish_fails_a_storage_where_a_bundle_was_not_staged(tmp_path, monkeypatch):
    net = StagedNet(staged_uploads(tmp_path, monkeypatch))
    root = tmp_path / "publish" / "ServerData"
    argv = ["fetch-staged", "--root", str(root), "--targets", json.dumps([R2]), "--release-id", ASSETS_RELEASE,
            "--platforms", PLATFORM]
    assert pc.main(argv, opener=net) == 0
    net.existing = {}
    assert run(root, monkeypatch, net) == 1


def test_clean_staged_deletes_every_staged_key_and_the_marker(tmp_path, monkeypatch):
    uploads = staged_uploads(tmp_path, monkeypatch)
    net = StagedNet(uploads)
    argv = ["clean-staged", "--targets", json.dumps([R2]), "--release-id", ASSETS_RELEASE, "--platforms", PLATFORM]
    assert pc.main(argv, opener=net) == 0
    deleted = [r.full_url for r in net.requests if r.get_method() == "DELETE"]
    staged = [r.full_url for r in uploads if STAGING in r.full_url]
    assert sorted(deleted) == sorted(staged)
    assert deleted[-1].endswith("staged.json")


def test_fetch_staged_refuses_a_path_outside_server_data(tmp_path, monkeypatch):
    marker = {"files": ["../evil.txt"], "kind": "assets"}
    net = FakeNet(public={STAGING + "staged.json": marker})
    argv = ["fetch-staged", "--root", str(tmp_path / "S"), "--targets", json.dumps([R2]),
            "--release-id", ASSETS_RELEASE, "--platforms", PLATFORM]
    assert pc.main(argv, opener=net) == 1
