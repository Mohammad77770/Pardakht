# -*- coding: utf-8 -*-
"""SARFIX — منطق خالص و قابل‌تست: لینک‌ها، توکن امضاشده، سیاست دسترسی، سهمیه، ذخیره‌ی لینک‌ها.
(بدون وابستگی به تلگرام؛ SQL با پارامترهای :name تا بعداً به PostgreSQL منتقل شود.)"""
import os, re, hmac, hashlib, secrets, sqlite3, time

LINK = re.compile(r"(?:https?://)?t\.me/(?:(c)/(\d+)|([A-Za-z0-9_]{4,}))/(?:\d+/)?(\d+)")
INVITE = re.compile(r"t\.me/(?:\+|joinchat/)([A-Za-z0-9_-]+)")


class UserError(Exception):
    """خطایی که متنش مستقیم به کاربر نشان داده می‌شود."""


def parse_link(text):
    m = LINK.search(text or "")
    if not m:
        return None
    private, cid, name, mid = m.groups()
    return {"private": bool(private), "chat": int(cid) if private else name, "msg_id": int(mid)}


def parse_invite(text):
    m = INVITE.search(text or "")
    return m.group(1) if m else None


# ---------- توکن امضاشده ----------
def make_token(secret: bytes):
    raw = secrets.token_urlsafe(24)
    sig = hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()[:20]
    token = f"{raw}.{sig}"
    return token, hashlib.sha256(token.encode()).hexdigest()


def token_hash_if_valid(token: str, secret: bytes):
    """هش توکن اگر امضا درست بود، وگرنه None (قبل از هر Query دیتابیس)."""
    if not token or token.count(".") != 1:
        return None
    raw, sig = token.split(".")
    good = hmac.new(secret, raw.encode(), hashlib.sha256).hexdigest()[:20]
    if not hmac.compare_digest(sig, good):
        return None
    return hashlib.sha256(token.encode()).hexdigest()


# ---------- سیاست دسترسی ----------
def decide_access(*, is_private, protected, requester_id, owner_id, granted):
    """خروجی: (مجاز؟، دلیل). Protected هرگز مجاز نیست."""
    if protected:
        return False, "protected"
    if not is_private:
        return True, "public"
    if requester_id == owner_id:
        return True, "owner"
    if granted:
        return True, "grant"
    return False, "private_not_authorized"


# ---------- روز سهمیه ----------
def quota_day(now_ts, reset_hour=0, tz_offset_min=210):
    return time.strftime("%Y-%m-%d", time.gmtime(now_ts + tz_offset_min * 60 - reset_hour * 3600))


def seconds_to_reset(now_ts, reset_hour=0, tz_offset_min=210):
    local = now_ts + tz_offset_min * 60
    start = ((local - reset_hour * 3600) // 86400) * 86400 + reset_hour * 3600
    return int(start + 86400 - local)


def human_bytes(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


# ---------- ذخیره‌سازی ----------
class Store:
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS quota (
      user_id INTEGER NOT NULL, day TEXT NOT NULL,
      limit_bytes INTEGER NOT NULL, used_bytes INTEGER NOT NULL DEFAULT 0,
      reserved_bytes INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY (user_id, day));
    CREATE TABLE IF NOT EXISTS links (
      id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT NOT NULL UNIQUE,
      user_id INTEGER NOT NULL, path TEXT NOT NULL, filename TEXT NOT NULL,
      size INTEGER NOT NULL, scope TEXT NOT NULL, expires_at INTEGER NOT NULL,
      max_downloads INTEGER, downloads INTEGER NOT NULL DEFAULT 0,
      served_bytes INTEGER NOT NULL DEFAULT 0, clients TEXT NOT NULL DEFAULT '',
      revoked INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0,
      created_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS reports (
      id INTEGER PRIMARY KEY AUTOINCREMENT, link_id INTEGER, user_id INTEGER,
      reason TEXT, created_at INTEGER NOT NULL);
    """

    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(self.SCHEMA)
        columns = [r["name"] for r in self.db.execute("PRAGMA table_info(links)")]
        for name, ddl in (("served_bytes", "INTEGER NOT NULL DEFAULT 0"), ("clients", "TEXT NOT NULL DEFAULT ''")):
            if name not in columns:
                self.db.execute(f"ALTER TABLE links ADD COLUMN {name} {ddl}")

    def recover(self, files_dir):
        """فقط هنگام شروع: رزروهای نیمه‌کاره آزاد و فایل‌های بی‌صاحب (دانلود ناتمام) حذف می‌شوند."""
        self.db.execute("UPDATE quota SET reserved_bytes = 0")
        keep = {os.path.abspath(r["path"]) for r in self.db.execute("SELECT path FROM links WHERE deleted = 0")}
        for entry in os.scandir(files_dir):
            if entry.is_file() and os.path.abspath(entry.path) not in keep:
                os.remove(entry.path)

    # --- سهمیه: رزرو اتمیک (یک UPDATE شرطی؛ معادل همان SQL در PostgreSQL) ---
    def reserve(self, user_id, day, n, limit):
        self.db.execute(
            "INSERT INTO quota (user_id, day, limit_bytes) VALUES (:u, :d, :l) "
            "ON CONFLICT(user_id, day) DO UPDATE SET limit_bytes = excluded.limit_bytes",
            {"u": user_id, "d": day, "l": limit})
        cur = self.db.execute(
            "UPDATE quota SET reserved_bytes = reserved_bytes + :n "
            "WHERE user_id = :u AND day = :d AND used_bytes + reserved_bytes + :n <= limit_bytes",
            {"u": user_id, "d": day, "n": n})
        return cur.rowcount == 1

    def commit(self, user_id, day, reserved, actual):
        self.db.execute(
            "UPDATE quota SET reserved_bytes = MAX(reserved_bytes - :r, 0), used_bytes = used_bytes + :a "
            "WHERE user_id = :u AND day = :d", {"u": user_id, "d": day, "r": reserved, "a": actual})

    def release(self, user_id, day, reserved):
        self.db.execute(
            "UPDATE quota SET reserved_bytes = MAX(reserved_bytes - :r, 0) WHERE user_id = :u AND day = :d",
            {"u": user_id, "d": day, "r": reserved})

    def remaining(self, user_id, day, limit):
        row = self.db.execute("SELECT used_bytes, reserved_bytes FROM quota WHERE user_id = :u AND day = :d",
                              {"u": user_id, "d": day}).fetchone()
        used = (row["used_bytes"] + row["reserved_bytes"]) if row else 0
        return max(limit - used, 0)

    # --- لینک‌ها ---
    def add_link(self, token_hash, user_id, path, filename, size, scope, ttl_seconds, max_downloads, now=None, **extra):
        """extra: ستون‌های افزوده‌ی لایه‌ی پلتفرم (bot_id, chat_id)؛ در همان INSERT نوشته می‌شوند."""
        if set(extra) - {"bot_id", "chat_id"}:
            raise ValueError(extra)
        now = int(now or time.time())
        columns = "".join(f", {k}" for k in extra)
        values = "".join(f", :{k}" for k in extra)
        cur = self.db.execute(
            "INSERT INTO links (token_hash, user_id, path, filename, size, scope, expires_at, max_downloads, "
            f"created_at{columns}) VALUES (:h, :u, :p, :f, :s, :sc, :e, :m, :c{values})",
            {"h": token_hash, "u": user_id, "p": path, "f": filename, "s": size, "sc": scope,
             "e": now + ttl_seconds, "m": max_downloads, "c": now, **extra})
        return cur.lastrowid

    def claim_download(self, token_hash, counts_as_new, now=None, nbytes=None, client=""):
        """خروجی: (row|None, خطا). max_downloads = تعداد دریافت‌ها. درخواست ناقص (ادامه/Range) از همان
        دستگاهی که دریافت را شروع کرده شمرده نمی‌شود (کروم هر دانلود را دو تکه می‌گیرد)، تا سقف
        max_downloads × حجم. هر درخواست دیگری یک دریافت است."""
        now = int(now or time.time())
        row = self.db.execute("SELECT * FROM links WHERE token_hash = :h", {"h": token_hash}).fetchone()
        if not row or row["deleted"]:
            return None, "not_found"
        if row["revoked"]:
            return None, "revoked"
        if row["expires_at"] <= now:
            return None, "expired"
        if nbytes is None:
            nbytes = row["size"] if counts_as_new else 0
        downloads, served, clients = row["downloads"], row["served_bytes"], row["clients"]
        maximum = row["max_downloads"]
        if maximum is None:
            downloads += int(counts_as_new)
        elif nbytes:
            key = hashlib.sha256(client.encode()).hexdigest()[:16]
            if key in clients.split() and nbytes < row["size"] and served + nbytes <= maximum * row["size"]:
                served += nbytes
            elif downloads < maximum:
                downloads += 1
                clients = f"{clients} {key}"
            else:
                return None, "limit"
        self.db.execute("UPDATE links SET downloads = :d, served_bytes = :s, clients = :c WHERE id = :i",
                        {"d": downloads, "s": served, "c": clients, "i": row["id"]})
        return row, None

    def get_link(self, token_hash):
        return self.db.execute("SELECT * FROM links WHERE token_hash = :h", {"h": token_hash}).fetchone()

    def revoke(self, link_id):
        row = self.db.execute("SELECT * FROM links WHERE id = :i", {"i": link_id}).fetchone()
        if row:
            self.db.execute("UPDATE links SET revoked = 1 WHERE id = :i", {"i": link_id})
        return row

    def expired_links(self, now=None):
        now = int(now or time.time())
        return self.db.execute(
            "SELECT * FROM links WHERE deleted = 0 AND (expires_at <= :n OR revoked = 1)", {"n": now}).fetchall()

    def mark_deleted(self, link_id):
        self.db.execute("UPDATE links SET deleted = 1 WHERE id = :i", {"i": link_id})

    def add_report(self, link_id, user_id, reason="user_report"):
        self.db.execute("INSERT INTO reports (link_id, user_id, reason, created_at) VALUES (:l, :u, :r, :c)",
                        {"l": link_id, "u": user_id, "r": reason, "c": int(time.time())})
