# LiveAsaan Panel — apni live, apne haath se
**Built: 2 Dec 2026 (new — FRONTIER//26 entry; loop + 12-hour auto-stop added 3 Dec 2026)**
Idea (user's own, from her Instagram Live experience + a StreamPanel Pro
screenshot she showed): small creators cannot go live from a PC / with a
pre-made video without learning OBS or depending on someone else's panel.
LiveAsaan = a simple server panel: card banao -> video + stream key ->
START -> server pushes the video to YouTube Live. No OBS, no PC left on.

## Run
```
python3 panel.py 8899   # http://127.0.0.1:8899
```
Videos go in `videos/` (or upload from Media Library — chunked upload with auto-retry, thumbnail auto-generated). A card's stream key is saved with the card (shown masked), so it only has to be typed once.

## Accounts (added 2 Dec 2026)
Every user signs up with their own email + password (hashed, per-user salt) and sees ONLY their own videos, cards and stream keys — each account has its own private folders on the server. The first account created claims the starter library. Logins are saved on disk, so they survive panel restarts and stay open on 2–3 devices at the same time. Uploads are resumable: if the page is closed mid-upload, picking the same file again continues where it stopped. The whole panel speaks 11 languages (English, Roman Urdu, Urdu, Hindi, Arabic, Spanish, French, German, Portuguese, Turkish, Indonesian) via a YouTube-style dropdown in Admin & Settings.

## Loop + 12-hour auto-stop (added 3 Dec 2026)
Whatever the video's length — small or big — a live now runs for up to 12 hours: the video loops seamlessly (`-stream_loop -1`) and the stream stops BY ITSELF at the 12-hour cap (`-t 43200` on the ffmpeg output; a card's own shorter limit, when set, still wins). Manual STOP works at any time as before, and when the cap ends the stream the card flips back to START on its own. No UI changes. Verified 3 Dec 2026 in a sandbox copy (local file sink, fake key): 20s clip looped continuously past 90s of output (frames checked at the loop points), stream self-stopped at the test cap, manual STOP mid-loop killed it instantly, login/media/card/key-prefill regressions all passed. The same change was then applied to the live panel and its ffmpeg command verified by dry run (`-t 43200` present).

## Verified 2 Dec 2026 (local test, dummy key)
- Page renders: telemetry (CPU / memory / live count / slots), media library with durations
- Card create + persist (cards.json, keys saved masked with the card), START spawns ffmpeg and shows LIVE + elapsed timer, STOP kills it, delete works, log clean
- Panel now: dark theme, collapsible left sidebar (Active Broadcasts / Media Library / Admin & Settings), English | Roman Urdu toggle, chunked uploads, per-card thumbnails, CPU/Memory bars coloured by real state
- VERIFIED 2 Dec 2026: real YouTube ingest — user's PRIVATE test stream, full 120s, no errors, auto-ended; user confirmed on her side "chali thi, band ho gai". Direct RTMP out of this box is reset (egress proxy only) — route is yt-bridge.js (proxy CONNECT tunnel to a.rtmp.youtube.com:1935); panel.py auto-starts the bridge on START. (Note: the panel now saves a card's key with the card — so please reset the test key in Studio, as in Next #1.)

## Next
1. Stream key used in the 2 Dec Private test: reset in YouTube Studio — DONE by user 2 Dec 2026.
2. Keep the repo in sync after panel changes — this README + panel.py are the current copies: https://github.com/xtaleora-create/liveasaan
3. Demo video (2-4 min) + FRONTIER//26 submission on 5 Dec 2026 (deadline ~12 Dec).
Note: FRONTIER//26 is the target for this entry — GenHacks is students-only and the user is not a student, so it is not submitted there.
