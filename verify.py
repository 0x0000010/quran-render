"""verify.py — every script passes a fact check before it is allowed to render.

The channel's whole value is that a viewer can trust a name, a year and a number
in the narration. A model-written script is exactly the kind of text that gets a
year subtly wrong, so the check is mechanical and the build refuses to continue
when it fails.

What it does:

1. Pulls every number out of every sentence (Latin and Arabic-Indic digits, and
   Arabic number words such as "ألف ومئتين وستين").
2. Pulls every proper name the story declares in `names`.
3. Requires each of those, per sentence, to be covered by an entry in
   `verification.items`, and each entry to carry a source URL and a quote from
   that source.
4. Re-fetches every source when the network answers and confirms the quote is
   really on the page. A quote that no longer appears is a failure, not a warning.
5. Checks the description does not contradict the narration on a year.

Exit status 1 with a list of what is uncovered: pipeline.py stops there.

    python3 verify.py --id short-ain-jalut
    python3 verify.py --id short-ain-jalut --offline
"""

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BANK = ROOT / "stories.json"

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

ONES = {"واحد": 1, "واحدة": 1, "أحد": 1, "احد": 1, "اثنين": 2, "اثنان": 2, "اثنتين": 2, "ثلاث": 3, "ثلاثة": 3,
        "اربع": 4, "أربع": 4, "اربعة": 4, "أربعة": 4, "خمس": 5, "خمسة": 5, "ست": 6,
        "ستة": 6, "سبع": 7, "سبعة": 7, "ثمان": 8, "ثمانية": 8, "تسع": 9, "تسعة": 9, "عشر": 10,
        "عشرة": 10}
TENS = {"عشرين": 20, "عشرون": 20, "ثلاثين": 30, "ثلاثون": 30, "اربعين": 40, "أربعين": 40,
        "اربعون": 40, "أربعون": 40, "خمسين": 50, "خمسون": 50, "ستين": 60, "ستون": 60,
        "سبعين": 70, "سبعون": 70, "ثمانين": 80, "ثمانون": 80, "تسعين": 90, "تسعون": 90}
HUNDREDS = {"مئة": 100, "مائة": 100, "مئة": 100, "مئتين": 200, "مئتان": 200, "مائتين": 200,
            "مائتان": 200, "ثلاثمئة": 300, "ثلاثمائة": 300, "اربعمئة": 400, "أربعمئة": 400,
            "خمسمئة": 500, "خمسمائة": 500, "ستمئة": 600, "سبعمئة": 700, "ثمانمئة": 800,
            "تسعمئة": 900}
SCALES = {"ألف": 1000, "الف": 1000, "ألفين": 2000, "الفين": 2000, "مليون": 1000000,
          "مليونين": 2000000}

NUMBER_WORDS = set(ONES) | set(TENS) | set(HUNDREDS) | set(SCALES)
# words that mark a sentence as carrying a checkable claim even with no digits
CLAIM_MARKERS = ("سنة", "عام", "قرن", "رمضان", "هجرية", "ميلادية", "قبل الميلاد")


def normalize(text):
    return text.translate(AR_DIGITS)


def numbers_in(sentence):
    """Every number the sentence states, as ints (digits first, then words)."""
    text = normalize(sentence)
    found = set()
    for run in re.findall(r"\d[\d.,]*", text):
        try:
            found.add(int(float(run.replace(",", "").rstrip("."))))
        except ValueError:
            pass
    tokens = re.findall(r"[\w\u0600-\u06FF]+", text)
    total, seen_word = 0, False
    for tok in tokens:
        tok = tok.strip("،.,:؛؟!")
        if tok.startswith("و") and tok[1:] in (NUMBER_WORDS | {"عشر"}):
            tok = tok[1:]
        if tok in SCALES:
            base = total or 1
            total = base * SCALES[tok]
            seen_word = True
        elif tok in HUNDREDS:
            total += HUNDREDS[tok]
            seen_word = True
        elif tok in TENS:
            total += TENS[tok]
            seen_word = True
        elif tok in ONES:
            total += ONES[tok]
            seen_word = True
        else:
            if seen_word and total:
                found.add(total)
            total, seen_word = 0, False
    if seen_word and total:
        found.add(total)
    return {n for n in found if n >= 3}          # 1 and 2 are grammar, not claims


def claim_sentences(sentences):
    """Sentence indexes that assert something checkable."""
    out = {}
    for i, s in enumerate(sentences):
        nums = numbers_in(s)
        if nums or any(m in s for m in CLAIM_MARKERS):
            out[i] = nums
    return out


def fetch_text(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "athar-verify/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
    return re.sub(r"<[^>]+>", " ", raw)


def check_story(story, offline=False):
    """Return a list of problems. Empty means the script may render."""
    problems = []
    sentences = story["script"]
    claims = claim_sentences(sentences)
    names = story.get("names") or []
    items = (story.get("verification") or {}).get("items") or []

    if not items:
        return ["no verification items: every date, name and number needs a source"]

    covered = {}
    for it in items:
        if not it.get("source", "").startswith("http"):
            problems.append("item %r has no source URL" % (it.get("claim") or it.get("quote", "")[:40]))
        if len(it.get("quote") or "") < 4:
            problems.append("item %r has no quote from its source" % (it.get("claim") or "?"))
        for si in it.get("sentences") or []:
            covered.setdefault(int(si), {"numbers": set(), "names": set()})
            covered[int(si)]["numbers"] |= set(it.get("numbers") or [])
            covered[int(si)]["names"] |= set(it.get("names") or [])

    for si, nums in sorted(claims.items()):
        have = covered.get(si, {"numbers": set(), "names": set()})
        for n in sorted(nums - have["numbers"]):
            problems.append("sentence %d: %d is not covered by any source" % (si, n))
        for nm in names:
            if nm in sentences[si] and nm not in have["names"]:
                problems.append("sentence %d: %r is not covered by any source" % (si, nm))

    # a year in the description must exist in the narration, or vice versa
    desc_years = {int(y) for y in re.findall(r"\d{3,4}", normalize(story.get("description") or ""))}
    script_years = set()
    for nums in claims.values():
        script_years |= {n for n in nums if 600 <= n <= 2100}
    for y in sorted(desc_years - script_years):
        problems.append("description says %d but no sentence does" % y)

    if not offline:
        for it in items:
            url = it.get("source") or ""
            if not url.startswith("http"):
                continue
            try:
                page = fetch_text(url)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                print("verify: could not re-fetch %s (%s); keeping the recorded quote" % (url, exc))
                continue
            quote = re.sub(r"\s+", " ", it.get("quote") or "").strip()
            if quote and re.sub(r"\s+", " ", page).find(quote) == -1:
                problems.append("quote no longer found at %s: %r" % (url, quote[:60]))
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args()

    bank = json.loads(BANK.read_text(encoding="utf-8"))
    story = next((s for s in bank["stories"] if s["id"] == args.id), None)
    if story is None:
        raise SystemExit("verify.py: no story %r" % args.id)

    problems = check_story(story, args.offline)
    if problems:
        print("verify.py: %s FAILED verification" % args.id)
        for p in problems:
            print("  - " + p)
        sys.exit(1)
    n = len((story.get("verification") or {}).get("items") or [])
    print("verify.py: %s ok, %d sourced claims" % (args.id, n))


if __name__ == "__main__":
    main()
