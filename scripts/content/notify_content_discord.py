#!/usr/bin/env python3
"""Post a content release (Assets / Data) to Discord.

One message per release, in the webhook's own channel: never in a thread, even
when the webhook URL carries a thread_id. It says what was released, the
version each platform got, its size and storages, or which job failed.

Environment:
    DISCORD_WEBHOOK_URL      Webhook. Empty: nothing is posted.
    BUILD_RESULT             Result of the content builds (success, failure, cancelled, skipped).
    PUBLISH_RESULT           Result of the publish job (success, failure, cancelled, skipped).
    CONTENT                  What was released (Data, Assets, Data + Assets).
    PLATFORMS                Platforms of the release (Android + iOS).
    NOTES                    Release notes.
    DATA_VERSION             Blueprint data version asked for ('' = the active one).
    DETAILS                  publish_content.py's `details` output (JSON list).
    GITHUB_TOKEN             Reads the run's jobs, start time and commit (optional).
    GITHUB_SERVER_URL GITHUB_REPOSITORY GITHUB_RUN_ID GITHUB_RUN_NUMBER
    GITHUB_SHA GITHUB_REF_NAME GITHUB_ACTOR GITHUB_EVENT_NAME

Never fails the workflow: a Discord problem is a ::warning::.
"""
import datetime
import json
import os
import sys
import urllib.parse
import urllib.request

USER_AGENT = "DiscordBot (https://github.com/Sparkore/unity-build-workflows, 1)"
COLORS = {"success": 0x2ECC71, "partial": 0xF1C40F, "failure": 0xE74C3C, "cancelled": 0x95A5A6}
ICONS = {"success": "✅", "partial": "⚠️", "failure": "❌", "cancelled": "⏹️"}
WORDS = {"success": "Released", "partial": "Partly released", "failure": "Failed", "cancelled": "Cancelled"}
PLATFORM_ICONS = {"android": "🤖", "ios": "🍎"}


def env(name, default=""):
    return (os.environ.get(name) or default).strip()


def warn(message):
    print(f"::warning title=Content release not posted to Discord::{message}")


def without_thread(url):
    """The webhook URL without thread_id, so the message lands in the channel itself."""
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if k != "thread_id"]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def overall(build_result, publish_result, details):
    """success | partial | failure | cancelled for the whole release."""
    if "cancelled" in (build_result, publish_result):
        return "cancelled"
    if build_result not in ("success", "") or publish_result != "success":
        return "partial" if any(s.get("ok") for d in details for s in d.get("storages", [])) else "failure"
    return "success"


def size_text(num_bytes):
    if num_bytes >= 1048576:
        return f"{num_bytes / 1048576:.1f} MB"
    return f"{max(num_bytes, 0) / 1024:.0f} KB"


def version_line(detail):
    kind = "Data" if detail.get("kind") == "data" else "Assets"
    platform = detail.get("platform", "?")
    storages = detail.get("storages") or []
    all_ok = bool(storages) and all(s.get("ok") for s in storages)
    marks = " · ".join(f"{s.get('id')} {'✅' if s.get('ok') else '❌'}" for s in storages)
    files = detail.get("files", 0)
    parts = [f"{'✅' if all_ok else '❌'} {PLATFORM_ICONS.get(platform.lower(), '📦')} **{platform}** · "
             f"{kind} `{detail.get('version', '?')}`",
             f"{files} file{'s' if files != 1 else ''}, {size_text(int(detail.get('bytes') or 0))}"]
    if marks:
        parts.append(marks)
    return " — ".join(parts)


def build_message(ctx):
    """The webhook payload for one release. ctx: plain values, see main()."""
    details = ctx.get("details") or []
    status = overall(ctx.get("build_result", ""), ctx.get("publish_result", ""), details)
    run_url = ctx.get("run_url", "")
    content = ctx.get("content") or "Content"

    lines = []
    sha = ctx.get("sha", "")
    if sha:
        commit = f"[`{sha[:8]}`]({ctx.get('repo_url', '')}/commit/{sha})" if ctx.get("repo_url") else f"`{sha[:8]}`"
        subject = ctx.get("commit_subject", "")
        lines.append(f"{commit} {subject}".strip())
    if ctx.get("notes"):
        lines.append(f"> {ctx['notes']}")

    fields = []
    if details:
        fields.append({"name": "📦 Versions", "value": "\n".join(version_line(d) for d in details)[:1024],
                       "inline": False})
    failed = ctx.get("failed_jobs") or []
    if failed:
        value = "\n".join(f"❌ [{j['name']}]({j['url']})" if j.get("url") else f"❌ {j['name']}" for j in failed[:8])
        fields.append({"name": "Failed jobs", "value": value[:1024], "inline": False})
    elif status in ("failure", "partial") and not details:
        stage = "build" if ctx.get("build_result") not in ("success", "") else "publish"
        fields.append({"name": "Failed", "value": f"{stage} · [logs]({run_url})" if run_url else stage,
                       "inline": False})

    fields.append({"name": "Platforms", "value": ctx.get("platforms") or "-", "inline": True})
    if ctx.get("branch"):
        branch_url = f"{ctx.get('repo_url', '')}/tree/{ctx['branch']}"
        fields.append({"name": "Branch", "value": f"[{ctx['branch']}]({branch_url})" if ctx.get("repo_url")
                       else ctx["branch"], "inline": True})
    trigger = " · ".join(x for x in (ctx.get("actor"), ctx.get("event")) if x)
    if trigger:
        fields.append({"name": "Trigger", "value": trigger, "inline": True})
    if "Data" in content:
        fields.append({"name": "Data version", "value": ctx.get("data_version") or "active", "inline": True})
    if ctx.get("duration"):
        fields.append({"name": "Duration", "value": ctx["duration"], "inline": True})
    if ctx.get("run_number"):
        fields.append({"name": "Run", "value": f"[#{ctx['run_number']}]({run_url})" if run_url
                       else f"#{ctx['run_number']}", "inline": True})
    if status in ("success", "partial"):
        fields.append({"name": "Next", "value": "Serve it from the hub: Content > Releases.", "inline": False})

    embed = {
        "title": f"{ICONS[status]} Content {WORDS[status]} — {content}"[:256],
        "color": COLORS[status],
        "description": "\n".join(lines)[:4096],
        "fields": fields[:25],
        "footer": {"text": ctx.get("repository", "")},
        "timestamp": ctx.get("timestamp") or datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    if run_url:
        embed["url"] = run_url
    return {"embeds": [embed], "allowed_mentions": {"parse": []}}


def github_get(path):
    token = env("GITHUB_TOKEN") or env("GH_TOKEN")
    if not token:
        return None
    api = env("GITHUB_API_URL", "https://api.github.com")
    request = urllib.request.Request(f"{api}{path}", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # context only; the message goes out without it
        print(f"[notify] GitHub {path}: {exc}")
        return None


def run_context(repo, run_id, sha):
    """Failed jobs, duration and commit subject of this run (best effort)."""
    failed, duration, subject = [], "", ""
    jobs = github_get(f"/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100") or {}
    for job in jobs.get("jobs", []):
        if job.get("conclusion") == "failure":
            failed.append({"name": job.get("name", "?"), "url": job.get("html_url", "")})
    run = github_get(f"/repos/{repo}/actions/runs/{run_id}") or {}
    started = run.get("run_started_at")
    if started:
        try:
            begin = datetime.datetime.fromisoformat(started.replace("Z", "+00:00"))
            seconds = int((datetime.datetime.now(datetime.timezone.utc) - begin).total_seconds())
            duration = f"{seconds // 60}m {seconds % 60}s" if seconds >= 60 else f"{seconds}s"
        except ValueError:
            pass
    if sha:
        commit = github_get(f"/repos/{repo}/commits/{sha}") or {}
        subject = ((commit.get("commit") or {}).get("message") or "").splitlines()[:1]
        subject = subject[0] if subject else ""
    return failed, duration, subject


def post(url, payload):
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.status


def main():
    webhook = env("DISCORD_WEBHOOK_URL")
    if not webhook:
        print("[notify] DISCORD_WEBHOOK_URL is not set: nothing posted.")
        return 0
    try:
        details = json.loads(env("DETAILS") or "[]")
        if not isinstance(details, list):
            details = []
    except ValueError:
        details = []

    repo, run_id, sha = env("GITHUB_REPOSITORY"), env("GITHUB_RUN_ID"), env("GITHUB_SHA")
    server = env("GITHUB_SERVER_URL", "https://github.com")
    failed, duration, subject = run_context(repo, run_id, sha) if repo and run_id else ([], "", "")
    ctx = {
        "build_result": env("BUILD_RESULT"), "publish_result": env("PUBLISH_RESULT"),
        "content": env("CONTENT"), "platforms": env("PLATFORMS"), "notes": env("NOTES"),
        "data_version": env("DATA_VERSION"), "details": details, "failed_jobs": failed,
        "duration": duration, "commit_subject": subject, "sha": sha,
        "repository": repo, "repo_url": f"{server}/{repo}" if repo else "",
        "run_url": f"{server}/{repo}/actions/runs/{run_id}" if repo and run_id else "",
        "run_number": env("GITHUB_RUN_NUMBER"), "branch": env("GITHUB_REF_NAME"),
        "actor": env("GITHUB_ACTOR"), "event": env("GITHUB_EVENT_NAME"),
    }
    payload = build_message(ctx)
    try:
        status = post(without_thread(webhook), payload)
        print(f"[notify] posted to Discord ({status}): {payload['embeds'][0]['title']}")
    except Exception as exc:
        warn(f"{type(exc).__name__}: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
