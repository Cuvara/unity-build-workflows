"""
Publishing remote content (scripts/content/publish_content.py).

The storages are faked at the HTTP layer (an `opener` that records requests),
so these tests pin what goes over the wire: which files, in which order, with
which cache headers, which are skipped, and that one storage failing does not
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

PROJECT, PLATFORM, BUILD = "game", "Android", "20260101-000000-abcdef"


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


class FakeNet:
    """Records requests; `existing` maps a URL substring to a Content-Length for HEAD hits."""

    def __init__(self, existing=None, fail_host=None, ccd_existing=()):
        self.requests = []
        self.existing = existing or {}
        self.fail_host = fail_host
        self.ccd_existing = ccd_existing   # path fragments CCD already has an entry for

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
            raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO())
        if "ccd/management" in url and method == "GET":
            if any(urllib.parse.quote(f, safe="") in url for f in self.ccd_existing):
                return FakeResponse(200, json.dumps({"entryid": "e1", "content_size": 1}).encode())
            raise urllib.error.HTTPError(url, 404, "nf", {}, io.BytesIO())
        if "ccd/management" in url and method == "PUT" and "path" in json.loads(request.data):
            # Like CCD: an update by path refuses a `path` field in the body.
            raise urllib.error.HTTPError(url, 400, "found unknown field: path", {}, io.BytesIO())
        if "ccd/management" in url:
            return FakeResponse(200, json.dumps({"signed_url": "https://upload.example/x"}).encode())
        return FakeResponse(200)

    def puts(self):
        return [r for r in self.requests if r.get_method() == "PUT"]


def make_build(tmp_path, mode="full"):
    root = tmp_path / "ServerData"
    base = root / PROJECT / PLATFORM
    (base / "bundles").mkdir(parents=True)
    build_dir = base / "builds" / BUILD
    build_dir.mkdir(parents=True)
    (base / "bundles" / "remote_abc.bundle").write_bytes(b"B" * 10)
    (build_dir / "catalog_content.bin").write_bytes(b"C" * 4)
    (build_dir / "catalog_content.hash").write_bytes(b"h")
    files = [
        {"path": f"{PROJECT}/{PLATFORM}/bundles/remote_abc.bundle", "size": 10, "md5": ""},
        {"path": f"{PROJECT}/{PLATFORM}/builds/{BUILD}/catalog_content.bin", "size": 4, "md5": ""},
        {"path": f"{PROJECT}/{PLATFORM}/builds/{BUILD}/catalog_content.hash", "size": 1, "md5": ""},
    ]
    report = {"schema": 1, "project": PROJECT, "platform": PLATFORM, "buildId": BUILD, "baseline": BUILD,
              "mode": mode, "blueprintVersion": "0.0.1", "totalBytes": 15, "files": files}
    (build_dir / "content-build.json").write_text(json.dumps(report))
    return root


R2 = {"id": "r2", "kind": "r2", "account_id": "acc", "bucket": "content",
      "public_base_url": "https://cdn.example.com", "priority": 0}
CCD = {"id": "ccd", "kind": "ccd", "project_id": "p", "environment_id": "e", "bucket_id": "b",
       "public_base_url": "https://ccd.example/?path={path}", "priority": 1}
CREDS = {"r2": {"access_key_id": "AK", "secret_access_key": "SK"}, "ccd": {"key_id": "K", "secret": "S"}}


def publish(tmp_path, monkeypatch, net, targets=(R2,), extra=()):
    root = make_build(tmp_path)
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    monkeypatch.delenv("HUB_CONTENT_REGISTER_URL", raising=False)
    argv = ["publish", "--root", str(root), "--targets", json.dumps(list(targets))] + list(extra)
    return pc.main(argv, opener=net)


def test_uploads_bundles_first_and_report_last(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net) == 0
    urls = [r.full_url for r in net.puts()]
    assert urls[0].endswith("/bundles/remote_abc.bundle")
    assert urls[-1].endswith(f"/builds/{BUILD}/content-build.json")
    assert all(u.startswith("https://acc.r2.cloudflarestorage.com/content/game/Android/") for u in urls)


def test_bundles_and_builds_are_immutable(tmp_path, monkeypatch):
    net = FakeNet()
    publish(tmp_path, monkeypatch, net)
    for request in net.puts():
        assert request.get_header("Cache-control") == pc.IMMUTABLE


def test_existing_bundle_is_skipped(tmp_path, monkeypatch, capsys):
    net = FakeNet(existing={"remote_abc.bundle": 10})
    assert publish(tmp_path, monkeypatch, net) == 0
    assert not any(r.full_url.endswith("remote_abc.bundle") for r in net.puts())
    assert "1 already there" in capsys.readouterr().out


def test_promote_writes_short_lived_manifest_with_serving_storages(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, targets=(R2, CCD), extra=["--promote-channel", "dev"]) == 0
    manifests = [r for r in net.puts() if f"/channels/dev/{BUILD}.json" in r.full_url]
    assert manifests, "the R2 manifest was not written"
    r2_manifest = manifests[0]
    assert r2_manifest.get_header("Cache-control") == pc.SHORT
    body = json.loads(r2_manifest.data)
    assert body["buildId"] == BUILD and body["channel"] == "dev" and body["schema"] == 1
    assert [s["id"] for s in body["storages"]] == ["r2", "ccd"]


def test_ccd_uploads_through_signed_url(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, targets=(CCD,)) == 0
    signed = [r for r in net.puts() if r.full_url == "https://upload.example/x"]
    assert len(signed) == 4   # bundle, catalog .bin, .hash, report
    creates = [r for r in net.requests if r.get_method() == "POST" and r.full_url.endswith("/entries/")]
    assert creates and creates[0].get_header("Authorization").startswith("Basic ")


def test_ccd_promote_updates_an_existing_manifest(tmp_path, monkeypatch):
    net = FakeNet(ccd_existing=(f"channels/dev/{BUILD}.json",))
    assert publish(tmp_path, monkeypatch, net, targets=(CCD,), extra=["--promote-channel", "dev"]) == 0
    updates = [r for r in net.requests if r.get_method() == "PUT" and "entry_by_path" in r.full_url]
    assert len(updates) == 1 and "path" not in json.loads(updates[0].data)
    creates = [r for r in net.requests if r.get_method() == "POST" and r.full_url.endswith("/entries/")]
    assert all(json.loads(r.data)["path"] for r in creates)


def test_one_storage_failing_does_not_stop_the_other(tmp_path, monkeypatch):
    net = FakeNet(fail_host="r2.cloudflarestorage.com")
    assert publish(tmp_path, monkeypatch, net, targets=(R2, CCD)) == 1
    assert any(r.full_url == "https://upload.example/x" for r in net.puts())


def test_missing_credentials_fail_closed(tmp_path, monkeypatch):
    root = make_build(tmp_path)
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", "{}")
    assert pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2])], opener=FakeNet()) == 1


def test_secrets_are_never_printed(tmp_path, monkeypatch, capsys):
    publish(tmp_path, monkeypatch, FakeNet(), targets=(R2, CCD))
    out = capsys.readouterr()
    assert "SK" not in out.out + out.err.replace("SKIP", "")


def test_no_report_is_an_error(tmp_path, monkeypatch):
    (tmp_path / "ServerData").mkdir()
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(CREDS))
    assert pc.main(["publish", "--root", str(tmp_path / "ServerData"), "--targets", json.dumps([R2])], opener=FakeNet()) == 1


def test_unknown_kind_is_reported(tmp_path, monkeypatch):
    bad = dict(R2, kind="ftp")
    assert publish(tmp_path, monkeypatch, FakeNet(), targets=(bad,)) == 1


def test_hub_registration(tmp_path, monkeypatch):
    net = FakeNet()
    monkeypatch.setenv("HUB_TOKEN", "tok")
    assert publish(tmp_path, monkeypatch, net, extra=["--hub-url", "https://hub.example/api/content"]) == 0
    hub = [r for r in net.requests if r.full_url == "https://hub.example/api/content"]
    assert hub and hub[0].get_header("Authorization") == "Bearer tok"
    assert json.loads(hub[0].data)["report"]["buildId"] == BUILD


def test_dry_run_uploads_nothing(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, extra=["--dry-run"]) == 0
    assert net.puts() == []


def test_fetch_state(tmp_path):
    class StateNet(FakeNet):
        def __call__(self, request, timeout=None):
            return FakeResponse(200, b"STATE")

    out = tmp_path / "state" / "addressables_content_state.bin"
    assert pc.main(["fetch-state", "--url", "https://cdn.example.com/x.bin", "--out", str(out)], opener=StateNet()) == 0
    assert out.read_bytes() == b"STATE"


# ── Promotion, --only, secrets on failure, Python 3.8 ────────────────────────

def manifest_bodies(net):
    return {r.full_url: json.loads(r.data) for r in net.puts() if f"/channels/dev/{BUILD}.json" in r.full_url}


S3 = {"id": "s3", "kind": "s3", "endpoint": "https://s3.example.org", "bucket": "b",
      "public_base_url": "https://b.example.org", "priority": 2}


def test_promote_happens_after_every_upload(tmp_path, monkeypatch):
    net = FakeNet()
    monkeypatch.setitem(CREDS, "s3", {"access_key_id": "A", "secret_access_key": "B"})
    assert publish(tmp_path, monkeypatch, net, targets=(R2, S3), extra=["--promote-channel", "dev"]) == 0
    urls = [r.full_url for r in net.puts()]
    first_manifest = min(i for i, u in enumerate(urls) if "/channels/" in u)
    last_report = max(i for i, u in enumerate(urls) if u.endswith("/content-build.json"))
    assert first_manifest > last_report, "a channel was promoted before every storage had the build"
    assert sum("/channels/" in u for u in urls) == 2


def test_promote_skips_and_omits_a_storage_that_failed(tmp_path, monkeypatch):
    net = FakeNet(fail_host="r2.cloudflarestorage.com")
    assert publish(tmp_path, monkeypatch, net, targets=(R2, CCD), extra=["--promote-channel", "dev"]) == 1
    manifests = [json.loads(r.data) for r in net.requests
                 if r.data and b'"channel": "dev"' in r.data]
    assert manifests, "the storage that got the build was not promoted"
    assert all([s["id"] for s in m["storages"]] == ["ccd"] for m in manifests), \
        "players were pointed at a storage that failed to receive the build"


def test_only_republish_keeps_every_storage_in_the_manifest(tmp_path, monkeypatch):
    net = FakeNet()
    assert publish(tmp_path, monkeypatch, net, targets=(R2, CCD),
                   extra=["--only", "r2", "--promote-channel", "dev"]) == 0
    bodies = manifest_bodies(net)
    assert bodies and all([s["id"] for s in b["storages"]] == ["r2", "ccd"] for b in bodies.values())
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
    root = make_build(tmp_path)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", json.dumps(secrets))
    monkeypatch.setenv("HUB_TOKEN", "HUBTOKENSENTINEL")
    for net in (FakeNet(), FakeNet(fail_host="example")):
        pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2, CCD]),
                 "--promote-channel", "dev", "--hub-url", "https://hub.example/api"], opener=net)
    out = capsys.readouterr()
    text = out.out + out.err + summary.read_text(encoding="utf-8")
    for value in ("AKIDSENTINEL123", "SECRETSENTINEL456", "CCDKEYSENTINEL", "CCDSECRETSENTINEL",
                  "HUBTOKENSENTINEL"):
        assert value not in text


def test_invalid_credentials_json_does_not_echo_it(tmp_path, monkeypatch, capsys):
    root = make_build(tmp_path)
    monkeypatch.setenv("CONTENT_STORAGE_CREDENTIALS", '{"r2": {"secret_access_key": "LEAKME"')
    assert pc.main(["publish", "--root", str(root), "--targets", json.dumps([R2])], opener=FakeNet()) == 1
    out = capsys.readouterr()
    assert "LEAKME" not in out.out + out.err


def test_the_script_is_python_3_8():
    import ast
    source = (REPO_ROOT / "scripts" / "content" / "publish_content.py").read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 8))
