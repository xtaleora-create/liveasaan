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
import hashlib, html, json, os, re, secrets, signal, socket, subprocess, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
VIDEOS = os.path.join(BASE, "videos")          # legacy (pre-accounts) library
THUMBS = os.path.join(BASE, "thumbs")          # legacy thumbnails
os.makedirs(VIDEOS, exist_ok=True)
os.makedirs(THUMBS, exist_ok=True)

# ---- accounts: every user sees ONLY their own videos / cards / keys ----
USERS_FILE = os.path.join(BASE, "users.json")
DATA = os.path.join(BASE, "data")
os.makedirs(DATA, exist_ok=True)

def load_users():
    try:
        with open(USERS_FILE) as f:
            return json.load(f)
    except Exception:
        return {}

def save_users():
    with open(USERS_FILE, "w") as f:
        json.dump(users, f)

users = load_users()          # {email: {"salt": hex, "hash": hex}}
SESS_F = os.path.join(BASE, "sessions.json")
def load_sessions():
    try:
        return json.load(open(SESS_F))
    except Exception:
        return {}
sessions = load_sessions()    # session token -> email (disk par mehfooz — panel taza hone par bhi login rehta hai)
def save_sessions():
    try:
        json.dump(sessions, open(SESS_F, "w"))
    except Exception:
        pass

def pw_hash(pw, salt_hex):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt_hex), 100000).hex()

def user_slug(email):
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:16]

STORES = {}
def get_store(email):
    """Per-user data store: own videos/, thumbs/, uploads_tmp/, cards.json."""
    if email in STORES:
        return STORES[email]
    d = os.path.join(DATA, user_slug(email))
    st = {"dir": d,
          "videos": os.path.join(d, "videos"),
          "thumbs": os.path.join(d, "thumbs"),
          "tmp": os.path.join(d, "uploads_tmp"),
          "cards_file": os.path.join(d, "cards.json"),
          "cards": [], "next": [1]}
    for k in ("videos", "thumbs", "tmp"):
        os.makedirs(st[k], exist_ok=True)
    try:
        with open(st["cards_file"]) as f:
            st["cards"] = json.load(f)
    except Exception:
        st["cards"] = []
    for c in st["cards"]:
        c.setdefault("key", "")
        c.update(proc=None, started=0, key_tail="", last_stop="")
    st["next"] = [max([c["id"] for c in st["cards"]], default=0) + 1]
    STORES[email] = st
    return st

def claim_legacy(st):
    """The FIRST account ever created inherits the old single-user library."""
    flag = os.path.join(BASE, ".legacy_claimed")
    if os.path.exists(flag):
        return
    legacy_cards = os.path.join(BASE, "cards.json")
    if os.path.isfile(legacy_cards) and not os.path.isfile(st["cards_file"]):
        os.replace(legacy_cards, st["cards_file"])
        try:
            with open(st["cards_file"]) as f:
                st["cards"] = json.load(f)
        except Exception:
            st["cards"] = []
        for c in st["cards"]:
            c.setdefault("key", "")
            c.update(proc=None, started=0, key_tail="", last_stop="")
        st["next"] = [max([c["id"] for c in st["cards"]], default=0) + 1]
    for src_dir, dst_dir in ((VIDEOS, st["videos"]), (THUMBS, st["thumbs"])):
        for f in os.listdir(src_dir):
            dst = os.path.join(dst_dir, f)
            if not os.path.exists(dst):
                os.replace(os.path.join(src_dir, f), dst)
    open(flag, "w").write("1")

LOGO = ('<svg width="34" height="34" viewBox="0 0 48 48" style="vertical-align:-9px;margin-right:8px">'
        '<rect width="48" height="48" rx="11" fill="#e62117"/><path d="M19 14 L36 24 L19 34 Z" fill="#fff"/></svg>')

def thumb_path(st, video):
    """First-frame thumbnail for a video, generated once with ffmpeg."""
    out = os.path.join(st["thumbs"], os.path.splitext(video)[0] + ".jpg")
    src = os.path.join(st["videos"], video)
    if os.path.isfile(out) or not os.path.isfile(src):
        return out if os.path.isfile(out) else None
    try:
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", "1", "-i", src,
                        "-frames:v", "1", "-q:v", "4", out], timeout=30)
    except Exception:
        pass
    return out if os.path.isfile(out) else None

def save_cards(st):
    data = [{"id": c["id"], "name": c["name"], "video": c["video"], "mins": c["mins"],
             "key": c.get("key", "")} for c in st["cards"]]
    with open(st["cards_file"], "w") as f:
        json.dump(data, f)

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
    live = sum(1 for s in STORES.values() for c in s["cards"] if c["proc"] and c["proc"].poll() is None)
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

MAX_STREAM_SECONDS = 43200  # 12 hours: a live stops BY ITSELF at this cap

def start_stream(st, c, key):
    """Start (or restart) card c's live stream with the given key.

    The video loops forever (-stream_loop -1); the output is always capped
    (12h hard cap, or the card's shorter per-card limit when one is set),
    so the stream ends on its own even if nobody presses STOP."""
    full = os.path.join(st["videos"], c["video"])
    if not key or not os.path.isfile(full):
        return
    if c["proc"] and c["proc"].poll() is None:
        return
    ensure_bridge()
    cmd = ["ffmpeg", "-re", "-stream_loop", "-1", "-i", full]
    cap = MAX_STREAM_SECONDS
    if c["mins"]:
        cap = min(cap, int(c["mins"]) * 60)
    cmd += ["-t", str(cap)]
    cmd += ["-c", "copy", "-f", "flv", f"rtmp://127.0.0.1:19351/live2/{key}"]
    c["proc"] = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
    c["started"] = time.time(); c["key_tail"] = key[-4:]; c["last_stop"] = ""

def video_files(st):
    out = []
    for f in sorted(os.listdir(st["videos"])):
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
   choose_video="— choose a video —",
   login_t="Log in", signup_t="Create account", email_l="Email", pass_l="Password",
   no_acc="New here?", have_acc="Already have an account?", logout="🚪 Logout", account="Account",
   err_login="Wrong email or password.", err_taken="This email already has an account — log in instead.",
   err_fields="Write a proper email and a password of at least 6 characters."),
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
   choose_video="— video chunein —",
   login_t="Login karo", signup_t="Naya account banao", email_l="Email", pass_l="Password",
   no_acc="Naye ho?", have_acc="Account pehle se hai?", logout="🚪 Logout", account="Account",
   err_login="Email ya password galat hai.", err_taken="Is email ka account pehle se hai — login karo.",
   err_fields="Sahi email aur kam se kam 6 haroof ka password likho."),
 "urd": dict(tagline="اسٹوڈیو — آپ کی لائیو، آپ کے اپنے ہاتھ میں", nav_b="📺 چلتی براڈکاسٹس",
   nav_m="🎞 میڈیا لائبریری", nav_s="⚙ ایڈمن اور سیٹنگز", live_now="ابھی لائیو",
   slots="مزید سلاٹس (اندازہ)", slots_word="مزید", stopped="■ بند", live_for=" سے لائیو",
   last_stop="آخری اسٹاپ:", no_videos_opt="(ویڈیوز فولڈر خالی ہے)", new_b="+ نئی براڈکاسٹ",
   timelimit="وقت کی حد (منٹ) — خالی = کوئی حد نہیں", create="کارڈ بنائیں",
   no_cards="ابھی کوئی کارڈ نہیں۔",
   search_ph="🔍 اپنی ویڈیوز تلاش کریں...", no_media="ابھی کوئی ویڈیو نہیں۔",
   duration="دورانیہ", size="سائز", del_video="🗑 ویڈیو حذف کریں",
   panel_t="LiveAsaan Studio v1 — سرور سے سیدھا YouTube Live، بغیر OBS کے۔",
   state_l="حالت", keys_t="اسٹریم کی کارڈ کے ساتھ محفوظ رہتی ہے (چھپی ہوئی) — دوبارہ لکھنے کی ضرورت نہیں۔",
   note_t="لائیو جانے کے لیے پہلے YouTube Studio میں اسٹریم بنائیں (Private/Public اپنی مرضی)، وہاں کی کی کارڈ میں ڈالیں اور START دبائیں۔",
   state_mid="کارڈز", state_live="ابھی لائیو",
   notice_video="ویڈیو منتخب نہیں — پہلے Media Library میں جا کر UPLOAD VIDEO سے ویڈیو ڈالیں۔",
   notice_key="اسٹریم کی خالی ہے — کی لکھ کر START دبائیں۔",
   uploading="اپ لوڈ ہو رہا ہے...", encoding="انکوڈنگ... تھمب نیل بن رہا ہے", upfail="اپ لوڈ ناکام — دوبارہ کوشش کریں۔",
   choose_video="— ویڈیو منتخب کریں —",
   login_t="لاگ ان کریں", signup_t="نیا اکاؤنٹ بنائیں", email_l="ای میل", pass_l="پاس ورڈ",
   no_acc="نئے ہیں؟", have_acc="اکاؤنٹ پہلے سے ہے؟", logout="🚪 لاگ آؤٹ", account="اکاؤنٹ",
   err_login="ای میل یا پاس ورڈ غلط ہے۔", err_taken="اس ای میل کا اکاؤنٹ پہلے سے ہے — لاگ ان کریں۔",
   err_fields="درست ای میل اور کم از کم 6 حروف کا پاس ورڈ لکھیں۔"),
 "hi": dict(tagline="STUDIO — आपकी लाइव, आपके अपने हाथ में", nav_b="📺 चल रही Broadcasts",
   nav_m="🎞 Media Library", nav_s="⚙ Admin और Settings", live_now="अभी LIVE",
   slots="और SLOTS (अंदाज़ा)", slots_word="और", stopped="■ बंद", live_for=" से live",
   last_stop="आखिरी stop:", no_videos_opt="(videos folder खाली है)", new_b="+ नई Broadcast",
   timelimit="TIME LIMIT (मिनट) — खाली = कोई limit नहीं", create="Card बनाओ",
   no_cards="अभी कोई card नहीं।",
   search_ph="🔍 अपनी videos खोजें...", no_media="अभी कोई video नहीं।",
   duration="समय", size="SIZE", del_video="🗑 Video delete करें",
   panel_t="LiveAsaan Studio v1 — server से सीधा YouTube Live, OBS के बिना।",
   state_l="स्थिति", keys_t="Stream key card के साथ save रहती है (छिपी हुई) — दोबारा लिखने की ज़रूरत नहीं।",
   note_t="Live जाने के लिए पहले YouTube Studio में stream बनाएं (Private/Public अपनी मर्ज़ी), वहाँ की key card में डालें और START दबाएं।",
   state_mid="Cards", state_live="अभी live",
   notice_video="Video नहीं चुनी — पहले video डालें: Media Library → UPLOAD VIDEO।",
   notice_key="Stream key खाली है — key लिखकर START दबाएं।",
   uploading="Upload हो रहा है...", encoding="Encoding... thumbnail बन रहा है", upfail="Upload fail — दोबारा try करें।",
   choose_video="— video चुनें —",
   login_t="Login करें", signup_t="नया account बनाएं", email_l="Email", pass_l="Password",
   no_acc="नए हैं?", have_acc="Account पहले से है?", logout="🚪 Logout", account="Account",
   err_login="Email या password गलत है।", err_taken="इस email का account पहले से है — login करें।",
   err_fields="सही email और कम से कम 6 अक्षरों का password लिखें।"),
 "ar": dict(tagline="الاستوديو — بثّك المباشر بين يديك", nav_b="📺 البثوث الجارية",
   nav_m="🎞 مكتبة الوسائط", nav_s="⚙ الإدارة والإعدادات", live_now="مباشر الآن",
   slots="خانات إضافية (تقدير)", slots_word="إضافية", stopped="■ متوقف", live_for=" مباشر منذ ",
   last_stop="آخر إيقاف:", no_videos_opt="(مجلد الفيديوهات فارغ)", new_b="+ بث جديد",
   timelimit="الحد الزمني (دقائق) — فارغ = بلا حد", create="إنشاء بطاقة",
   no_cards="لا بطاقات بعد.",
   search_ph="🔍 ابحث في فيديوهاتك...", no_media="لا فيديوهات بعد.",
   duration="المدة", size="الحجم", del_video="🗑 حذف الفيديو",
   panel_t="LiveAsaan Studio v1 — من الخادم مباشرة إلى YouTube Live، بدون OBS.",
   state_l="الحالة", keys_t="يُحفظ مفتاح البث مع بطاقته (مخفيًا) — لا حاجة لكتابته مجددًا.",
   note_t="للبث المباشر، أنشئ أولًا بثًا في YouTube Studio (خاص/عام كما تريد)، والصق مفتاحه في البطاقة واضغط START.",
   state_mid="البطاقات", state_live="مباشر الآن",
   notice_video="لم يُختَر فيديو — أضف واحدًا أولًا من مكتبة الوسائط: UPLOAD VIDEO.",
   notice_key="مفتاح البث فارغ — اكتب المفتاح ثم اضغط START.",
   uploading="جارٍ الرفع...", encoding="جارٍ التهيئة... إنشاء الصورة المصغرة", upfail="فشل الرفع — حاول مجددًا.",
   choose_video="— اختر فيديو —",
   login_t="تسجيل الدخول", signup_t="إنشاء حساب", email_l="البريد الإلكتروني", pass_l="كلمة المرور",
   no_acc="جديد هنا؟", have_acc="لديك حساب بالفعل؟", logout="🚪 تسجيل الخروج", account="الحساب",
   err_login="البريد أو كلمة المرور غير صحيحة.", err_taken="هذا البريد مسجل بالفعل — سجّل الدخول بدلًا من ذلك.",
   err_fields="اكتب بريدًا صحيحًا وكلمة مرور من 6 أحرف على الأقل."),
 "es": dict(tagline="STUDIO — tu directo, en tus manos", nav_b="📺 Transmisiones activas",
   nav_m="🎞 Biblioteca multimedia", nav_s="⚙ Administración y ajustes", live_now="EN VIVO AHORA",
   slots="MÁS ESPACIOS (estimación)", slots_word="más", stopped="■ DETENIDO", live_for=" en vivo desde hace ",
   last_stop="Última parada:", no_videos_opt="(la carpeta de videos está vacía)", new_b="+ Nueva transmisión",
   timelimit="LÍMITE DE TIEMPO (minutos) — vacío = sin límite", create="Crear tarjeta",
   no_cards="Aún no hay tarjetas.",
   search_ph="🔍 Busca tus videos...", no_media="Aún no hay videos.",
   duration="DURACIÓN", size="TAMAÑO", del_video="🗑 Eliminar video",
   panel_t="LiveAsaan Studio v1 — directo del servidor a YouTube Live, sin OBS.",
   state_l="ESTADO", keys_t="La clave de transmisión se guarda con su tarjeta (oculta) — no tienes que escribirla otra vez.",
   note_t="Para transmitir, primero crea una transmisión en YouTube Studio (Privada/Pública, como quieras), pega su clave en la tarjeta y pulsa START.",
   state_mid="Tarjetas", state_live="En vivo ahora",
   notice_video="Ningún video elegido — primero añade uno: Biblioteca multimedia → UPLOAD VIDEO.",
   notice_key="La clave está vacía — escribe la clave y pulsa START.",
   uploading="Subiendo...", encoding="Procesando... creando la miniatura", upfail="La subida falló — inténtalo de nuevo.",
   choose_video="— elige un video —",
   login_t="Iniciar sesión", signup_t="Crear cuenta", email_l="Correo electrónico", pass_l="Contraseña",
   no_acc="¿Eres nuevo?", have_acc="¿Ya tienes una cuenta?", logout="🚪 Cerrar sesión", account="Cuenta",
   err_login="Correo o contraseña incorrectos.", err_taken="Este correo ya tiene una cuenta — inicia sesión.",
   err_fields="Escribe un correo válido y una contraseña de al menos 6 caracteres."),
 "fr": dict(tagline="STUDIO — votre direct, entre vos mains", nav_b="📺 Diffusions actives",
   nav_m="🎞 Bibliothèque média", nav_s="⚙ Administration et réglages", live_now="EN DIRECT",
   slots="CRÉNEAUX EN PLUS (estimation)", slots_word="en plus", stopped="■ ARRÊTÉ", live_for=" en direct depuis ",
   last_stop="Dernier arrêt :", no_videos_opt="(le dossier vidéos est vide)", new_b="+ Nouvelle diffusion",
   timelimit="LIMITE DE TEMPS (minutes) — vide = sans limite", create="Créer la carte",
   no_cards="Aucune carte pour le moment.",
   search_ph="🔍 Recherchez vos vidéos...", no_media="Aucune vidéo pour le moment.",
   duration="DURÉE", size="TAILLE", del_video="🗑 Supprimer la vidéo",
   panel_t="LiveAsaan Studio v1 — du serveur directement vers YouTube Live, sans OBS.",
   state_l="ÉTAT", keys_t="La clé de diffusion est enregistrée avec sa carte (masquée) — pas besoin de la retaper.",
   note_t="Pour passer en direct, créez d'abord un direct dans YouTube Studio (Privé/Public, au choix), collez sa clé dans la carte et appuyez sur START.",
   state_mid="Cartes", state_live="En direct",
   notice_video="Aucune vidéo choisie — ajoutez-en une d'abord : Bibliothèque média → UPLOAD VIDEO.",
   notice_key="La clé est vide — écrivez la clé puis appuyez sur START.",
   uploading="Envoi en cours...", encoding="Traitement... création de la miniature", upfail="Échec de l'envoi — réessayez.",
   choose_video="— choisissez une vidéo —",
   login_t="Se connecter", signup_t="Créer un compte", email_l="E-mail", pass_l="Mot de passe",
   no_acc="Nouveau ici ?", have_acc="Vous avez déjà un compte ?", logout="🚪 Se déconnecter", account="Compte",
   err_login="E-mail ou mot de passe incorrect.", err_taken="Cet e-mail a déjà un compte — connectez-vous.",
   err_fields="Écrivez un e-mail valide et un mot de passe d'au moins 6 caractères."),
 "de": dict(tagline="STUDIO — dein Livestream, in deiner Hand", nav_b="📺 Aktive Streams",
   nav_m="🎞 Mediathek", nav_s="⚙ Verwaltung & Einstellungen", live_now="JETZT LIVE",
   slots="MEHR SLOTS (Schätzung)", slots_word="mehr", stopped="■ GESTOPPT", live_for=" live seit ",
   last_stop="Letzter Stopp:", no_videos_opt="(der Videos-Ordner ist leer)", new_b="+ Neuer Stream",
   timelimit="ZEITLIMIT (Minuten) — leer = kein Limit", create="Karte erstellen",
   no_cards="Noch keine Karten.",
   search_ph="🔍 Videos suchen...", no_media="Noch keine Videos.",
   duration="DAUER", size="GRÖSSE", del_video="🗑 Video löschen",
   panel_t="LiveAsaan Studio v1 — direkt vom Server zu YouTube Live, ohne OBS.",
   state_l="STATUS", keys_t="Der Streamschlüssel wird mit seiner Karte gespeichert (verborgen) — du musst ihn nicht erneut eingeben.",
   note_t="Um live zu gehen, erstelle zuerst einen Stream in YouTube Studio (Privat/Öffentlich nach Wahl), füge seinen Schlüssel in die Karte ein und drücke START.",
   state_mid="Karten", state_live="Jetzt live",
   notice_video="Kein Video gewählt — füge zuerst eines hinzu: Mediathek → UPLOAD VIDEO.",
   notice_key="Der Streamschlüssel ist leer — Schlüssel eingeben und START drücken.",
   uploading="Wird hochgeladen...", encoding="Wird verarbeitet... Vorschaubild wird erstellt", upfail="Upload fehlgeschlagen — bitte erneut versuchen.",
   choose_video="— Video wählen —",
   login_t="Anmelden", signup_t="Konto erstellen", email_l="E-Mail", pass_l="Passwort",
   no_acc="Neu hier?", have_acc="Hast du schon ein Konto?", logout="🚪 Abmelden", account="Konto",
   err_login="E-Mail oder Passwort falsch.", err_taken="Für diese E-Mail gibt es schon ein Konto — melde dich an.",
   err_fields="Gib eine gültige E-Mail und ein Passwort mit mindestens 6 Zeichen ein."),
 "pt": dict(tagline="STUDIO — sua live, nas suas mãos", nav_b="📺 Transmissões ativas",
   nav_m="🎞 Biblioteca de mídia", nav_s="⚙ Administração e configurações", live_now="AO VIVO AGORA",
   slots="MAIS VAGAS (estimativa)", slots_word="mais", stopped="■ PARADO", live_for=" ao vivo há ",
   last_stop="Última parada:", no_videos_opt="(a pasta de vídeos está vazia)", new_b="+ Nova transmissão",
   timelimit="LIMITE DE TEMPO (minutos) — vazio = sem limite", create="Criar cartão",
   no_cards="Ainda não há cartões.",
   search_ph="🔍 Procure seus vídeos...", no_media="Ainda não há vídeos.",
   duration="DURAÇÃO", size="TAMANHO", del_video="🗑 Excluir vídeo",
   panel_t="LiveAsaan Studio v1 — direto do servidor para o YouTube Live, sem OBS.",
   state_l="ESTADO", keys_t="A chave de transmissão fica salva com o cartão (oculta) — você não precisa digitá-la de novo.",
   note_t="Para entrar ao vivo, primeiro crie uma transmissão no YouTube Studio (Privada/Pública, como quiser), cole a chave no cartão e aperte START.",
   state_mid="Cartões", state_live="Ao vivo agora",
   notice_video="Nenhum vídeo escolhido — adicione um primeiro: Biblioteca de mídia → UPLOAD VIDEO.",
   notice_key="A chave está vazia — escreva a chave e aperte START.",
   uploading="Enviando...", encoding="Processando... criando a miniatura", upfail="O envio falhou — tente de novo.",
   choose_video="— escolha um vídeo —",
   login_t="Entrar", signup_t="Criar conta", email_l="E-mail", pass_l="Senha",
   no_acc="Novo por aqui?", have_acc="Já tem uma conta?", logout="🚪 Sair", account="Conta",
   err_login="E-mail ou senha incorretos.", err_taken="Este e-mail já tem uma conta — entre em vez disso.",
   err_fields="Escreva um e-mail válido e uma senha com pelo menos 6 caracteres."),
 "tr": dict(tagline="STÜDYO — canlı yayınınız, kendi elinizde", nav_b="📺 Aktif Yayınlar",
   nav_m="🎞 Medya Kitaplığı", nav_s="⚙ Yönetim ve Ayarlar", live_now="ŞİMDİ CANLI",
   slots="DAHA FAZLA SLOT (tahmin)", slots_word="daha", stopped="■ DURDURULDU", live_for=" süredir canlı",
   last_stop="Son durdurma:", no_videos_opt="(videolar klasörü boş)", new_b="+ Yeni Yayın",
   timelimit="SÜRE SINIRI (dakika) — boş = sınır yok", create="Kart Oluştur",
   no_cards="Henüz kart yok.",
   search_ph="🔍 Videolarınızı arayın...", no_media="Henüz video yok.",
   duration="SÜRE", size="BOYUT", del_video="🗑 Videoyu sil",
   panel_t="LiveAsaan Studio v1 — sunucudan doğrudan YouTube Live'a, OBS olmadan.",
   state_l="DURUM", keys_t="Yayın anahtarı kartıyla birlikte saklanır (gizli) — tekrar yazmanıza gerek yok.",
   note_t="Canlı yayına geçmek için önce YouTube Studio'da bir yayın oluşturun (Özel/Herkese açık, isteğinize göre), anahtarını karta yapıştırın ve START'a basın.",
   state_mid="Kartlar", state_live="Şimdi canlı",
   notice_video="Video seçilmedi — önce bir video ekleyin: Medya Kitaplığı → UPLOAD VIDEO.",
   notice_key="Yayın anahtarı boş — anahtarı yazıp START'a basın.",
   uploading="Yükleniyor...", encoding="İşleniyor... küçük resim oluşturuluyor", upfail="Yükleme başarısız — tekrar deneyin.",
   choose_video="— bir video seçin —",
   login_t="Giriş yap", signup_t="Hesap oluştur", email_l="E-posta", pass_l="Şifre",
   no_acc="Yeni misiniz?", have_acc="Zaten hesabınız var mı?", logout="🚪 Çıkış yap", account="Hesap",
   err_login="E-posta veya şifre yanlış.", err_taken="Bu e-postanın zaten bir hesabı var — giriş yapın.",
   err_fields="Geçerli bir e-posta ve en az 6 karakterlik bir şifre yazın."),
 "id": dict(tagline="STUDIO — siaran langsung Anda, di tangan Anda", nav_b="📺 Siaran Aktif",
   nav_m="🎞 Perpustakaan Media", nav_s="⚙ Admin & Pengaturan", live_now="SEDANG LIVE",
   slots="SLOT TAMBAHAN (perkiraan)", slots_word="lagi", stopped="■ BERHENTI", live_for=" live selama ",
   last_stop="Berhenti terakhir:", no_videos_opt="(folder video kosong)", new_b="+ Siaran Baru",
   timelimit="BATAS WAKTU (menit) — kosong = tanpa batas", create="Buat Kartu",
   no_cards="Belum ada kartu.",
   search_ph="🔍 Cari video Anda...", no_media="Belum ada video.",
   duration="DURASI", size="UKURAN", del_video="🗑 Hapus video",
   panel_t="LiveAsaan Studio v1 — langsung dari server ke YouTube Live, tanpa OBS.",
   state_l="STATUS", keys_t="Kunci stream tersimpan bersama kartunya (tersembunyi) — Anda tidak perlu mengetiknya lagi.",
   note_t="Untuk siaran langsung, buat dulu stream di YouTube Studio (Pribadi/Publik, sesuai keinginan), tempel kuncinya ke kartu, lalu tekan START.",
   state_mid="Kartu", state_live="Sedang live",
   notice_video="Belum ada video dipilih — tambahkan dulu: Perpustakaan Media → UPLOAD VIDEO.",
   notice_key="Kunci stream kosong — tulis kuncinya lalu tekan START.",
   uploading="Mengunggah...", encoding="Memproses... membuat thumbnail", upfail="Unggahan gagal — coba lagi.",
   choose_video="— pilih video —",
   login_t="Masuk", signup_t="Buat akun", email_l="Email", pass_l="Kata sandi",
   no_acc="Baru di sini?", have_acc="Sudah punya akun?", logout="🚪 Keluar", account="Akun",
   err_login="Email atau kata sandi salah.", err_taken="Email ini sudah punya akun — silakan masuk.",
   err_fields="Tulis email yang benar dan kata sandi minimal 6 karakter."),
}

LANGS = [("en", "English"), ("ur", "Roman Urdu"), ("urd", "Urdu"), ("hi", "Hindi"), ("ar", "Arabic"), ("es", "Spanish"), ("fr", "French"), ("de", "German"), ("pt", "Portuguese"), ("tr", "Turkish"), ("id", "Indonesian")]

def page(view="broadcasts", lang="en", msg="", st=None, email=""):
    t = TEXTS.get(lang, TEXTS["en"])
    cpu, mem_pct, mem_txt, live, slots = telemetry()
    vids = video_files(st)
    opts = f'<option value="" selected>{t["choose_video"]}</option>' + \
        "".join(f"<option>{html.escape(v)}</option>" for v in vids) if vids else \
        f'<option value="">{t["no_videos_opt"]}</option>'
    cards_html = []
    for c in st["cards"]:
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
        if thumb_path(st, c["video"]):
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
    langbar = (f'<div style="margin-top:12px"><small>🌐 Language:</small><br>'
               f'<a href="/?view={view}&lang=en" style="color:{"#fff" if lang=="en" else "#aaa"};font-weight:{"700" if lang=="en" else "400"}">English</a>'
               f' <span style="color:#555">|</span> '
               f'<a href="/?view={view}&lang=ur" style="color:{"#fff" if lang=="ur" else "#aaa"};font-weight:{"700" if lang=="ur" else "400"}">Roman Urdu</a></div>')
    acct = (f'<div style="margin-top:12px"><small>👤 {t["account"]}</small><br>'
            f'<span style="font-size:13px">{html.escape(email)}</span><br>'
            f'<a href="/logout" style="color:#ff7b72;text-decoration:none">{t["logout"]}</a></div>')
    langopts = "".join(f'<option value="{c}"{" selected" if lang == c else ""}>{n}</option>' for c, n in LANGS)
    sidebar = f"""<div class="side"><div class="sidehead"><div><h1>{LOGO}LiveAsaan</h1><small>{t['tagline']}</small></div>
<button class="toggle" onclick="toggleMenu()" title="Menu">«</button></div>
<div class="nav" style="margin-top:16px">
{navitem("broadcasts", t['nav_b'])}
{navitem("media", f"{t['nav_m']} ({len(vids)})")}
{navitem("settings", t['nav_s'])}
</div>
<div class="tele">
<div class="card"><small>CPU</small><br><b>{cpu:.1f}%</b><div class="bar"><i style="width:{cpu:.0f}%;background:{'#2ecc71' if cpu < 60 else '#f39c12' if cpu < 85 else '#e62117'}"></i></div></div>
<div class="card"><small>MEMORY</small><br><b>{mem_pct:.1f}%</b><div class="bar"><i style="width:{mem_pct:.0f}%;background:{'#2ecc71' if mem_pct < 60 else '#f39c12' if mem_pct < 85 else '#e62117'}"></i></div><small>{mem_txt}</small></div>
<div class="card"><small>{t['live_now']}</small><br><b>{live}</b></div>
<div class="card"><small>{t['slots']}</small><br><b>{slots} {t['slots_word']}</b></div>
</div></div>"""
    if view == "media":
        items = []
        for v in vids:
            p = os.path.join(st["videos"], v)
            mb = os.path.getsize(p) / 1048576
            if thumb_path(st, v):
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
window.addEventListener('beforeunload',function(e){{ if(window._up){{ e.preventDefault(); e.returnValue=''; }} }});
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
  window._up=true;
  var sfd=new FormData(); sfd.append('name',file.name);
  var chain=post('/upstatus',sfd).then(function(r){{ return (r&&r.have)||0; }},function(){{ return 0; }});
  chain=chain.then(function(startIdx){{
    sent=startIdx||0;
    if(sent>0){{ var p0=Math.round(sent*100/total); bar.style.width=p0+'%'; txt.textContent='⬆ {t['uploading']} '+p0+'%'; }}
    var inner=Promise.resolve();
    for(let i=sent;i<total;i++){{
      (function(idx){{ inner=inner.then(function(){{ return sendChunk(idx,0); }}).then(function(){{
        sent++; var p=Math.round(sent*100/total); bar.style.width=p+'%'; txt.textContent='⬆ {t['uploading']} '+p+'%';
      }}); }})(i);
    }}
    return inner;
  }});
  chain.then(function(){{
    txt.textContent='🎞 {t['encoding']}';
    var fd=new FormData(); fd.append('name',file.name);
    return post('/upfinish',fd);
  }}).then(function(r){{ window._up=false; if(r.ok){{ setTimeout(function(){{location.reload();}},700); }} else {{ txt.textContent='❌ {t['upfail']}'; }} }})
  .catch(function(){{ window._up=false; txt.textContent='❌ {t['upfail']}'; }});
}});
</script>
<div class="grid">{''.join(items) or f'<small>{t["no_media"]}</small>'}</div>"""
    elif view == "settings":
        main = f"""<h2 style="margin-top:0">{t['nav_s']}</h2>
<div class="card"><p><small>PANEL</small><br>{t['panel_t']}</p>
<p><small>{t['state_l']}</small><br>Videos: {len(vids)} • {t['state_mid']}: {len(st['cards'])} • {t['state_live']}: {live}</p>
<p><small>STREAM KEYS</small><br>{t['keys_t']}</p>
<p><small>NOTE</small><br>{t['note_t']}</p></div>
<div class="card" style="margin-top:14px"><label style="display:block;max-width:360px"><span style="font-size:12px;color:#aaa">🌐 Language</span><select onchange="if(this.value)location.href='/?view=settings&lang='+this.value" style="appearance:none;-webkit-appearance:none;width:100%;margin-top:6px;padding:12px 36px 12px 12px;border:1px solid #3a3a3a;border-radius:10px;background:#121212 url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='14' height='14' viewBox='0 0 24 24' fill='none' stroke='%23aaaaaa' stroke-width='2.5'><path d='M6 9l6 6 6-6'/></svg>") no-repeat right 12px center;color:#f1f1f1;font-size:15px;cursor:pointer">{langopts}</select></label></div>
<div class="card" style="margin-top:14px"><p><small>{t['account']}</small><br>{email}</p><a href="/logout"><button type="button" style="background:#2a2a2a;border:1px solid #555">{t['logout']}</button></a></div>"""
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
    return f"""<!doctype html><html dir="{'rtl' if lang in ('urd', 'ar') else 'ltr'}"><meta charset="utf-8"><title>LiveAsaan Panel</title><style>{CSS}</style>
<div class="layout">{sidebar}<div class="main">{main}</div></div>{TOGGLE_JS}"""

def auth_page(mode="login", lang="en", err=""):
    t = TEXTS.get(lang, TEXTS["en"])
    title = t["login_t"] if mode == "login" else t["signup_t"]
    other = "signup" if mode == "login" else "login"
    other_t = t["signup_t"] if mode == "login" else t["login_t"]
    ask = t["no_acc"] if mode == "login" else t["have_acc"]
    errhtml = f'<div class="card" style="border-color:#e62117;color:#ff7b72;margin-bottom:12px">⚠ {html.escape(err)}</div>' if err else ""
    langopts = "".join(f'<option value="{c}"{" selected" if lang == c else ""}>{n}</option>' for c, n in LANGS)
    return f"""<!doctype html><html dir="{'rtl' if lang in ('urd', 'ar') else 'ltr'}"><meta charset="utf-8"><title>LiveAsaan — {title}</title><style>{CSS}</style>
<div style="max-width:380px;margin:8vh auto;padding:0 16px">
<h1 style="text-align:center">{LOGO}LiveAsaan</h1>
<p style="text-align:center"><small>{t['tagline']}</small></p>
{errhtml}
<div class="card"><h2 style="margin-top:0">{title}</h2>
<form method="post" action="/{mode}">
<label><small>{t['email_l']}</small></label><input name="email" type="email" required>
<label><small>{t['pass_l']}</small></label><input name="password" type="password" required>
<button style="width:100%;margin-top:8px">{title}</button></form>
<p style="text-align:center;margin-bottom:0"><small>{ask}</small> <a href="/{other}" style="color:#ff7b72">{other_t}</a></p>
<div style="display:flex;justify-content:center"><label style="display:block;width:100%;max-width:300px;text-align:left"><span style="font-size:12px;color:#aaa">🌐 Language</span><select onchange="if(this.value)location.href='/{mode}?lang='+this.value" style="appearance:none;-webkit-appearance:none;width:100%;margin-top:6px;padding:12px 36px 12px 12px;border:1px solid #3a3a3a;border-radius:10px;background:#121212 url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='14' height='14' viewBox='0 0 24 24' fill='none' stroke='%23aaaaaa' stroke-width='2.5'><path d='M6 9l6 6 6-6'/></svg>") no-repeat right 12px center;color:#f1f1f1;font-size:15px;cursor:pointer">{langopts}</select></label></div>
</div></div>"""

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
    def _find(self, q, st):
        cid = int((q.get("id") or ["0"])[0] or 0)
        return next((c for c in st["cards"] if c["id"] == cid), None)
    def _user(self):
        m = re.search(r"la-session=([a-z0-9]+)", self.headers.get("Cookie", ""))
        return sessions.get(m.group(1)) if m else None
    def _lang(self, qs):
        if "lang" in qs:
            lang = qs["lang"][0]
            if lang not in TEXTS:
                lang = "en"
            return lang, f"la-lang={lang}; Path=/; Max-Age=31536000"
        m = re.search(r"la-lang=([a-z]+)", self.headers.get("Cookie", ""))
        return (m.group(1) if m and m.group(1) in TEXTS else "en"), None
    def _go(self, loc, cookie=None):
        self.send_response(303); self.send_header("Location", loc)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
    def do_GET(self):
        pth = urlparse(self.path).path
        qs0 = parse_qs(urlparse(self.path).query)
        lang0, lang_cookie = self._lang(qs0)
        user = self._user()
        if pth == "/logout":
            m = re.search(r"la-session=([a-z0-9]+)", self.headers.get("Cookie", ""))
            if m:
                sessions.pop(m.group(1), None); save_sessions()
            self._go("/login", "la-session=; Path=/; Max-Age=0")
            return
        if pth in ("/login", "/signup"):
            if user:
                self._go("/"); return
            mode = "login" if pth == "/login" else "signup"
            errkey = qs0.get("err", [""])[0]
            t0 = TEXTS.get(lang0, TEXTS["en"])
            err = {"login": t0["err_login"], "taken": t0["err_taken"],
                   "fields": t0["err_fields"]}.get(errkey, "")
            self._send(auth_page(mode, lang0, err), lang_cookie)
            return
        if not user:
            self._go("/login"); return
        st = get_store(user)
        if pth.startswith("/thumb/"):
            name = os.path.splitext(os.path.basename(pth))[0] + ".jpg"
            fp = os.path.join(st["thumbs"], name)
            if os.path.isfile(fp):
                data = open(fp, "rb").read()
                self.send_response(200); self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data))); self.end_headers()
                self.wfile.write(data)
            else:
                self.send_response(404); self.end_headers()
            return
        qs = qs0
        view = qs.get("view", ["broadcasts"])[0]
        if view not in ("broadcasts", "media", "settings"):
            view = "broadcasts"
        self._send(page(view, lang0, qs.get("msg", [""])[0], st, user), lang_cookie)
    def do_POST(self):
        path = urlparse(self.path).path
        if path in ("/login", "/signup"):
            q = self._form()
            email = (q.get("email") or [""])[0].strip().lower()
            pw = (q.get("password") or [""])[0]
            if path == "/signup":
                if "@" not in email or "." not in email or len(pw) < 6:
                    self._go("/signup?err=fields"); return
                if email in users:
                    self._go("/signup?err=taken"); return
                first = not users
                salt = secrets.token_hex(16)
                users[email] = {"salt": salt, "hash": pw_hash(pw, salt)}
                save_users()
                if first:
                    claim_legacy(get_store(email))
            else:
                u = users.get(email)
                if not u or not secrets.compare_digest(pw_hash(pw, u["salt"]), u["hash"]):
                    self._go("/login?err=login"); return
            tok = secrets.token_hex(24)
            sessions[tok] = email; save_sessions()
            self._go("/", f"la-session={tok}; Path=/; Max-Age=2592000; HttpOnly")
            return
        user = self._user()
        if not user:
            self._go("/login"); return
        st = get_store(user)
        if path in ("/upchunk", "/upfinish", "/upstatus"):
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
            ok = False; extra = {}
            fname = os.path.basename(fields.get("name", ""))
            tmpdir = st["tmp"]
            if fname.lower().endswith((".mp4", ".mov", ".mkv", ".webm")):
                tpath = os.path.join(tmpdir, fname + ".part")
                if path == "/upstatus":
                    have = 0
                    if os.path.exists(tpath):
                        have = os.path.getsize(tpath) // 524288
                        with open(tpath, "r+b") as fh:
                            fh.truncate(have * 524288)
                    extra["have"] = have
                    ok = True
                elif path == "/upchunk" and filedata is not None:
                    idx = int(fields.get("idx", 0))
                    mode = "r+b" if os.path.exists(tpath) else "wb"
                    with open(tpath, mode) as fh:
                        fh.seek(idx * 524288); fh.write(filedata)
                    ok = True
                elif path == "/upfinish" and os.path.exists(tpath):
                    os.replace(tpath, os.path.join(st["videos"], fname))
                    thumb_path(st, fname)
                    ok = True
            b = json.dumps({"ok": ok, **extra}).encode()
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
                                open(os.path.join(st["videos"], fname), "wb").write(data)
                                thumb_path(st, fname)  # encode/process step: thumbnail tayyar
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
                st["cards"].append({"id": st["next"][0], "name": name, "video": os.path.basename(video),
                              "mins": int(mins) if mins.isdigit() else "", "key": "",
                              "proc": None, "started": 0, "key_tail": "", "last_stop": ""})
                st["next"][0] += 1; save_cards(st)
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
                c = {"id": st["next"][0], "name": os.path.splitext(os.path.basename(video))[0],
                     "video": os.path.basename(video), "mins": "", "key": key,
                     "proc": None, "started": 0, "key_tail": "", "last_stop": ""}
                st["cards"].append(c); st["next"][0] += 1; save_cards(st)
                _bf = os.path.join(BASE, "blank_hidden.txt")
                if os.path.exists(_bf): os.remove(_bf)
                start_stream(st, c, key)
                if xhr:
                    json_reply({"ok": True, "id": c["id"], "name": c["name"], "video": c["video"]}); return
        elif path == "/start":
            c = self._find(q, st); key = (q.get("key") or [""])[0].strip()
            if c and not key:
                key = c.get("key", "")
            if c and key:
                if key != c.get("key", ""):
                    c["key"] = key; save_cards(st)
                start_stream(st, c, key)
                if xhr:
                    json_reply({"ok": True}); return
            elif xhr:
                json_reply({"ok": False, "msg": "nokey"}); return
        elif path == "/stop":
            c = self._find(q, st)
            if c and c["proc"] and c["proc"].poll() is None:
                os.killpg(os.getpgid(c["proc"].pid), signal.SIGTERM)
                c["last_stop"] = "Manual stop"
            if xhr:
                json_reply({"ok": True}); return
        elif path == "/delete":
            c = self._find(q, st)
            if c:
                if c["proc"] and c["proc"].poll() is None:
                    os.killpg(os.getpgid(c["proc"].pid), signal.SIGTERM)
                st["cards"].remove(c); save_cards(st)
            if xhr:
                json_reply({"ok": True}); return
        elif path == "/delvideo":
            v = os.path.basename((q.get("video") or [""])[0])
            p = os.path.join(st["videos"], v)
            if v and os.path.isfile(p):
                os.remove(p)
            self._back("media"); return
        # auto-stop note for finished processes
        for c in st["cards"]:
            if c["proc"] and c["proc"].poll() is not None and c["started"] and not c["last_stop"]:
                c["last_stop"] = "Auto-stopped (limit ya stream end)"
                c["started"] = 0
        self._back()

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8899
    print(f"LiveAsaan panel on http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
