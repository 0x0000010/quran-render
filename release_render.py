"""release_render.py — keep renders out of git, in GitHub releases.

A rendered video is 8-80 MB and permanent in git history once committed, so a
render lives as a release asset tagged `render-<story id>` instead. The publish
workflow downloads the asset for the story it is about to publish and deletes
the release once the video is up.

    python3 release_render.py upload short-hattin
    python3 release_render.py fetch short-hattin
    python3 release_render.py fetch-next short
    python3 release_render.py drop short-hattin
    python3 release_render.py list

The token comes from GITHUB_TOKEN/GH_TOKEN, or from the origin remote's URL,
which is how the sandbox clone is authenticated.
"""

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RENDERS = ROOT / "renders"
ARTIFACTS = ("video.mp4", "thumbnail.jpg", "video_meta.json", "CREDITS.txt")


def repo_and_token():
    url = subprocess.run(["git", "-C", str(ROOT), "remote", "get-url", "origin"],
                         capture_output=True, text=True, check=True).stdout.strip()
    m = re.search(r"github\.com[/:]([^/]+)/([^/.]+?)(?:\.git)?$", url)
    if not m:
        sys.exit("release_render: cannot read owner/repo from origin: %s" % url)
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        token = re.search(r"x-access-token:([^@]+)@", url)
        token = token.group(1) if token else None
    if not token:
        sys.exit("release_render: no GitHub token in the environment or origin URL")
    return "%s/%s" % (m.group(1), m.group(2)), token


def api(path, method="GET", data=None, raw=False, accept="application/vnd.github+json"):
    repo, token = repo_and_token()
    url = path if path.startswith("http") else "https://api.github.com/repos/%s%s" % (repo, path)
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", "Bearer %s" % token)
    req.add_header("Accept", accept)
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if body:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            payload = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        if e.code == 404 and method == "GET":
            return None
        sys.exit("release_render: %s %s failed: %s %s" % (method, url, e.code, detail))
    if raw:
        return payload
    return json.loads(payload) if payload else None


def tag_for(story_id):
    return "render-%s" % story_id


def find_release(story_id):
    return api("/releases/tags/%s" % tag_for(story_id))


def cmd_upload(story_id):
    src = RENDERS / story_id
    if not (src / "video.mp4").exists():
        sys.exit("release_render: no render at %s" % src)
    rel = find_release(story_id)
    if rel is None:
        rel = api("/releases", method="POST", data={
            "tag_name": tag_for(story_id),
            "name": "render %s" % story_id,
            "body": "Checked render for %s, kept out of git." % story_id,
        })
        print("release_render: created %s" % rel["html_url"])
    have = {a["name"] for a in rel.get("assets", [])}
    for name in ARTIFACTS:
        path = src / name
        if not path.exists():
            continue
        if name in have:
            print("release_render: %s already uploaded" % name)
            continue
        upload_url = rel["upload_url"].split("{")[0]
        with open(path, "rb") as f:
            data = f.read()
        req = urllib.request.Request("%s?name=%s" % (upload_url, name), data=data, method="POST")
        req.add_header("Authorization", "Bearer %s" % repo_and_token()[1])
        req.add_header("Content-Type", "application/octet-stream")
        with urllib.request.urlopen(req, timeout=600) as r:
            print("release_render: uploaded %s (%d bytes)" % (name, len(data)))


def cmd_fetch(story_id):
    rel = find_release(story_id)
    if rel is None:
        sys.exit("release_render: no release %s; nothing to fetch" % tag_for(story_id))
    dest = RENDERS / story_id
    dest.mkdir(parents=True, exist_ok=True)
    for asset in rel.get("assets", []):
        target = dest / asset["name"]
        if target.exists() and target.stat().st_size == asset["size"]:
            print("release_render: %s already here" % asset["name"])
            continue
        data = api(asset["url"], raw=True, accept="application/octet-stream")
        target.write_bytes(data)
        print("release_render: fetched %s (%d bytes)" % (asset["name"], len(data)))


def cmd_drop(story_id):
    rel = find_release(story_id)
    if rel is None:
        print("release_render: nothing to drop for %s" % story_id)
        return
    api("/releases/%s" % rel["id"], method="DELETE")
    print("release_render: dropped %s" % rel["html_url"])


def cmd_list():
    rels = api("/releases?per_page=100") or []
    if not rels:
        print("release_render: no releases")
    for r in rels:
        if r["tag_name"].startswith("render-"):
            print("%-28s %s" % (r["tag_name"], ", ".join(a["name"] for a in r.get("assets", []))))


def cmd_drop_today():
    """Drop the release for anything published today (UTC), after it is up."""
    import datetime
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    bank = json.load(open(ROOT / "stories.json", encoding="utf-8"))
    for s in bank.get("stories", []):
        if (s.get("published_at") or "")[:10] == today:
            cmd_drop(s["id"])


def cmd_fetch_next(fmt):
    """Fetch the render for the story the publish step will take next.

    Selection is by bank status alone: the whole point is that the file is not
    on disk yet, so requiring it locally (as pipeline.pick does) would find
    nothing to fetch.
    """
    bank = json.load(open(ROOT / "stories.json", encoding="utf-8"))
    waiting = [s for s in bank.get("stories", [])
               if s.get("format") == fmt and s.get("status") == "rendered"]
    if not waiting:
        sys.exit("release_render: no rendered %s story is waiting in the bank" % fmt)
    story = waiting[0]
    print("release_render: next %s to publish is %s" % (fmt, story["id"]))
    cmd_fetch(story["id"])


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    cmd = sys.argv[1]
    if cmd == "upload":
        cmd_upload(sys.argv[2])
    elif cmd == "fetch":
        cmd_fetch(sys.argv[2])
    elif cmd == "fetch-next":
        cmd_fetch_next(sys.argv[2] if len(sys.argv) > 2 else "short")
    elif cmd == "drop":
        cmd_drop(sys.argv[2])
    elif cmd == "drop-today":
        cmd_drop_today()
    elif cmd == "list":
        cmd_list()
    else:
        sys.exit(__doc__)
