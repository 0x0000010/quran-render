# أثر — Arabic history channel pipeline

One command takes the next story in `stories.json` to a published video.

    python3 pipeline.py --format short          # daily Short, 1080x1920
    python3 pipeline.py --format long           # weekly documentary, 1920x1080
    python3 pipeline.py --id short-ain-jalut --no-upload

## What each piece does

- `stories.json` — the story bank. Each entry carries the written script (a list
  of Arabic sentences), a picture brief per scene, the title, the description and
  the tags. Scripts are written, not generated: the pipeline never invents text.
- `pipeline.py` — picks the next ready story, builds the payload, renders, uploads,
  marks the story published and appends to `published.jsonl`.
- `story.py` — the renderer. Narration through edge-tts (sentence by sentence),
  word-timed burned-in Arabic captions, Ken Burns stills cut on sentence
  boundaries, title card, brand line, cover, `CREDITS.txt`, `video_meta.json`.
- `upload.py` — YouTube Data API insert with the synthetic-media flag, thumbnail,
  category 27, Arabic language.

## Scene images

Only licence-clean, keyless sources: the Cleveland Museum of Art Open Access API
(CC0) and the Library of Congress Prints and Photographs (no known
restrictions). Wikimedia, the Met and Openverse do not answer from here.

A scene is one of:

    "egyptian temple"                          search phrase
    ["mamluk", "cairo"]                        phrases, tried in order
    {"cma": "114235", "dept": "Islamic Art"}   one object, with a collection guard
    {"cma": "...", "crop": [x0,y0,x1,y1]}      plus a window into the page

`dept` is a guard: an object from another collection is refused, so a scene
declared for Islamic history cannot quietly show a pre-Columbian figurine
because the title said "warrior".

## Disclosure

Every description ends with the synthetic-voice disclosure, and `upload.py` sets
`status.containsSyntheticMedia`. The credits for every image are written into the
description automatically.

## Publishing

`.github/workflows/publish.yml` runs the pipeline on a schedule (daily Short,
Friday long-form). It stays inert until the repository variable
`PUBLISH_ENABLED` is `true`; until then it runs only on manual dispatch.
