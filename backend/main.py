import os, hmac, hashlib, json, time, base64, secrets, sqlite3, asyncio
from datetime import datetime
from urllib.parse import parse_qsl
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import CommandStart

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://example.com")
SECRET_KEY = os.getenv("SECRET_KEY") or secrets.token_hex(32)   # admin tokenlari uchun
SUPER_LOGIN = os.getenv("SUPER_LOGIN", "")                       # server egasi
SUPER_PASS = os.getenv("SUPER_PASS", "")
DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip().strip('"').strip("'")
# Render/Neon ulanish manzilini normallashtirish va placeholderlarni erta aniqlash.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]
if DATABASE_URL and any(x in DATABASE_URL.lower() for x in ("...", "your_", "username:password", "host:port")):
    raise RuntimeError(
        "DATABASE_URL noto'g'ri: Render Environment ichiga PostgreSQL bazasining "
        "haqiqiy Internal/External Database URL manzilini kiriting. Uch nuqta (...) "
        "yoki namuna qiymat ishlatilmasin."
    )
DB = os.getenv("DB_PATH", "salon.db")
if DATABASE_URL:
    import psycopg2, psycopg2.extras

# ---------- baza ----------
def run(sql, args=(), fetch=False):
    if DATABASE_URL:
        conn = psycopg2.connect(DATABASE_URL, connect_timeout=10)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        sql = sql.replace("?", "%s")
    else:
        conn = sqlite3.connect(DB); conn.row_factory = sqlite3.Row; cur = conn.cursor()
    try:
        cur.execute(sql, args)
        out = [dict(r) for r in cur.fetchall()] if fetch else cur.rowcount
        conn.commit()
        return out
    finally:
        conn.close()

def init():
    pk = "SERIAL PRIMARY KEY" if DATABASE_URL else "INTEGER PRIMARY KEY AUTOINCREMENT"
    run("CREATE TABLE IF NOT EXISTS tg_users(user_id BIGINT PRIMARY KEY, name TEXT, phone TEXT)")
    run(f"CREATE TABLE IF NOT EXISTS admins(id {pk}, org TEXT NOT NULL, login TEXT UNIQUE NOT NULL, pass_hash TEXT NOT NULL)")
    run(f"CREATE TABLE IF NOT EXISTS services(id {pk}, admin_id BIGINT NOT NULL, name TEXT NOT NULL, cat TEXT NOT NULL)")
    run(f"""CREATE TABLE IF NOT EXISTS time_slots(id {pk}, service_id BIGINT NOT NULL, starts_at TEXT NOT NULL,
        when_text TEXT NOT NULL, old_price BIGINT NOT NULL, new_price BIGINT NOT NULL,
        booked_by BIGINT, booked_name TEXT, booked_phone TEXT)""")

# ---------- parol va tokenlar ----------
def hash_pw(pw):
    salt = secrets.token_hex(8)
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 100_000).hex()

def check_pw(pw, stored):
    try:
        salt, h = stored.split("$")
        return hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 100_000).hex(), h)
    except Exception:
        return False

def make_token(role, sub):
    body = base64.urlsafe_b64encode(json.dumps({"r": role, "s": sub, "e": int(time.time()) + 43200}).encode()).decode()
    return body + "." + hmac.new(SECRET_KEY.encode(), body.encode(), hashlib.sha256).hexdigest()

def read_token(authorization):
    try:
        body, sig = authorization.replace("Bearer ", "").split(".")
        good = hmac.new(SECRET_KEY.encode(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, good): raise ValueError
        d = json.loads(base64.urlsafe_b64decode(body))
        if d["e"] < time.time(): raise ValueError
        return d
    except Exception:
        raise HTTPException(401, "Qaytadan kiring")

def need_admin(authorization):
    d = read_token(authorization)
    if d["r"] != "admin" or not run("SELECT id FROM admins WHERE id=?", (d["s"],), fetch=True):
        raise HTTPException(401, "Qaytadan kiring")
    return d["s"]

def need_super(authorization):
    if read_token(authorization)["r"] != "super": raise HTTPException(401, "Qaytadan kiring")

_tries = {}
def throttle(request: Request):
    ip = (request.headers.get("x-forwarded-for") or request.client.host or "?").split(",")[0].strip()
    n, t0 = _tries.get(ip, (0, time.time()))
    if time.time() - t0 > 300: n, t0 = 0, time.time()
    if n >= 8: raise HTTPException(429, "Juda ko‘p urinish. 5 daqiqadan keyin qayta urining")
    _tries[ip] = (n + 1, t0)

# ---------- Telegram foydalanuvchisi ----------
def tg_user(init_data):
    if not BOT_TOKEN: raise HTTPException(503, "Bot sozlanmagan")
    try:
        data = dict(parse_qsl(init_data, keep_blank_values=True))
        got = data.pop("hash")
        check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), got): raise ValueError
        if time.time() - int(data["auth_date"]) > 3 * 86400: raise ValueError
        u = json.loads(data["user"])
        return {"id": int(u["id"]), "name": u.get("first_name", "")}
    except Exception:
        raise HTTPException(401, "Ilovani Telegram orqali oching")

def current_user(init_data):
    u = tg_user(init_data)
    run("INSERT INTO tg_users(user_id,name) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET name=excluded.name", (u["id"], u["name"]))
    return run("SELECT * FROM tg_users WHERE user_id=?", (u["id"],), fetch=True)[0]

def norm_phone(p):
    d = "".join(c for c in p if c.isdigit())
    if len(d) == 9: d = "998" + d
    if not 10 <= len(d) <= 15: raise HTTPException(400, "Telefon raqam noto‘g‘ri")
    if d.startswith("998") and len(d) == 12:
        return f"+998 {d[3:5]} {d[5:8]} {d[8:10]} {d[10:]}"
    return "+" + d

# ---------- bot ----------
bot = Bot(BOT_TOKEN) if BOT_TOKEN else None
dp = Dispatcher()
_tasks = set()
def spawn(coro):
    t = asyncio.create_task(coro); _tasks.add(t); t.add_done_callback(_tasks.discard)

def kb():
    return types.InlineKeyboardMarkup(inline_keyboard=[[types.InlineKeyboardButton(
        text="💇 Ilovani ochish", web_app=types.WebAppInfo(url=WEBAPP_URL))]])

@dp.message(CommandStart())
async def start(m: types.Message):
    run("INSERT INTO tg_users(user_id,name) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET name=excluded.name", (m.from_user.id, m.from_user.first_name))
    await m.answer(f"Assalomu alaykum, {m.from_user.first_name}! Bekor qilingan bo‘sh vaqtlarni chegirma bilan band qiling.", reply_markup=kb())
    await m.answer("Bron qilish uchun telefon raqamingiz kerak bo‘ladi.", reply_markup=types.ReplyKeyboardMarkup(
        keyboard=[[types.KeyboardButton(text="📱 Raqamni yuborish", request_contact=True)]], resize_keyboard=True, one_time_keyboard=True))

@dp.message(F.contact)
async def got_contact(m: types.Message):
    if m.contact.user_id != m.from_user.id: return
    try: ph = norm_phone(m.contact.phone_number)
    except HTTPException: return
    run("INSERT INTO tg_users(user_id,name,phone) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET phone=excluded.phone", (m.from_user.id, m.from_user.first_name, ph))
    await m.answer("✅ Raqamingiz saqlandi.", reply_markup=types.ReplyKeyboardRemove())
    await m.answer("Ilovani oching:", reply_markup=kb())

async def send(uid, text, markup=True):
    if not bot: return
    try: await bot.send_message(uid, text, reply_markup=kb() if markup else None)
    except Exception: pass

async def broadcast(text, skip=None):
    for u in run("SELECT user_id FROM tg_users", fetch=True):
        if u["user_id"] != skip: await send(u["user_id"], text)
        await asyncio.sleep(0.05)

def money(x): return f"{x:,}".replace(",", " ") + " so‘m"
MONTHS = ["yanvar","fevral","mart","aprel","may","iyun","iyul","avgust","sentyabr","oktyabr","noyabr","dekabr"]
def when_text(iso):
    try: d = datetime.strptime(iso, "%Y-%m-%dT%H:%M")
    except ValueError: raise HTTPException(400, "Sana va vaqt noto‘g‘ri")
    return f"{d.day}-{MONTHS[d.month-1]}, {d:%H:%M}"

SLOT_SQL = """SELECT t.id, t.service_id, t.starts_at, t.when_text, t.old_price, t.new_price, t.booked_by, t.booked_name, t.booked_phone,
    s.name, s.cat, a.org FROM time_slots t JOIN services s ON s.id=t.service_id JOIN admins a ON a.id=s.admin_id"""

def slot_info(sid):
    r = run(SLOT_SQL + " WHERE t.id=?", (sid,), fetch=True)
    return r[0] if r else None

def free_text(s):
    off = round((1 - s["new_price"] / s["old_price"]) * 100) if s["old_price"] else 0
    return f"🔥 Yangi bo‘sh vaqt!\n{s['org']}\n{s['name']}\n{s['when_text']}\n{money(s['new_price'])} (-{off}%)"

@asynccontextmanager
async def lifespan(app):
    init()
    task = asyncio.create_task(dp.start_polling(bot)) if bot else None
    yield
    if task: task.cancel()

app = FastAPI(lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

@app.get("/")
def root(): return {"ok": True}

# ================= MIJOZ (Telegram Mini App) =================
@app.get("/api/me")
def me(x_init_data: str = Header("")):
    u = current_user(x_init_data)
    return {"user_id": u["user_id"], "name": u["name"], "phone": u["phone"]}

class Phone(BaseModel): phone: str

@app.post("/api/me/phone")
def set_phone(b: Phone, x_init_data: str = Header("")):
    u = current_user(x_init_data)
    run("UPDATE tg_users SET phone=? WHERE user_id=?", (norm_phone(b.phone), u["user_id"]))
    return {"ok": True}

@app.get("/api/services")
def services(x_init_data: str = Header("")):
    tg_user(x_init_data)
    return run("""SELECT s.id, s.name, s.cat, a.org,
        (SELECT COUNT(*) FROM time_slots t WHERE t.service_id=s.id AND t.booked_by IS NULL) AS free
        FROM services s JOIN admins a ON a.id=s.admin_id ORDER BY s.id""", fetch=True)

@app.get("/api/slots")
def slots(x_init_data: str = Header("")):
    tg_user(x_init_data)
    return run(SLOT_SQL + " WHERE t.booked_by IS NULL ORDER BY t.starts_at, t.id", fetch=True)

@app.get("/api/my")
def my(x_init_data: str = Header("")):
    u = tg_user(x_init_data)
    return run(SLOT_SQL + " WHERE t.booked_by=? ORDER BY t.starts_at, t.id", (u["id"],), fetch=True)

@app.post("/api/slots/{sid}/book")
async def book(sid: int, x_init_data: str = Header("")):
    u = current_user(x_init_data)
    if not u["phone"]: raise HTTPException(400, "Avval telefon raqamingizni kiriting")
    if run("UPDATE time_slots SET booked_by=?, booked_name=?, booked_phone=? WHERE id=? AND booked_by IS NULL",
           (u["user_id"], u["name"], u["phone"], sid)) != 1:
        raise HTTPException(409, "Vaqt band bo‘ldi")
    s = slot_info(sid)
    spawn(send(u["user_id"], f"✅ Band qilindi\n{s['org']}\n{s['name']}\n{s['when_text']}"))
    return {"ok": True}

@app.post("/api/slots/{sid}/cancel")
async def user_cancel(sid: int, x_init_data: str = Header("")):
    u = tg_user(x_init_data)
    if run("UPDATE time_slots SET booked_by=NULL, booked_name=NULL, booked_phone=NULL WHERE id=? AND booked_by=?", (sid, u["id"])) != 1:
        raise HTTPException(404, "Bron topilmadi")
    spawn(broadcast(free_text(slot_info(sid)), skip=u["id"]))
    return {"ok": True}

# ================= LOGIN (admin / super admin) =================
class Login(BaseModel):
    role: str
    login: str
    password: str

@app.post("/api/auth/login")
def login(b: Login, request: Request):
    throttle(request)
    if b.role == "super":
        ok = bool(SUPER_LOGIN and SUPER_PASS) and hmac.compare_digest(b.login.encode(), SUPER_LOGIN.encode()) \
             and hmac.compare_digest(b.password.encode(), SUPER_PASS.encode())
        if not ok: raise HTTPException(401, "Login yoki parol noto‘g‘ri")
        return {"token": make_token("super", 0), "role": "super", "org": "Server egasi"}
    r = run("SELECT * FROM admins WHERE login=?", (b.login.strip(),), fetch=True)
    if not r or not check_pw(b.password, r[0]["pass_hash"]): raise HTTPException(401, "Login yoki parol noto‘g‘ri")
    return {"token": make_token("admin", r[0]["id"]), "role": "admin", "org": r[0]["org"]}

# ================= SUPER ADMIN =================
class NewAdmin(BaseModel):
    org: str
    login: str
    password: str

@app.get("/api/super/admins")
def list_admins(authorization: str = Header("")):
    need_super(authorization)
    return run("""SELECT a.id, a.org, a.login, (SELECT COUNT(*) FROM services s WHERE s.admin_id=a.id) AS services
        FROM admins a ORDER BY a.id""", fetch=True)

@app.post("/api/super/admins")
def add_admin(b: NewAdmin, authorization: str = Header("")):
    need_super(authorization)
    org, lg = b.org.strip(), b.login.strip()
    if not org or len(lg) < 3 or len(b.password) < 6: raise HTTPException(400, "Login kamida 3, parol kamida 6 belgi bo‘lsin")
    if run("SELECT id FROM admins WHERE login=?", (lg,), fetch=True): raise HTTPException(409, "Bu login band")
    run("INSERT INTO admins(org,login,pass_hash) VALUES(?,?,?)", (org, lg, hash_pw(b.password)))
    return {"ok": True}

@app.post("/api/super/admins/{aid}/password")
def reset_pw(aid: int, b: Phone, authorization: str = Header("")):
    need_super(authorization)
    if len(b.phone) < 6: raise HTTPException(400, "Parol kamida 6 belgi bo‘lsin")
    run("UPDATE admins SET pass_hash=? WHERE id=?", (hash_pw(b.phone), aid))
    return {"ok": True}

@app.delete("/api/super/admins/{aid}")
def del_admin(aid: int, authorization: str = Header("")):
    need_super(authorization)
    run("DELETE FROM time_slots WHERE service_id IN (SELECT id FROM services WHERE admin_id=?)", (aid,))
    run("DELETE FROM services WHERE admin_id=?", (aid,))
    run("DELETE FROM admins WHERE id=?", (aid,))
    return {"ok": True}

# ================= ADMIN =================
class NewService(BaseModel):
    name: str
    cat: str

@app.get("/api/admin/services")
def a_services(authorization: str = Header("")):
    aid = need_admin(authorization)
    return run("SELECT id, name, cat FROM services WHERE admin_id=? ORDER BY id", (aid,), fetch=True)

@app.post("/api/admin/services")
def a_add_service(b: NewService, authorization: str = Header("")):
    aid = need_admin(authorization)
    if not b.name.strip() or not b.cat.strip(): raise HTTPException(400, "Nom va turkumni yozing")
    run("INSERT INTO services(admin_id,name,cat) VALUES(?,?,?)", (aid, b.name.strip(), b.cat.strip()))
    return {"ok": True}

@app.delete("/api/admin/services/{sid}")
async def a_del_service(sid: int, authorization: str = Header("")):
    aid = need_admin(authorization)
    if not run("SELECT id FROM services WHERE id=? AND admin_id=?", (sid, aid), fetch=True): raise HTTPException(404)
    for s in run(SLOT_SQL + " WHERE t.service_id=? AND t.booked_by IS NOT NULL", (sid,), fetch=True):
        spawn(send(s["booked_by"], f"❌ Broningiz bekor qilindi\n{s['org']} · {s['name']}\n{s['when_text']}", False))
    run("DELETE FROM time_slots WHERE service_id=?", (sid,))
    run("DELETE FROM services WHERE id=?", (sid,))
    return {"ok": True}

class NewSlot(BaseModel):
    service_id: int
    starts_at: str
    old_price: int
    new_price: int

@app.get("/api/admin/slots")
def a_slots(authorization: str = Header("")):
    aid = need_admin(authorization)
    return run(SLOT_SQL + " WHERE s.admin_id=? ORDER BY t.starts_at DESC, t.id DESC", (aid,), fetch=True)

@app.post("/api/admin/slots")
async def a_add_slot(b: NewSlot, authorization: str = Header("")):
    aid = need_admin(authorization)
    if not run("SELECT id FROM services WHERE id=? AND admin_id=?", (b.service_id, aid), fetch=True): raise HTTPException(404, "Servis topilmadi")
    if not (0 < b.new_price <= b.old_price): raise HTTPException(400, "Narxlar noto‘g‘ri (chegirmali narx eski narxdan oshmasin)")
    r = run("INSERT INTO time_slots(service_id,starts_at,when_text,old_price,new_price) VALUES(?,?,?,?,?) RETURNING id",
            (b.service_id, b.starts_at, when_text(b.starts_at), b.old_price, b.new_price), fetch=True)
    spawn(broadcast(free_text(slot_info(r[0]["id"]))))
    return {"ok": True}

def own_slot(sid, aid):
    s = slot_info(sid)
    r = run("SELECT id FROM services WHERE id=? AND admin_id=?", (s["service_id"], aid), fetch=True) if s else None
    if not r: raise HTTPException(404, "Topilmadi")
    return s

@app.post("/api/admin/slots/{sid}/cancel")
async def a_cancel(sid: int, authorization: str = Header("")):
    s = own_slot(sid, need_admin(authorization))
    if s["booked_by"] is None: raise HTTPException(404, "Bu vaqt band emas")
    run("UPDATE time_slots SET booked_by=NULL, booked_name=NULL, booked_phone=NULL WHERE id=?", (sid,))
    spawn(send(s["booked_by"], f"❌ Broningiz tashkilot tomonidan bekor qilindi\n{s['org']} · {s['name']}\n{s['when_text']}", False))
    spawn(broadcast(free_text(s), skip=s["booked_by"]))
    return {"ok": True}

@app.delete("/api/admin/slots/{sid}")
async def a_del_slot(sid: int, authorization: str = Header("")):
    s = own_slot(sid, need_admin(authorization))
    if s["booked_by"] is not None:
        spawn(send(s["booked_by"], f"❌ Broningiz bekor qilindi\n{s['org']} · {s['name']}\n{s['when_text']}", False))
    run("DELETE FROM time_slots WHERE id=?", (sid,))
    return {"ok": True}
