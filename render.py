import json, os, subprocess, urllib.request

W, H = 1080, 1920

def fetch(url, path):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=300) as r, open(path, "wb") as f:
        f.write(r.read())
    return path

def run(*args):
    subprocess.run(args, check=True)

def clean(text):
    return " ".join(text.replace("{", "(").replace("}", ")").replace("\\", " ").split())

def fit(text, big, mid, small):
    return big if len(text) <= 90 else mid if len(text) <= 180 else small

def ass_time(sec):
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return "%d:%02d:%05.2f" % (h, m, s)

HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: AR,Amiri,96,&H00FFFFFF,&H00FFFFFF,&H64000000,&H64000000,0,0,0,0,100,100,0,0,1,1,2,2,70,70,0,-1
Style: EN,Oswald,50,&H00FFFFFF,&H00FFFFFF,&H64000000,&H64000000,0,0,0,0,100,100,0,0,1,1,2,8,110,110,0,1
Style: BRAND,Oswald,40,&H26FFFFFF,&H00FFFFFF,&H64000000,&H64000000,0,0,0,0,100,100,4,0,1,0,1,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

def write_ass(path, blocks, brand, hook, hook_once=False):
    with open(path, "w", encoding="utf-8") as f:
        f.write(HEADER)
        for idx, b in enumerate(blocks):
            st, en = ass_time(b["start"]), ass_time(b["end"])
            f.write("Dialogue: 0,%s,%s,AR,,0,0,0,,{\\pos(540,920)\\fs%d}%s\n"
                    % (st, en, fit(b["ar"], 165, 140, 110), b["ar"]))
            f.write("Dialogue: 0,%s,%s,EN,,0,0,0,,{\\pos(540,975)\\fs%d}%s\n"
                    % (st, en, fit(b["en"], 66, 56, 46), b["en"]))
            f.write("Dialogue: 0,%s,%s,BRAND,,0,0,0,,{\\pos(540,1650)}%s\n"
                    % (st, en, clean(brand)))
            if hook and (idx == 0 or not hook_once):
                f.write("Dialogue: 0,%s,%s,AR,,0,0,0,,{\\an5\\pos(540,430)\\fs150}%s\n"
                        % (st, ass_time(b["start"] + 5), clean(hook)))

def duration(path):
    return float(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]
    ).decode().strip())

def render_short(data):
    parts = []
    for i, s in enumerate(data["segments"]):
        audio = fetch(s["audio"], "a%d.mp3" % i)
        video = fetch(s["video"], "v%d.mp4" % i)
        dur = duration(audio)
        ar, en = clean(s["arabic"]), clean(s["english"]).upper()
        write_ass("s%d.ass" % i, [{"start": 0, "end": 600, "ar": ar, "en": en}], data.get("brand", "AHMED QURAN"), data.get("hook"))
        vf = ("scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,fps=30,"
              "drawbox=color=black@0.55:t=fill,ass=s%d.ass:fontsdir=fonts") % (W, H, W, H, i)
        run("ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", video, "-i", audio,
            "-map", "0:v:0", "-map", "1:a:0", "-vf", vf, "-t", str(dur),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k", "p%d.mp4" % i)
        parts.append("file 'p%d.mp4'\n" % i)
    with open("list.txt", "w") as f:
        f.writelines(parts)
    run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "list.txt",
        "-c", "copy", "-movflags", "+faststart", "short.mp4")

def render_long(data):
    segs = data["segments"]
    if not segs:
        raise SystemExit("long mode needs at least one segment")
    bg = fetch(data["background"], "bg.mp4")
    blocks = []
    t = 0.0
    for i, s in enumerate(segs):
        audio = fetch(s["audio"], "a%d.mp3" % i)
        d = duration(audio)
        blocks.append({"start": t, "end": t + d,
                       "ar": clean(s["arabic"]), "en": clean(s["english"]).upper()})
        t += d
    total = t
    write_ass("long.ass", blocks, data.get("brand", "AHMED QURAN"), data.get("hook"), hook_once=True)
    with open("alist.txt", "w") as f:
        for i in range(len(segs)):
            f.write("file 'a%d.mp3'\n" % i)
    try:
        run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "alist.txt",
            "-c", "copy", "full.mp3")
    except subprocess.CalledProcessError:
        run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "alist.txt",
            "-c:a", "libmp3lame", "-b:a", "128k", "full.mp3")
    vf = ("scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,fps=30,"
          "drawbox=color=black@0.55:t=fill,ass=long.ass:fontsdir=fonts") % (W, H, W, H)
    run("ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", bg, "-i", "full.mp3",
        "-map", "0:v:0", "-map", "1:a:0", "-vf", vf, "-t", str(total),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "160k",
        "-movflags", "+faststart", "short.mp4")

def main():
    data = json.loads(os.environ["PAYLOAD"])
    if data.get("mode") == "long":
        render_long(data)
    else:
        render_short(data)

main()
