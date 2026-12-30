"""Story mode: vertical faceless Short from Arabic narration + scene backgrounds.

Input: PAYLOAD env var (JSON) with
  mode        "story"
  title       video title (also used by upload.py)
  description video description (upload.py)
  tags        comma separated tags (upload.py)
  script      Arabic narration, either a string or a list of sentences
  scenes      list of scene sources, one per beat. Each entry is one of:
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

Output: short.mp4 at the repo root, 1080x1920 30fps h264, narration only audio,
word-timed burned-in Arabic captions.
"""

import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

W, H = 1080, 1920
FPS = 30
VOICE = os.environ.get("STORY_VOICE", "ar-EG-ShakirNeural")   # STORY_VOICE overrides without a code change
RATE = "+8%"

CAPTION_Y = 1265          # lower-middle third, above the Shorts UI band
CAPTION_FS = 80           # one size for every chunk, so captions do not jump
CAPTION_MAX_WORDS = 4
CAPTION_MAX_CHARS = 27    # per caption chunk, keeps the text inside the safe area

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff")
VIDEO_EXT = (".mp4", ".mov", ".webm", ".m4v", ".mkv", ".avi")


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
    return [s.strip() for s in out.splitlines() if s.strip()]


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

def load_payload():
    raw = os.environ.get("PAYLOAD")
    if not raw:
        fail("PAYLOAD env var is empty; story mode needs the JSON payload")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        fail("PAYLOAD is not valid JSON: %s" % e)

    mode = data.get("mode")
    if mode != "story":
        fail('mode must be "story", got %r' % (mode,))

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

def synthesize(text, audio_path):
    """Return word boundaries [(start, end, word)] in seconds, and write the mp3."""
    try:
        import edge_tts
    except ImportError:
        fail("edge-tts is not installed (pip install edge-tts)")

    async def go():
        comm = edge_tts.Communicate(text, VOICE, rate=RATE, boundary="WordBoundary")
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

    words, last = None, None
    for attempt in range(1, 4):
        try:
            words = asyncio.run(go())
            break
        except Exception as e:  # transient service or network failures happen
            last = e
            note("edge-tts attempt %d/3 failed: %s" % (attempt, e))
            time.sleep(5 * attempt)
    if words is None:
        fail("edge-tts failed after 3 attempts with voice %s: %s" % (VOICE, last))
    if not os.path.exists(audio_path) or os.path.getsize(audio_path) == 0:
        fail("edge-tts produced no audio for voice %s" % VOICE)
    if not words:
        fail("edge-tts returned no WordBoundary events; captions cannot be word-timed")
    return words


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
    """Group word boundaries into 2-4 word caption chunks, never across a sentence end."""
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
        if len(cur) >= CAPTION_MAX_WORDS or chars >= CAPTION_MAX_CHARS or (len(cur) >= 2 and ends_sentence):
            chunks.append(cur)
            cur = []
    if cur:
        if chunks and len(cur) == 1 and len(" ".join(x[2] for x in chunks[-1])) < CAPTION_MAX_CHARS:
            chunks[-1].extend(cur)
        else:
            chunks.append(cur)
    return fix_boundaries(chunks)



# Words that must not start a caption: they bind to the word before them, so a
# break in front of them reads as a broken phrase (e.g. "ما رجعش", "وسبع تاشر").
BINDING_PREFIX = {
    "ما", "لا", "لم", "لن", "إن", "ان", "أن", "قد", "لقد", "كان", "كانت", "و", "ف",
    "ثم", "لكن", "بل", "من", "في", "على", "إلى", "الى", "عن", "مع", "ولا", "اللي",
}
CAPTION_HARD_MAX_CHARS = 34


def fix_boundaries(chunks):
    """Pull a caption that starts with a binding particle back into the one before it."""
    out = []
    for ch in chunks:
        if out and ch and ch[0][2].strip("،,.؟!") in BINDING_PREFIX:
            merged = out[-1] + ch
            if len(" ".join(x[2] for x in merged)) <= CAPTION_HARD_MAX_CHARS:
                out[-1] = merged
                continue
            if len(out[-1]) > 1:
                out[-1], ch = out[-1][:-1], [out[-1][-1]] + ch
        out.append(ch)
    return out


ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: CAP,Tajawal,80,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,7,2,5,80,80,0,-1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def write_captions(path, words, total, starts=None):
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
    with open(path, "w", encoding="utf-8") as f:
        f.write(ASS_HEADER)
        for start, end, text in shown:
            f.write("Dialogue: 0,%s,%s,CAP,,0,0,0,,{\\an5\\pos(%d,%d)\\fs%d}%s\n"
                    % (ass_time(start), ass_time(end), W // 2, CAPTION_Y, CAPTION_FS, text))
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


def scene_intervals(sentences, words, scenes, total):
    """One interval per scene, cut at sentence starts where possible."""
    starts = sentence_starts(sentences, words, total)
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

SCENE_VF = ("scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,"
            "setsar=1,fps=%d,drawbox=color=black@0.45:t=fill") % (W, H, W, H, FPS)


def build_scene(src, kind, idx, secs, out):
    if kind is None:
        try:
            streams = probe_streams(src)
        except subprocess.CalledProcessError:
            fail("scene %d is not a usable image or video: %s" % (idx + 1, src))
        kind = "image" if "video" not in streams else "video"

    if kind == "image":
        run("ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", str(FPS),
            "-t", "%.3f" % secs, "-i", src, "-vf", SCENE_VF,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-an", out)
    else:
        run("ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", src,
            "-t", "%.3f" % secs, "-vf", SCENE_VF,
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


def render_story(data):
    sentences = data["sentences"]
    text = narrate_text(sentences)

    note("resolving %d scene(s)" % len(data["scenes"]))
    assets = resolve_scenes(data)
    write_credits(assets)
    scenes = [a["path"] for a in assets]

    note("narrating %d sentence(s) with %s at %s" % (len(sentences), VOICE, RATE))
    words = synthesize(text, "narration.mp3")
    total = duration("narration.mp3")
    if total <= 0:
        fail("narration.mp3 has no duration")
    note("narration: %.2fs, %d word boundaries" % (total, len(words)))

    starts = sentence_starts(sentences, words, total)
    if starts is None:
        note("WARNING: word boundaries did not line up with the script; captions and scenes are timed by audio position only")
    write_captions("captions.ass", words, total, starts)

    intervals = scene_intervals(sentences, words, scenes, total)
    for k, (start, secs) in enumerate(intervals):
        note("scene %d/%d: %s  %.2fs -> %.2fs" % (k + 1, len(intervals), scenes[k], start, start + secs))

    parts = []
    for k, (_, secs) in enumerate(intervals):
        parts.append(build_scene(assets[k]["path"], assets[k]["kind"], k, secs, "p%d.mp4" % k))
    with open("list.txt", "w") as f:
        for k in range(len(parts)):
            f.write("file 'p%d.mp4'\n" % k)
    run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "list.txt",
        "-c", "copy", "base.mp4")

    run("ffmpeg", "-y", "-v", "error", "-i", "base.mp4", "-i", "narration.mp3",
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", "ass=captions.ass:fontsdir=fonts",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
        "-t", "%.3f" % total, "-movflags", "+faststart", "short.mp4")

    verify(total)
    return total


def verify(audio_secs):
    if not os.path.exists("short.mp4"):
        fail("short.mp4 was not produced")
    streams = probe_streams("short.mp4")
    if "video" not in streams:
        fail("short.mp4 has no video stream")
    if "audio" not in streams:
        fail("short.mp4 has no audio stream")
    wh = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0", "short.mp4"]).decode().strip()
    if wh.replace(" ", "") != "%d,%d" % (W, H):
        fail("short.mp4 is %s, expected %dx%d" % (wh, W, H))
    got = duration("short.mp4")
    if abs(got - audio_secs) > 0.6:
        fail("short.mp4 is %.2fs but the narration is %.2fs" % (got, audio_secs))
    note("short.mp4 ok: %dx%d, audio %.2fs, video %.2fs" % (W, H, audio_secs, got))


def main():
    data = load_payload()
    render_story(data)


if __name__ == "__main__":
    main()
