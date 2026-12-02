#!/usr/bin/env python3
"""LiveAsaan Panel - v1 (stdlib only, no installs).

Server-side panel so small creators can go live THEMSELVES:
  broadcast cards (video + stream key + time limit) -> START ->
  ffmpeg (-re, loop) pushes the video file to YouTube Live over RTMP.
  No OBS, no PC left on - the server does the work.

Stream keys are kept in memory only and never written to disk.
Card settings (name/video/minutes) persist in cards.json (no keys).
Run:  python3 panel.py [port]     (default 8899, binds 127.0.0.1)
"""
import html, json, os, signal, socket, subprocess, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
VIDEOS = os.path.join(BASE, "videos")
CARDS_FILE = os.path.join(BASE, "cards.json")
os.makedirs(VIDEOS, exist_ok=True)

def load_cards():
    try:
        with open(CARDS_FILE) as f:
            return json.load(f)
    except Exception:
        return []

def save_cards():
    data = [{"id": c["id"], "name": c["name"], "video": c["video"], "mins": c["mins"]} for c in cards]
    with open(CARDS_FILE, "w") as f:
        json.dump(data, f)

cards = load_cards()          # each: id,name,video,mins + runtime: proc,started,key_tail,last_stop
for c in cards:
    c.update(proc=None, started=0, key_tail="", last_stop="")
_next = [max([c["id"] for c in cards], default=0) + 1]

def telemetry():
    cpu = 0.0
    try:
        with open("/proc/loadavg") as f:
            load1 = float(f.read().split()[0])
        cpu = min(100.0, load1 / max(1, os.cpu_count() or 1) * 100)
    except Exception:
        pass
    mem_pct, mem_txt = 0.0, ""
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":")
                info[k] = int(v.split()[0])
        total, avail = info["MemTotal"], info["MemAvailable"]
        mem_pct = (1 - avail / total) * 100
        mem_txt = f"{(total-avail)/1048576:.2f} / {total/1048576:.2f} GB"
    except Exception:
        pass
    live = sum(1 for c in cards if c["proc"] and c["proc"].poll() is None)
    slots = max(0, 6 - live)  # conservative estimate, same idea as pro panels
    return cpu, mem_pct, mem_txt, live, slots

def ensure_bridge():
    """Direct RTMP out of this server is reset by the egress setup; the local
    bridge (yt-bridge.js) tunnels it through the HTTP proxy. Start if needed."""
    try:
        with socket.create_connection(("127.0.0.1", 19351), timeout=1):
            return
    except OSError:
        pass
    subprocess.Popen(["node", os.path.join(BASE, "yt-bridge.js")],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    time.sleep(1)

def video_files():
    out = []
    for f in sorted(os.listdir(VIDEOS)):
        if f.lower().endswith((".mp4", ".mkv", ".mov")):
            out.append(f)
    return out

def duration_str(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "csv=p=0", path], capture_output=True, text=True, timeout=10)
        s = float(r.stdout.strip())
        return f"{int(s//60)}:{int(s%60):02d}"
    except Exception:
        return "?:??"

CSS = """body{font-family:system-ui;background:#faf3ea;color:#26221e;margin:0}
.wrap{max-width:1080px;margin:0 auto;padding:24px}
h1{margin:0 0 4px} small{color:#8a7f74}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px;margin-top:14px}
.card{background:#fff;border:1px solid #e7ddd2;border-radius:14px;padding:16px}
button{background:#f4633a;color:#fff;border:0;border-radius:10px;padding:10px 18px;font-weight:700;cursor:pointer}
button.stop{background:#26221e} button.del{background:#eee;color:#26221e;padding:8px 12px}
input,select{padding:9px;border:1px solid #d8cfc4;border-radius:8px;width:100%;margin:6px 0;box-sizing:border-box}
.on{color:#1d9e57;font-weight:700}.off{color:#c0392b;font-weight:700}
.bar{height:8px;background:#f0e6da;border-radius:6px;overflow:hidden}.bar i{display:block;height:100%;background:#f4633a}
.tele{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin:16px 0}
.tele .card{padding:12px 16px}.tele b{font-size:20px}"""

def page():
    cpu, mem_pct, mem_txt, live, slots = telemetry()
    vids = video_files()
    opts = "".join(f"<option>{html.escape(v)}</option>" for v in vids) or \
        '<option value="">(videos/ folder khali hai)</option>'
    cards_html = []
    for c in cards:
        alive = c["proc"] is not None and c["proc"].poll() is None
        elapsed = ""
        if alive:
            s = int(time.time() - c["started"])
            elapsed = f" • {s//3600}:{(s%3600)//60:02d}:{s%60:02d} se live"
        status = f'<span class="on">● LIVE{elapsed}</span>' if alive else '<span class="off">■ STOPPED</span>'
        last = f'<br><small>Last stop: {html.escape(c["last_stop"])}</small>' if c["last_stop"] else ""
        keyline = f'…{c["key_tail"]}' if c["key_tail"] else "(key START par dalegi)"
        btn = (f'<form method="post" action="/stop"><input type="hidden" name="id" value="{c["id"]}">'
               f'<button class="stop">■ STOP</button></form>') if alive else (
               f'<form method="post" action="/start"><input type="hidden" name="id" value="{c["id"]}">'
               f'<label><small>STREAM KEY</small></label><input name="key" type="password" required placeholder="••••••••••••">'
               f'<button>▶ START</button></form>')
        cards_html.append(f"""<div class="card"><h3 style="margin:0">{html.escape(c['name'])}</h3>
        {status}{last}<p><small>VIDEO</small><br>{html.escape(c['video'])} ({duration_str(os.path.join(VIDEOS, c['video']))})<br>
        <small>STREAM KEY</small><br>{keyline}<br><small>Limit: {c['mins'] if c['mins'] else '∞'} min</small></p>
        {btn}
        <form method="post" action="/delete" style="margin-top:8px"><input type="hidden" name="id" value="{c['id']}">
        <button class="del">🗑 Delete card</button></form></div>""")
    media = "".join(f"<li>{html.escape(v)} — {duration_str(os.path.join(VIDEOS, v))}</li>" for v in vids) or "<li><small>koi video nahi</small></li>"
    return f"""<!doctype html><meta charset="utf-8"><title>LiveAsaan Panel</title><style>{CSS}</style>
<div class="wrap"><h1>📡 LiveAsaan <small>STUDIO</small></h1>
<small>Apni live, apne haath se — server chalata hai, OBS nahi chahiye.</small>
<div class="tele">
<div class="card"><small>CPU</small><br><b>{cpu:.1f}%</b><div class="bar"><i style="width:{cpu:.0f}%"></i></div></div>
<div class="card"><small>MEMORY</small><br><b>{mem_pct:.1f}%</b><div class="bar"><i style="width:{mem_pct:.0f}%"></i></div><small>{mem_txt}</small></div>
<div class="card"><small>ABHI LIVE</small><br><b>{live}</b></div>
<div class="card"><small>AUR SLOTS (andaza)</small><br><b>{slots} aur</b></div>
</div>
<div class="card"><h3 style="margin-top:0">+ New Broadcast</h3>
<form method="post" action="/create">
<label><small>NAAM</small></label><input name="name" required placeholder="e.g. Meri Pehli Live">
<label><small>VIDEO</small></label><select name="video">{opts}</select>
<label><small>TIME LIMIT (minute) — khali = bina limit</small></label><input name="mins" type="number" min="1" placeholder="e.g. 690">
<button>Card banao</button></form></div>
<h2>Active Broadcasts</h2><div class="grid">{''.join(cards_html) or '<small>Abhi koi card nahi — upar se pehla card banao.</small>'}</div>
<div class="card" style="margin-top:16px"><h3 style="margin-top:0">🎞 Media Library ({len(vids)})</h3><ul>{media}</ul></div>
</div>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, body):
        b = body.encode()
        self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def _back(self):
        self.send_response(303); self.send_header("Location", "/"); self.end_headers()
    def _form(self):
        return parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
    def _find(self, q):
        cid = int((q.get("id") or ["0"])[0] or 0)
        return next((c for c in cards if c["id"] == cid), None)
    def do_GET(self):
        self._send(page())
    def do_POST(self):
        q = self._form(); path = urlparse(self.path).path
        if path == "/create":
            name = (q.get("name") or ["New Stream"])[0].strip() or "New Stream"
            video = (q.get("video") or [""])[0]
            mins = (q.get("mins") or [""])[0]
            if video:
                cards.append({"id": _next[0], "name": name, "video": os.path.basename(video),
                              "mins": int(mins) if mins.isdigit() else "",
                              "proc": None, "started": 0, "key_tail": "", "last_stop": ""})
                _next[0] += 1; save_cards()
        elif path == "/start":
            c = self._find(q); key = (q.get("key") or [""])[0].strip()
            full = os.path.join(VIDEOS, c["video"]) if c else ""
            if c and key and os.path.isfile(full) and not (c["proc"] and c["proc"].poll() is None):
                ensure_bridge()
                cmd = ["ffmpeg", "-re", "-stream_loop", "-1", "-i", full]
                if c["mins"]:
                    cmd += ["-t", str(int(c["mins"]) * 60)]
                cmd += ["-c", "copy", "-f", "flv", f"rtmp://127.0.0.1:19351/live2/{key}"]
                c["proc"] = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                             start_new_session=True)
                c["started"] = time.time(); c["key_tail"] = key[-4:]; c["last_stop"] = ""
        elif path == "/stop":
            c = self._find(q)
            if c and c["proc"] and c["proc"].poll() is None:
                os.killpg(os.getpgid(c["proc"].pid), signal.SIGTERM)
                c["last_stop"] = "Manual stop"
        elif path == "/delete":
            c = self._find(q)
            if c:
                if c["proc"] and c["proc"].poll() is None:
                    os.killpg(os.getpgid(c["proc"].pid), signal.SIGTERM)
                cards.remove(c); save_cards()
        # auto-stop note for finished processes
        for c in cards:
            if c["proc"] and c["proc"].poll() is not None and c["started"] and not c["last_stop"]:
                c["last_stop"] = "Auto-stopped (limit ya stream end)"
                c["started"] = 0
        self._back()

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8899
    print(f"LiveAsaan panel on http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
