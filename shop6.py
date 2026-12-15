import os, re, hmac, urllib.request, urllib.parse, json, base64, sqlite3, time, threading
import hashlib, shutil, subprocess, tempfile
from html import escape
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import telebot

TOKEN = os.getenv("BOT_TOKEN")
OWNER = 8977427583
WEBAPP = os.getenv("WEBAPP_URL", "")          # رابط السيرفر العام (HTTPS)
bot = telebot.TeleBot(TOKEN, num_threads=1)
db = sqlite3.connect("shop.db", check_same_thread=False, isolation_level=None)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS games(id INTEGER PRIMARY KEY, name TEXT, emoji TEXT);
CREATE TABLE IF NOT EXISTS packs(id INTEGER PRIMARY KEY, game INT, section TEXT, name TEXT, price REAL, cost REAL, gift TEXT, best INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS methods(id INTEGER PRIMARY KEY, name TEXT, number TEXT);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, banned INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY, name TEXT, link TEXT);
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, user INT, game TEXT, pack TEXT, price REAL, cost REAL, gid TEXT, method TEXT, photo TEXT, status TEXT DEFAULT 'pending', created TEXT, done TEXT);
""")

def q(sql, *a): return db.execute(sql, a).fetchall()
def one(sql, *a): return db.execute(sql, a).fetchone()

if not one("SELECT 1 FROM games"):
    for n, e in [("ببجي موبايل", "🪂"), ("فري فاير", "🔥"), ("بيس / فيفا", "⚽"), ("جواهر ألعاب تانية", "💎")]:
        q("INSERT INTO games(name,emoji) VALUES(?,?)", n, e)
    for n, p, best in [("60 شدة", 55, 0), ("325 شدة", 245, 0), ("660 شدة", 500, 1)]:
        q("INSERT INTO packs(game,section,name,price,cost,gift,best) VALUES(1,'شدات',?,?,?,'',?)", n, p, p, best)
    for n in ("محفظة", "انستا باي"):
        q("INSERT INTO methods(name,number) VALUES(?,'')", n)

# تعديل الألعاب ورصيد العملاء (بيشتغل على القاعدة القديمة كمان)
if one("SELECT 1 FROM games WHERE name='بيس / فيفا'"):
    q("UPDATE games SET name='بيس موبايل' WHERE name='بيس / فيفا'")
    q("INSERT INTO games(name,emoji) VALUES('فيفا موبايل','🏆')")
q("DELETE FROM packs WHERE game IN (SELECT id FROM games WHERE name='جواهر ألعاب تانية')")
q("DELETE FROM games WHERE name='جواهر ألعاب تانية'")
if "balance" not in [c["name"] for c in q("PRAGMA table_info(users)")]:
    q("ALTER TABLE users ADD COLUMN balance REAL DEFAULT 0")
q("CREATE TABLE IF NOT EXISTS deposits(id INTEGER PRIMARY KEY, user INT, amount REAL, method TEXT, photo TEXT, status TEXT DEFAULT 'pending')")

# أعمدة جديدة: أكونت وباسورد بيس + ملاحظة فحص الإسكرين
db.execute("PRAGMA secure_delete=ON")   # الباسورد الممسوح مايفضلش جوه ملف القاعدة
for table, col in (("orders", "account"), ("orders", "password"), ("orders", "note"), ("deposits", "note")):
    if col not in [c["name"] for c in q(f"PRAGMA table_info({table})")]:
        q(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")
for col, kind in (("code", "TEXT"), ("code_wait", "INT DEFAULT 0")):   # كود تأكيد بيس
    if col not in [c["name"] for c in q("PRAGMA table_info(orders)")]:
        q(f"ALTER TABLE orders ADD COLUMN {col} {kind}")
q("CREATE TABLE IF NOT EXISTS used_photos(hash TEXT PRIMARY KEY, user INT)")
q("CREATE TABLE IF NOT EXISTS secret_msgs(order_id INT, chat INT, msg INT)")   # رسائل الأدمن اللي فيها باسورد

def balance(uid): return one("SELECT balance FROM users WHERE id=?", uid)["balance"]

# باقات المتجر (بتتضاف مرة واحدة بس، وبعدها عدّل من لوحة الأدمن)
if one("PRAGMA user_version")[0] < 1:
    catalog = {
        "بيس موبايل": ("كوينز", "كوين 🟡", "500:270 1000:470 1500:720 2000:900 3000:1300 4000:1800 5000:2000 6000:2450 7000:2900 8000:3300 10000:3550 15000:5200 20000:7200 30000:10200"),
        "فيفا موبايل": ("FC Points", "FC Points", "40:40 100:70 520:270 1070:520 2200:1020 5750:2520 12000:5020"),
        "فري فاير": ("جواهر", "جوهرة", "110:80 231:135 460:250 510:300 583:300 814:415 1188:590 1650:820 2420:1155 3000:1435 5600:2685 8000:3805 10000:4735")}
    for game, (section, unit, items) in catalog.items():
        g = one("SELECT id FROM games WHERE name=?", game)
        if not g: continue
        q("DELETE FROM packs WHERE game=?", g["id"])
        for item in items.split():
            amount, price = item.split(":")
            q("INSERT INTO packs(game,section,name,price,cost,gift) VALUES(?,?,?,?,?,'')", g["id"], section, f"{amount} {unit}", float(price), float(price))
    q("PRAGMA user_version=1")

STATUS = {"pending": "⏳ مراجعة", "accepted": "🔄 جاري الشحن", "done": "✅ تم", "rejected": "❌ مرفوض"}
menu, step = {}, {}   # أزرار المستخدم الحالية / الخطوة المنتظرة

def is_admin(u): return u == OWNER or bool(one("SELECT 1 FROM admins WHERE id=?", u))
def today(): return datetime.now().strftime("%Y-%m-%d")
def now(): return datetime.now().strftime("%Y-%m-%d %H:%M")
def money(x): return f"{x:g} ج"
def copy(x): return f"<code>{escape(str(x))}</code>"   # دوسة واحدة على النص تنسخه
def is_pes(game): return "بيس" in game

# ألوان الأزرار: primary أزرق، success أخضر، danger أحمر (Bot API 9.4)
def btn(text, style="primary", **kw): return {"text": text, "style": style, **kw}

def send(uid, text, rows, mode=None):
    """rows: صفوف من (نص الزرار, دالة). بتظهر على الكيبورد"""
    menu[uid] = {t: f for r in rows for t, f in r}
    kb = [[btn(t) for t, _ in r] for r in rows]
    kb.append([btn("🏠 الرئيسية")])
    bot.send_message(uid, text, parse_mode=mode, reply_markup=json.dumps({"keyboard": kb, "resize_keyboard": True}))

def grid(items, n=2): return [items[i:i+n] for i in range(0, len(items), n)]

def ask(uid, text, fn, mode=None):
    send(uid, text, [], mode)
    step[uid] = fn

# ---------- المستخدم ----------
MAIN = ["🎮 شحن لعبة", "💰 أسعار الشحن", "📞 الدعم / كلمنا", "👤 حسابي"]

def home(uid):
    step.pop(uid, None); menu[uid] = {}
    kb = [[btn(MAIN[0], "success")], [btn(MAIN[1]), btn(MAIN[2])], [btn(MAIN[3])]]
    app = btn("📱 التطبيق", web_app={"url": app_url(uid)}) if WEBAPP else btn("📱 التطبيق")
    kb.append([app])
    kb.insert(3, [btn("💳 إيداع الأموال", "success")])
    if is_admin(uid): kb.insert(0, [btn("⚙️ لوحة الأدمن", "danger")])
    if waiting_order(uid): kb.insert(0, [btn(CODE_BTN, "danger")])
    bot.send_message(uid, "اهلا بك في استور حمزاوي لبيع وشراء وتبديل وشحن حسابات بيس وببجي وفري فاير", reply_markup=json.dumps({"keyboard": kb, "resize_keyboard": True}))

def app_url(uid):
    data = {
        "g": [[g["id"], g["name"], g["emoji"], [[p["id"], p["name"], p["price"], p["gift"], p["best"], p["section"]]
               for p in q("SELECT * FROM packs WHERE game=?", g["id"])]] for g in q("SELECT * FROM games")],
        "m": [[m["id"], m["name"]] for m in q("SELECT * FROM methods WHERE number!=''")] + [[-1, "رصيدي"]],
        "o": [[o["id"], o["game"], o["pack"], o["price"], STATUS[o["status"]]] for o in q("SELECT * FROM orders WHERE user=? ORDER BY id DESC LIMIT 5", uid)],
        "n": one("SELECT COUNT(DISTINCT user) c FROM orders WHERE status='done' AND done LIKE ?", today() + "%")["c"]}
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    return f"{WEBAPP}?d={base64.urlsafe_b64encode(raw).decode()}"

def games_menu(uid):
    rows = grid([(f"{g['emoji']} {g['name']}", lambda u, g=g["id"]: sections(u, g)) for g in q("SELECT * FROM games")])
    send(uid, "اختار اللعبة 👇", rows)
    if WEBAPP:  # sendData بيشتغل بس من زرار الكيبورد
        kb = [[btn("📱 افتح المتجر", "success", web_app={"url": app_url(uid)})]]
        kb += [[btn(t) for t, _ in r] for r in rows] + [[btn("🏠 الرئيسية")]]
        bot.send_message(uid, "أو اشحن من الميني آب ✨", reply_markup=json.dumps({"keyboard": kb, "resize_keyboard": True}))

def sections(uid, gid):
    s = [r["section"] for r in q("SELECT DISTINCT section FROM packs WHERE game=?", gid)]
    if len(s) < 2: return packs(uid, gid, s[0] if s else "")
    send(uid, "اختار القسم", grid([(x, lambda u, x=x: packs(u, gid, x)) for x in s]) + [[("🔙 رجوع", games_menu)]])

def packs(uid, gid, sec):
    rows = [[(f"{'🔥 ' if p['best'] else ''}{p['name']} - {money(p['price'])}", lambda u, i=p["id"]: get_id(u, i))]
            for p in q("SELECT * FROM packs WHERE game=? AND section=?", gid, sec)]
    send(uid, "اختار الباقة" if rows else "مفيش باقات لسه", rows + [[("🔙 رجوع", games_menu)]])

NAME_KEY = os.getenv("NAME_API_KEY", "")   # اشتراك من neferbyte.com (خدمة خارجية مدفوعة)
SLUGS = {"ببجي موبايل": "pubgm-global", "فري فاير": "ff-global"}

def check_player(uid, pid, gid, then):
    g = one("SELECT g.name FROM packs p JOIN games g ON g.id=p.game WHERE p.id=?", pid)
    slug = g and SLUGS.get(g["name"])
    if not NAME_KEY or not slug: return then(gid)
    try:
        req = urllib.request.Request(f"https://api.neferbyte.com/game-id-checker/{slug}/{gid}",
                                     headers={"x-api-key": NAME_KEY, "User-Agent": "shop-bot"})
        res = json.load(urllib.request.urlopen(req, timeout=10))
        name = res["data"]["username"]
    except Exception as e:
        print("name check:", e)
        return send(uid, f"مقدرناش نتأكد من الاسم. راجع الـ ID: {copy(gid)}",
                    [[("➡️ الـ ID صح، كمل", lambda u: then(gid))], [("🔙 رجوع", games_menu)]], "HTML")
    send(uid, f"👤 اسم اللاعب: {escape(name)}\nالـ ID: {copy(gid)}\nده حسابك؟",
         [[("✅ أيوه كمل", lambda u: then(f"{gid} ({name})"))], [("🔙 لأ، رجوع", games_menu)]], "HTML")

def choose(uid, pid, gid):
    rows = [[(f"{'🟣' if i == 0 else '🟠'} {x['name']}", lambda u, mid=x["id"]: pay(u, pid, gid, mid))]
            for i, x in enumerate(q("SELECT * FROM methods WHERE number!=''"))]
    rows.append([("💼 من رصيدي", lambda u: pay(u, pid, gid, -1))])
    send(uid, "اختار طريقة الدفع" if rows else "طرق الدفع لسه متضافتش، كلم الدعم", rows)

def get_account(uid, then):
    """بيس موبايل: ياخد الأكونت والباسورد بدل الـ ID"""
    def got_account(m):
        account = (m.text or "").strip()
        if not 3 <= len(account) <= 100: return ask(uid, "ابعت الأكونت كتابة (الإيميل أو Konami ID)", got_account)
        def got_password(m):
            password = (m.text or "").strip()
            if not 4 <= len(password) <= 100: return ask(uid, "ابعت الباسورد كتابة", got_password)
            try: bot.delete_message(uid, m.message_id)   # نمسح الباسورد من الشات
            except Exception as e: print("delete:", e)
            send(uid, f"الأكونت: {copy(account)}\nاستلمنا الباسورد 🔒\nالبيانات صح؟",
                 [[("✅ أيوه كمل", lambda u: then((account, password)))], [("🔁 ابعتهم تاني", lambda u: get_account(u, then))]], "HTML")
        ask(uid, "🔑 ابعت الباسورد بتاع الأكونت", got_password)
    ask(uid, "📧 ابعت الأكونت (الإيميل أو Konami ID) بتاع بيس موبايل", got_account)

def get_id(uid, pid):
    g = one("SELECT g.name FROM packs p JOIN games g ON g.id=p.game WHERE p.id=?", pid)
    if not g: return games_menu(uid)
    if is_pes(g["name"]): return get_account(uid, lambda creds: choose(uid, pid, creds))
    def got(m):
        gid = (m.text or "").strip()
        if not (gid.isdigit() and 4 <= len(gid) <= 20): return ask(uid, "الـ ID لازم أرقام بس، ابعته تاني", got)
        check_player(uid, pid, gid, lambda full: choose(uid, pid, full))
    ask(uid, "✍️ ابعت الـ ID بتاعك في اللعبة", got)

# ---------- كود تأكيد بيس موبايل ----------
CODE_BTN = "🔑 ابعت الكود"

def waiting_order(uid):
    """آخر طلب الأدمن مستني كود عليه من العميل"""
    return one("SELECT id FROM orders WHERE user=? AND code_wait=1 AND status='accepted' ORDER BY done DESC, id DESC LIMIT 1", uid)

def clean_code(text):
    return re.sub(r"[\s-]", "", normalize(text or "")) if text else ""

def ask_code(uid, oid=None):
    o = waiting_order(uid) if oid is None else {"id": oid}
    if not o:
        home(uid); return bot.send_message(uid, "مفيش كود مطلوب منك دلوقتي")
    ask(uid, f"🔑 طلب رقم {o['id']}: محتاجين كود التأكيد اللي وصلك على إيميل الأكونت.\nابعته هنا دلوقتي",
        lambda m: got_code(uid, o["id"], m.text))

def got_code(uid, oid, text):
    code = (text or "").strip().replace(" ", "").replace("-", "")
    code = code.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))
    if not re.fullmatch(r"[A-Za-z0-9]{4,12}", code):
        return ask(uid, "ابعت الكود بس (أرقام أو حروف إنجليزي)", lambda m: got_code(uid, oid, m.text))
    if not db.execute("UPDATE orders SET code=?, code_wait=0 WHERE id=? AND user=? AND code_wait=1 AND status='accepted'", (code, oid, uid)).rowcount:
        home(uid); return bot.send_message(uid, "الطلب ده مش مستني كود دلوقتي")
    home(uid); bot.send_message(uid, "استلمنا الكود ✅ جاري الشحن")
    refresh_order(oid)

def refresh_order(oid):
    """يمسح رسايل الطلب القديمة عند الأدمنز ويبعت النسخة الجديدة"""
    delete_order_msgs(oid)
    for a in admins():
        try: show_order(a, oid)
        except Exception as e: print("notify:", e)

# ---------- فحص إسكرين التحويل (محتاج برنامج tesseract على السيرفر) ----------
TESSERACT = os.getenv("TESSERACT_CMD") or shutil.which("tesseract")
RECEIPT_WORDS = ("تحويل", "ارسال", "المبلغ", "جنيه", "العمليه", "فودافون", "انستا", "محفظه",
                 "transfer", "instapay", "vodafone", "egp", "transaction", "successful", "sent", "received", "amount")
bad_tries = {}   # عدد المحاولات المرفوضة لكل عميل

def normalize(text):
    text = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹أإآةى٫٬", "01234567890123456789اااهي.,"))
    return re.sub(r"[\u064B-\u0652\u0640\u200e\u200f\u202a-\u202e]", "", text).lower()

def read_image(data):
    """يرجع النص اللي في الصورة، أو None لو القراءة مش متاحة"""
    if not TESSERACT: return None
    with tempfile.TemporaryDirectory() as tmp:
        paths = [os.path.join(tmp, "a.jpg")]
        with open(paths[0], "wb") as f: f.write(data)
        try:   # نسخة مكبرة وواضحة (بتفرق مع الوضع الليلي)، لو Pillow متسطبة
            from PIL import Image, ImageOps
            img = ImageOps.grayscale(Image.open(paths[0]))
            if sum(img.resize((1, 1)).getdata()) < 128: img = ImageOps.invert(img)
            img = img.resize((img.width * 2, img.height * 2))
            paths.append(os.path.join(tmp, "b.png")); img.save(paths[1])
        except Exception as e: print("image:", e)
        texts = []
        for path in paths:
            for lang in ("ara+eng", "eng"):
                try: r = subprocess.run([TESSERACT, path, "stdout", "-l", lang], capture_output=True, timeout=30)
                except Exception as e: print("ocr:", e); break
                if r.returncode == 0: texts.append(r.stdout.decode("utf-8", "replace")); break
    return "\n".join(texts) if texts else None

def number_in(number, text):
    want = normalize(number)
    digits = re.sub(r"\D", "", want)
    if len(digits) >= 10 and not re.search(r"[a-z@]", want):   # رقم موبايل أو حساب
        joined = re.sub(r"(?<=\d)[ \-]+(?=\d)", "", text)
        return digits[-10:] in joined
    return re.sub(r"\s", "", want) in re.sub(r"\s", "", text)   # عنوان انستا باي

def amount_in(amount, text):
    plain = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    value = re.escape(f"{amount:.2f}".rstrip("0").rstrip("."))
    return bool(re.search(rf"(?<![\d.]){value}(?:\.0{{1,2}})?(?!\d|\.\d)", plain))

def check_receipt(uid, msg, number, amount, retry):
    """يرجع (ملاحظة للأدمن، بصمة الصورة). ولو الصورة مرفوضة يطلب غيرها ويرجع None"""
    try: data = bot.download_file(bot.get_file(msg.photo[-1].file_id).file_path)
    except Exception as e:
        print("download:", e)
        return "⚠️ الفحص التلقائي ماشتغلش، راجع الصورة بنفسك", None
    digest = hashlib.sha256(data).hexdigest()
    if one("SELECT 1 FROM used_photos WHERE hash=?", digest):
        ask(uid, "❌ الإسكرين دي اتبعتت قبل كده. ابعت إسكرين التحويل الجديد", retry)
        return None
    text = read_image(data)
    if text is None: return "⚠️ الفحص التلقائي ماشتغلش، راجع الصورة بنفسك", digest
    text = normalize(text)
    problem = None
    if not (any(w in text for w in RECEIPT_WORDS) and re.search(r"\d{2}", text)):
        problem = "الصورة دي مش باين إنها إسكرين تحويل"
    elif not number_in(number, text):
        problem = "رقم المحفظة/الحساب بتاعنا مش ظاهر في الإسكرين"
    if problem:
        bad_tries[uid] = bad_tries.get(uid, 0) + 1
        if bad_tries[uid] < 3:   # تالت مرة تروح للأدمن عشان مانظلمش عميل بسبب غلطة قراءة
            ask(uid, f"❌ {problem}\nاتأكد إنك حولت على {copy(number)} وابعت الإسكرين كاملة وواضحة", retry, "HTML")
            return None
        note = f"⚠️ {problem}"
    else:
        note = "🔎 الفحص التلقائي: إسكرين تحويل والرقم ظاهر"
    if not amount_in(amount, text): note += f"\n⚠️ المبلغ {money(amount)} مش ظاهر في الإسكرين"
    bad_tries.pop(uid, None)
    return note, digest

def remember_photo(uid, digest):
    if digest: q("INSERT OR IGNORE INTO used_photos VALUES(?,?)", digest, uid)

def pay(uid, pid, gid, mid):
    p = one("SELECT p.*, g.name gname FROM packs p JOIN games g ON g.id=p.game WHERE p.id=?", pid)
    m = one("SELECT * FROM methods WHERE id=? AND number!=''", mid)
    account = password = None
    if isinstance(gid, tuple): (account, password), gid = gid, ""   # بيس موبايل
    if mid == -1 and p:
        if not db.execute("UPDATE users SET balance=balance-? WHERE id=? AND balance>=?", (p["price"], uid, p["price"])).rowcount:
            home(uid); return bot.send_message(uid, f"رصيدك {money(balance(uid))} مش كفاية، دوس إيداع الأموال")
        oid = db.execute("INSERT INTO orders(user,game,pack,price,cost,gid,method,created,account,password) VALUES(?,?,?,?,?,?,'رصيدي',?,?,?)",
              (uid, p["gname"], p["name"], p["price"], p["cost"], gid, now(), account, password)).lastrowid
        home(uid); bot.send_message(uid, f"استلمنا طلبك رقم {oid} واتخصم من رصيدك ✅")
        for a in admins():
            try: show_order(a, oid)
            except Exception as e: print("notify:", e)
        return
    if not p or not m: return games_menu(uid)
    def photo(msg):
        if not msg.photo: return ask(uid, "ابعت صورة التحويل (صورة مش كلام)", photo)
        checked = check_receipt(uid, msg, m["number"], p["price"], photo)
        if not checked: return
        note, digest = checked
        oid = db.execute("INSERT INTO orders(user,game,pack,price,cost,gid,method,photo,created,account,password,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
              (uid, p["gname"], p["name"], p["price"], p["cost"], gid, m["name"], msg.photo[-1].file_id, now(), account, password, note)).lastrowid
        remember_photo(uid, digest)
        home(uid)
        bot.send_message(uid, f"استلمنا طلبك رقم {oid} ⏳ هنراجع التحويل")
        for a in {OWNER, *[r["id"] for r in q("SELECT id FROM admins")]}:
            try: show_order(a, oid)
            except Exception as e: print("notify:", e)
    send(uid, f"حوّل {copy(format(p['price'], 'g'))} ج على {escape(m['name'])}:\n{copy(m['number'])}\n(دوس على الرقم عشان تنسخه)",
         [[("📸 ابعت صورة التحويل", lambda u: ask(u, "📸 ابعت الصورة دلوقتي", photo))]], "HTML")
    step[uid] = photo   # لو بعت الصورة على طول تتقبل

# ---------- فحص التحويلات من رسائل المحفظة ----------
SMS_KEY = os.getenv("SMS_KEY", "")                  # كلمة سر طويلة من اختيارك
SMS_SENDER = os.getenv("SMS_SENDER", "VF-Cash")     # اسم مرسل رسائل المحفظة
pay_lock = threading.Lock()
q("CREATE TABLE IF NOT EXISTS sms(id INTEGER PRIMARY KEY, phone TEXT, amount REAL, at REAL, used INT DEFAULT 0, body TEXT UNIQUE)")
for col in ("phone TEXT", "matched INT DEFAULT 0"):
    if col.split()[0] not in [c["name"] for c in q("PRAGMA table_info(deposits)")]:
        q("ALTER TABLE deposits ADD COLUMN " + col)

def tell(chat, text):
    try: bot.send_message(chat, text)
    except Exception as e: print(e)

def match_deposit(did):
    """يربط الإيداع برسالة وصول الفلوس (نفس الرقم والمبلغ خلال 24 ساعة)"""
    with pay_lock:
        d = one("SELECT * FROM deposits WHERE id=? AND matched=0 AND status!='rejected'", did)
        if not d or not d["phone"]: return False
        m = one("SELECT id FROM sms WHERE used=0 AND phone=? AND amount=? AND at>?", d["phone"], d["amount"], time.time() - 86400)
        if not m: return False
        q("UPDATE sms SET used=1 WHERE id=?", m["id"])
        q("UPDATE deposits SET matched=1 WHERE id=?", did)
        if d["status"] != "pending": return False   # الأدمن قبله يدوي قبل كده
        q("UPDATE deposits SET status='done' WHERE id=?", did)
        q("UPDATE users SET balance=balance+? WHERE id=?", d["amount"], d["user"])
    tell(d["user"], f"وصل التحويل ✅ اتضاف {money(d['amount'])} لرصيدك")
    for a in admins():
        try: bot.send_message(a, f"✅ إيداع تلقائي #{did}: {money(d['amount'])} من {copy(d['phone'])}", parse_mode="HTML")
        except Exception as e: print(e)
    return True

def on_sms(sender, text):
    if sender.strip().lower() != SMS_SENDER.lower(): return
    got = re.search(r"(?:استلام|received).*?([\d,]+(?:\.\d+)?)\s*(?:جنيه|جنية|ج\.?م|EGP)", text, re.S | re.I)
    phone = re.search(r"01[0125]\d{8}", text)
    if not got or not phone: return
    q("INSERT OR IGNORE INTO sms(phone,amount,at,body) VALUES(?,?,?,?)", phone.group(), float(got.group(1).replace(",", "")), time.time(), text)
    for d in q("SELECT id FROM deposits WHERE phone=? AND matched=0 AND status!='rejected'", phone.group()):
        match_deposit(d["id"])

def admins(): return {OWNER, *[r["id"] for r in q("SELECT id FROM admins")]}

def show_deposit(a, did):
    d = one("SELECT * FROM deposits WHERE id=?", did)
    ik = [[btn("✅ قبول الإيداع", "success", callback_data=f"dep_ok:{did}"), btn("❌ رفض", "danger", callback_data=f"dep_no:{did}")]]
    cap = f"💳 إيداع #{did}\nالمبلغ: {money(d['amount'])}\nالدفع: {escape(d['method'])}\nالعميل: {copy(d['user'])}"
    if d["phone"]: cap += f"\nحوّل من: {copy(d['phone'])}"
    if d["note"]: cap += f"\n\n{escape(d['note'])}"
    bot.send_photo(a, d["photo"], caption=cap, parse_mode="HTML", reply_markup=json.dumps({"inline_keyboard": ik}))

def deposit(uid):
    def amount(m):
        try:
            value = float((m.text or "").strip())
            assert 1 <= value <= 100000
        except (ValueError, AssertionError):
            return ask(uid, "ابعت المبلغ أرقام بس، مثلاً 100", amount)
        rows = [[(x["name"], lambda u, mid=x["id"]: transfer(u, value, mid))] for x in q("SELECT * FROM methods WHERE number!=''")]
        send(uid, "اختار طريقة الإيداع" if rows else "طرق الإيداع لسه متضافتش، كلم الدعم", rows)
    ask(uid, f"رصيدك: {money(balance(uid))}\nابعت المبلغ اللي عايز تودعه", amount)

def transfer(uid, value, mid):
    meth = one("SELECT * FROM methods WHERE id=?", mid)
    if not meth: return home(uid)
    auto = bool(SMS_KEY) and "محفظة" in meth["name"]
    phone = None
    def photo(msg):
        if not msg.photo: return ask(uid, "ابعت صورة التحويل (صورة مش كلام)", photo)
        checked = check_receipt(uid, msg, meth["number"], value, photo)
        if not checked: return
        note, digest = checked
        did = db.execute("INSERT INTO deposits(user,amount,method,photo,phone,note) VALUES(?,?,?,?,?,?)",
                         (uid, value, meth["name"], msg.photo[-1].file_id, phone, note)).lastrowid
        remember_photo(uid, digest)
        home(uid)
        if auto and match_deposit(did): return
        bot.send_message(uid, "استلمنا الإيداع ⏳ هنراجعه")
        for a in admins():
            try: show_deposit(a, did)
            except Exception as e: print("notify:", e)
    def number(msg):
        nonlocal phone
        phone = (msg.text or "").strip()
        if not re.fullmatch(r"01[0125][0-9]{8}", phone): return ask(uid, "ابعت رقم صحيح من 11 رقم", number)
        did = db.execute("INSERT INTO deposits(user,amount,method,phone) VALUES(?,?,?,?)", (uid, value, meth["name"], phone)).lastrowid
        if match_deposit(did): return home(uid)
        q("DELETE FROM deposits WHERE id=?", did)
        ask(uid, "لسه ما وصلتش رسالة التحويل، ابعت صورة التحويل 📸", photo)
    head = f"حوّل {copy(format(value, 'g'))} ج على {escape(meth['name'])}:\n{copy(meth['number'])}\n(دوس على الرقم عشان تنسخه)\n"
    if auto: ask(uid, head + "بعد التحويل ابعت الرقم اللي حوّلت منه", number, "HTML")
    else: ask(uid, head + "وبعدين ابعت صورة التحويل 📸", photo, "HTML")

def pending_deposits(uid):
    rows = q("SELECT id FROM deposits WHERE status='pending' AND photo IS NOT NULL LIMIT 10")
    for r in rows: show_deposit(uid, r["id"])
    if not rows: bot.send_message(uid, "مفيش إيداعات جديدة")

def prices(uid):
    lines = []
    for g in q("SELECT * FROM games"):
        lines.append(f"\n{g['emoji']} {g['name']}")
        lines += [f"• {p['name']} — {money(p['price'])}" for p in q("SELECT * FROM packs WHERE game=?", g["id"])] or ["• قريباً"]
    bot.send_message(uid, "\n".join(lines) or "قريباً")

def support(uid):
    def got(m):
        for a in {OWNER, *[r["id"] for r in q("SELECT id FROM admins")]}:
            try:
                bot.send_message(a, f"📞 رسالة دعم من {copy(uid)} (اعمل Reply على الرسالة اللي تحت)", parse_mode="HTML")
                bot.forward_message(a, uid, m.message_id)
                sent_support[a] = uid
            except Exception as e: print(e)
        home(uid); bot.send_message(uid, "وصلتنا ✅ هنرد عليك")
    ask(uid, "اكتب مشكلتك أو ابعت صورة", got)
sent_support = {}

def account(uid):
    s = one("SELECT COUNT(*) c, COALESCE(SUM(price),0) s FROM orders WHERE user=? AND status='done'", uid)
    last = "\n".join(f"#{o['id']} {o['game']} {o['pack']} {STATUS[o['status']]}" for o in q("SELECT * FROM orders WHERE user=? ORDER BY id DESC LIMIT 5", uid))
    bot.send_message(uid, f"👤 ID: {copy(uid)}\nرصيدك: {money(balance(uid))}\nشحنت {s['c']} مرة بإجمالي {money(s['s'])}\n\n{escape(last)}", parse_mode="HTML")

# ---------- الاشتراك الإجباري ----------
def missing_channels(uid):
    out = []
    for c in q("SELECT * FROM channels"):
        try:
            if bot.get_chat_member(c["name"], uid).status in ("left", "kicked"): out.append(c)
        except Exception as e: print("channel:", c["name"], e)
    return out

def subscribed(uid):
    if is_admin(uid): return True
    need = missing_channels(uid)
    if not need: return True
    step.pop(uid, None); menu[uid] = {}
    links = [[btn("📢 " + c["name"], url=c["link"])] for c in need]
    bot.send_message(uid, "لازم تشترك في القنوات دي الأول 👇", reply_markup=json.dumps({"inline_keyboard": links}))
    bot.send_message(uid, "بعد الاشتراك دوس الزرار", reply_markup=json.dumps({"keyboard": [[btn("✅ اشتركت", "success")]], "resize_keyboard": True}))
    return False

def channel_admin(uid):
    def add(chat, link):
        try: ok = bot.get_chat_member(chat, bot.get_me().id).status == "administrator"
        except Exception: ok = False
        if not ok or not link.startswith("https://t.me/"):
            bot.send_message(uid, "⚠️ ماتضافتش: خلي البوت أدمن في القناة واتأكد إن الرابط بيبدأ بـ https://t.me/")
            raise ValueError
        q("INSERT INTO channels(name,link) VALUES(?,?)", chat, link)
    def delete(u, i):
        q("DELETE FROM channels WHERE id=?", i); bot.send_message(u, "اتحذفت ✅"); admin(u)
    rows = [[(f"🗑️ {c['name']}", lambda u, i=c["id"]: delete(u, i))] for c in q("SELECT * FROM channels")]
    rows.append([("➕ إضافة قناة", lambda u: form(u, "معرف القناة | الرابط\nمثال: @mychannel | https://t.me/mychannel", 2, add))])
    rows.append([("🔙 لوحة الأدمن", admin)])
    send(uid, "قنوات الاشتراك الإجباري (دوس على قناة لحذفها)", rows)

# ---------- الأدمن ----------
def show_order(a, oid):
    o = one("SELECT * FROM orders WHERE id=?", oid)
    ik = []
    if o["status"] == "pending":
        ik = [[btn("✅ قبول وشحن", "success", callback_data=f"accepted:{oid}"), btn("❌ رفض", "danger", callback_data=f"rejected:{oid}")]]
    elif o["status"] == "accepted":
        ik = [[btn("✅ تم الشحن", "success", callback_data=f"done:{oid}"), btn("❌ رفض", "danger", callback_data=f"rejected:{oid}")]]
    if o["account"] and o["status"] in ("pending", "accepted"):
        ik.insert(0, [btn("🔑 طلب الكود", "primary", callback_data=f"code:{oid}")])
    if o["account"]:
        secret = o["password"] is not None
        who = f"الأكونت: {copy(o['account'])}\nالباسورد: {copy(o['password']) if secret else '🔒 اتمسح'}"
        if o["code"]: who += f"\n🔑 الكود: {copy(o['code'])}"
        elif o["code_wait"]: who += "\n⏳ مستني الكود من العميل"
    else:
        secret = False
        gid, _, name = o["gid"].partition(" ")
        who = f"الـ ID: {copy(gid)} {escape(name)}"
    cap = (f"طلب #{oid} 🔔 {STATUS[o['status']]}\nاللعبة: {escape(o['game'])}\nالباقة: {escape(o['pack'])}\n{who}\n"
           f"السعر: {money(o['price'])}\nالدفع: {escape(o['method'])}\nالعميل: {copy(o['user'])}\n{o['created']}")
    if o["note"]: cap += f"\n\n{escape(o['note'])}"
    mk = json.dumps({"inline_keyboard": ik})
    if o["photo"]: sent = bot.send_photo(a, o["photo"], caption=cap, parse_mode="HTML", reply_markup=mk)
    else: sent = bot.send_message(a, cap, parse_mode="HTML", reply_markup=mk)
    if secret: q("INSERT INTO secret_msgs VALUES(?,?,?)", oid, a, sent.message_id)

def delete_order_msgs(oid):
    for r in q("SELECT * FROM secret_msgs WHERE order_id=?", oid):
        try: bot.delete_message(r["chat"], r["msg"])
        except Exception as e: print("wipe:", e)
    q("DELETE FROM secret_msgs WHERE order_id=?", oid)

def wipe_secret(oid):
    """بعد ما الطلب يخلص: يمسح الباسورد والكود من القاعدة ومن رسائل الأدمنز"""
    q("UPDATE orders SET password=NULL, code=NULL, code_wait=0 WHERE id=?", oid)
    delete_order_msgs(oid)

def list_orders(uid, status):
    rows = q("SELECT id FROM orders WHERE status=? ORDER BY id LIMIT 10", status)
    for r in rows: show_order(uid, r["id"])
    if not rows: bot.send_message(uid, "مفيش طلبات 👌")

def all_orders(uid):
    t = "\n".join(f"#{o['id']} {o['created']} | {o['game']} {o['pack']} | {STATUS[o['status']]}" for o in q("SELECT * FROM orders ORDER BY id DESC LIMIT 30"))
    bot.send_message(uid, t or "مفيش طلبات")

def form(uid, prompt, count, save):
    """يستقبل بيانات مفصولة بـ | ويحفظها"""
    def got(m):
        v = [x.strip() for x in (m.text or "").split("|")]
        try:
            assert len(v) == count and v[0]
            save(*v)
        except (ValueError, AssertionError):
            return ask(uid, "❌ صيغة غلط\n" + prompt, got)
        bot.send_message(uid, "تم ✅"); admin(uid)
    ask(uid, prompt, got)

def pick(uid, title, table, fn):
    send(uid, title, [[(f"{r['id']}. {r['name']}", lambda u, i=r["id"]: fn(u, i))] for r in q(f"SELECT * FROM {table}")] + [[("🔙 لوحة الأدمن", admin)]])

def game_admin(uid, gid):
    def add(sec, name, price, cost, gift):
        q("INSERT INTO packs(game,section,name,price,cost,gift) VALUES(?,?,?,?,?,?)", gid, sec, name, float(price), float(cost), "" if gift == "-" else gift)
    def delete(u):
        q("DELETE FROM packs WHERE game=?", gid); q("DELETE FROM games WHERE id=?", gid); admin(u)
    rows = [[(f"{p['id']}. {p['name']} - {money(p['price'])}", lambda u, i=p["id"]: pack_admin(u, i))] for p in q("SELECT * FROM packs WHERE game=?", gid)]
    send(uid, "اختار باقة تعدلها أو ضيف جديدة", rows + [[("➕ باقة / قسم", lambda u: form(u, "القسم | اسم الباقة | السعر | التكلفة | الهدية أو -", 5, add))],
                                                        [("🗑️ حذف اللعبة", delete), ("🔙 لوحة الأدمن", admin)]])

def pack_admin(uid, pid):
    def price(p, c): q("UPDATE packs SET price=?, cost=? WHERE id=?", float(p), float(c), pid)
    def best(u):
        q("UPDATE packs SET best=(id=?) WHERE game=(SELECT game FROM packs WHERE id=?)", pid, pid); admin(u)
    def delete(u): q("DELETE FROM packs WHERE id=?", pid); admin(u)
    send(uid, "تعديل الباقة", [[("✏️ السعر", lambda u: form(u, "السعر | التكلفة", 2, price)), ("🔥 الأكثر مبيعاً", best)],
                              [("🗑️ حذف الباقة", delete), ("🔙 لوحة الأدمن", admin)]])

def new_game(uid):
    form(uid, "اسم اللعبة | إيموجي", 2, lambda n, e: q("INSERT INTO games(name,emoji) VALUES(?,?)", n, e))

def method_admin(uid):
    def edit(u, i):
        send(u, "طريقة الدفع", [[("✏️ تغيير الرقم", lambda u: form(u, "الاسم | الرقم", 2, lambda n, num: q("UPDATE methods SET name=?, number=? WHERE id=?", n, num, i)))],
                               [("🗑️ حذف الطريقة", lambda u: (q("DELETE FROM methods WHERE id=?", i), admin(u)))]])
    pick(uid, "اختار طريقة، أو ضيف جديدة", "methods", edit)
    add = lambda u: form(u, "الاسم | الرقم", 2, lambda n, num: q("INSERT INTO methods(name,number) VALUES(?,?)", n, num))
    menu[uid]["➕ طريقة دفع"] = add
    kb = [[btn(t)] for t in menu[uid]] + [[btn("🏠 الرئيسية")]]
    bot.send_message(uid, "👇", reply_markup=json.dumps({"keyboard": kb, "resize_keyboard": True}))

def profit(uid):
    r = one("SELECT COUNT(*) c, COALESCE(SUM(price),0) s, COALESCE(SUM(price-cost),0) p FROM orders WHERE status='done' AND done LIKE ?", today() + "%")
    bot.send_message(uid, f"📊 النهاردة\nطلبات: {r['c']}\nمبيعات: {money(r['s'])}\nربح: {money(r['p'])}")

def users_count(uid): bot.send_message(uid, f"👥 المشتركين: {one('SELECT COUNT(*) c FROM users')['c']}")

def ban(uid):
    def save(i, v):
        assert v in ("0", "1") and not is_admin(int(i))
        q("UPDATE users SET banned=? WHERE id=?", int(v), int(i))
    form(uid, "ID العميل | 1 للحظر أو 0 لفك الحظر", 2, save)

def broadcast(uid):
    def got(m):
        def run():
            n = 0
            for r in q("SELECT id FROM users WHERE banned=0"):
                try: bot.copy_message(r["id"], uid, m.message_id); n += 1
                except Exception: pass
                time.sleep(0.05)
            bot.send_message(uid, f"اتبعتت لـ {n}")
        send(uid, "تأكيد الإرسال للكل؟", [[("✅ ابعت", lambda u: (threading.Thread(target=run).start(), admin(u)))], [("إلغاء", admin)]])
    ask(uid, "ابعت الرسالة أو صورة العرض", got)

def staff(uid, add):
    if uid != OWNER: return bot.send_message(uid, "للمالك بس")
    sql = "INSERT OR IGNORE INTO admins VALUES(?)" if add else "DELETE FROM admins WHERE id=?"
    form(uid, "ابعت الـ ID بتاع المساعد", 1, lambda i: q(sql, int(i)))

def admin(uid):
    if not is_admin(uid): return home(uid)
    step.pop(uid, None)
    send(uid, "⚙️ لوحة الأدمن", [
        [("📥 طلبات جديدة", lambda u: list_orders(u, "pending")), ("✅ تم الشحن", lambda u: list_orders(u, "accepted"))],
        [("❌ رفض الطلب", lambda u: list_orders(u, "pending")), ("📋 كل الطلبات", all_orders)],
        [("💰 تعديل الأسعار", lambda u: pick(u, "اختار اللعبة", "games", game_admin)), ("➕ إضافة لعبة جديدة", new_game)],
        [("💳 طرق الدفع", method_admin), ("📊 أرباح اليوم", profit)],
        [("👥 عدد المشتركين", users_count), ("🚫 حظر عميل", ban)],
        [("📢 إرسال رسالة للكل", broadcast)],
        [("🔒 الاشتراك الإجباري", channel_admin), ("💵 طلبات الإيداع", pending_deposits)],
        [("👨‍💻 إضافة أدمن جديد", lambda u: staff(u, True)), ("🗑️ حذف أدمن", lambda u: staff(u, False))]])

# ---------- استقبال الرسائل ----------
@bot.callback_query_handler(func=lambda c: True)
def on_callback(c):
    if not is_admin(c.from_user.id): return
    new, oid = c.data.split(":")
    if new.startswith("dep_"):
        status = "done" if new == "dep_ok" else "rejected"
        if not db.execute("UPDATE deposits SET status=? WHERE id=? AND status='pending'", (status, int(oid))).rowcount:
            return bot.answer_callback_query(c.id, "اتعامل معاه قبل كده")
        d = one("SELECT * FROM deposits WHERE id=?", int(oid))
        if status == "done": q("UPDATE users SET balance=balance+? WHERE id=?", d["amount"], d["user"])
        bot.answer_callback_query(c.id, "تم")
        bot.delete_message(c.message.chat.id, c.message.message_id)
        try: bot.send_message(d["user"], f"تم إضافة {money(d['amount'])} لرصيدك ✅" if status == "done" else "الإيداع اترفض ❌ كلم الدعم")
        except Exception as e: print(e)
        return
    if new == "code":
        oid = int(oid)
        o = one("SELECT * FROM orders WHERE id=? AND account IS NOT NULL AND status IN ('pending','accepted')", oid)
        if not o: return bot.answer_callback_query(c.id, "الطلب اتعامل معاه قبل كده")
        q("UPDATE orders SET status='accepted', code=NULL, code_wait=1, done=? WHERE id=?", now(), oid)
        try: ask_code(o["user"], oid)
        except Exception as e:
            print("code:", e)
            bot.answer_callback_query(c.id, "معرفتش أبعت للعميل، ممكن يكون عامل بلوك للبوت")
        else: bot.answer_callback_query(c.id, "طلبنا الكود من العميل")
        return refresh_order(oid)
    allowed = {"accepted": "('pending')", "done": "('accepted')", "rejected": "('pending','accepted')"}[new]
    cur = db.execute(f"UPDATE orders SET status=?, done=? WHERE id=? AND status IN {allowed}", (new, now(), int(oid)))
    if not cur.rowcount: return bot.answer_callback_query(c.id, "الطلب اتعامل معاه قبل كده")
    bot.answer_callback_query(c.id, "تم")
    o = one("SELECT * FROM orders WHERE id=?", int(oid))
    user = o["user"]
    if new == "rejected" and o["method"] == "رصيدي":   # رجوع الفلوس للرصيد
        q("UPDATE users SET balance=balance+? WHERE id=?", o["price"], user)
    text = {"accepted": "طلبك اتقبل وجاري الشحن 🔄", "done": f"تم الشحن بنجاح ✅\n{o['game']} - {o['pack']} اتشحنت على حسابك",
            "rejected": "طلبك اترفض ❌ كلم الدعم"}[new]
    if new == "done" and o["account"]: text += "\n🔒 يفضل تغير باسورد الأكونت دلوقتي"
    try: bot.send_message(user, f"#{oid}: {text}")
    except Exception as e: print(e)
    if new in ("done", "rejected"): wipe_secret(int(oid))
    try: bot.delete_message(c.message.chat.id, c.message.message_id)
    except Exception as e: print(e)   # ممكن تكون اتمسحت مع الباسورد
    show_order(c.message.chat.id, int(oid))

@bot.message_handler(content_types=["text", "photo", "web_app_data"], chat_types=["private"])
def on_message(m):
    uid, t = m.from_user.id, m.text
    q("INSERT OR IGNORE INTO users(id,name) VALUES(?,?)", uid, m.from_user.first_name)
    if one("SELECT banned FROM users WHERE id=?", uid)["banned"]: return bot.send_message(uid, "🚫 حسابك محظور")
    if not subscribed(uid): return
    if t and (t.startswith("/start") or t in ("🏠 الرئيسية", "✅ اشتركت")): return home(uid)
    if t == "📱 التطبيق": return bot.send_message(uid, "التطبيق لسه مش متفعل")
    if m.web_app_data:
        try:
            d = json.loads(m.web_app_data.data)
            p = one("SELECT p.price, g.name gname FROM packs p JOIN games g ON g.id=p.game WHERE p.id=?", int(d["p"]))
            gid = str(d["id"])
            assert p and p["price"] == d["price"]
            if is_pes(p["gname"]):
                pid, mid = int(d["p"]), int(d["m"])
                return get_account(uid, lambda creds: pay(uid, pid, creds, mid))
            assert gid.isdigit() and 4 <= len(gid) <= 20
            return check_player(uid, int(d["p"]), gid, lambda full: pay(uid, int(d["p"]), full, int(d["m"])))
        except Exception:
            bot.send_message(uid, "البيانات اتغيرت، افتح المتجر تاني"); return games_menu(uid)
    r = m.reply_to_message
    if is_admin(uid) and r and r.forward_date and t:
        target = r.forward_from.id if r.forward_from else sent_support.get(uid)
        if target: bot.send_message(target, "📞 الدعم: " + t); return bot.send_message(uid, "اترد ✅")
    main = dict(zip(MAIN, [games_menu, prices, support, account]))
    main["⚙️ لوحة الأدمن"] = admin
    main["💳 إيداع الأموال"] = deposit
    main[CODE_BTN] = ask_code
    fn = main.get(t) or menu.get(uid, {}).get(t)
    if fn: step.pop(uid, None); return fn(uid)
    if uid in step: return step.pop(uid)(m)
    o = waiting_order(uid)   # لو البوت اتعمله ريستارت أو العميل رجع للرئيسية وبعت الكود على طول
    if o and re.fullmatch(r"[A-Za-z0-9]{4,12}", clean_code(t)): return got_code(uid, o["id"], t)
    home(uid)

# ---------- الميني آب (مدمج جوه البوت) ----------
HTML = r"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>متجر الشحن</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<link href="https://fonts.googleapis.com/css2?family=Cairo:wght@500;700;900&display=swap" rel="stylesheet">
<style>
:root{--bg:#121212;--card:#1d1a29;--p:#8B5CF6;--gold:#FFC107;--green:#22c55e}
*{box-sizing:border-box;margin:0;font-family:Cairo,sans-serif}
body{background:var(--bg);color:#fff;padding:14px 14px 96px}
.count{text-align:center;color:var(--gold);font-weight:700;font-size:14px;margin-bottom:10px}
.hero{border-radius:20px;padding:30px 18px;font-size:27px;font-weight:900;line-height:1.5;background:linear-gradient(135deg,#4c1d95,#8B5CF6 60%,#db2777)}
input{width:100%;background:var(--card);border:1px solid #352f4d;border-radius:12px;color:#fff;padding:13px;margin:12px 0;font-size:16px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.game{height:140px;border-radius:18px;display:flex;flex-direction:column;align-items:center;justify-content:center;font-weight:700;text-align:center;border:0;color:#fff;font-size:15px}
.game span{font-size:48px}
.pack{position:relative;background:var(--card);border-radius:16px;padding:18px;margin-bottom:12px;overflow:hidden}
.pack.best{border:2px solid var(--gold);padding-top:40px}
.ribbon{position:absolute;top:0;inset-inline:0;background:var(--gold);color:#121212;text-align:center;font-weight:900;font-size:13px}
.price{color:var(--green);font-weight:900;font-size:20px}.gift{color:var(--gold)}
.btn{width:100%;background:var(--p);color:#fff;border:0;border-radius:12px;padding:13px;font-size:16px;font-weight:700;margin-top:10px}
.methods{display:flex;gap:8px}.methods .btn{background:var(--card);border:2px solid #352f4d}.methods .btn.on{border-color:var(--p);background:#35265f}
h2{margin:8px 0 12px}
nav{position:fixed;bottom:0;left:0;right:0;display:flex;background:#1a1724;padding:8px 0 calc(8px + env(safe-area-inset-bottom))}
nav button{flex:1;background:none;border:0;color:#8b859e;font-size:12px}nav button.on{color:var(--p)}nav span{display:block;font-size:21px}
</style></head><body>
<main id="v"></main>
<nav id="n"></nav>
<script>
const tg=window.Telegram.WebApp;tg.ready();tg.expand();
let D={g:[],m:[],o:[],n:0};
try{const s=new URLSearchParams(location.search).get('d').replace(/-/g,'+').replace(/_/g,'/');
D=JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(s),c=>c.charCodeAt(0))))}catch(e){}
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const v=document.getElementById('v');
const colors=['#b45309,#422006','#dc2626,#450a0a','#15803d,#052e16','#2563eb,#172554','#7c3aed,#2e1065'];
const card=(g,i)=>`<button class="game" data-n="${esc(g[1])}" style="background:linear-gradient(160deg,${colors[i%5]})" onclick="packs(${g[0]})"><span>${esc(g[2])}</span>${esc(g[1])}</button>`;
function tab(i){
 document.getElementById('n').innerHTML=[['🏠','الرئيسية'],['🎮','ألعابي'],['🧾','طلباتي'],['👤','حسابي']].map((x,j)=>`<button class="${i==j?'on':''}" onclick="go(${j})"><span>${x[0]}</span>${x[1]}</button>`).join('');
 scrollTo(0,0);
}
const orders=()=>D.o.map(o=>`<div class="pack"><b>#${o[0]} ${esc(o[1])}</b><div>${esc(o[2])} <span class="price">${o[3]} ج</span></div>${esc(o[4])}</div>`).join('')||'<p>لسه مفيش طلبات. اختار لعبة من الرئيسية.</p>';
function go(i){
 tab(i);
 if(i==0)v.innerHTML=`<div class="count">⚡ ${D.n?`شحنا لـ ${D.n} لاعب النهاردة`:'كل تحويل بيتراجع قبل الشحن'}</div>
 <div class="hero">اشحن لعبتك في دقيقة ⚡</div><input placeholder="دور على لعبتك..." oninput="search(this.value)"><div class="grid">${D.g.map(card).join('')}</div>`;
 else if(i==1){const mine=D.g.filter(g=>D.o.some(o=>o[1]==g[1]));v.innerHTML='<h2>ألعابي</h2>'+(mine.length?`<div class="grid">${mine.map(card).join('')}</div>`:'<p>الألعاب اللي تشحنها هتظهر هنا.</p>')}
 else if(i==2)v.innerHTML='<h2>طلباتي</h2>'+orders();
 else{const u=tg.initDataUnsafe?.user;v.innerHTML=`<h2>حسابي</h2><div class="pack">👤 ${esc(u?.first_name||'لاعب')}<p>لمعرفة إجمالي شحنك دوس «حسابي» في البوت.</p></div>`}
}
function search(t){t=t.toLowerCase();document.querySelectorAll('.game').forEach(e=>e.style.display=e.dataset.n.toLowerCase().includes(t)?'':'none')}
function packs(id){
 tab(0);const g=D.g.find(x=>x[0]==id);let last='';
 v.innerHTML=`<h2>${esc(g[2])} ${esc(g[1])}</h2>`+[...g[3]].sort((a,b)=>a[5].localeCompare(b[5])).map(p=>{
 const head=p[5]!=last?`<h3>${esc(last=p[5])}</h3>`:'';
 return head+`<div class="pack ${p[4]?'best':''}">${p[4]?'<div class="ribbon">الأكثر مبيعاً 🔥</div>':''}<b style="font-size:21px">${esc(p[1])} ${esc(g[2])}</b>
 ${p[3]?`<div class="gift">+ ${esc(p[3])}</div>`:''}<div class="price">السعر: ${p[2]} ج</div><button class="btn" onclick="checkout(${id},${p[0]})">اشحن دلوقتي</button></div>`}).join('')||'<p>قريباً</p>';
}
let method=0;
function checkout(gid,pid){
 const g=D.g.find(x=>x[0]==gid),p=g[3].find(x=>x[0]==pid),pes=g[1].includes('بيس');method=0;
 v.innerHTML=`<h2>الدفع</h2><div class="pack"><b>${esc(p[1])}</b><div class="price">${p[2]} ج</div></div>
 ${pes?'<p style="margin:12px 0">🔒 بعد التأكيد هنطلب منك الأكونت والباسورد في الشات</p>':'<input id="id" inputmode="numeric" placeholder="الـ ID بتاعك في اللعبة">'}
 <div class="methods">${D.m.map(m=>`<button class="btn" onclick="pickM(this,${m[0]})">${esc(m[1])}</button>`).join('')}</div>
 <button class="btn" onclick="confirmOrder(${pid},${p[2]},${pes})">تأكيد الطلب ✅</button>
 <button class="btn" style="background:#2b2738" onclick="packs(${gid})">🔙 رجوع</button>`;
}
function pickM(el,id){method=id;document.querySelectorAll('.methods .btn').forEach(b=>b.classList.toggle('on',b==el))}
function confirmOrder(p,price,pes){
 const id=pes?'':document.getElementById('id').value.trim();
 if(!pes&&!/^\d{4,20}$/.test(id))return tg.showAlert('اكتب الـ ID أرقام بس');
 if(!method)return tg.showAlert('اختار طريقة الدفع');
 tg.sendData(JSON.stringify({p,price,id,m:method}));
}
go(0);
</script></body></html>
"""

class Web(BaseHTTPRequestHandler):
    def do_GET(self):
        body = HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        key = urllib.parse.parse_qs(url.query).get("key", [""])[0]
        size = int(self.headers.get("Content-Length") or 0)
        if url.path != "/sms" or not SMS_KEY or not hmac.compare_digest(key.encode(), SMS_KEY.encode()) or not 0 < size <= 5000:
            self.send_response(403); self.end_headers(); return
        raw = self.rfile.read(size).decode("utf-8", "replace")
        try:
            if raw.lstrip().startswith("{"): data = json.loads(raw, strict=False)
            else: data = {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}
            on_sms(str(data["from"]), str(data["text"]))
            self.send_response(200)
        except Exception as e:
            print("sms:", e); self.send_response(400)
        self.end_headers()
    def log_message(self, *args): pass

web = ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "8080"))), Web)
threading.Thread(target=web.serve_forever, daemon=True).start()

print("Bot is running...")
bot.infinity_polling()

