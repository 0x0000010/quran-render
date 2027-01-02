"""today_check.py — has a video already gone out today (UTC)?

GitHub delivers scheduled events hours late, so a run can arrive after a manual
dispatch has already published. The answer lives in the bank, which is
committed; published.jsonl is gitignored, so it cannot be the record here.

    python3 today_check.py            # prints skip=true|false for GITHUB_OUTPUT
"""

import datetime
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def published_today(bank_path=None, today=None, fmt=None):
    """Story ids published today, optionally only in one format.

    Per format, not per day: Friday has a Short slot and a long-form slot, and
    the second of them must not be skipped just because the first one went out.
    """
    bank = json.load(open(bank_path or ROOT / "stories.json", encoding="utf-8"))
    day = today or datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    return [s["id"] for s in bank.get("stories", [])
            if (s.get("published_at") or "")[:10] == day
            and (fmt is None or s.get("format") == fmt)]


if __name__ == "__main__":
    hits = published_today(fmt=sys.argv[1] if len(sys.argv) > 1 else None)
    print("skip=%s" % ("true" if hits else "false"))
    if hits:
        print("already published today: %s" % ", ".join(hits), file=sys.stderr)
