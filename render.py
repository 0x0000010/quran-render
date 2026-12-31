"""quran-render — builds Ahmed's YouTube videos.

Two products come out of this file:

  * a Quran Short: 1080x1920, 60 seconds or less, built around the strongest
    ayah of a surah, first frame carrying that ayah in large Arabic type.
  * the weekly compilation: one full-surah recitation, published once a week.

The Short is the default for every payload that is not explicitly
``mode: "compilation"``. That is deliberate: a payload asking for a full surah
still comes out as a Short trimmed to the strongest passage, so no run can
publish a 5-27 minute vertical video again.
"""

import json
import os
import re
import subprocess
import urllib.request

W, H = 1080, 1920

MAX_TOTAL = 58.0       # hard ceiling for a Short, whatever the audio does
RECITE_TARGET = 38.0   # keep adding ayat until the recitation reaches this
RECITE_CAP = 52.0      # never add an ayah that pushes the recitation past this
OPENING_BIG = 8.0      # seconds the opening ayah keeps the large size

FONT_AR = "fonts/Amiri-Regular.ttf"
FONT_LATIN = "fonts/Oswald.ttf"

# The strongest ayah of each surah, in priority order. Every pick was checked
# against the Uthmani text from api.alquran.cloud; the numbers are ayah numbers.
PICKS = {
    2: [152, 186, 286],
    3: [8, 139, 173],
    13: [28],
    14: [7],
    17: [82],
    19: [4, 96],
    20: [25, 111],
    21: [87],
    23: [118],
    25: [74],
    26: [80],
    27: [62],
    28: [24],
    29: [69, 2],
    32: [16, 4],
    36: [58, 81, 82],
    39: [53],
    40: [60],
    44: [51, 40],
    50: [16, 18],
    51: [56],
    54: [17],
    55: [26, 13, 3],
    59: [22],
    65: [2],
    67: [1, 3],
    68: [4, 51],
    78: [31, 6],
    83: [14, 22],
    91: [9],
    93: [3],
    94: [5],
    99: [7],
    103: [1],
    112: [1],
}

RECITER_DEFAULT = "ar.alafasy"

RECITERS = {
    "ar.alafasy": "مشاري العفاسي",
    "ar.husary": "محمود خليل الحصري",
    "ar.minshawi": "محمد صديق المنشاوي",
    "ar.mahermuaiqly": "ماهر المعيقلي",
    "ar.abdulbasitmurattal": "عبد الباسط عبد الصمد",
}

DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u06E5\u06E6\u08F0-\u08F2\u0640]")


# ---------------------------------------------------------------- helpers

def fetch(url, path):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=300) as r, open(path, "wb") as f:
        f.write(r.read())
    return path


def run(*args):
    subprocess.run(args, check=True)


def clean(text):
    """Make a string safe for an ASS dialogue line."""
    t = str(text or "").replace("{", "(").replace("}", ")").replace("\\", " ")
    return " ".join(t.split())


def plain(text):
    """Arabic without diacritics, for names we print and compare."""
    t = DIACRITICS.sub("", str(text or ""))
    t = t.replace("\u0671", "\u0627")
    return " ".join(t.split())


def duration(path):
    out = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]
    ).decode().strip()
    return float(out)


def ass_time(sec):
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return "%d:%02d:%05.2f" % (h, m, s)


# ---------------------------------------------------------------- text layout

def _font(size):
    try:
        from PIL import ImageFont
        return ImageFont.truetype(FONT_AR, size)
    except Exception:
        return None


def _width(font, text):
    if font is not None:
        return font.getlength(text)
    # Rough Arabic advance when Pillow is unavailable; deliberately generous.
    return len(text) * 0.52 * font_size_guess


font_size_guess = 100


LIBASS_SCALE = 0.355   # measured: libass renders ~0.355 of Pillow's advance width


def _measure(text, font, fs):
    if font is not None:
        return font.getlength(text) * LIBASS_SCALE
    return len(text) * 0.19 * fs


def wrap(text, font, max_w, fs):
    words = text.split()
    if not words:
        return [""]
    lines, cur = [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if _measure(trial, font, fs) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def fit(text, sizes, max_w, max_h, max_lines):
    """Largest font size from `sizes` whose wrapped text fits the box."""
    for fs in sizes:
        lines = wrap(text, _font(fs), max_w, fs)
        if len(lines) <= max_lines and len(lines) * fs * 1.30 <= max_h:
            return fs, lines
    fs = sizes[-1]
    return fs, wrap(text, _font(fs), max_w, fs)


def dialogue(start, end, text, fs, x, y, style="AR"):
    body = "\\N".join(text) if isinstance(text, list) else clean(text)
    return "Dialogue: 0,%s,%s,%s,,0,0,0,,{\\an5\\pos(%d,%d)\\fs%d}%s\n" % (
        ass_time(start), ass_time(end), style, x, y, fs, body)


HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: AR,Amiri,120,&H00FFFFFF,&H00FFFFFF,&H90000000,&H90000000,0,0,0,0,100,100,0,0,1,3,2,5,60,60,60,-1
Style: LBL,Amiri,52,&H00A0D9F0,&H00FFFFFF,&H90000000,&H90000000,0,0,0,0,100,100,0,0,1,2,1,5,60,60,60,-1
Style: BRAND,Amiri,38,&H45FFFFFF,&H00FFFFFF,&H90000000,&H90000000,0,0,0,0,100,100,3,0,1,0,1,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


# ---------------------------------------------------------------- selection

def surah_name(number):
    try:
        table = json.load(open("surahs.json", encoding="utf-8"))
        for row in table:
            if row["number"] == number:
                return plain(row["name"]).replace("سورة", "").strip()
    except Exception:
        pass
    return ""


def surah_number_from_title(title):
    text = plain(title)
    text = re.sub(r"#\S+", " ", text)
    text = text.split("|")[-1]
    name = text.replace("كاملة", "").replace("سورة", "").strip()
    if not name:
        return None
    try:
        table = json.load(open("surahs.json", encoding="utf-8"))
    except Exception:
        return None
    for row in table:
        if plain(row["name"]).replace("سورة", "").strip() == name:
            return row["number"]
    return None


def surah_ayahs(number):
    try:
        table = json.load(open("surahs.json", encoding="utf-8"))
        for row in table:
            if row["number"] == int(number or 0):
                return row["ayahs"]
    except Exception:
        pass
    return None


def strongest_ayah(surah, n_ayahs):
    for pick in PICKS.get(int(surah or 0), []):
        if 1 <= pick <= n_ayahs:
            return pick
    return 1


def measure(segment_audio, path):
    fetch(segment_audio, path)
    return duration(path)


def build_passage(segments, start_index, end_index=None, workdir="."):
    """Take the strongest ayah and keep adding the ones after it until the
    recitation is long enough for a Short, never past the cap."""
    chosen, total = [], 0.0
    stop = len(segments) if end_index is None else min(end_index, len(segments))
    for i in range(start_index, stop):
        seg = segments[i]
        path = os.path.join(workdir, "a%d.mp3" % i)
        try:
            d = measure(seg["audio"], path)
        except Exception:
            break
        if chosen and total + d > RECITE_CAP:
            break
        chosen.append(dict(seg, seconds=d, path=path))
        total += d
        if total >= RECITE_TARGET:
            break
    if not chosen:
        raise SystemExit("no recitation audio could be downloaded")
    return chosen


# ---------------------------------------------------------------- render

def background_path(url):
    """A local file, a downloaded URL, or the bundled fallback."""
    try:
        if not url:
            raise ValueError("no background in payload")
        if os.path.exists(url):
            return url
        fetch(url, "bg.mp4")
        return "bg.mp4"
    except Exception as exc:
        # The pipeline must not stop dead because a stock-footage lookup failed.
        fallback = os.path.join("assets", "bg-ocean.mp4")
        if not os.path.exists(fallback):
            raise SystemExit("no background video: %s" % exc)
        print("background unavailable (%s); using %s" % (exc, fallback))
        return fallback


def build_short(data):
    segments = data.get("segments") or []
    if not segments:
        raise SystemExit("payload has no segments")

    surah = data.get("surah")
    if not surah:
        surah = surah_number_from_title(data.get("title") or "")

    n = len(segments)
    ayah_count = surah_ayahs(surah)
    whole_surah = bool(ayah_count) and n == ayah_count

    if data.get("from"):
        # n8n already picked the passage; render exactly it.
        start = max(0, int(data["from"]) - 1)
        end = min(n, int(data.get("to") or n))
        picked = build_passage(segments, start, end)
    elif whole_surah or n > 12:
        # A full surah arrived: cut it down to the strongest passage.
        start = strongest_ayah(surah, n) - 1
        picked = build_passage(segments, start)
    else:
        # A short passage with no range: it is already the passage.
        start = 0
        picked = build_passage(segments, 0)

    total_audio = sum(p["seconds"] for p in picked)
    total = min(MAX_TOTAL, total_audio)

    # ---- subtitles: opening ayah big, the rest at reading size
    cues = []
    t = 0.0
    for idx, seg in enumerate(picked):
        ar = clean(seg.get("arabic"))
        end = t + seg["seconds"]
        if idx == 0:
            big_end = min(end, t + OPENING_BIG)
            fs, lines = fit(ar, [400, 360, 320, 285, 250, 220, 195, 170, 150, 132, 115], 940, 900, 4)
            cues.append(dialogue(t, big_end, lines, fs, 540, 900))
            if end > big_end:
                fs2, lines2 = fit(ar, [230, 205, 185, 165, 148, 132, 118, 105, 94], 900, 720, 5)
                cues.append(dialogue(big_end, end, lines2, fs2, 540, 880))
        else:
            fs, lines = fit(ar, [230, 205, 185, 165, 148, 132, 118, 105, 94], 900, 720, 5)
            cues.append(dialogue(t, end, lines, fs, 540, 880))
        t = end

    label = "سورة " + (surah_name(surah) or "")
    if label.strip() == "سورة":
        label = ""
    if label:
        cues.insert(0, dialogue(0, min(12.0, total), label, 104, 540, 300, "LBL"))

    brand = clean(data.get("brand") or "")
    if not brand or re.fullmatch(r"[A-Za-z0-9 .|_-]+", brand):
        brand = "أحمد · قرآن"
    cues.append("Dialogue: 0,%s,%s,AR,,0,0,0,,{\\an5\\pos(540,1690)\\fs76\\alpha&H45&}%s\n"
                % (ass_time(0), ass_time(total), brand))

    with open("short.ass", "w", encoding="utf-8") as f:
        f.write(HEADER)
        f.writelines(cues)

    # ---- audio
    with open("alist.txt", "w") as f:
        for seg in picked:
            f.write("file '%s'\n" % os.path.abspath(seg["path"]))

    # ---- background
    bg = background_path(picked[0].get("video") or data.get("background"))

    vf = ("scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,fps=30,"
          "drawbox=color=black@0.42:t=fill,vignette=PI/4.6,ass=short.ass:fontsdir=fonts") % (W, H, W, H)
    run("ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", bg,
        "-f", "concat", "-safe", "0", "-i", "alist.txt",
        "-map", "0:v:0", "-map", "1:a:0", "-vf", vf, "-t", "%.2f" % total,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
        "-movflags", "+faststart", "short.mp4")

    write_meta(data, surah, picked, start, total)


def write_meta(data, surah, picked, start, total):
    name = surah_name(surah) or ""
    first = start + 1
    last = start + len(picked)
    hook = clean(data.get("hook") or "")
    hook = re.sub(r"#\w+", "", hook).strip()

    if name and hook:
        title = "سورة %s | %s" % (name, hook)
    elif name:
        title = "سورة %s | تلاوة خاشعة" % name
    else:
        title = hook or "تلاوة من القرآن الكريم"
    title = title[:100]

    reciter = RECITERS.get(str(data.get("reciter") or ""), "")
    desc = []
    if name:
        desc.append("سورة %s | الآيات %d-%d" % (name, first, last))
    if reciter:
        desc.append("القارئ: " + reciter)
    desc.append("النص والتلاوة: AlQuran Cloud API")
    desc.append("الخلفية المرئية: " + (data.get("credit") or "Pixabay"))
    desc.append("#قرآن #تلاوة #Quran #Shorts")

    meta = {
        "kind": "short",
        "title": title,
        "description": "\n".join(desc),
        "tags": "القرآن الكريم,تلاوة,قرآن,%s,Quran,Shorts" % name,
        "surah": surah,
        "surah_name": name,
        "from": first,
        "to": last,
        "seconds": round(total, 2),
    }
    with open("video_meta.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    print("short: surah %s ayah %d-%d, %.1fs" % (surah, first, last, total))


CW, CH = 1920, 1080

HEADER_WIDE = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: AR,Amiri,120,&H00FFFFFF,&H00FFFFFF,&H90000000,&H90000000,0,0,0,0,100,100,0,0,1,3,2,5,80,80,80,-1
Style: LBL,Amiri,54,&H00A0D9F0,&H00FFFFFF,&H90000000,&H90000000,0,0,0,0,100,100,0,0,1,2,1,5,80,80,80,-1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def wide_dialogue(start, end, lines, fs, x, y, style="AR"):
    body = "\\N".join(lines) if isinstance(lines, list) else clean(lines)
    return "Dialogue: 0,%s,%s,%s,,0,0,0,,{\\an5\\pos(%d,%d)\\fs%d}%s\n" % (
        ass_time(start), ass_time(end), style, x, y, fs, body)


def thumbnail(frame, path, surah_label, subtitle):
    """A 1280x720 cover: the surah name big over a darkened still."""
    try:
        from PIL import Image, ImageDraw, ImageFont, ImageEnhance
    except Exception as exc:
        print("thumbnail skipped: %s" % exc)
        return
    img = Image.open(frame).convert("RGB").resize((1280, 720), Image.LANCZOS)
    img = ImageEnhance.Brightness(img).enhance(0.45)
    draw = ImageDraw.Draw(img)

    def load(size):
        return ImageFont.truetype(FONT_AR, size)

    def place(text, size, y, fill):
        font = load(size)
        while size > 30 and draw.textlength(text, font=font) > 1060:
            size -= 6
            font = load(size)
        draw.text((640, y), text, font=font, fill=fill, anchor="mm",
                  stroke_width=4, stroke_fill=(0, 0, 0))

    place(surah_label, 150, 265, (255, 255, 255))
    place(subtitle, 66, 445, (240, 217, 160))
    place("أحمد · قرآن", 44, 625, (200, 200, 200))
    img.save(path, quality=90)
    print("thumbnail: %s" % path)


def render_compilation(data):
    """The weekly long compilation: one full surah in 16:9, with a cover."""
    segs = data["segments"]
    if not segs:
        raise SystemExit("compilation needs at least one segment")
    bg = background_path(data.get("background"))

    blocks, t = [], 0.0
    for i, seg in enumerate(segs):
        audio = fetch(seg["audio"], "a%d.mp3" % i)
        d = duration(audio)
        blocks.append({"start": t, "end": t + d, "ar": clean(seg["arabic"])})
        t += d
    total = t

    with open("compilation.ass", "w", encoding="utf-8") as f:
        f.write(HEADER_WIDE)
        for b in blocks:
            fs, lines = fit(b["ar"], [300, 270, 240, 215, 195, 175, 155, 140, 125, 110], 1600, 620, 4)
            f.write(wide_dialogue(b["start"], b["end"], lines, fs, 960, 545))
        name = surah_name(data.get("surah")) or ""
        if name:
            f.write(wide_dialogue(0, total, "سورة " + name, 70, 960, 110, "LBL"))
        f.write(wide_dialogue(0, total, "أحمد · قرآن", 58, 960, 990, "LBL"))

    with open("alist.txt", "w") as f:
        for i in range(len(segs)):
            f.write("file '%s'\n" % os.path.abspath("a%d.mp3" % i))

    vf = ("scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,fps=30,"
          "drawbox=color=black@0.52:t=fill,vignette=PI/4.8,"
          "ass=compilation.ass:fontsdir=fonts") % (CW, CH, CW, CH)
    run("ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", bg,
        "-f", "concat", "-safe", "0", "-i", "alist.txt",
        "-map", "0:v:0", "-map", "1:a:0", "-vf", vf, "-t", "%.2f" % total,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "160k",
        "-movflags", "+faststart", "short.mp4")

    name = surah_name(data.get("surah")) or ""
    reciter = data.get("reciter_name") or RECITERS.get(str(data.get("reciter") or RECITER_DEFAULT), "")
    label = ("سورة " + name).strip()
    subtitle = "تلاوة كاملة" + (" | " + reciter if reciter else "")

    try:
        run("ffmpeg", "-y", "-v", "error", "-ss", "2", "-i", bg,
            "-frames:v", "1", "-vf", "scale=1280:720", "thumb_frame.png")
        thumbnail("thumb_frame.png", "thumbnail.jpg", label, subtitle)
    except Exception as exc:
        print("thumbnail failed: %s" % exc)

    desc = [label, "تلاوة كاملة" + (" للقارئ " + reciter if reciter else ""),
            "النص والتلاوة: " + (data.get("audio_source") or "AlQuran Cloud API"),
            "الخلفية المرئية: " + (data.get("credit") or "Pixabay"),
            "#قرآن #تلاوة #Quran"]
    with open("video_meta.json", "w", encoding="utf-8") as f:
        json.dump({"kind": "compilation",
                   "title": ("%s كاملة%s" % (label, (" | " + reciter) if reciter else ""))[:100],
                   "description": "\n".join(desc),
                   "tags": "القرآن الكريم,تلاوة,قرآن,%s,Quran,سورة %s" % (name, name),
                   "surah": data.get("surah"),
                   "surah_name": name,
                   "seconds": round(total, 2)}, f, ensure_ascii=False, indent=1)
    print("compilation: surah %s, %d ayat, %.1fs" % (data.get("surah"), len(segs), total))


def main():
    data = json.loads(os.environ["PAYLOAD"])
    if data.get("mode") == "compilation":
        render_compilation(data)
    else:
        build_short(data)


main()
