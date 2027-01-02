"""Story mode: one narrated history video, vertical Short or 16:9 documentary.

Input: PAYLOAD env var (JSON) with
  format      "short" (1080x1920, 45-60s) or "long" (1920x1080, 8-15 min)
  title       video title (also what upload.py publishes)
  card_title  what the opening title card shows (defaults to title)
  kicker      small label above the card, e.g. "التاريخ الإسلامي"
  brand       the small standing mark at the bottom of the frame
  description video description (upload.py appends credits and the disclosure)
  tags        comma separated tags (upload.py)
  hashtags    list of hashtags for the end of the description
  script      Arabic narration, either a string or a list of sentences
  scenes      list of scene sources, one per cut. Each entry is one of:
                "https://..."            image or video URL, downloaded as-is
                "/path/to/pic.jpg"      a local image or video file
                "egyptian pharaoh"      a search phrase, resolved to a public-domain image
                ["pharaoh", "egypt"]    alternative phrases, tried in order
                {"terms": [...], "min_side": 1200}
  scene_terms same as scenes, when scenes is absent
  topic       a single search phrase used for every scene, with scene_count
  scene_count how many scenes to resolve when only topic is given

Scene images are resolved from keyless, license-clean sources (see the scene
sources section): the Cleveland Museum of Art Open Access API (CC0) first, the
Library of Congress Prints and Photographs API (no known restrictions) second.
Pictures are cached under scene_cache/ and their credits are written to
CREDITS.txt and credits.json.

Output: video.mp4 at the repo root, 30fps h264 with narration-only audio,
word-timed burned-in Arabic captions, a title card and a brand mark, plus
thumbnail.jpg and video_meta.json.
"""

import asyncio
import hashlib
import json
import shutil
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

FPS = 30
VOICE = os.environ.get("STORY_VOICE", "ar-EG-ShakirNeural")   # STORY_VOICE overrides without a code change
RATE = os.environ.get("STORY_RATE", "+8%")


def fail(msg):
    raise SystemExit("story.py: " + msg)


def note(msg):
    print("story.py: " + msg, flush=True)


def run(*args):
    subprocess.run(args, check=True, stdin=subprocess.DEVNULL)


def duration(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]
    ).decode().strip()
    return float(out)


def probe_streams(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", path]
    ).decode()
    return [s.strip().strip(",") for s in out.splitlines() if s.strip().strip(",")]

# ---------------------------------------------------------------- http

# Both scene sources are keyless public APIs and ask only for light, identified
# use. Keep one request at a time, pause between calls, and cache what we fetch
# so a re-render does not touch them at all.
HTTP_UA = "quran-render/1.0 (+https://github.com/0x0000010/quran-render)"
HTTP_TIMEOUT = 120
SEARCH_PAUSE = 1.0        # seconds between API calls to one source
SCENE_MIN_SIDE = 900      # px; the frame is 1080x1920, so a smaller source goes soft
CACHE_DIR = "scene_cache"


def http_get(url, tries=3, accept=None):
    """GET bytes with an identifying UA, retrying 429 and 5xx with backoff."""
    headers = {"User-Agent": HTTP_UA}
    if accept:
        headers["Accept"] = accept
    last = None
    for attempt in range(1, tries + 1):
        wait = 4 * attempt
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (408, 429, 500, 502, 503, 504):
                raise
            wait = float(e.headers.get("Retry-After") or 0) or wait
        except (urllib.error.URLError, OSError) as e:
            last = e
        if attempt < tries:
            note("retrying in %.0fs after %s" % (wait, last))
            time.sleep(wait)
    raise RuntimeError("GET failed after %d tries: %s (%s)" % (tries, url, last))


def http_json(url):
    return json.loads(http_get(url, accept="application/json").decode("utf-8"))


def fetch(url, path):
    body = http_get(url)
    if not body:
        fail("downloaded an empty file from %s" % url)
    with open(path, "wb") as f:
        f.write(body)
    return path


def strip_ext(url):
    return re.sub(r"[?#].*$", "", url).lower()


def scene_kind(url):
    """'image', 'video', or None when the extension does not say."""
    base = strip_ext(url)
    if base.endswith(IMAGE_EXT):
        return "image"
    if base.endswith(VIDEO_EXT):
        return "video"
    return None


def image_size(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path]).decode().strip()
    w, h = out.split("x")[:2]
    return int(w), int(h)


def cached_path(url):
    os.makedirs(CACHE_DIR, exist_ok=True)
    ext = os.path.splitext(strip_ext(url))[1] or ".img"
    return os.path.join(CACHE_DIR, hashlib.sha1(url.encode("utf-8")).hexdigest()[:16] + ext)


def download_asset(url, min_side=SCENE_MIN_SIDE):
    """Download an image once, then reuse the cached copy. Returns (path, size)."""
    path = cached_path(url)
    if not os.path.exists(path) or os.path.getsize(path) < 1024:
        body = http_get(url)
        if len(body) < 1024:
            raise RuntimeError("only %d bytes from %s" % (len(body), url))
        with open(path, "wb") as f:
            f.write(body)
    try:
        size = image_size(path)
    except (subprocess.CalledProcessError, ValueError, OSError):
        if os.path.exists(path):
            os.remove(path)
        raise RuntimeError("not a decodable image: %s" % url)
    if max(size) < min_side:
        os.remove(path)
        raise RuntimeError("only %dx%d, under the %dpx minimum: %s"
                           % (size[0], size[1], min_side, url))
    if max(size) / float(min(size)) > MAX_ASPECT:
        os.remove(path)
        raise RuntimeError("aspect %dx%d is too extreme to crop to 9:16: %s"
                           % (size[0], size[1], url))
    return path, size


# ---------------------------------------------------------------- scene sources
#
# Wikimedia upload.wikimedia.org is unusable from here (403 to every full-size and
# thumbnail URL), the Met API answers 410, and Openverse answers 429. These two
# keyless APIs do work, and both serve only content we are free to reuse:
#   cma  Cleveland Museum of Art Open Access, filtered to share_license_status CC0
#        (public domain dedication, no attribution required, 3400px derivatives)
#   loc  Library of Congress Prints and Photographs, filtered to records whose
#        rights say "no known restrictions on publication" or "public domain"
# Each candidate carries its credit line so the render can write them down.

CMA_API = "https://openaccess-api.clevelandart.org/api/artworks/"
LOC_API = "https://www.loc.gov/photos/"

PREFERRED_TYPES = {"painting", "print", "manuscript", "photograph", "drawing",
                   "book", "miniature", "drawing and watercolor"}
OBJECT_TYPES = {"vessels", "vessel", "ceramic", "textile", "tools and equipment",
                "funerary equipment", "jewelry", "metalwork", "miscellaneous",
                "embroidery", "lace", "bound volume", "costume and accessories",
                "architectural fragment", "arms and armor"}
MAX_ASPECT = 3.2          # reject strips and panoramas: the frame crops hard


def cma_creator(record):
    for c in record.get("creators") or []:
        if c.get("description"):
            return c["description"].strip()
    return ""


def cma_candidates(term, limit=10):
    query = urllib.parse.urlencode({"q": term, "has_image": 1, "cc0": 1, "limit": limit})
    data = http_json(CMA_API + "?" + query)
    time.sleep(SEARCH_PAUSE)
    out = []
    for a in data.get("data") or []:
        if (a.get("share_license_status") or "") != "CC0":
            continue
        images = a.get("images") or {}
        pick = images.get("print") or images.get("web") or {}
        url = pick.get("url")
        if not url:
            continue
        out.append({
            "provider": "cma",
            "id": "cma:%s" % a.get("id"),
            "title": (a.get("title") or "").strip(),
            "kind": (a.get("type") or "").strip(),
            "artist": cma_creator(a),
            "date": (a.get("creation_date") or "").strip(),
            "url": url,
            "page": a.get("url") or "",
            "license": "CC0 1.0 public domain dedication",
            "credit": "Cleveland Museum of Art Open Access",
            "width": int(pick.get("width") or 0),
            "height": int(pick.get("height") or 0),
        })
    return out


def cma_by_id(cid, dept=None):
    """One specific Cleveland object, for scenes where the picture has to match
    the period rather than whatever a keyword search returns first.

    `dept` is a guard, not decoration: it refuses an object from another
    collection, so an Islamic-history scene can never quietly end up showing a
    pre-Columbian figurine because the title said "warrior".
    """
    data = http_json(CMA_API.rstrip("/") + "/" + str(cid))
    time.sleep(SEARCH_PAUSE)
    a = data.get("data") or {}
    if (a.get("share_license_status") or "") != "CC0":
        raise RuntimeError("cma %s is %s, not CC0" % (cid, a.get("share_license_status")))
    got_dept = (a.get("department") or "")
    if dept and dept.lower() not in got_dept.lower():
        raise RuntimeError("cma %s is from %r, not %r" % (cid, got_dept, dept))
    images = a.get("images") or {}
    pick = images.get("print") or images.get("web") or {}
    url = pick.get("url")
    if not url:
        raise RuntimeError("cma %s has no image" % cid)
    return {
        "provider": "cma",
        "id": "cma:%s" % a.get("id"),
        "title": (a.get("title") or "").strip(),
        "kind": (a.get("type") or "").strip(),
        "artist": cma_creator(a),
        "date": (a.get("creation_date") or "").strip(),
        "url": url,
        "page": a.get("url") or "",
        "license": "CC0 1.0 public domain dedication",
        "credit": "Cleveland Museum of Art Open Access",
        "width": int(pick.get("width") or 0),
        "height": int(pick.get("height") or 0),
    }


def loc_image(record):
    """The largest derivative LOC lists for a record, without its #h=&w= suffix."""
    urls = [str(u).split("#")[0] for u in (record.get("image_url") or [])]
    for suffix in ("v.jpg", "r.jpg", "t.gif"):
        for u in urls:
            if u.lower().endswith(suffix):
                return u
    return urls[-1] if urls else ""


def loc_candidates(term, limit=10):
    query = urllib.parse.urlencode({"q": term, "fo": "json", "c": limit})
    data = http_json(LOC_API + "?" + query)
    time.sleep(SEARCH_PAUSE)
    out = []
    for r in data.get("results") or []:
        if r.get("access_restricted"):
            continue
        url = loc_image(r)
        if not url:
            continue
        item = r.get("item") or {}
        formats = r.get("original_format") or []
        out.append({
            "provider": "loc",
            "id": "loc:%s" % (r.get("id") or url),
            "title": (r.get("title") or "").strip(),
            "kind": (formats[0] if formats else "").lower(),
            "artist": ", ".join(item.get("contributors") or [])[:120],
            "date": (r.get("date") or "").strip(),
            "url": url,
            "page": (r.get("id") or "").strip(),
            "license": "Library of Congress: no known restrictions on publication",
            "credit": "Library of Congress, Prints and Photographs Division",
            "width": 0,
            "height": 0,
            # what the record is actually about, for the relevance check
            "subjects": " ".join(str(x) for x in (r.get("subject") or [])).lower(),
            "collection": " ".join(str(x) for x in (r.get("partof") or [])).lower(),
            # rights are confirmed per item before use, see candidate_ok
            "rights": (item.get("rights_advisory") or item.get("rights_information")
                       or r.get("rights_advisory") or ""),
            "item": (r.get("id") or ""),
        })
    return out


SEARCH_SOURCES = (cma_candidates, loc_candidates)

LOC_RIGHTS_CACHE = {}
RIGHTS_OK = re.compile(r"no known restrictions|public domain", re.I)


def loc_item_rights(item_url):
    """The item record's own rights line, fetched once per item."""
    if item_url in LOC_RIGHTS_CACHE:
        return LOC_RIGHTS_CACHE[item_url]
    rights = ""
    try:
        data = http_json(item_url.rstrip("/") + "?fo=json")
        time.sleep(SEARCH_PAUSE)
        item = data.get("item") or {}
        rights = item.get("rights_advisory") or item.get("rights_information") or ""
    except Exception as e:
        note("could not read rights for %s: %s" % (item_url, e))
    LOC_RIGHTS_CACHE[item_url] = rights
    return rights


def candidate_ok(c):
    """Only reuse what the source itself clears: CC0, or no known restrictions."""
    if c["provider"] == "cma":
        return True                     # the search was already filtered to CC0
    if c["provider"] == "loc":
        rights = c.get("rights") or loc_item_rights(c.get("item") or "")
        c["rights"] = rights
        return bool(rights and RIGHTS_OK.search(rights))
    return True


def word_hit(word, text):
    """Loose word match, so egypt hits egyptian and bedouin hits bedouins."""
    if word in text:
        return True
    return len(word) >= 5 and word[:5] in text


def rank_candidates(cands, term):
    """Rank a pool from every source together.

    A record is judged on its title and, where the source gives them, on the
    subjects its curators assigned: a Library of Congress photo titled "The
    Egyptian temple" is a cave in Kentucky, and only the subjects say so.
    """
    words = [w for w in re.findall(r"\w+", term.lower()) if len(w) > 2]
    total = max(1, len(cands))
    scored = []
    for i, c in enumerate(cands):
        title = (c["title"] or "").lower()
        subject = ((c.get("subjects") or "") + " " + (c.get("collection") or "")).strip()
        title_hits = sum(1 for w in words if word_hit(w, title))
        subject_hits = sum(1 for w in words if word_hit(w, subject)) if subject else 0
        if subject and not subject_hits and not title_hits:
            continue                    # nothing in the record is about what we asked for
        if subject and not subject_hits and c["provider"] == "loc":
            continue                    # the title promises it, the record does not
        matched = max(title_hits, subject_hits)
        kind = (c["kind"] or "").lower()
        s = 1.0 * (1.0 - i / float(total))          # the source's own relevance order
        s += 1.5 * matched / max(1, len(words))
        if title_hits and subject_hits:
            s += 0.5
        if kind in PREFERRED_TYPES:
            s += 1.0
        if kind in OBJECT_TYPES:
            s -= 0.5
        if max(c["width"], c["height"]) >= 1500:
            s += 0.5
        scored.append((s, c))
    scored.sort(key=lambda t: t[0], reverse=True)
    return [c for _, c in scored]


def title_key(c):
    return re.sub(r"[^\w ]", "", (c["title"] or "").lower())


def search_scene(terms, used, used_titles, idx, min_side):
    """Resolve one scene: pool every source for a phrase, then take the best image.

    Phrases are tried in the order the payload lists them, so a caller can put the
    most specific one first and let the resolver fall back.
    """
    problems = []
    for term in terms:
        pool = []
        for source in SEARCH_SOURCES:
            try:
                pool.extend(source(term))
            except Exception as e:
                problems.append("%s/%r: %s" % (source.__name__, term, e))
                note("scene %d: %s search for %r failed: %s" % (idx + 1, source.__name__, term, e))
        for c in rank_candidates(pool, term):
            if c["id"] in used or title_key(c) in used_titles:
                continue
            if not candidate_ok(c):
                problems.append("%s: rights not clear (%s)" % (c["id"], (c.get("rights") or "")[:60]))
                continue
            try:
                path, size = download_asset(c["url"], min_side)
            except Exception as e:
                problems.append("%s: %s" % (c["id"], e))
                continue
            used.add(c["id"])
            used_titles.add(title_key(c))
            c["width"], c["height"] = size
            note("scene %d: %s (%s, %s) %dx%d" % (idx + 1, c["title"], c["provider"],
                                                   c["license"], size[0], size[1]))
            return path, c
    fail("no usable image for scene %d from terms %r; tried: %s"
         % (idx + 1, terms, "; ".join(problems[-6:]) or "nothing"))


def scene_specs(data):
    """Normalize scenes / scene_terms / topic into one spec per scene."""
    raw = data.get("scenes") or data.get("scene_terms")
    if raw is None and data.get("topic"):
        count = int(data.get("scene_count") or 0)
        if count < 1:
            fail("a topic needs scene_count (how many scenes to fill)")
        raw = [data["topic"]] * count
    if not isinstance(raw, list) or not raw:
        fail("scenes must be a non-empty list of URLs, files or search phrases")
    specs = [s for s in raw if (s if isinstance(s, (dict, list)) else str(s).strip())]
    if not specs:
        fail("scenes list has no usable entries")
    return specs


def resolve_scenes(data):
    """Turn every scene spec into a local file: [{path, kind, credit}]"""
    used, used_titles, assets = set(), set(), []
    for idx, spec in enumerate(scene_specs(data)):
        min_side = SCENE_MIN_SIDE
        if isinstance(spec, dict):
            min_side = int(spec.get("min_side") or SCENE_MIN_SIDE)
            cid = spec.get("cma") or spec.get("cma_id")
            crop = spec.get("crop")
            if cid:
                try:
                    c = cma_by_id(cid, spec.get("dept"))
                    # An object may come back later in the episode with a
                    # different crop, which is better than a search result that
                    # lands on a page of manuscript text. The spec has to ask.
                    if c["id"] in used and not spec.get("reuse"):
                        raise RuntimeError("already used")
                    path, size = download_asset(c["url"], min_side)
                    used.add(c["id"])
                    used_titles.add(title_key(c))
                    c["width"], c["height"] = size
                    note("scene %d: %s (%s, %s) %dx%d" % (idx + 1, c["title"], c["provider"],
                                                          c["license"], size[0], size[1]))
                    assets.append({"path": path, "kind": "image", "credit": c, "crop": crop})
                    continue
                except Exception as e:
                    note("scene %d: curated cma %s unavailable (%s); falling back to search"
                         % (idx + 1, cid, e))
            terms = spec.get("terms") or spec.get("query") or spec.get("q") or []
            if isinstance(terms, str):
                terms = [terms]
            terms = [str(t).strip() for t in terms if str(t).strip()]
            if not terms:
                fail("scene %d is a dict with no terms" % (idx + 1))
            path, credit = search_scene(terms, used, used_titles, idx, min_side)
            assets.append({"path": path, "kind": "image", "credit": credit})
            continue

        if isinstance(spec, list):
            terms = [str(t).strip() for t in spec if str(t).strip()]
            if not terms:
                fail("scene %d is an empty list of terms" % (idx + 1))
            path, credit = search_scene(terms, used, used_titles, idx, min_side)
            assets.append({"path": path, "kind": "image", "credit": credit})
            continue

        text = str(spec).strip()
        if re.match(r"^https?://", text, re.I):
            kind = scene_kind(text)
            if kind == "video":
                path = fetch(text, "scene%d%s" % (idx, os.path.splitext(strip_ext(text))[1] or ".mp4"))
                size = None
            else:
                path, size = download_asset(text, min_side)
                kind = "image"
            note("scene %d: %s" % (idx + 1, text))
            assets.append({"path": path, "kind": kind, "credit": {
                "provider": "url", "title": text, "artist": "", "date": "",
                "url": text, "page": text, "license": "supplied in the payload, licence unchecked",
                "credit": "payload URL", "width": (size or (0, 0))[0], "height": (size or (0, 0))[1]}})
        elif os.path.exists(text):
            kind = scene_kind(text) or "image"
            note("scene %d: local file %s" % (idx + 1, text))
            assets.append({"path": text, "kind": kind, "credit": {
                "provider": "file", "title": os.path.basename(text), "artist": "", "date": "",
                "url": text, "page": text, "license": "supplied in the payload, licence unchecked",
                "credit": "local file", "width": 0, "height": 0}})
        else:
            path, credit = search_scene([text], used, used_titles, idx, min_side)
            assets.append({"path": path, "kind": "image", "credit": credit})
    return assets


def write_credits(assets):
    lines = []
    for i, a in enumerate(assets, 1):
        c = a["credit"]
        bits = [x for x in (c.get("artist"), c.get("date")) if x]
        lines.append("%d. %s%s. %s. %s. %s" % (
            i, c.get("title") or c.get("path") or "scene %d" % i,
            (" - " + ", ".join(bits)) if bits else "",
            c.get("license") or "", c.get("credit") or "", c.get("page") or ""))
    with open("CREDITS.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    with open("credits.json", "w", encoding="utf-8") as f:
        json.dump([a["credit"] for a in assets], f, ensure_ascii=False, indent=2)
    note("scene credits: %d written to CREDITS.txt" % len(lines))


# ---------------------------------------------------------------- payload
#
# The canvas comes from the payload: "short" is the 9:16 daily Short, "long" is
# the 16:9 documentary. Everything below reads CV instead of module constants so
# one renderer serves both without a second copy of the scene logic.

CANVASES = {
    "short": {
        "w": 1080, "h": 1920,
        "caption_y": 1272, "caption_fs": 78, "caption_words": 4, "caption_chars": 27,
        "caption_max_chars": 34,
        "title_y": 556, "title_fs": 132, "title_max_w": 940,
        "kicker_y": 400, "kicker_fs": 62,
        "brand_y": 1808, "brand_fs": 40,
        "dark": 0.36, "zoom": 0.0011,
        "band_y": 336, "band_h": 330,
    },
    "long": {
        "w": 1920, "h": 1080,
        "caption_y": 946, "caption_fs": 56, "caption_words": 7, "caption_chars": 46,
        "caption_max_chars": 58,
        "title_y": 330, "title_fs": 92, "title_max_w": 1560,
        "kicker_y": 196, "kicker_fs": 46,
        "brand_y": 1032, "brand_fs": 34,
        "dark": 0.46, "zoom": 0.0008,
        "band_y": 118, "band_h": 330,
    },
}

CV = dict(CANVASES["short"])
FORMAT = "short"


def set_canvas(fmt):
    global CV, FORMAT
    if fmt not in CANVASES:
        fail("format must be one of %s, got %r" % (", ".join(CANVASES), fmt))
    FORMAT = fmt
    CV = dict(CANVASES[fmt])


def load_payload():
    raw = os.environ.get("PAYLOAD")
    if not raw:
        fail("PAYLOAD env var is empty; a render needs the JSON payload")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        fail("PAYLOAD is not valid JSON: %s" % e)

    set_canvas(data.get("format") or "short")

    title = (data.get("title") or "").strip()
    if not title:
        fail("payload has no title")

    for field in ("description", "tags"):
        if not (data.get(field) or "").strip():
            note("WARNING: payload has no %s; upload.py will publish without it" % field)

    script = data.get("script")
    if isinstance(script, str):
        sentences = split_sentences(script)
    elif isinstance(script, list):
        sentences = [str(s).strip() for s in script if str(s).strip()]
    else:
        fail("script must be a string or a list of sentences, got %s" % type(script).__name__)
    if not sentences:
        fail("script is empty; nothing to narrate")

    specs = scene_specs(data)
    if len(specs) > len(sentences):
        note("WARNING: %d scenes for %d sentences; scene cuts will not all land on a sentence"
             % (len(specs), len(sentences)))

    data["title"] = title
    data["sentences"] = sentences
    data["scenes"] = specs
    return data


SENT_SPLIT = re.compile(r"[.؟!?\n]+")


def split_sentences(text):
    parts = [p.strip() for p in SENT_SPLIT.split(text)]
    return [p for p in parts if p]


# ---------------------------------------------------------------- narration

FALLBACK_VOICES = ("ar-EG-ShakirNeural", "ar-EG-SalmaNeural")


def speak(text, audio_path, voice):
    """One edge-tts request: write the mp3, return its word boundaries."""
    try:
        import edge_tts
    except ImportError:
        fail("edge-tts is not installed (pip install edge-tts)")

    async def go():
        comm = edge_tts.Communicate(text, voice, rate=RATE, boundary="WordBoundary")
        words = []
        with open(audio_path, "wb") as f:
            async for chunk in comm.stream():
                if chunk["type"] == "audio":
                    f.write(chunk["data"])
                elif chunk["type"] == "WordBoundary":
                    start = chunk["offset"] / 1e7
                    end = (chunk["offset"] + chunk["duration"]) / 1e7
                    words.append((start, end, chunk["text"]))
        return words

    words = asyncio.run(go())
    if not os.path.exists(audio_path) or os.path.getsize(audio_path) == 0:
        raise RuntimeError("no audio for %r" % text[:40])
    if not words:
        raise RuntimeError("no word boundaries for %r" % text[:40])
    return words


# The speech service drops connections in bursts, so a sentence gets several
# tries on each voice with a widening pause. Patience here is cheap: a retry
# costs a minute, a video with a silent sentence costs the channel's credibility.
TTS_ATTEMPTS = int(os.environ.get("STORY_TTS_ATTEMPTS", "5"))
TTS_BACKOFF = (5, 12, 25, 40, 60)


def synth_sentence(text, path, idx):
    """Narrate one sentence, trying the primary voice, then the second, then again."""
    voices = [VOICE] + [v for v in FALLBACK_VOICES if v != VOICE]
    last = None
    for voice in voices:
        for attempt in range(1, TTS_ATTEMPTS + 1):
            try:
                return speak(text, path, voice)
            except Exception as e:      # the service drops connections under load
                last = e
                wait = TTS_BACKOFF[min(attempt - 1, len(TTS_BACKOFF) - 1)]
                note("sentence %d on %s, attempt %d/%d failed: %s (waiting %ds)"
                     % (idx + 1, voice, attempt, TTS_ATTEMPTS, e, wait))
                time.sleep(wait)
    # Leave nothing behind that a later run could mistake for a finished clip.
    for stale in (path, "s%d.json" % idx):
        try:
            os.remove(stale)
        except OSError:
            pass
    fail("narration failed on sentence %d after %d attempts on %d voices: %s "
         "- refusing to build a video with a silent sentence"
         % (idx + 1, TTS_ATTEMPTS, len(voices), last))


def synthesize(sentences, audio_path):
    """Narrate sentence by sentence, join the clips, and return (words, starts).

    One request per sentence is far more reliable than one long request, and it
    hands back exact sentence starts, which is what the scene cuts and the
    opening title card are timed against.
    """
    gap = 0.34 if FORMAT == "long" else 0.16
    if not os.path.exists("silence.mp3"):
        run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
            "anullsrc=r=24000:cl=mono", "-t", "%.2f" % gap, "-q:a", "9", "silence.mp3")

    words, starts, clips, offset = [], [], [], 0.0
    for i, s in enumerate(sentences):
        path = "s%d.mp3" % i
        side = "s%d.json" % i
        ws = None
        if os.path.exists(path) and os.path.exists(side) and os.path.getsize(path) > 1000:
            try:
                with open(side, encoding="utf-8") as f:
                    cached = json.load(f)
                # A cached clip is only good if it still has sound in it: an
                # interrupted run can leave a zero-length file behind.
                if cached.get("text") == s and cached.get("words") and duration(path) > 0.2:
                    ws = [tuple(w) for w in cached["words"]]
                    note("sentence %d/%d: reusing clip" % (i + 1, len(sentences)))
            except (ValueError, KeyError, OSError):
                ws = None
        if ws is None:
            ws = synth_sentence(s, path, i)
            if not ws or duration(path) < 0.2:
                fail("sentence %d came back with no usable audio; refusing to build "
                     "a video with a silent sentence" % (i + 1))
            with open(side, "w", encoding="utf-8") as f:
                json.dump({"text": s, "words": ws}, f)
        d = duration(path)
        starts.append(offset)
        for (a, b, w) in ws:
            words.append((a + offset, b + offset, w))
        clips.append(path)
        offset += d + gap
        note("sentence %d/%d: %.2fs" % (i + 1, len(sentences), d))

    with open("alist.txt", "w") as f:
        for i, c in enumerate(clips):
            f.write("file '%s'\n" % os.path.abspath(c))
            if i + 1 < len(clips):
                f.write("file '%s'\n" % os.path.abspath("silence.mp3"))
    run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "alist.txt",
        "-c:a", "libmp3lame", "-ar", "24000", "-ac", "1", "-q:a", "3", audio_path)
    total = duration(audio_path)
    if abs(total - (offset - gap)) > 1.5:
        note("WARNING: joined narration is %.2fs, sentences summed to %.2fs" % (total, offset - gap))
    return words, starts


# ---------------------------------------------------------------- text utils

DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")


def norm(word):
    w = unicodedata.normalize("NFKC", word)
    w = DIACRITICS.sub("", w)
    w = w.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ى", "ي")
    w = re.sub(r"[^\w\u0600-\u06FF]", "", w)
    return w.strip()


def ass_clean(text):
    return " ".join(text.replace("{", "(").replace("}", ")").replace("\\", " ").split())


def ass_time(sec):
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return "%d:%02d:%05.2f" % (h, m, s)


# ---------------------------------------------------------------- captions

def sentence_index(t, starts):
    """How many sentence starts are at or before time t."""
    return sum(1 for x in starts if t + 0.02 >= x)


def chunk_words(words, starts=None):
    """Group word boundaries into short caption chunks, never across a sentence end."""
    max_words, max_chars = CV["caption_words"], CV["caption_chars"]
    chunks, cur, cur_sent = [], [], None
    for w in words:
        sent = sentence_index(w[0], starts) if starts else 0
        if cur and sent != cur_sent:
            chunks.append(cur)
            cur = []
        cur.append(w)
        cur_sent = sent
        chars = len(" ".join(x[2] for x in cur))
        ends_sentence = bool(re.search(r"[.\u061f!?,]\s*$", w[2]))
        if len(cur) >= max_words or chars >= max_chars or (len(cur) >= 2 and ends_sentence):
            chunks.append(cur)
            cur = []
    if cur:
        if chunks and len(cur) == 1 and len(" ".join(x[2] for x in chunks[-1])) < max_chars:
            chunks[-1].extend(cur)
        else:
            chunks.append(cur)
    return split_at_sentences(fix_boundaries(chunks), starts)


def split_at_sentences(chunks, starts):
    """A caption never straddles two sentences.

    fix_boundaries pulls a chunk that opens on a binding word ("كان", "و", "من")
    back into the chunk before it, which is right inside a sentence and wrong
    across one: it glued the last words of one sentence onto the first words of
    the next.
    """
    if not starts:
        return chunks
    out = []
    for ch in chunks:
        cur = []
        for w in ch:
            if cur and sentence_index(w[0], starts) != sentence_index(cur[-1][0], starts):
                out.append(cur)
                cur = []
            cur.append(w)
        if cur:
            out.append(cur)
    return out


# Words that must not start a caption: they bind to the word before them, so a
# break in front of them reads as a broken phrase (e.g. "ما رجعش", "وسبع تاشر").
BINDING_PREFIX = {
    "ما", "لا", "لم", "لن", "إن", "ان", "أن", "قد", "لقد", "كان", "كانت", "و", "ف",
    "ثم", "لكن", "بل", "من", "في", "على", "إلى", "الى", "عن", "مع", "ولا", "اللي",
}


def fix_boundaries(chunks):
    """Pull a caption that starts with a binding particle back into the one before it."""
    hard = CV["caption_max_chars"]
    out = []
    for ch in chunks:
        if out and ch and ch[0][2].strip("،,.؟!") in BINDING_PREFIX:
            merged = out[-1] + ch
            if len(" ".join(x[2] for x in merged)) <= hard:
                out[-1] = merged
                continue
            if len(out[-1]) > 1:
                out[-1], ch = out[-1][:-1], [out[-1][-1]] + ch
        out.append(ch)
    return out


def ass_header():
    w, h = CV["w"], CV["h"]
    return """[Script Info]
ScriptType: v4.00+
PlayResX: %d
PlayResY: %d
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: CAP,Tajawal,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,7,2,5,60,60,0,-1
Style: TITLE,Amiri,%d,&H00FFFFFF,&H00FFFFFF,&H00202020,&H00202020,0,0,0,0,100,100,1,0,1,4,3,5,60,60,0,-1
Style: KICK,Amiri,%d,&H0050C8E0,&H00FFFFFF,&H00202020,&H00202020,0,0,0,0,100,100,2,0,1,2,1,5,60,60,0,-1
Style: BRAND,Tajawal,%d,&H55FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,1,0,1,1,1,5,0,0,0,-1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
""" % (w, h, CV["caption_fs"], CV["title_fs"], CV["kicker_fs"], CV["brand_fs"])


def write_captions(path, words, total, starts=None, data=None):
    """Captions, plus the opening title card and the standing brand line."""
    chunks = chunk_words(words, starts)
    shown = []
    for ch in chunks:
        text = ass_clean(" ".join(x[2] for x in ch))
        if not text:
            continue
        start = max(0.0, min(ch[0][0] - 0.06, total))
        end = max(start + 0.25, min(ch[-1][1] + 0.10, total))
        shown.append([start, end, text])

    for i in range(len(shown) - 1):
        if shown[i][1] > shown[i + 1][0]:
            shown[i][1] = shown[i + 1][0]
    if shown:
        shown[-1][1] = total

    if not shown:
        fail("no caption lines were produced from the word boundaries")

    data = data or {}
    title = ass_clean(data.get("card_title") or data.get("title") or "")
    kicker = ass_clean(data.get("kicker") or "")
    brand = ass_clean(data.get("brand") or "")
    title_hold = float(data.get("title_seconds") or (3.2 if FORMAT == "short" else 5.0))

    with open(path, "w", encoding="utf-8") as f:
        f.write(ass_header())
        if title:
            end = min(title_hold, max(1.5, total * 0.35))
            f.write("Dialogue: 1,%s,%s,TITLE,,0,0,0,,{\\an5\\pos(%d,%d)\\fs%d\\fad(260,420)}%s\n"
                    % (ass_time(0), ass_time(end), CV["w"] // 2, CV["title_y"],
                       CV["title_fs"], title))
        if kicker:
            end = min(title_hold, max(1.5, total * 0.35))
            f.write("Dialogue: 1,%s,%s,KICK,,0,0,0,,{\\an5\\pos(%d,%d)\\fs%d\\fad(260,420)}%s\n"
                    % (ass_time(0), ass_time(end), CV["w"] // 2, CV["kicker_y"],
                       CV["kicker_fs"], kicker))
        for start, end, text in shown:
            f.write("Dialogue: 0,%s,%s,CAP,,0,0,0,,{\\an5\\pos(%d,%d)\\fs%d}%s\n"
                    % (ass_time(start), ass_time(end), CV["w"] // 2, CV["caption_y"],
                       CV["caption_fs"], text))
        if brand:
            f.write("Dialogue: 0,%s,%s,BRAND,,0,0,0,,{\\an5\\pos(%d,%d)\\fs%d}%s\n"
                    % (ass_time(0), ass_time(total), CV["w"] // 2, CV["brand_y"],
                       CV["brand_fs"], brand))
    note("captions: %d chunks from %d word boundaries" % (len(shown), len(words)))


# ---------------------------------------------------------------- scene timing

def sentence_starts(sentences, words, total):
    """Start time of each sentence, from the word boundaries when they line up."""
    script_words = [norm(w) for s in sentences for w in s.split()]
    script_words = [w for w in script_words if w]
    bounds = [(norm(w[2]), w[0]) for w in words]
    bounds = [b for b in bounds if b[0]]

    if len(script_words) == len(bounds) and all(a == b[0] for a, b in zip(script_words, bounds)):
        starts, i = [], 0
        for s in sentences:
            starts.append(bounds[i][1])
            i += len([w for w in s.split() if norm(w)])
        return starts

    # fall back to matching each sentence's first word in order
    starts, pos = [], 0
    for s in sentences:
        first = next((norm(w) for w in s.split() if norm(w)), "")
        hit = None
        for j in range(pos, len(bounds)):
            if bounds[j][0] == first:
                hit = j
                break
        if hit is None:
            return None
        starts.append(bounds[hit][1])
        pos = hit + 1

    if any(b <= a for a, b in zip(starts, starts[1:])):
        return None
    return starts


def scene_intervals(sentences, words, scenes, total, starts=None):
    """One interval per scene, cut at sentence starts where possible."""
    starts = starts or sentence_starts(sentences, words, total)
    n = len(scenes)

    if starts is None:
        note("WARNING: word boundaries did not line up with the script; cutting scenes evenly")
        starts = [total * i / len(sentences) for i in range(len(sentences))]

    if n == len(sentences):
        cuts = list(starts)
    else:
        cuts = []
        for k in range(n):
            target = total * k / n
            cuts.append(min(starts, key=lambda t: abs(t - target)) if k else 0.0)
        for k in range(1, n):  # keep cuts strictly increasing
            if cuts[k] <= cuts[k - 1]:
                cuts[k] = cuts[k - 1] + 0.05
    cuts[0] = 0.0

    out = []
    for k in range(n):
        start = cuts[k]
        end = cuts[k + 1] if k + 1 < n else total
        out.append((start, max(0.05, end - start)))
    # snap the total exactly onto the narration
    drift = total - sum(d for _, d in out)
    out[-1] = (out[-1][0], out[-1][1] + drift)
    return out


# ---------------------------------------------------------------- video

def scene_vf():
    """Scale-crop to the canvas, then darken so the type always sits on tone."""
    w, h = CV["w"], CV["h"]
    return ("scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,"
            "setsar=1,drawbox=color=black@%.2f:t=fill") % (w, h, w, h, CV["dark"])


def crop_filter(crop):
    """An optional window on the source, as fractions, before the frame is filled.

    A manuscript folio carries its text panel top and bottom; without this the
    9:16 crop keeps all of it and the painting ends up a band in the middle.
    """
    if not crop:
        return ""
    x0, y0, x1, y1 = [float(v) for v in crop]
    return ("crop=iw*%.3f:ih*%.3f:iw*%.3f:ih*%.3f," % (x1 - x0, y1 - y0, x0, y0))


def build_scene(src, kind, idx, secs, out, crop=None):
    """A still drifts slowly inward; a video is looped and darkened the same way."""
    w, h = CV["w"], CV["h"]
    pre = crop_filter(crop)
    if kind is None:
        try:
            streams = probe_streams(src)
        except subprocess.CalledProcessError:
            fail("scene %d is not a usable image or video: %s" % (idx + 1, src))
        kind = "image" if "video" not in streams else "video"

    if kind == "image":
        # 1.4x oversample, then a slow zoom, so the still has motion without
        # jitter and the crop always has pixels to spare.
        big_w, big_h = int(w * 1.4) // 2 * 2, int(h * 1.4) // 2 * 2
        zmax = 1.0 + min(0.16, CV["zoom"] * secs * 30)
        vf = (pre + "scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,"
              "zoompan=z='min(1+%f*in,%.3f)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
              ":d=1:s=%dx%d:fps=%d,setsar=1,drawbox=color=black@%.2f:t=fill"
              % (big_w, big_h, big_w, big_h, CV["zoom"] / 30.0, zmax, w, h, FPS, CV["dark"]))
        run("ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", str(FPS),
            "-t", "%.3f" % secs, "-i", src, "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-an", out)
    else:
        run("ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", src,
            "-t", "%.3f" % secs, "-vf", pre + scene_vf(),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-an", out)
    return out


def narrate_text(sentences):
    out = []
    for s in sentences:
        s = s.strip()
        if s and s[-1] not in ".!?\u061f,":
            s += "."
        out.append(s)
    return " ".join(out)


def resolve_cached(data):
    """Scene resolution costs a handful of API calls; keep the answer for a retry."""
    key = hashlib.sha1(json.dumps(data["scenes"], ensure_ascii=False, sort_keys=True)
                       .encode("utf-8")).hexdigest()
    if os.path.exists("scenes_resolved.json"):
        try:
            with open("scenes_resolved.json", encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("key") == key and all(os.path.exists(a["path"]) for a in cached["assets"]):
                note("scenes: reusing %d already resolved" % len(cached["assets"]))
                return cached["assets"]
        except (ValueError, KeyError, OSError):
            pass
    assets = resolve_scenes(data)
    with open("scenes_resolved.json", "w", encoding="utf-8") as f:
        json.dump({"key": key, "assets": assets}, f, ensure_ascii=False, indent=1)
    return assets


def narration_cached(sentences):
    """Skip the synthesis when the same script was already narrated."""
    key = hashlib.sha1("\n".join(sentences).encode("utf-8")).hexdigest()
    if os.path.exists("narration.json") and os.path.exists("narration.mp3"):
        try:
            with open("narration.json", encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("key") == key:
                note("narration: reusing %.2fs already synthesized" % duration("narration.mp3"))
                return cached["words"], cached["starts"]
        except (ValueError, KeyError, OSError):
            pass
    words, starts = synthesize(sentences, "narration.mp3")
    with open("narration.json", "w", encoding="utf-8") as f:
        json.dump({"key": key, "words": words, "starts": starts}, f)
    return words, starts


def render_story(data):
    sentences = data["sentences"]
    text = narrate_text(sentences)

    note("format %s: %dx%d" % (FORMAT, CV["w"], CV["h"]))
    note("resolving %d scene(s)" % len(data["scenes"]))
    assets = resolve_cached(data)
    write_credits(assets)
    scenes = [a["path"] for a in assets]

    note("narrating %d sentence(s) with %s at %s" % (len(sentences), VOICE, RATE))
    words, starts = narration_cached(sentences)
    total = duration("narration.mp3")
    if total <= 0:
        fail("narration.mp3 has no duration")
    note("narration: %.2fs, %d word boundaries" % (total, len(words)))
    if not starts or any(b <= a for a, b in zip(starts, starts[1:])):
        starts = sentence_starts(sentences, words, total)
    if starts is None:
        note("WARNING: word boundaries did not line up with the script; captions and scenes are timed by audio position only")
    write_captions("captions.ass", words, total, starts, data)

    intervals = scene_intervals(sentences, words, scenes, total, starts)
    for k, (start, secs) in enumerate(intervals):
        note("scene %d/%d: %s  %.2fs -> %.2fs" % (k + 1, len(intervals), scenes[k], start, start + secs))

    manifest = {}
    if os.path.exists("parts.json"):
        try:
            with open("parts.json", encoding="utf-8") as f:
                manifest = json.load(f)
        except (ValueError, OSError):
            manifest = {}

    style = hashlib.sha1(json.dumps(CV, sort_keys=True).encode("utf-8")).hexdigest()[:10]

    def save_manifest():
        with open("parts.json", "w", encoding="utf-8") as f:
            json.dump({"style": style, "parts": seen}, f, indent=1)

    todo, parts, seen = [], [None] * len(intervals), {}
    for k, (_, secs) in enumerate(intervals):
        out = "p%d.mp4" % k
        src, crop = assets[k]["path"], assets[k].get("crop")
        seen[out] = {"src": src, "crop": crop, "secs": round(secs, 3)}
        same = (manifest.get("style") == style
                and manifest.get("parts", {}).get(out, {}).get("src") == src
                and manifest.get("parts", {}).get(out, {}).get("crop") == crop)
        if os.path.exists(out) and same and abs(duration(out) - secs) < 0.05:
            note("scene %d/%d: reusing %s" % (k + 1, len(intervals), out))
            parts[k] = out
            continue
        todo.append((k, out, src, crop, secs))

    def one(item):
        k, out, src, crop, secs = item
        return k, build_scene(src, assets[k]["kind"], k, secs, out, crop)

    if todo:
        # Two encodes at a time: this box has two cores and a Short has eight scenes.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            for k, out in pool.map(one, todo):
                parts[k] = out
    # Saved only after the clips exist. Written before the build, an interrupted
    # run leaves a manifest claiming a scene it never made, and the next run
    # then reuses the old clip under the new scene's name - a stale frame that
    # ships silently.
    save_manifest()
    with open("list.txt", "w") as f:
        for k in range(len(parts)):
            f.write("file 'p%d.mp4'\n" % k)
    run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "list.txt",
        "-c", "copy", "base.mp4")

    # The repo may sit on a network volume that shows a just-written file before
    # it is complete. Mux and verify on local disk, then copy the finished file in.
    scratch = os.environ.get("STORY_SCRATCH") or "/tmp"
    os.makedirs(scratch, exist_ok=True)
    final = os.path.join(scratch, "video.mp4")
    hold = float(data.get("title_seconds") or (3.2 if FORMAT == "short" else 5.0))
    band = ("drawbox=color=black@0.52:x=0:y=%d:w=%d:h=%d:t=fill:enable='lt(t,%.2f)',"
            % (CV["band_y"], CV["w"], CV["band_h"], hold))
    # The final encode is the one step that cannot be resumed, and a long
    # episode can outlast a single work session. If a finished video.mp4 of the
    # right length is already there, keep it and go straight to the checks.
    reuse = os.path.exists("video.mp4") and abs(duration("video.mp4") - total) < 0.6
    if reuse:
        note("video.mp4 already covers this narration (%.2fs), keeping it" % total)
        shutil.copyfile("video.mp4", final)
    else:
        run("ffmpeg", "-y", "-v", "error", "-i", "base.mp4", "-i", "narration.mp3",
            "-map", "0:v:0", "-map", "1:a:0",
            "-vf", band + "ass=captions.ass:fontsdir=fonts",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
            "-t", "%.3f" % total, "-movflags", "+faststart", final)

    verify(final, total)
    shutil.copyfile(final, "video.mp4")
    make_thumbnail(assets, data, total)
    write_meta(data, assets, total)
    return total


def verify(path, audio_secs):
    if not os.path.exists(path):
        fail("%s was not produced" % path)
    # A slow filesystem can still be flushing the container when ffmpeg returns.
    streams = []
    for _ in range(6):
        try:
            streams = probe_streams(path)
            if "video" in streams and "audio" in streams:
                break
        except subprocess.CalledProcessError:
            pass
        time.sleep(2)
    if not streams:
        fail("video.mp4 is not readable")

    if "video" not in streams:
        fail("video.mp4 has no video stream")
    if "audio" not in streams:
        fail("video.mp4 has no audio stream")
    wh = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0", path]).decode().strip().strip(",")
    if wh.replace(" ", "") != "%d,%d" % (CV["w"], CV["h"]):
        fail("video.mp4 is %s, expected %dx%d" % (wh, CV["w"], CV["h"]))
    got = duration(path)
    if abs(got - audio_secs) > 0.6:
        fail("video.mp4 is %.2fs but the narration is %.2fs" % (got, audio_secs))
    note("video ok: %dx%d, audio %.2fs, video %.2fs" % (CV["w"], CV["h"], audio_secs, got))


# ---------------------------------------------------------------- cover

THUMB_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: T,Amiri,150,&H00FFFFFF,&H00FFFFFF,&H00080808,&H00080808,0,0,0,0,100,100,2,0,1,6,4,5,50,50,0,-1
Style: K,Amiri,50,&H0060D0E8,&H00FFFFFF,&H00080808,&H00080808,0,0,0,0,100,100,2,0,1,4,2,5,50,50,0,-1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def content_box(path):
    """The part of a museum page that is actually picture, as fractions.

    A scanned folio carries its paper margin and page edge inside the file, and a
    16:9 cover built on the whole page leaves a blank parchment column down one
    side. Flat paper has almost no local variance, so the busy columns and rows
    mark where the picture really is.
    """
    from PIL import Image, ImageStat
    im = Image.open(path).convert("L")
    im.thumbnail((160, 160))
    w, h = im.size
    cols = [ImageStat.Stat(im.crop((x, 0, x + 1, h))).stddev[0] for x in range(w)]
    rows = [ImageStat.Stat(im.crop((0, y, w, y + 1))).stddev[0] for y in range(h)]

    def span(vals):
        top = max(vals) or 1.0
        thr = top * 0.22
        idx = [i for i, v in enumerate(vals) if v >= thr]
        if not idx:
            return 0.0, 1.0
        return idx[0] / float(len(vals)), (idx[-1] + 1) / float(len(vals))

    x0, x1 = span(cols)
    y0, y1 = span(rows)
    if x1 - x0 < 0.25 or y1 - y0 < 0.25:      # nothing decisive found; keep the page
        return 0.0, 0.0, 1.0, 1.0
    return x0, y0, x1, y1


def edge_flatness(path):
    """How alive the left and right thirds of a finished cover are, against its centre.

    Paper margin is textured, so absolute variance says nothing; what separates a
    blank column from artwork is that it carries far less detail than the middle.
    """
    from PIL import Image, ImageStat
    im = Image.open(path).convert("L")
    w, h = im.size
    left = ImageStat.Stat(im.crop((0, 0, w // 3, h))).stddev[0]
    right = ImageStat.Stat(im.crop((w - w // 3, 0, w, h))).stddev[0]
    mid = ImageStat.Stat(im.crop((w // 3, 0, 2 * w // 3, h))).stddev[0] or 1.0
    return left / mid, right / mid


def make_thumbnail(assets, data, total):
    """A 1280x720 cover: the strongest scene, cropped into its picture, title in Amiri.

    Drawn through libass rather than Pillow so the Arabic is shaped and connected
    the way the narration's captions are. The cover is checked, not assumed: a
    frame with a flat blank third is rejected and cropped in tighter until the
    artwork fills the frame.
    """
    try:
        pick = int(data.get("cover_scene") or 0)
    except (TypeError, ValueError):
        pick = 0
    pick = max(0, min(pick, len(assets) - 1))
    src = assets[pick]["path"]
    title = ass_clean(data.get("cover_title") or data.get("title") or "")
    kicker = ass_clean(data.get("kicker") or "")

    with open("cover.ass", "w", encoding="utf-8") as f:
        f.write(THUMB_HEADER)
        f.write("Dialogue: 0,0:00:00.00,0:00:10.00,T,,0,0,0,,{\\an5\\pos(640,548)\\fs168}%s\n" % title)
        if kicker:
            f.write("Dialogue: 0,0:00:00.00,0:00:10.00,K,,0,0,0,,{\\an5\\pos(640,110)\\fs50}%s\n" % kicker)

    try:
        if assets[pick]["kind"] == "video":
            run("ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", src, "-frames:v", "1",
                "-vf", "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720",
                "cover_frame.png")
            src = "cover_frame.png"

        order = [pick] + [i for i in range(len(assets)) if i != pick]
        best = None
        for cand in order:
            src2 = assets[cand]["path"]
            if assets[cand]["kind"] == "video":
                run("ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", src2, "-frames:v", "1",
                    "-vf", "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720",
                    "cover_frame.png")
                src2 = "cover_frame.png"
            # The scene's own crop already frames the picture on the page; fall
            # back to detecting the picture area only when it carries no crop.
            box = data.get("cover_crop") or assets[cand].get("crop") or list(content_box(src2))
            x0, y0, x1, y1 = [float(v) for v in box]
            for shrink in (0.0, 0.12, 0.24, 0.36):
                dx, dy = (x1 - x0) * shrink / 2.0, (y1 - y0) * shrink / 2.0
                crop = crop_filter([x0 + dx, y0 + dy, x1 - dx, y1 - dy])
                run("ffmpeg", "-y", "-v", "error", "-i", src2,
                    "-vf", crop
                           + "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,"
                             "eq=brightness=-0.10:saturation=1.05,"
                             "drawbox=color=black@0.20:t=fill,"
                             "drawbox=color=black@0.55:y=430:w=1280:h=290:t=fill,"
                             "ass=cover.ass:fontsdir=fonts",
                    "-frames:v", "1", "-q:v", "3", "thumbnail.jpg")
                left, right = edge_flatness("thumbnail.jpg")
                note("cover: scene %d crop %s edges %.2f/%.2f"
                     % (cand + 1, [round(v, 3) for v in (x0 + dx, y0 + dy, x1 - dx, y1 - dy)],
                        left, right))
                if min(left, right) >= 0.55:
                    best = cand
                    break
            if best is not None:
                break
        if best is None:
            note("WARNING: no scene gave a clean cover; kept the last attempt")
        else:
            pick = best
        note("thumbnail.jpg written from scene %d" % (pick + 1))
    except Exception as exc:
        note("thumbnail skipped: %s" % exc)


# ---------------------------------------------------------------- metadata

DISCLOSURE = ("تنبيه: التعليق الصوتي في هذا الفيديو مُولَّد بالذكاء الاصطناعي، "
              "والنص مكتوب لنا، والصور من مقتنيات عامة.")


def write_meta(data, assets, total):
    """video_meta.json is what upload.py publishes, so the disclosure lives here."""
    desc = (data.get("description") or "").strip()
    credits = []
    for a in assets:
        c = a["credit"]
        name = (c.get("title") or "").strip()
        artist = (c.get("artist") or "").strip()
        line = name + ((" — " + artist) if artist else "")
        line = (line or c.get("credit") or "").strip()
        if line and line not in credits:
            credits.append(line)
    sources = sorted({a["credit"].get("credit") or "" for a in assets if a["credit"].get("credit")})

    parts = [desc] if desc else []
    if credits:
        parts.append("الصور (مصادر مفتوحة):\n" + "\n".join("• " + c for c in credits[:24]))
    if sources:
        parts.append("المصادر: " + "، ".join(s for s in sources if s))
    parts.append(DISCLOSURE)
    tags_line = " ".join("#" + t.strip().lstrip("#") for t in (data.get("hashtags") or []) if t.strip())
    if tags_line:
        parts.append(tags_line)

    meta = {
        "kind": FORMAT,
        "story": data.get("story_id") or "",
        "title": (data.get("title") or "")[:100],
        "description": "\n\n".join(p for p in parts if p),
        "tags": data.get("tags") or "",
        "category_id": data.get("category_id") or "27",
        "seconds": round(total, 2),
        "width": CV["w"],
        "height": CV["h"],
        "voice": VOICE,
        "synthetic": True,
        "scenes": [a["credit"].get("title") or a["path"] for a in assets],
    }
    with open("video_meta.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    note("video_meta.json written: %s" % meta["title"])


def main():
    data = load_payload()
    render_story(data)


if __name__ == "__main__":
    main()
