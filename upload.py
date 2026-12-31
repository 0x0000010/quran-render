import json, os, urllib.request, urllib.parse

CLIENT_ID = os.environ["YT_CLIENT_ID"]
CLIENT_SECRET = os.environ["YT_CLIENT_SECRET"]
REFRESH = os.environ["YT_REFRESH_TOKEN"]
PAYLOAD = json.loads(os.environ.get("PAYLOAD") or "{}")

def post_json(url, data, headers):
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read().decode())

# 1. turn the refresh token into an access token
body = urllib.parse.urlencode({
    "client_id": CLIENT_ID,
    "client_secret": CLIENT_SECRET,
    "refresh_token": REFRESH,
    "grant_type": "refresh_token",
}).encode()
tok = post_json("https://oauth2.googleapis.com/token", body,
                {"Content-Type": "application/x-www-form-urlencoded"})
access = tok["access_token"]

# 2. open a resumable upload session
# render.py decides the title and description for whatever it actually built, so a
# payload written for a full surah can never label a 60-second Short "كاملة".
meta_file = {}
try:
    with open("video_meta.json", encoding="utf-8") as f:
        meta_file = json.load(f)
except Exception:
    pass

title = meta_file.get("title") or PAYLOAD.get("title") or "Quran"
description = meta_file.get("description") or PAYLOAD.get("description") or ""
tags = meta_file.get("tags") or PAYLOAD.get("tags") or ""
if meta_file.get("kind") == "short":
    title = title.replace("كاملة", "").replace("  ", " ").strip(" |")

meta = {
    "snippet": {
        "title": title[:100],
        "description": description,
        "tags": [t.strip() for t in tags.split(",") if t.strip()][:30],
        "categoryId": "22",
    },
    "status": {
        "privacyStatus": "public",
        "selfDeclaredMadeForKids": False,
    },
}
size = os.path.getsize("short.mp4")
req = urllib.request.Request(
    "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
    data=json.dumps(meta).encode(),
    headers={
        "Authorization": "Bearer " + access,
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "video/mp4",
        "X-Upload-Content-Length": str(size),
    },
    method="POST",
)
with urllib.request.urlopen(req, timeout=180) as r:
    session = r.headers["Location"]

# 3. send the file
with open("short.mp4", "rb") as f:
    blob = f.read()
req = urllib.request.Request(session, data=blob, headers={
    "Content-Type": "video/mp4",
    "Content-Length": str(size),
}, method="PUT")
with urllib.request.urlopen(req, timeout=1800) as r:
    res = json.loads(r.read().decode())

vid = res["id"]
url = "https://youtu.be/" + vid
print("uploaded:", url)
with open("video_url.txt", "w") as f:
    f.write(url + "\n")
