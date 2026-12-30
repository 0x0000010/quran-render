"""Story mode: vertical faceless Short from Arabic narration + scene backgrounds.

Input: PAYLOAD env var (JSON) with
  mode        "story"
  title       video title (also used by upload.py)
  description video description (upload.py)
  tags        comma separated tags (upload.py)
  script      Arabic narration, either a string or a list of sentences
  scenes      list of image or video URLs, one per beat

Output: short.mp4 at the repo root, 1080x1920 30fps h264, narration only audio,
word-timed burned-in Arabic captions.
"""

import asyncio
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.request

W, H = 1080, 1920
FPS = 30
VOICE = "ar-EG-ShakirNeural"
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


def fetch(url, path):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=300) as r, open(path, "wb") as f:
        f.write(r.read())
    if os.path.getsize(path) == 0:
        fail("downloaded an empty file from %s" % url)
    return path


def strip_ext(url):
    return re.sub(r"[?#].*$", "", url).lower()


def scene_kind(url):
    """'image', 'video', or None when the URL extension does not say."""
    base = strip_ext(url)
    if base.endswith(IMAGE_EXT):
        return "image"
    if base.endswith(VIDEO_EXT):
        return "video"
    return None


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

    scenes = data.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        fail("scenes must be a non-empty list of image or video URLs")
    scenes = [str(s).strip() for s in scenes if str(s).strip()]
    if not scenes:
        fail("scenes list has no usable URLs")

    data["title"] = title
    data["sentences"] = sentences
    data["scenes"] = scenes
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


def build_scene(url, idx, secs, out):
    src = fetch(url, "scene%d%s" % (idx, os.path.splitext(strip_ext(url))[1] or ".bin"))
    kind = scene_kind(url)
    if kind is None:
        try:
            streams = probe_streams(src)
        except subprocess.CalledProcessError:
            fail("scene %d is not a usable image or video: %s" % (idx + 1, url))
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
    scenes = data["scenes"]
    text = narrate_text(sentences)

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
        parts.append(build_scene(scenes[k], k, secs, "p%d.mp4" % k))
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
