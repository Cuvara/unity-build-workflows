"""Content release on Discord: one message per release, in the webhook's own
channel, success or failure, and never a failed workflow."""
import json
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "content"))

import notify_content_discord as ncd  # noqa: E402

WORKFLOWS = REPO_ROOT / ".github" / "workflows"

ANDROID = {"kind": "assets", "platform": "Android", "version": "1.15", "files": 42, "bytes": 36700160,
           "storages": [{"id": "r2", "ok": True, "uploaded": 3, "skipped": 39},
                        {"id": "ccd", "ok": True, "uploaded": 3, "skipped": 39}]}
IOS_DATA = {"kind": "data", "platform": "iOS", "version": "0.0.1.4", "files": 1, "bytes": 2048,
            "storages": [{"id": "r2", "ok": True}, {"id": "ccd", "ok": False, "error": "403"}]}


def ctx(**over):
    base = {"build_result": "success", "publish_result": "success", "content": "Assets",
            "platforms": "Android + iOS", "details": [ANDROID], "sha": "a14cd40deadbeef",
            "commit_subject": "New event", "repo_url": "https://github.com/o/r", "repository": "o/r",
            "run_url": "https://github.com/o/r/actions/runs/1", "run_number": "12", "branch": "develop",
            "actor": "dev", "event": "workflow_dispatch", "timestamp": "2026-12-14T00:00:00+00:00"}
    base.update(over)
    return base


def embed(**over):
    return ncd.build_message(ctx(**over))["embeds"][0]


def field(e, name):
    return next((f["value"] for f in e["fields"] if f["name"] == name), None)


# ── Message ──────────────────────────────────────────────────────────────────

def test_a_release_lists_each_platform_version_size_and_storage():
    e = embed()
    assert e["title"] == "✅ Content Released — Assets"
    assert e["color"] == ncd.COLORS["success"]
    line = field(e, "📦 Versions")
    assert "**Android** · Assets `1.15`" in line
    assert "42 files, 35.0 MB" in line
    assert "r2 ✅ · ccd ✅" in line
    assert "Content > Releases" in field(e, "Next")
    assert e["url"].endswith("/runs/1")


def test_a_storage_that_failed_makes_the_release_partial():
    e = embed(publish_result="failure", details=[ANDROID, IOS_DATA], content="Data + Assets")
    assert e["title"].startswith("⚠️ Content Partly released")
    assert "❌ 🍎 **iOS** · Data `0.0.1.4`" in field(e, "📦 Versions")
    assert "ccd ❌" in field(e, "📦 Versions")
    assert field(e, "Data version") == "active"


def test_a_failed_build_names_the_failed_jobs():
    e = embed(build_result="failure", publish_result="skipped", details=[],
              failed_jobs=[{"name": "Assets iOS / Addressables", "url": "https://x/job/9"}])
    assert e["title"] == "❌ Content Failed — Assets"
    assert field(e, "Failed jobs") == "❌ [Assets iOS / Addressables](https://x/job/9)"
    assert field(e, "📦 Versions") is None and field(e, "Next") is None


def test_a_failure_without_job_names_still_says_which_stage():
    e = embed(build_result="success", publish_result="failure", details=[])
    assert field(e, "Failed").startswith("publish")


def test_cancelled_is_grey():
    e = embed(build_result="cancelled", publish_result="skipped", details=[])
    assert e["title"].startswith("⏹️ Content Cancelled") and e["color"] == ncd.COLORS["cancelled"]


def test_notes_and_commit_go_in_the_description():
    e = embed(notes="Winter event")
    assert "[`a14cd40d`](https://github.com/o/r/commit/a14cd40deadbeef) New event" in e["description"]
    assert "> Winter event" in e["description"]


def test_nobody_is_pinged():
    assert ncd.build_message(ctx(notes="@everyone"))["allowed_mentions"] == {"parse": []}


# ── Posting ──────────────────────────────────────────────────────────────────

def test_the_message_never_goes_to_a_thread():
    url = "https://discord.com/api/webhooks/1/abc?thread_id=99&wait=true"
    assert ncd.without_thread(url) == "https://discord.com/api/webhooks/1/abc?wait=true"
    assert ncd.without_thread("https://discord.com/api/webhooks/1/abc") == "https://discord.com/api/webhooks/1/abc"


def test_no_webhook_posts_nothing(monkeypatch, capsys):
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(ncd, "post", lambda *a: (_ for _ in ()).throw(AssertionError("posted")))
    assert ncd.main() == 0
    assert "nothing posted" in capsys.readouterr().out


def test_a_discord_error_is_a_warning_not_a_failure(monkeypatch, capsys):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/1/abc?thread_id=5")
    monkeypatch.setenv("DETAILS", json.dumps([ANDROID]))
    for name in ("GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_TOKEN", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    sent = {}

    def fail(url, payload):
        sent["url"] = url
        raise OSError("boom")

    monkeypatch.setattr(ncd, "post", fail)
    assert ncd.main() == 0
    assert "thread_id" not in sent["url"]
    assert "::warning title=Content release not posted to Discord::OSError: boom" in capsys.readouterr().out


# ── Wiring ───────────────────────────────────────────────────────────────────

def test_publish_content_notifies_after_any_outcome():
    wf = yaml.safe_load((WORKFLOWS / "publish-content.yml").read_text(encoding="utf-8"))
    call = wf.get("on", wf.get(True))["workflow_call"]
    assert call["secrets"]["DISCORD_WEBHOOK_URL"]["required"] is False
    assert call["inputs"]["build-result"]["default"] == "success"
    assert wf["jobs"]["publish"]["if"] == "inputs.build-result == 'success'"
    notify = wf["jobs"]["notify"]
    assert notify["if"] == "always()" and notify["needs"] == "publish"
    step = next(s for s in notify["steps"] if s.get("name") == "Post the release to Discord")
    assert step["continue-on-error"] is True
    assert step["env"]["DETAILS"] == "${{ needs.publish.outputs.details }}"
    assert step["env"]["PUBLISH_RESULT"] == "${{ needs.publish.result }}"


def test_the_template_runs_publish_after_a_failed_build_with_the_webhook():
    tpl = yaml.safe_load((REPO_ROOT / "templates" / "consumer-12-content-release.yml").read_text(encoding="utf-8"))
    publish = tpl["jobs"]["publish"]
    assert publish["if"] == "${{ always() && needs.plan.result == 'success' }}"
    assert publish["with"]["build-result"] == "${{ needs.build.result }}"
    assert publish["secrets"]["DISCORD_WEBHOOK_URL"] == "${{ secrets.DISCORD_WEBHOOK_URL }}"
    # The content builds get no webhook: they would post to the build threads.
    assert "DISCORD_WEBHOOK_URL" not in (tpl["jobs"]["build"].get("secrets") or {})
