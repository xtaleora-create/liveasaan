# LiveAsaan Panel — apni live, apne haath se
**Built: 2 Dec 2026 (new, for GenHacks — deadline 26 Dec 2026)**
Idea (user's own, from her Instagram Live experience + a StreamPanel Pro
screenshot she showed): small creators cannot go live from a PC / with a
pre-made video without learning OBS or depending on someone else's panel.
LiveAsaan = a simple server panel: card banao -> video + stream key ->
START -> server pushes the video to YouTube Live. No OBS, no PC left on.

## Run
```
python3 panel.py 8899   # http://127.0.0.1:8899
```
Videos go in `videos/`. Stream keys live in memory only — never saved.

## Verified 2 Dec 2026 (local test, dummy key)
- Page renders: telemetry (CPU / memory / live count / slots), media library with durations
- Card create + persist (cards.json, no keys), START spawns ffmpeg and shows LIVE + elapsed timer, STOP kills it, delete works, log clean
- VERIFIED 2 Dec 2026: real YouTube ingest — user's PRIVATE test stream, full 120s, no errors, auto-ended; user confirmed on her side "chali thi, band ho gai". Direct RTMP out of this box is reset (egress proxy only) — route is yt-bridge.js (proxy CONNECT tunnel to a.rtmp.youtube.com:1935); panel.py auto-starts the bridge on START. Key was used transiently for this test only, never saved; user to reset it in Studio.

## Next
1. User creates a Private test stream in YouTube Studio -> secure key hand-off -> 2-min Private test live -> stop -> she resets the key.
2. New GitHub repo `liveasaan` under xtaleora-create (user creates repo, uploads panel.py + README, same flow as storyspark-ai).
3. Demo video (2-4 min) + GenHacks submission by ~24 Dec.
Note: SLAY HACKS (7 Dec) requires clear AI use — this panel's core is not AI, so GenHacks is the honest target.
