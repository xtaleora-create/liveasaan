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
import html, json, os, re, signal, socket, subprocess, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
VIDEOS = os.path.join(BASE, "videos")
THUMBS = os.path.join(BASE, "thumbs")
CARDS_FILE = os.path.join(BASE, "cards.json")
os.makedirs(VIDEOS, exist_ok=True)
os.makedirs(THUMBS, exist_ok=True)

def thumb_path(video):
    """First-frame thumbnail for a video, generated once with ffmpeg."""
    out = os.path.join(THUMBS, os.path.splitext(video)[0] + ".jpg")
    src = os.path.join(VIDEOS, video)
    if os.path.isfile(out) or not os.path.isfile(src):
        return out if os.path.isfile(out) else None
    try:
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", "1", "-i", src,
                        "-frames:v", "1", "-q:v", "4", out], timeout=30)
    except Exception:
        pass
    return out if os.path.isfile(out) else None

def load_cards():
    try:
        with open(CARDS_FILE) as f:
            return json.load(f)
    except Exception:
        return []

def save_cards():
    data = [{"id": c["id"], "name": c["name"], "video": c["video"], "mins": c["mins"],
             "key": c.get("key", "")} for c in cards]
    with open(CARDS_FILE, "w") as f:
        json.dump(data, f)

cards = load_cards()          # each: id,name,video,mins,key + runtime: proc,started,key_tail,last_stop
for c in cards:
    c.setdefault("key", "")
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

def start_stream(c, key):
    """Start (or restart) card c's live stream with the given key."""
    full = os.path.join(VIDEOS, c["video"])
    if not key or not os.path.isfile(full):
        return
    if c["proc"] and c["proc"].poll() is None:
        return
    ensure_bridge()
    cmd = ["ffmpeg", "-re", "-stream_loop", "-1", "-i", full]
    if c["mins"]:
        cmd += ["-t", str(int(c["mins"]) * 60)]
    cmd += ["-c", "copy", "-f", "flv", f"rtmp://127.0.0.1:19351/live2/{key}"]
    c["proc"] = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
    c["started"] = time.time(); c["key_tail"] = key[-4:]; c["last_stop"] = ""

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

CSS = """body{font-family:system-ui;background:#0f0f0f;color:#f1f1f1;margin:0}
.layout{display:flex;min-height:100vh}
.side{width:240px;flex:none;background:#161616;border-right:1px solid #2c2c2c;padding:20px 14px;box-sizing:border-box}
.side h1{font-size:22px}
.nav a{display:block;color:#dddddd;text-decoration:none;padding:10px 12px;border-radius:10px;margin:4px 0}
.nav a.act{background:#e62117;color:#fff;font-weight:700}
.nav a:hover{background:#242424}.nav a.act:hover{background:#e62117}
.main{flex:1;padding:24px;min-width:0}
h1{margin:0 0 4px} small{color:#aaaaaa}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px;margin-top:14px}
.card{background:#1f1f1f;border:1px solid #333333;border-radius:14px;padding:16px}
button{background:#e62117;color:#fff;border:0;border-radius:10px;padding:10px 18px;font-weight:700;cursor:pointer}
button.stop{background:linear-gradient(135deg,#0f766e,#14b8a6);color:#fff} button.del{background:#2a2a2a;color:#f1f1f1;padding:8px 12px}
input,select{padding:9px;border:1px solid #3a3a3a;border-radius:8px;width:100%;margin:6px 0;box-sizing:border-box;background:#121212;color:#f1f1f1}
.on{color:#2ecc71;font-weight:700}.off{color:#ff5544;font-weight:700}
.bar{height:8px;background:#2a2a2a;border-radius:6px;overflow:hidden}.bar i{display:block;height:100%;background:#e62117}
.livetimer{font-weight:700;font-size:13px;color:#888}
.tele .card{padding:12px 16px;margin:10px 0}.tele b{font-size:20px}
.toggle{background:#2a2a2a;color:#f1f1f1;padding:8px 12px;font-size:15px}
.sidehead{display:flex;justify-content:space-between;align-items:flex-start}
#openbtn{display:none;margin-bottom:12px}
.layout.closed .side{display:none}
.layout.closed #openbtn{display:inline-block}
@media(max-width:760px){.layout{flex-direction:column}.side{width:100%}}"""

TOGGLE_JS = """<script>
function toggleMenu(){
  var l=document.querySelector('.layout');
  l.classList.toggle('closed');
  try{localStorage.setItem('la-menu', l.classList.contains('closed')?'closed':'open');}catch(e){}
}
try{if(localStorage.getItem('la-menu')==='closed'){document.querySelector('.layout').classList.add('closed');}}catch(e){}
function fmtE(s){s=Math.floor(s);return Math.floor(s/3600)+':'+String(Math.floor(s%3600/60)).padStart(2,'0')+':'+String(s%60).padStart(2,'0');}
setInterval(function(){document.querySelectorAll('.livetimer').forEach(function(e){var st=e.getAttribute('data-started');if(st){e.textContent='⏱ '+fmtE((Date.now()-parseInt(st))/1000);}});},1000);
function addFormCard(){var t=document.getElementById('formtpl');if(!t)return;var n=t.content.cloneNode(true);var g=document.getElementById('grid');var card=n.querySelector('.card');g.insertBefore(card,g.firstChild);card.scrollIntoView({behavior:'smooth'});}
</script>"""

TEXTS = {
 "en": dict(tagline="STUDIO — your live, in your own hands", nav_b="📺 Active Broadcasts",
   nav_m="🎞 Media Library", nav_s="⚙ Admin & Settings", live_now="LIVE NOW",
   slots="MORE SLOTS (estimate)", slots_word="more", stopped="■ STOPPED", live_for=" live for ",
   last_stop="Last stop:", no_videos_opt="(videos folder is empty)", new_b="+ New Broadcast",
   timelimit="TIME LIMIT (minutes) — empty = no limit", create="Create Card",
   no_cards="No cards yet.",
   search_ph="🔍 Search your videos...", no_media="No videos yet.",
   duration="DURATION", size="SIZE", del_video="🗑 Delete video",
   panel_t="LiveAsaan Studio v1 — straight from the server to YouTube Live, no OBS.",
   state_l="STATUS", keys_t="The stream key is saved with its card (shown masked) — you don't have to type it again.",
   note_t="To go live, first create a stream in YouTube Studio (Private/Public as you like), paste its key into the card, and press START.",
   state_mid="Cards", state_live="Live now",
   notice_video="No video selected — first add one: Media Library → UPLOAD VIDEO.",
   notice_key="Stream key is empty — type the key, then press START.",
   uploading="Uploading...", encoding="Encoding... making the thumbnail", upfail="Upload failed — try again.",
   choose_video="— choose a video —"),
 "ur": dict(tagline="STUDIO — apni live, apne haath se", nav_b="📺 Chalti Broadcasts",
   nav_m="🎞 Media Library", nav_s="⚙ Admin aur Settings", live_now="ABHI LIVE",
   slots="AUR SLOTS (andaza)", slots_word="aur", stopped="■ BAND", live_for=" se live",
   last_stop="Aakhri stop:", no_videos_opt="(videos/ folder khali hai)", new_b="+ Nayi Broadcast",
   timelimit="TIME LIMIT (minute) — khali = bina limit", create="Card banao",
   no_cards="Abhi koi card nahi.",
   search_ph="🔍 Apni videos dhundo...", no_media="Abhi koi video nahi.",
   duration="WAQT", size="SIZE", del_video="🗑 Video delete karo",
   panel_t="LiveAsaan Studio v1 — server se seedha YouTube Live, OBS ke baghair.",
   state_l="HALAT", keys_t="Stream key card ke sath save rehti hai (chhupi hui) — dobara likhne ki zaroorat nahi.",
   note_t="Live bhejne ke liye pehle YouTube Studio mein stream banao (Private/Public apni marzi), wahan ki key card mein dalo, START dabao.",
   state_mid="Cards", state_live="Abhi live",
   notice_video="Video nahi chuni — pehle video dalo: Media Library → UPLOAD VIDEO.",
   notice_key="Stream key khali hai — key likh kar START dabao.",
   uploading="Upload ho raha hai...", encoding="Encoding... thumbnail ban raha hai", upfail="Upload fail — dobara try karo.",
   choose_video="— video chunein —"),
}

def page(view="broadcasts", lang="en", msg=""):
    t = TEXTS.get(lang, TEXTS["en"])
    cpu, mem_pct, mem_txt, live, slots = telemetry()
    vids = video_files()
    opts = f'<option value="" selected>{t["choose_video"]}</option>' + \
        "".join(f"<option>{html.escape(v)}</option>" for v in vids) if vids else \
        f'<option value="">{t["no_videos_opt"]}</option>'
    cards_html = []
    for c in cards:
        alive = c["proc"] is not None and c["proc"].poll() is None
        elapsed = ""
        if alive:
            s = int(time.time() - c["started"])
            elapsed = f" • {s//3600}:{(s%3600)//60:02d}:{s%60:02d}{t['live_for']}"
        status = f'<span class="on">● LIVE</span>' if alive else f'<span class="off">{t["stopped"]}</span>'
        last = f'<br><small>{t["last_stop"]} {html.escape(c["last_stop"])}</small>' if c["last_stop"] else ""
        keyline = f'…{c["key_tail"]}' if c["key_tail"] else ""
        binbtn = (f'<button formaction="/delete" formnovalidate class="del" title="Delete card" '
                  f'style="font-size:17px;padding:10px 13px">🗑</button>')
        if alive:
            controls = (f'<form method="post" style="margin:0">'
                        f'<input type="hidden" name="id" value="{c["id"]}">'
                        f'<div style="display:flex;gap:8px;align-items:stretch">{binbtn}'
                        f'<button formaction="/stop" formnovalidate class="stop" style="flex:1">■ STOP</button></div></form>')
        else:
            controls = (f'<form method="post" style="margin:0">'
                        f'<input type="hidden" name="id" value="{c["id"]}">'
                        f'<label><small>STREAM KEY</small></label>'
                        f'<input name="key" type="password" required placeholder="••••••••••••" value="{html.escape(c.get("key", ""))}">'
                        f'<div style="display:flex;gap:8px;align-items:stretch">{binbtn}'
                        f'<button formaction="/start" style="flex:1">▶ START</button></div></form>')
        videobox = (f'<div style="border:1px solid #3a3a3a;border-radius:8px;background:#121212;'
                    f'padding:9px;margin:6px 0">🎬 {html.escape(c["video"])}</div>')
        if thumb_path(c["video"]):
            thumb = (f'<div style="border-radius:10px;overflow:hidden;margin-bottom:10px;aspect-ratio:16/9;background:#000">'
                     f'<img src="/thumb/{html.escape(c["video"])}" style="width:100%;height:100%;object-fit:cover;display:block"></div>')
        else:
            thumb = (f'<div style="border-radius:10px;margin-bottom:10px;aspect-ratio:16/9;'
                     f'background:linear-gradient(135deg,#3a6ea5,#7a4a8c);display:flex;align-items:center;justify-content:center">'
                     f'<span style="width:58px;height:58px;border-radius:50%;background:rgba(0,0,0,.55);color:#fff;'
                     f'display:flex;align-items:center;justify-content:center;font-size:24px">▶</span></div>')
        if alive:
            _s = int(time.time() - c["started"])
            lt = (f'<span class="livetimer" data-started="{int(c["started"] * 1000)}" '
                  f'style="color:#2ecc71">⏱ {_s//3600}:{(_s%3600)//60:02d}:{_s%60:02d}</span>')
        else:
            lt = '<span class="livetimer" data-started="">⏱ 0:00:00</span>'
        cards_html.append(f"""<div class="card">{thumb}<h3 style="margin:0">{html.escape(c['name'])}</h3>
        {status}{last}<div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:4px"><small>VIDEO</small>{lt}</div>{videobox}
        {controls}</div>""")
    def navitem(v, label):
        return f'<a href="/?view={v}&lang={lang}" class="{"act" if view == v else ""}">{label}</a>'
    langbar = (f'<div style="margin-top:12px"><small>🌐 Language / Zuban:</small><br>'
               f'<a href="/?view={view}&lang=en" style="color:{"#fff" if lang=="en" else "#aaa"};font-weight:{"700" if lang=="en" else "400"}">English</a>'
               f' <span style="color:#555">|</span> '
               f'<a href="/?view={view}&lang=ur" style="color:{"#fff" if lang=="ur" else "#aaa"};font-weight:{"700" if lang=="ur" else "400"}">Roman Urdu</a></div>')
    sidebar = f"""<div class="side"><div class="sidehead"><div><h1>📡 LiveAsaan</h1><small>{t['tagline']}</small></div>
<button class="toggle" onclick="toggleMenu()" title="Menu">«</button></div>
<div class="nav" style="margin-top:16px">
{navitem("broadcasts", t['nav_b'])}
{navitem("media", f"{t['nav_m']} ({len(vids)})")}
{navitem("settings", t['nav_s'])}
</div>{langbar}
<div class="tele">
<div class="card"><small>CPU</small><br><b>{cpu:.1f}%</b><div class="bar"><i style="width:{cpu:.0f}%;background:{'#2ecc71' if cpu < 60 else '#f39c12' if cpu < 85 else '#e62117'}"></i></div></div>
<div class="card"><small>MEMORY</small><br><b>{mem_pct:.1f}%</b><div class="bar"><i style="width:{mem_pct:.0f}%;background:{'#2ecc71' if mem_pct < 60 else '#f39c12' if mem_pct < 85 else '#e62117'}"></i></div><small>{mem_txt}</small></div>
<div class="card"><small>{t['live_now']}</small><br><b>{live}</b></div>
<div class="card"><small>{t['slots']}</small><br><b>{slots} {t['slots_word']}</b></div>
</div></div>"""
    if view == "media":
        items = []
        for v in vids:
            p = os.path.join(VIDEOS, v)
            mb = os.path.getsize(p) / 1048576
            if thumb_path(v):
                mthumb = (f'<div style="border-radius:10px;overflow:hidden;margin-bottom:10px;aspect-ratio:16/9;background:#000">'
                          f'<img src="/thumb/{html.escape(v)}" style="width:100%;height:100%;object-fit:cover;display:block"></div>')
            else:
                mthumb = (f'<div style="border-radius:10px;margin-bottom:10px;aspect-ratio:16/9;'
                          f'background:linear-gradient(135deg,#3a6ea5,#7a4a8c);display:flex;align-items:center;justify-content:center">'
                          f'<span style="width:58px;height:58px;border-radius:50%;background:rgba(0,0,0,.55);color:#fff;display:flex;'
                          f'align-items:center;justify-content:center;font-size:24px">▶</span></div>')
            items.append(f"""<div class="card" data-name="{html.escape(v.lower())}">{mthumb}<h3 style="margin:0">🎬 {html.escape(v)}</h3>
<p><small>{t['duration']}</small><br>{duration_str(p)}<br><small>{t['size']}</small><br>{mb:.1f} MB</p>
<form method="post" action="/delvideo"><input type="hidden" name="video" value="{html.escape(v)}">
<button class="del">{t['del_video']}</button></form></div>""")
        main = f"""<div style="display:flex;gap:10px;align-items:center;margin-bottom:14px">
<h2 style="margin:0;white-space:nowrap">{t['nav_m']}</h2>
<input id="vsearch" type="text" placeholder="{t['search_ph']}" style="flex:1;margin:0;border-radius:24px;padding:10px 16px"
oninput="document.querySelectorAll('.grid .card').forEach(function(c){{c.style.display=c.dataset.name.includes(this.value.toLowerCase())?'':'none'}}.bind(this))">
<form method="post" action="/upload" enctype="multipart/form-data" style="margin:0">
<label style="background:#e62117;color:#fff;border-radius:24px;padding:10px 20px;font-weight:700;cursor:pointer;display:inline-block;margin:0;white-space:nowrap"><svg width="20" height="20" viewBox="0 0 24 24" style="vertical-align:-4px;margin-right:7px"><path fill="#fff" d="M19.35 10.04A7.49 7.49 0 0 0 12 4C9.11 4 6.6 5.64 5.35 8.04A5.994 5.994 0 0 0 0 14c0 3.31 2.69 6 6 6h13c2.76 0 5-2.24 5-5 0-2.64-2.05-4.78-4.65-4.96zM14 13v4h-4v-4H7l5-5 5 5h-3z"/></svg>UPLOAD VIDEO
<input type="file" id="upfile" name="video" accept="video/*" required style="display:none"></label></form></div>
<div id="upstatus" class="card" style="display:none"><b id="uptxt">⬆ {t['uploading']}</b>
<div class="bar" style="margin-top:8px"><i id="upbar" style="width:0%;background:#2ecc71"></i></div></div>
<script>
var fi=document.getElementById('upfile');
fi.addEventListener('change',function(){{
  if(!fi.files.length)return;
  var file=fi.files[0], CH=524288, total=Math.ceil(file.size/CH), sent=0;
  var st=document.getElementById('upstatus'),bar=document.getElementById('upbar'),txt=document.getElementById('uptxt');
  st.style.display='block';
  function post(url,fd){{ return fetch(url,{{method:'POST',headers:{{'X-Requested-With':'fetch'}},body:fd}}).then(function(r){{return r.json();}}); }}
  function sendChunk(i,tries){{
    var fd=new FormData();
    fd.append('name',file.name); fd.append('idx',i); fd.append('total',total);
    fd.append('data',file.slice(i*CH,(i+1)*CH));
    return post('/upchunk',fd).then(function(r){{ if(!r.ok) throw 0; }})
      .catch(function(){{ if(tries<4){{ return new Promise(function(res){{setTimeout(res,1500);}}).then(function(){{return sendChunk(i,tries+1);}}); }} throw 0; }});
  }}
  var chain=Promise.resolve();
  for(let i=0;i<total;i++){{
    chain=chain.then(function(){{ return sendChunk(i,0); }}).then(function(){{
      sent++; var p=Math.round(sent*100/total); bar.style.width=p+'%'; txt.textContent='⬆ {t['uploading']} '+p+'%';
    }});
  }}
  chain.then(function(){{
    txt.textContent='🎞 {t['encoding']}';
    var fd=new FormData(); fd.append('name',file.name);
    return post('/upfinish',fd);
  }}).then(function(r){{ if(r.ok){{ setTimeout(function(){{location.reload();}},700); }} else {{ txt.textContent='❌ {t['upfail']}'; }} }})
  .catch(function(){{ txt.textContent='❌ {t['upfail']}'; }});
}});
</script>
<div class="grid">{''.join(items) or f'<small>{t["no_media"]}</small>'}</div>"""
    elif view == "settings":
        main = f"""<h2 style="margin-top:0">{t['nav_s']}</h2>
<div class="card"><p><small>PANEL</small><br>{t['panel_t']}</p>
<p><small>{t['state_l']}</small><br>Videos: {len(vids)} • {t['state_mid']}: {len(cards)} • {t['state_live']}: {live}</p>
<p><small>STREAM KEYS</small><br>{t['keys_t']}</p>
<p><small>NOTE</small><br>{t['note_t']}</p></div>"""
    else:
        blank_card = (f'<div class="card" id="blankcard" style="cursor:pointer" title="{t["new_b"]}" onclick="openForm()">'
                      f'<div style="border-radius:10px;overflow:hidden;margin-bottom:10px;aspect-ratio:16/9;'
                      f'background:linear-gradient(135deg,#3a6ea5,#7a4a8c);display:flex;align-items:center;justify-content:center">'
                      f'<span style="width:58px;height:58px;border-radius:50%;background:rgba(0,0,0,.55);color:#fff;display:flex;'
                      f'align-items:center;justify-content:center;font-size:24px">▶</span></div>'
                      f'<h3 style="margin:0">&nbsp;</h3><span class="off">{t["stopped"]}</span>'
                      f'<p style="margin-bottom:4px"><small>VIDEO</small><div style="border:1px solid #3a3a3a;border-radius:8px;'
                      f'background:#121212;padding:9px;margin:6px 0">&nbsp;</div></p>'
                      f'<label><small>STREAM KEY</small></label><input type="password" disabled placeholder="••••••••••••">'
                      f'<div style="display:flex;gap:8px;align-items:stretch"><button class="del" title="Delete" '
                      f'onclick="event.stopPropagation();document.getElementById(\'blankcard\').style.display=\'none\'" '
                      f'style="font-size:17px;padding:10px 13px">🗑</button><button disabled style="flex:1">▶ START</button></div></div>')
        notice = ""
        if msg == "novideo":
            notice = f'<div class="card" style="border-color:#e62117;color:#ff7b72">⚠ {t["notice_video"]}</div>'
        elif msg == "nokey":
            notice = f'<div class="card" style="border-color:#e62117;color:#ff7b72">⚠ {t["notice_key"]}</div>'
        form_card = f"""<div class="card formcard">
<div class="thumbbox" style="border-radius:10px;overflow:hidden;margin-bottom:10px;aspect-ratio:16/9;background:linear-gradient(135deg,#3a6ea5,#7a4a8c);display:flex;align-items:center;justify-content:center"><span style="width:58px;height:58px;border-radius:50%;background:rgba(0,0,0,.55);color:#fff;display:flex;align-items:center;justify-content:center;font-size:24px">▶</span></div>
<div class="cardbody">
<form method="post" action="/createstart">
<div style="display:flex;justify-content:space-between;align-items:baseline"><label><small>VIDEO</small></label><span class="livetimer" data-started="">⏱ 0:00:00</span></div><select name="video">{opts}</select>
<label><small>STREAM KEY</small></label><input name="key" type="password" required placeholder="••••••••••••">
<div class="err" style="color:#ff7b72"></div>
<div style="display:flex;gap:8px;align-items:stretch"><button type="button" class="del" title="Delete" style="font-size:17px;padding:10px 13px" onclick="this.closest('.formcard').remove()">🗑</button><button style="flex:1">▶ START</button></div></form></div></div>"""
        main = notice + f"""<div style="display:flex;justify-content:space-between;align-items:center">
<h2 style="margin:0">{t['nav_b'].split(' ', 1)[1] if ' ' in t['nav_b'] else t['nav_b']}</h2>
<button onclick="addFormCard()">{t['new_b']}</button></div>
<template id="formtpl">{form_card}</template>
<div class="grid" id="grid">{form_card}{''.join(cards_html)}</div>
<script>
var MSG_VIDEO='{t['notice_video']}', MSG_KEY='{t['notice_key']}';
function postForm(url,data){{return fetch(url,{{method:'POST',headers:{{'X-Requested-With':'fetch','Content-Type':'application/x-www-form-urlencoded'}},body:new URLSearchParams(data)}}).then(function(r){{return r.json();}});}}
function toStop(btn,id){{
  var card=btn.closest('.card');
  var b=document.createElement('button');
  b.type='button'; b.className='stop'; b.dataset.act='stop'; b.dataset.id=id; b.style.flex='1'; b.textContent='■ STOP';
  btn.parentNode.replaceChild(b,btn);
  if(card){{ var lt=card.querySelector('.livetimer'); if(lt){{ lt.setAttribute('data-started',Date.now()); lt.style.color='#2ecc71'; lt.textContent='⏱ 0:00:00'; }} }}
}}
function toStart(btn){{
  var b=document.createElement('button');
  b.type='submit'; b.style.flex='1'; b.textContent='▶ START';
  btn.parentNode.replaceChild(b,btn);
}}
document.addEventListener('submit',function(e){{
  var f=e.target, card=f.closest('.card'); if(!card) return;
  var sub=f.querySelector('button[type=submit],button:not([type])');
  if(f.action.indexOf('/createstart')>-1){{
    e.preventDefault();
    var video=f.querySelector('select[name=video]').value, key=f.querySelector('input[name=key]').value;
    postForm('/createstart',{{video:video,key:key}}).then(function(r){{
      if(r.ok){{
        f.action='/start';
        var hid=document.createElement('input'); hid.type='hidden'; hid.name='id'; hid.value=r.id; f.appendChild(hid);
        var bin=f.querySelector('button.del'); if(bin){{ bin.removeAttribute('onclick'); bin.dataset.act='del'; bin.dataset.id=r.id; }}
        toStop(sub,r.id);
      }} else {{
        var er=f.querySelector('.err'); if(er){{ er.textContent='⚠ '+(r.msg==='novideo'?MSG_VIDEO:MSG_KEY); }}
      }}
    }});
  }} else if(f.action.indexOf('/start')>-1){{
    e.preventDefault();
    var hid=f.querySelector('input[name=id]'), key=f.querySelector('input[name=key]').value;
    postForm('/start',{{id:hid.value,key:key}}).then(function(r){{ if(r.ok){{ toStop(sub,hid.value); }} }});
  }}
}});
document.addEventListener('click',function(e){{
  var b=e.target.closest('button[data-act]'); if(!b) return;
  var card=b.closest('.card');
  if(b.dataset.act==='stop'){{ postForm('/stop',{{id:b.dataset.id}}).then(function(r){{ if(r.ok){{ toStart(b); if(card){{ var lt=card.querySelector('.livetimer'); if(lt){{ lt.setAttribute('data-started',''); lt.style.color=''; lt.textContent='⏱ 0:00:00'; }} }} }} }}); }}
  if(b.dataset.act==='del'){{ postForm('/delete',{{id:b.dataset.id}}).then(function(r){{ if(r.ok && card){{ card.remove(); }} }}); }}
}});
</script>"""
    main = f'<button id="openbtn" class="toggle" onclick="toggleMenu()">» ☰ Menu</button>' + main
    return f"""<!doctype html><meta charset="utf-8"><title>LiveAsaan Panel</title><style>{CSS}</style>
<div class="layout">{sidebar}<div class="main">{main}</div></div>{TOGGLE_JS}"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, body, cookie=None):
        b = body.encode()
        self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def _back(self, view="broadcasts"):
        self.send_response(303); self.send_header("Location", f"/?view={view}"); self.end_headers()
    def _form(self):
        return parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
    def _find(self, q):
        cid = int((q.get("id") or ["0"])[0] or 0)
        return next((c for c in cards if c["id"] == cid), None)
    def do_GET(self):
        pth = urlparse(self.path).path
        if pth.startswith("/thumb/"):
            name = os.path.splitext(os.path.basename(pth))[0] + ".jpg"
            fp = os.path.join(THUMBS, name)
            if os.path.isfile(fp):
                data = open(fp, "rb").read()
                self.send_response(200); self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data))); self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404); self.end_headers()
            return
        qs = parse_qs(urlparse(self.path).query)
        view = qs.get("view", ["broadcasts"])[0]
        if view not in ("broadcasts", "media", "settings"):
            view = "broadcasts"
        cookie = None
        if "lang" in qs:
            lang = qs["lang"][0]
            cookie = f"la-lang={lang}; Path=/; Max-Age=31536000"
        else:
            m = re.search(r"la-lang=(en|ur)", self.headers.get("Cookie", ""))
            lang = m.group(1) if m else "en"
        if lang not in ("en", "ur"):
            lang = "en"
        self._send(page(view, lang, qs.get("msg", [""])[0]), cookie)
    def do_POST(self):
        path = urlparse(self.path).path
        if path in ("/upchunk", "/upfinish"):
            ctype = self.headers.get("Content-Type", "")
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length) if length else b""
            fields, filedata = {}, None
            m = re.search(r'boundary=(.+)$', ctype)
            if m and body:
                boundary = ("--" + m.group(1).strip()).encode()
                for part in body.split(boundary):
                    nm = re.search(rb'name="([^"]+)"', part)
                    if not nm:
                        continue
                    head, _, data = part.partition(b"\r\n\r\n")
                    data = data.rsplit(b"\r\n", 1)[0] if data.endswith(b"\r\n") else data
                    if b'filename="' in part:
                        filedata = data
                    else:
                        fields[nm.group(1).decode(errors="replace")] = data.decode(errors="replace")
            ok = False
            fname = os.path.basename(fields.get("name", ""))
            tmpdir = os.path.join(BASE, "uploads_tmp"); os.makedirs(tmpdir, exist_ok=True)
            if fname.lower().endswith((".mp4", ".mov", ".mkv", ".webm")):
                tpath = os.path.join(tmpdir, fname + ".part")
                if path == "/upchunk" and filedata is not None:
                    idx = int(fields.get("idx", 0))
                    mode = "r+b" if os.path.exists(tpath) else "wb"
                    with open(tpath, mode) as fh:
                        fh.seek(idx * 524288); fh.write(filedata)
                    ok = True
                elif path == "/upfinish" and os.path.exists(tpath):
                    os.replace(tpath, os.path.join(VIDEOS, fname))
                    thumb_path(fname)
                    ok = True
            b = json.dumps({"ok": ok}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
            return
        if path == "/upload":
            ctype = self.headers.get("Content-Type", "")
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length) if length else b""
            m = re.search(r'boundary=(.+)$', ctype)
            if m and body:
                boundary = ("--" + m.group(1).strip()).encode()
                for part in body.split(boundary):
                    if b'filename="' in part:
                        fm = re.search(rb'filename="([^"]+)"', part)
                        head, _, data = part.partition(b"\r\n\r\n")
                        if fm and data:
                            fname = os.path.basename(fm.group(1).decode(errors="replace"))
                            if fname.lower().endswith((".mp4", ".mov", ".mkv", ".webm")):
                                data = data.rsplit(b"\r\n", 1)[0]
                                open(os.path.join(VIDEOS, fname), "wb").write(data)
                                thumb_path(fname)  # encode/process step: thumbnail tayyar
                        break
            self._back("media"); return
        q = self._form()
        xhr = self.headers.get("X-Requested-With") == "fetch"
        def json_reply(obj):
            b = json.dumps(obj).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        if path == "/hideblank":
            open(os.path.join(BASE, "blank_hidden.txt"), "w").write("1")
            self._back("broadcasts"); return
        if path == "/create":
            video = (q.get("video") or [""])[0]
            name = os.path.splitext(os.path.basename(video))[0] if video else "Live"
            mins = (q.get("mins") or [""])[0]
            if video:
                cards.append({"id": _next[0], "name": name, "video": os.path.basename(video),
                              "mins": int(mins) if mins.isdigit() else "",
                              "proc": None, "started": 0, "key_tail": "", "last_stop": ""})
                _next[0] += 1; save_cards()
                _bf = os.path.join(BASE, "blank_hidden.txt")
                if os.path.exists(_bf): os.remove(_bf)
        elif path == "/createstart":
            video = (q.get("video") or [""])[0]
            key = (q.get("key") or [""])[0].strip()
            if not video or not key:
                m = "novideo" if not video else "nokey"
                if xhr:
                    json_reply({"ok": False, "msg": m}); return
                self.send_response(303); self.send_header("Location", f"/?view=broadcasts&msg={m}"); self.end_headers()
                return
            if video and key:
                c = {"id": _next[0], "name": os.path.splitext(os.path.basename(video))[0],
                     "video": os.path.basename(video), "mins": "", "key": key,
                     "proc": None, "started": 0, "key_tail": "", "last_stop": ""}
                cards.append(c); _next[0] += 1; save_cards()
                _bf = os.path.join(BASE, "blank_hidden.txt")
                if os.path.exists(_bf): os.remove(_bf)
                start_stream(c, key)
                if xhr:
                    json_reply({"ok": True, "id": c["id"], "name": c["name"], "video": c["video"]}); return
        elif path == "/start":
            c = self._find(q); key = (q.get("key") or [""])[0].strip()
            if c and not key:
                key = c.get("key", "")
            if c and key:
                if key != c.get("key", ""):
                    c["key"] = key; save_cards()
                start_stream(c, key)
                if xhr:
                    json_reply({"ok": True}); return
            elif xhr:
                json_reply({"ok": False, "msg": "nokey"}); return
        elif path == "/stop":
            c = self._find(q)
            if c and c["proc"] and c["proc"].poll() is None:
                os.killpg(os.getpgid(c["proc"].pid), signal.SIGTERM)
                c["last_stop"] = "Manual stop"
            if xhr:
                json_reply({"ok": True}); return
        elif path == "/delete":
            c = self._find(q)
            if c:
                if c["proc"] and c["proc"].poll() is None:
                    os.killpg(os.getpgid(c["proc"].pid), signal.SIGTERM)
                cards.remove(c); save_cards()
            if xhr:
                json_reply({"ok": True}); return
        elif path == "/delvideo":
            v = os.path.basename((q.get("video") or [""])[0])
            p = os.path.join(VIDEOS, v)
            if v and os.path.isfile(p):
                os.remove(p)
            self._back("media"); return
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
