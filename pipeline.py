"""pipeline.py — one command takes the next story in the bank to a finished video.

    python3 pipeline.py --format short            # render, then upload
    python3 pipeline.py --format short --no-upload
    python3 pipeline.py --id short-ain-jalut --no-upload
    python3 pipeline.py --list

The story bank (stories.json) holds the scripts. Nothing here writes a script:
the words come from the bank, and a run only picks, renders, publishes and
records. That keeps the writing deliberate and the pipeline mechanical.
"""

import argparse
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BANK = ROOT / "stories.json"
LOG = ROOT / "published.jsonl"


def load_bank():
    with open(BANK, encoding="utf-8") as f:
        return json.load(f)


def save_bank(bank):
    with open(BANK, "w", encoding="utf-8") as f:
        json.dump(bank, f, ensure_ascii=False, indent=2)
        f.write("\n")


def entries(bank, fmt=None):
    rows = bank.get("stories") or []
    return [s for s in rows if fmt is None or s.get("format") == fmt]


RENDERS = ROOT / "renders"
ARTIFACTS = ("video.mp4", "thumbnail.jpg", "video_meta.json", "CREDITS.txt")


def pick(bank, fmt, story_id=None, rendered_only=False):
    if story_id:
        for s in entries(bank):
            if s.get("id") == story_id:
                return s
        raise SystemExit("pipeline.py: no story with id %r" % story_id)
    if rendered_only:
        # A scheduled slot may only publish a story that has already been
        # rendered and looked at. "ready" means written and verified, not filmed.
        for s in entries(bank, fmt):
            if s.get("status") == "rendered" and (RENDERS / s["id"] / "video.mp4").exists():
                return s
        raise SystemExit("pipeline.py: no rendered %s story is waiting; render one first" % fmt)
    for s in entries(bank, fmt):
        if s.get("status", "ready") == "ready":
            return s
    raise SystemExit("pipeline.py: no %s story is ready; add one to stories.json" % fmt)


def build_payload(bank, story):
    ch = bank.get("channel") or {}
    payload = {
        "format": story["format"],
        "story_id": story["id"],
        "title": story["title"],
        "card_title": story.get("card_title") or story["title"],
        "kicker": story.get("kicker") or "",
        "cover_title": story.get("cover_title") or story.get("card_title") or story["title"],
        "cover_scene": story.get("cover_scene", 0),
        "cover_crop": story.get("cover_crop"),
        "brand": ch.get("brand_line") or ch.get("brand") or "",
        "description": story.get("description") or "",
        "tags": story.get("tags") or "",
        "hashtags": story.get("hashtags") or [],
        "category_id": story.get("category_id") or ch.get("category_id") or "27",
        "script": story["script"],
        "scenes": story["scenes"],
    }
    if story.get("title_seconds"):
        payload["title_seconds"] = story["title_seconds"]
    return payload


def run(cmd, env=None):
    print("pipeline.py: " + " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=str(ROOT), env=env, check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--format", choices=["short", "long"], default=None)
    ap.add_argument("--id", default=None)
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--publish", action="store_true",
                    help="upload the next story that is already rendered and checked; never renders")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    bank = load_bank()

    if args.list:
        for s in entries(bank):
            print("%-28s %-6s %-9s %s" % (s["id"], s["format"], s.get("status", "ready"),
                                          s.get("title", "")[:60]))
        return

    story = pick(bank, args.format, args.id, rendered_only=args.publish)
    payload = build_payload(bank, story)

    with open(ROOT / "payload.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print("pipeline.py: story %s (%s, %d sentences, %d scenes)"
          % (story["id"], story["format"], len(payload["script"]), len(payload["scenes"])))
    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=1)[:2000])
        return

    # Nothing renders or publishes until every date, name and number in the
    # script has a source recorded against it. There is deliberately no flag to
    # bypass this: the channel's description promises the check, so the check is
    # part of the build.
    run([sys.executable, "verify.py", "--id", story["id"]])

    env = dict(os.environ)
    env["PAYLOAD"] = json.dumps(payload, ensure_ascii=False)

    if args.publish:
        src = RENDERS / story["id"]
        for name in ARTIFACTS:
            if (src / name).exists():
                (ROOT / name).write_bytes((src / name).read_bytes())
        print("pipeline.py: publishing the checked render in %s" % src)
    else:
        run([sys.executable, "story.py"], env=env)
        dest = RENDERS / story["id"]
        dest.mkdir(parents=True, exist_ok=True)
        for name in ARTIFACTS:
            if (ROOT / name).exists():
                (dest / name).write_bytes((ROOT / name).read_bytes())
        print("pipeline.py: render kept in %s" % dest)

    url = ""
    if not args.no_upload:
        run([sys.executable, "upload.py"], env=env)
        try:
            url = (ROOT / "video_url.txt").read_text(encoding="utf-8").strip()
        except OSError:
            url = ""

    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    story["status"] = "published" if url else "rendered"
    story["video_url"] = url
    story["rendered_at"] = story.get("rendered_at") or now
    if url:
        story["published_at"] = now
    save_bank(bank)

    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": story["id"], "format": story["format"], "url": url,
                            "at": now}, ensure_ascii=False) + "\n")

    print("pipeline.py: done %s %s" % (story["id"], url or "(not uploaded)"))


if __name__ == "__main__":
    main()
