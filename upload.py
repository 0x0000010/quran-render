"""upload.py — publishes the rendered video.mp4 with the metadata story.py wrote.

video_meta.json carries the title, the description (already holding the source
credits and the synthetic-voice disclosure) and the tags, so this file stays a
transport: auth, insert, thumbnail. Nothing here invents copy.

Env: YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN (from the repo secrets),
     YT_PRIVACY (public by default; private/unlisted for a preview run).
"""

import json
import os
import urllib.parse
import urllib.request

CLIENT_ID = os.environ["YT_CLIENT_ID"]
CLIENT_SECRET = os.environ["YT_CLIENT_SECRET"]
REFRESH = os.environ["YT_REFRESH_TOKEN"]
PRIVACY = os.environ.get("YT_PRIVACY", "public").strip() or "public"


def post_json(url, data, headers):
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read().decode())


def main():
    with open("video_meta.json", encoding="utf-8") as f:
        meta_file = json.load(f)

    body = urllib.parse.urlencode({
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "refresh_token": REFRESH,
        "grant_type": "refresh_token",
    }).encode()
    tok = post_json("https://oauth2.googleapis.com/token", body,
                    {"Content-Type": "application/x-www-form-urlencoded"})
    access = tok["access_token"]

    title = (meta_file.get("title") or "").strip()[:100]
    if not title:
        raise SystemExit("upload.py: video_meta.json has no title")
    description = meta_file.get("description") or ""
    if "الذكاء الاصطناعي" not in description:
        # A render that somehow lost the disclosure does not get to publish quietly.
        description += ("\n\nتنبيه: التعليق الصوتي في هذا الفيديو مُولَّد بالذكاء الاصطناعي، "
                        "والنص مكتوب لنا، والصور من مقتنيات عامة.")
    tags = [t.strip() for t in (meta_file.get("tags") or "").split(",") if t.strip()][:30]

    meta = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": str(meta_file.get("category_id") or "27"),
            "defaultLanguage": "ar",
            "defaultAudioLanguage": "ar",
        },
        "status": {
            "privacyStatus": PRIVACY,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
    }

    size = os.path.getsize("video.mp4")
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

    with open("video.mp4", "rb") as f:
        blob = f.read()
    req = urllib.request.Request(session, data=blob, headers={
        "Content-Type": "video/mp4",
        "Content-Length": str(size),
    }, method="PUT")
    with urllib.request.urlopen(req, timeout=1800) as r:
        res = json.loads(r.read().decode())

    vid = res["id"]
    url = "https://youtu.be/" + vid
    print("uploaded:", url, "(%s)" % PRIVACY)

    if os.path.exists("thumbnail.jpg"):
        try:
            with open("thumbnail.jpg", "rb") as f:
                img = f.read()
            req = urllib.request.Request(
                "https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId=" + vid,
                data=img,
                headers={"Authorization": "Bearer " + access,
                         "Content-Type": "image/jpeg",
                         "Content-Length": str(len(img))},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=180) as r:
                r.read()
            print("thumbnail set")
        except Exception as exc:
            print("thumbnail not set:", exc)

    with open("video_url.txt", "w") as f:
        f.write(url + "\n")


if __name__ == "__main__":
    main()
