import json, os, subprocess, urllib.request

W, H = 1080, 1920

def fetch(url, path):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r, open(path, "wb") as f:
        f.write(r.read())
    return path

def run(*args):
    subprocess.run(args, check=True)

def clean(text):
    return " ".join(text.replace("{", "(").replace("}", ")").replace("\\", " ").split())

def fit(text, big, mid, small):
    return big if len(text) <= 90 else mid if len(text) <= 180 else small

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

def main():
    data = json.loads(os.environ["PAYLOAD"])
    parts = []
    for i, s in enumerate(data["segments"]):
        audio = fetch(s["audio"], f"a{i}.mp3")
        video = fetch(s["video"], f"v{i}.mp4")
        dur = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", audio]).decode().strip())
        ar, en = clean(s["arabic"]), clean(s["english"]).upper()
        line = "Dialogue: 0,0:00:00.00,0:10:00.00,{},,0,0,0,,{}\n"
        with open(f"s{i}.ass", "w", encoding="utf-8") as f:
            f.write(HEADER)
            f.write(line.format("AR", "{\\pos(540,920)\\fs%d}%s" % (fit(ar, 165, 140, 110), ar)))
            f.write(line.format("EN", "{\\pos(540,975)\\fs%d}%s" % (fit(en, 66, 56, 46), en)))
            f.write(line.format("BRAND", "{\\pos(540,1650)}" + clean(data.get("brand", "AHMED QURAN"))))
        if data.get("hook"):
            with open(f"s{i}.ass", "a", encoding="utf-8") as f:
                f.write(line.format("AR", "{\\an5\\pos(540,430)\\fs150}" + clean(data["hook"])))
        vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps=30,drawbox=color=black@0.55:t=fill,ass=s{i}.ass:fontsdir=fonts"
        run("ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", video, "-i", audio, "-map", "0:v:0", "-map", "1:a:0", "-vf", vf, "-t", str(dur), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k", f"p{i}.mp4")
        parts.append(f"file 'p{i}.mp4'\n")
    with open("list.txt", "w") as f:
        f.writelines(parts)
    run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", "list.txt", "-c", "copy", "-movflags", "+faststart", "short.mp4")

main()
