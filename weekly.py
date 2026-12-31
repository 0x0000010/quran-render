"""Builds the payload for the weekly long compilation.

The daily Shorts come from n8n. The compilation is one full surah a week, and
it is driven from here so it keeps running even if the n8n workflow is paused.
The surah rotates by ISO week through the same twelve surahs the daily list uses.
"""

import datetime
import json
import urllib.request

SURAHS = [36, 55, 67, 50, 19, 20, 29, 32, 44, 68, 78, 83]

# reciter.json is the single switch for the recitation the compilation uses.
with open("reciter.json", encoding="utf-8") as _f:
    RECITER = json.load(_f)
EDITION = RECITER["edition"]


def editions(surah):
    url = "https://api.alquran.cloud/v1/surah/%d/editions/%s,en.sahih" % (surah, EDITION)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.load(r)["data"]
    ar, en = data[0]["ayahs"], data[1]["ayahs"]
    return [{"audio": a["audio"], "arabic": a["text"], "english": e["text"]}
            for a, e in zip(ar, en)]


def main():
    week = datetime.date.today().isocalendar()[1]
    surah = SURAHS[week % len(SURAHS)]
    payload = {
        "mode": "compilation",
        "brand": "AHMED QURAN",
        "surah": surah,
        "background": "assets/bg-ocean-wide.mp4",
        "credit": "Wikimedia Commons",
        "reciter": EDITION,
        "reciter_name": RECITER.get("name", ""),
        "audio_source": RECITER.get("source", ""),
        "segments": editions(surah),
    }
    print(json.dumps(payload, ensure_ascii=False))


main()
