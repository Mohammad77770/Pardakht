# -*- coding: utf-8 -*-
"""SARFIX — لایه‌ی داده و قواعد کسب‌وکار (بدون تلگرام): Tenant، پلن، دفترکل، اشتراک، معرف،
کانال تأییدشده، تاریخچه، پیام همگانی، Migration و پشتیبان. همه‌ی مبالغ عدد صحیح‌اند.
bot_id=0 ربات مادر است؛ ربات‌های فرزند شناسه‌ی مثبت دارند."""
import os, time, shutil, sqlite3
from contextlib import contextmanager
import sarfix_core as core

ALL_BOTS = -1
DAY = 86400

# تنظیمات قابل‌تغییر از پنل (/set). مقدارها پیش‌فرض‌اند.
DEFAULT_SETTINGS = {
    "open_public": "",        # خالی = از متغیر OPEN_TO_PUBLIC
    "cost_percent": "0",      # درصد هزینه‌ای که پیش از تقسیم سود کم می‌شود
    "ref_levels": "",         # مثل 10,5 = سطح ۱ ده درصد، سطح ۲ پنج درصد. خالی = بدون پورسانت
    "max_bots_per_user": "3",
    "min_withdraw": "0",
    "rate_per_minute": "20",
    "payment_info": "",       # متن راهنمای واریز؛ تا خالی است شارژ کیف پول غیرفعال است
    "support": "",
    "currency": "تومان",
}

PLAN_FIELDS = {"title", "volume_bytes", "days", "price", "max_downloads", "max_file_bytes", "concurrency", "active"}

MIGRATIONS = ["""
ALTER TABLE links ADD COLUMN bot_id INTEGER NOT NULL DEFAULT 0;
ALTER TABLE links ADD COLUMN chat_id INTEGER;
CREATE TABLE bots (id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL, tg_id INTEGER NOT NULL UNIQUE,
  username TEXT NOT NULL, token_enc TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
  banned INTEGER NOT NULL DEFAULT 0, welcome TEXT, created_at INTEGER NOT NULL);
CREATE TABLE users (bot_id INTEGER NOT NULL, user_id INTEGER NOT NULL, referrer_id INTEGER,
  created_at INTEGER NOT NULL, PRIMARY KEY (bot_id, user_id));
CREATE TABLE blocks (bot_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY (bot_id, user_id));
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE plans (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
  volume_bytes INTEGER, days INTEGER, price INTEGER, max_downloads INTEGER, max_file_bytes INTEGER,
  concurrency INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 0);
INSERT INTO plans (code, title, active) VALUES ('free', 'رایگان', 1);
INSERT INTO plans (code, title, volume_bytes) VALUES ('10g', '۱۰ گیگابایت', 10737418240),
  ('20g', '۲۰ گیگابایت', 21474836480), ('50g', '۵۰ گیگابایت', 53687091200), ('100g', '۱۰۰ گیگابایت', 107374182400);
CREATE TABLE bot_prices (bot_id INTEGER NOT NULL, plan_id INTEGER NOT NULL, price INTEGER NOT NULL,
  PRIMARY KEY (bot_id, plan_id));
CREATE TABLE ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  account TEXT NOT NULL CHECK (account IN ('wallet','earnings')), amount INTEGER NOT NULL, kind TEXT NOT NULL,
  ref TEXT NOT NULL, idem TEXT NOT NULL UNIQUE, created_at INTEGER NOT NULL);
CREATE INDEX ledger_owner ON ledger (bot_id, user_id, account);
CREATE TRIGGER ledger_no_update BEFORE UPDATE ON ledger BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER ledger_no_delete BEFORE DELETE ON ledger BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TABLE topups (id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  amount INTEGER NOT NULL, note TEXT, status TEXT NOT NULL DEFAULT 'pending', created_at INTEGER NOT NULL);
CREATE TABLE subscriptions (id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  plan_id INTEGER NOT NULL, volume_bytes INTEGER NOT NULL, used_bytes INTEGER NOT NULL DEFAULT 0,
  reserved_bytes INTEGER NOT NULL DEFAULT 0, max_downloads INTEGER, downloads INTEGER NOT NULL DEFAULT 0,
  reserved_count INTEGER NOT NULL DEFAULT 0, max_file_bytes INTEGER, concurrency INTEGER NOT NULL DEFAULT 1,
  expires_at INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'active');
CREATE TABLE purchases (id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  plan_id INTEGER NOT NULL, price INTEGER NOT NULL, discount_code TEXT, sub_id INTEGER, idem TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'paid', created_at INTEGER NOT NULL);
CREATE TABLE discounts (code TEXT PRIMARY KEY, percent INTEGER NOT NULL CHECK (percent BETWEEN 1 AND 100),
  max_uses INTEGER NOT NULL, uses INTEGER NOT NULL DEFAULT 0);
CREATE TABLE withdrawals (id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  amount INTEGER NOT NULL, destination TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created_at INTEGER NOT NULL);
CREATE TABLE grants (chat_id INTEGER NOT NULL, bot_id INTEGER NOT NULL, approved_by INTEGER NOT NULL,
  created_at INTEGER NOT NULL, PRIMARY KEY (chat_id, bot_id));
CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, bot_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  day TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'running', free INTEGER NOT NULL DEFAULT 0,
  bytes INTEGER NOT NULL DEFAULT 0, filename TEXT, created_at INTEGER NOT NULL);
CREATE TABLE broadcasts (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, send_at INTEGER NOT NULL,
  reported INTEGER NOT NULL DEFAULT 0);
CREATE TABLE deliveries (broadcast_id INTEGER NOT NULL, bot_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY (broadcast_id, bot_id, user_id));
CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, actor INTEGER NOT NULL, action TEXT NOT NULL,
  detail TEXT NOT NULL, created_at INTEGER NOT NULL);
"""]


class Usage:
    """سهمیه‌ی رزروشده برای یک دانلود؛ دقیقاً یک بار commit یا release شود."""

    def __init__(self, commit, release):
        self.commit, self.release = commit, release


class Platform(core.Store):
    def __init__(self, path=":memory:"):
        super().__init__(path)
        self._migrate(path)

    def _migrate(self, path):
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version < len(MIGRATIONS) and path != ":memory:" and self.db.execute("SELECT 1 FROM links LIMIT 1").fetchone():
            copy = sqlite3.connect(f"{path}.before-v{len(MIGRATIONS)}")
            self.db.backup(copy)
            copy.close()
        for number, script in enumerate(MIGRATIONS[version:], version + 1):
            try:
                self.db.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
            except Exception:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise

    def q(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    @contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def audit(self, actor, action, detail=""):
        self.db.execute("INSERT INTO audit (actor, action, detail, created_at) VALUES (?,?,?,?)",
                        (actor, action, str(detail), int(time.time())))

    # ---------- تنظیمات، کاربران، مسدودی ----------
    def setting(self, key):
        row = self.one("SELECT value FROM settings WHERE key = ?", key)
        return row["value"] if row else DEFAULT_SETTINGS[key]

    def set_setting(self, key, value):
        if key not in DEFAULT_SETTINGS:
            raise core.UserError("تنظیم ناشناخته")
        value = str(value).strip()
        if key == "ref_levels" and value:
            levels = self._levels(value)
            if any(p < 0 for p in levels) or sum(levels) > 100:
                raise core.UserError("مجموع درصدها باید بین ۰ و ۱۰۰ باشد.")
        if key in ("cost_percent", "max_bots_per_user", "min_withdraw", "rate_per_minute"):
            if not value.isdigit() or (key == "cost_percent" and int(value) > 100):
                raise core.UserError("عدد نامعتبر")
        self.db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))

    @staticmethod
    def _levels(text):
        try:
            return [int(x) for x in text.split(",") if x.strip()]
        except ValueError:
            raise core.UserError("مثال درست: 10,5")

    def seen(self, bot_id, user_id, referrer_id=None):
        """معرف فقط در اولین ورود ثبت می‌شود؛ خود-معرفی و معرفِ ناشناس پذیرفته نیست."""
        if referrer_id == user_id or not (referrer_id and self.one(
                "SELECT 1 FROM users WHERE bot_id = ? AND user_id = ?", bot_id, referrer_id)):
            referrer_id = None
        self.db.execute("INSERT OR IGNORE INTO users (bot_id, user_id, referrer_id, created_at) VALUES (?,?,?,?)",
                        (bot_id, user_id, referrer_id, int(time.time())))

    def is_blocked(self, bot_id, user_id):
        return bool(self.one("SELECT 1 FROM blocks WHERE user_id = ? AND bot_id IN (?, ?)", user_id, bot_id, ALL_BOTS))

    def block(self, user_id, bot_id=ALL_BOTS, blocked=True):
        sql = "INSERT OR IGNORE INTO blocks (bot_id, user_id) VALUES (?, ?)" if blocked else \
            "DELETE FROM blocks WHERE bot_id = ? AND user_id = ?"
        self.db.execute(sql, (bot_id, user_id))

    # ---------- ربات‌های فرزند ----------
    def add_bot(self, owner_id, tg_id, username, token_enc):
        with self.tx():
            if self.one("SELECT 1 FROM bots WHERE tg_id = ?", tg_id):
                raise core.UserError("این ربات قبلاً ثبت شده است.")
            count = self.one("SELECT COUNT(*) c FROM bots WHERE owner_id = ?", owner_id)["c"]
            if count >= int(self.setting("max_bots_per_user")):
                raise core.UserError("به سقف تعداد ربات رسیده‌ای.")
            return self.db.execute(
                "INSERT INTO bots (owner_id, tg_id, username, token_enc, created_at) VALUES (?,?,?,?,?)",
                (owner_id, tg_id, username, token_enc, int(time.time()))).lastrowid

    def bot(self, bot_id):
        return self.one("SELECT * FROM bots WHERE id = ?", bot_id)

    def own_bot(self, bot_id, owner_id):
        row = self.one("SELECT * FROM bots WHERE id = ? AND owner_id = ?", bot_id, owner_id)
        if not row:
            raise core.UserError("چنین رباتی در حساب تو نیست.")
        return row

    def set_bot(self, bot_id, owner_id, field, value):
        self.own_bot(bot_id, owner_id)
        if field not in ("active", "welcome"):
            raise ValueError(field)
        self.db.execute(f"UPDATE bots SET {field} = ? WHERE id = ?", (value, bot_id))

    def bot_stats(self, bot_id):
        return {
            "users": self.one("SELECT COUNT(*) c FROM users WHERE bot_id = ?", bot_id)["c"],
            "downloads": self.one("SELECT COUNT(*) c FROM jobs WHERE bot_id = ? AND status = 'done'", bot_id)["c"],
            "bytes": self.one("SELECT COALESCE(SUM(bytes),0) s FROM jobs WHERE bot_id = ?", bot_id)["s"],
            "sales": self.one("SELECT COALESCE(SUM(price),0) s FROM purchases WHERE bot_id = ? AND status = 'paid'",
                              bot_id)["s"],
        }

    # ---------- کانال‌های تأییدشده ----------
    def grant(self, chat_id, bot_id, approved_by):
        self.db.execute("INSERT OR REPLACE INTO grants VALUES (?,?,?,?)",
                        (chat_id, bot_id, approved_by, int(time.time())))
        self.audit(approved_by, "grant", f"{chat_id} bot={bot_id}")

    def ungrant(self, chat_id, actor):
        """مجوز را برمی‌دارد و لینک‌های صادرشده از آن کانال را (جز لینک‌های خود actor) باطل می‌کند."""
        self.db.execute("DELETE FROM grants WHERE chat_id = ?", (chat_id,))
        self.db.execute("UPDATE links SET revoked = 1 WHERE chat_id = ? AND user_id != ?", (chat_id, actor))
        self.audit(actor, "ungrant", chat_id)

    def is_granted(self, chat_id, bot_id):
        return bool(self.one("SELECT 1 FROM grants WHERE chat_id = ? AND bot_id IN (?, ?)", chat_id, bot_id, ALL_BOTS))

    # ---------- پلن‌ها ----------
    def plan(self, code_or_id):
        column = "id" if isinstance(code_or_id, int) else "code"
        return self.one(f"SELECT * FROM plans WHERE {column} = ?", code_or_id)

    def add_plan(self, code, title):
        self.db.execute("INSERT OR IGNORE INTO plans (code, title) VALUES (?, ?)", (code, title))

    def set_plan(self, code, field, value):
        """value = None یعنی «بدون مقدار/نامحدود»."""
        if field not in PLAN_FIELDS or not self.plan(code):
            raise core.UserError("پلن یا فیلد ناشناخته")
        if field != "title" and value is not None:
            value = int(value)
            if value < 0 or (field == "concurrency" and value < 1):
                raise core.UserError("عدد نامعتبر")
        self.db.execute(f"UPDATE plans SET {field} = ? WHERE code = ?", (value, code))

    def sellable_plans(self):
        return self.q("SELECT * FROM plans WHERE active = 1 AND code != 'free' AND price IS NOT NULL "
                      "AND days IS NOT NULL AND volume_bytes IS NOT NULL ORDER BY volume_bytes")

    def price_for(self, bot_id, plan):
        row = self.one("SELECT price FROM bot_prices WHERE bot_id = ? AND plan_id = ?", bot_id, plan["id"])
        return max(row["price"], plan["price"]) if row else plan["price"]

    def set_bot_price(self, bot_id, owner_id, code, price):
        self.own_bot(bot_id, owner_id)
        plan = self.plan(code)
        if not plan or plan["price"] is None or code == "free":
            raise core.UserError("این پلن هنوز قیمت پایه ندارد.")
        if price < plan["price"]:
            raise core.UserError(f"قیمت نباید کمتر از قیمت پایه ({plan['price']}) باشد.")
        self.db.execute("INSERT OR REPLACE INTO bot_prices VALUES (?,?,?)", (bot_id, plan["id"], price))

    # ---------- دفترکل و کیف پول ----------
    def post(self, bot_id, user_id, account, amount, kind, ref, idem):
        return self.db.execute(
            "INSERT OR IGNORE INTO ledger (bot_id, user_id, account, amount, kind, ref, idem, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (bot_id, user_id, account, amount, kind, ref, idem, int(time.time()))).rowcount == 1

    def balance(self, bot_id, user_id, account="wallet"):
        return self.one("SELECT COALESCE(SUM(amount),0) s FROM ledger WHERE bot_id = ? AND user_id = ? AND account = ?",
                        bot_id, user_id, account)["s"]

    def request_topup(self, bot_id, user_id, amount, note=""):
        if amount <= 0:
            raise core.UserError("مبلغ نامعتبر")
        if self.one("SELECT COUNT(*) c FROM topups WHERE bot_id = ? AND user_id = ? AND status = 'pending'",
                    bot_id, user_id)["c"] >= 3:
            raise core.UserError("چند درخواست در انتظار داری؛ صبر کن بررسی شوند.")
        return self.db.execute("INSERT INTO topups (bot_id, user_id, amount, note, created_at) VALUES (?,?,?,?,?)",
                               (bot_id, user_id, amount, note[:200], int(time.time()))).lastrowid

    def decide_topup(self, topup_id, approve, admin):
        with self.tx():
            row = self.one("SELECT * FROM topups WHERE id = ? AND status = 'pending'", topup_id)
            if not row:
                raise core.UserError("درخواست در انتظاری با این شماره نیست.")
            self.db.execute("UPDATE topups SET status = ? WHERE id = ?",
                            ("approved" if approve else "rejected", topup_id))
            if approve:
                self.post(row["bot_id"], row["user_id"], "wallet", row["amount"], "topup",
                          f"topup:{topup_id}", f"topup:{topup_id}")
            self.audit(admin, "topup", f"{topup_id} approve={approve}")
        return row

    # ---------- خرید، بازپرداخت ----------
    def quote(self, bot_id, plan, code=None):
        price = self.price_for(bot_id, plan)
        if not code:
            return price
        d = self.one("SELECT * FROM discounts WHERE code = ? AND uses < max_uses", code)
        if not d:
            raise core.UserError("کد تخفیف نامعتبر یا تمام شده است.")
        return price - price * d["percent"] // 100

    def buy(self, bot_id, user_id, plan_id, idem, code=None, expected=None, now=None):
        """idem کلید یکتای درخواست است (دو بار زدن دکمه = یک خرید). expected قیمتی است که کاربر دیده."""
        now = int(now or time.time())
        with self.tx():
            if self.one("SELECT 1 FROM purchases WHERE idem = ?", idem):
                raise core.UserError("این خرید قبلاً انجام شده است.")
            plan = self.plan(int(plan_id))
            if not plan or plan["id"] not in [p["id"] for p in self.sellable_plans()]:
                raise core.UserError("این پلن فروخته نمی‌شود.")
            price = self.quote(bot_id, plan, code)
            if expected is not None and price != expected:
                raise core.UserError("قیمت تغییر کرده؛ دوباره پلن‌ها را باز کن.")
            if self.balance(bot_id, user_id) < price:
                raise core.UserError("موجودی کیف پول کافی نیست.")
            last = self.one("SELECT MAX(expires_at) e FROM subscriptions WHERE bot_id = ? AND user_id = ? "
                            "AND plan_id = ? AND status = 'active'", bot_id, user_id, plan["id"])["e"]
            sub = self.db.execute(
                "INSERT INTO subscriptions (bot_id, user_id, plan_id, volume_bytes, max_downloads, max_file_bytes, "
                "concurrency, expires_at) VALUES (?,?,?,?,?,?,?,?)",
                (bot_id, user_id, plan["id"], plan["volume_bytes"], plan["max_downloads"], plan["max_file_bytes"],
                 plan["concurrency"], max(now, last or 0) + plan["days"] * DAY)).lastrowid
            pid = self.db.execute(
                "INSERT INTO purchases (bot_id, user_id, plan_id, price, discount_code, sub_id, idem, created_at) "
                "VALUES (?,?,?,?,?,?,?,?)", (bot_id, user_id, plan["id"], price, code, sub, idem, now)).lastrowid
            if code:
                self.db.execute("UPDATE discounts SET uses = uses + 1 WHERE code = ?", (code,))
            ref = f"purchase:{pid}"
            self.post(bot_id, user_id, "wallet", -price, "purchase", ref, f"{ref}:wallet")
            self._share(bot_id, user_id, plan, price, ref)
        return pid

    def _share(self, bot_id, user_id, plan, price, ref):
        owner_share = 0
        child = self.bot(bot_id) if bot_id else None
        if child:
            owner_share = min(price, self.price_for(bot_id, plan) - plan["price"])
            if owner_share:
                self.post(bot_id, child["owner_id"], "earnings", owner_share, "markup", ref, f"{ref}:markup")
        net = max(0, price - owner_share - price * int(self.setting("cost_percent")) // 100)
        current, visited = user_id, {user_id}
        for level, percent in enumerate(self._levels(self.setting("ref_levels")), 1):
            row = self.one("SELECT referrer_id FROM users WHERE bot_id = ? AND user_id = ?", bot_id, current)
            current = row["referrer_id"] if row else None
            if not current or current in visited:
                break
            visited.add(current)
            if net * percent // 100:
                self.post(bot_id, current, "earnings", net * percent // 100, f"referral{level}", ref, f"{ref}:ref{level}")

    def refund(self, purchase_id, admin):
        with self.tx():
            row = self.one("SELECT * FROM purchases WHERE id = ? AND status = 'paid'", purchase_id)
            if not row:
                raise core.UserError("خرید قابل بازپرداختی با این شماره نیست.")
            self.db.execute("UPDATE purchases SET status = 'refunded' WHERE id = ?", (purchase_id,))
            self.db.execute("UPDATE subscriptions SET status = 'refunded' WHERE id = ?", (row["sub_id"],))
            for e in self.q("SELECT * FROM ledger WHERE ref = ?", f"purchase:{purchase_id}"):
                self.post(e["bot_id"], e["user_id"], e["account"], -e["amount"], "refund", e["ref"], f"refund:{e['id']}")
            self.audit(admin, "refund", purchase_id)
        return row

    # ---------- برداشت ----------
    def request_withdrawal(self, bot_id, user_id, amount, destination):
        with self.tx():
            if amount <= 0 or amount < int(self.setting("min_withdraw")):
                raise core.UserError("مبلغ کمتر از حداقل برداشت است.")
            if amount > self.balance(bot_id, user_id, "earnings"):
                raise core.UserError("درآمد قابل برداشت کافی نیست.")
            wid = self.db.execute(
                "INSERT INTO withdrawals (bot_id, user_id, amount, destination, created_at) VALUES (?,?,?,?,?)",
                (bot_id, user_id, amount, destination[:100], int(time.time()))).lastrowid
            self.post(bot_id, user_id, "earnings", -amount, "withdraw", f"wd:{wid}", f"wd:{wid}")
        return wid

    def decide_withdrawal(self, wid, approve, admin):
        with self.tx():
            row = self.one("SELECT * FROM withdrawals WHERE id = ? AND status = 'pending'", wid)
            if not row:
                raise core.UserError("درخواست در انتظاری با این شماره نیست.")
            self.db.execute("UPDATE withdrawals SET status = ? WHERE id = ?", ("paid" if approve else "rejected", wid))
            if not approve:
                self.post(row["bot_id"], row["user_id"], "earnings", row["amount"], "withdraw_rejected",
                          f"wd:{wid}", f"wd:{wid}:reject")
            self.audit(admin, "withdrawal", f"{wid} approve={approve}")
        return row

    # ---------- سهمیه و دانلود ----------
    def active_subs(self, bot_id, user_id, now=None):
        return self.q("SELECT s.*, p.title FROM subscriptions s JOIN plans p ON p.id = s.plan_id "
                      "WHERE s.bot_id = ? AND s.user_id = ? AND s.status = 'active' AND s.expires_at > ? "
                      "ORDER BY s.expires_at, s.id", bot_id, user_id, int(now or time.time()))

    def concurrency(self, bot_id, user_id):
        return max([s["concurrency"] for s in self.active_subs(bot_id, user_id)] + [self.plan("free")["concurrency"]])

    def free_limits(self, cfg):
        p = self.plan("free")
        return (p["volume_bytes"] if p["volume_bytes"] is not None else cfg.free_daily,
                p["max_file_bytes"] or cfg.max_file, p["max_downloads"])

    def new_job(self, bot_id, user_id, day):
        return self.db.execute("INSERT INTO jobs (bot_id, user_id, day, created_at) VALUES (?,?,?,?)",
                               (bot_id, user_id, day, int(time.time()))).lastrowid

    def finish_job(self, job_id, status, size=0, filename=None):
        self.db.execute("UPDATE jobs SET status = ?, bytes = ?, filename = ? WHERE id = ?",
                        (status, size, filename, job_id))

    def history(self, bot_id, user_id, limit=10):
        return self.q("SELECT * FROM jobs WHERE bot_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
                      bot_id, user_id, limit)

    def begin_usage(self, bot_id, user_id, size, cfg, job_id=None):
        """اول اشتراک‌ها (نزدیک‌ترین انقضا)، وگرنه سهمیه‌ی رایگان روزانه (مشترک بین همه‌ی ربات‌ها،
        تا ساختن ربات فرزند سهمیه‌ی رایگان را تکثیر نکند). رزرو اتمیک است."""
        for s in self.active_subs(bot_id, user_id):
            if size > (s["max_file_bytes"] or cfg.max_file):
                continue
            if self.db.execute(
                    "UPDATE subscriptions SET reserved_bytes = reserved_bytes + :n, reserved_count = reserved_count + 1 "
                    "WHERE id = :i AND used_bytes + reserved_bytes + :n <= volume_bytes "
                    "AND (max_downloads IS NULL OR downloads + reserved_count < max_downloads)",
                    {"n": size, "i": s["id"]}).rowcount:
                def settle(actual, sid=s["id"], done=True):
                    self.db.execute(
                        "UPDATE subscriptions SET reserved_bytes = MAX(reserved_bytes - ?, 0), "
                        "reserved_count = MAX(reserved_count - 1, 0), used_bytes = used_bytes + ?, "
                        "downloads = downloads + ? WHERE id = ?", (size, actual, int(done), sid))
                return Usage(settle, lambda settle=settle: settle(0, done=False))
        daily, max_file, max_count = self.free_limits(cfg)
        if size > max_file:
            raise core.UserError(f"حجم فایل ({core.human_bytes(size)}) بیشتر از سقف مجاز ({core.human_bytes(max_file)}) است.")
        now = time.time()
        day = core.quota_day(now, cfg.reset_hour, cfg.tz_min)
        if max_count is not None and self.one(
                "SELECT COUNT(*) c FROM jobs WHERE user_id = ? AND day = ? AND free = 1 "
                "AND status IN ('running','done')", user_id, day)["c"] >= max_count:
            raise core.UserError("تعداد دانلود رایگان امروز تمام شده است.")
        if not self.reserve(user_id, day, size, daily):
            left = self.remaining(user_id, day, daily)
            hours = core.seconds_to_reset(now, cfg.reset_hour, cfg.tz_min) // 3600
            raise core.UserError(f"سهمیه‌ی امروزت کافی نیست. باقی‌مانده: {core.human_bytes(left)}؛ "
                                 f"حجم این فایل: {core.human_bytes(size)}. تمدید حدود {hours} ساعت دیگر.")
        if job_id:
            self.db.execute("UPDATE jobs SET free = 1 WHERE id = ?", (job_id,))
        return Usage(lambda actual: self.commit(user_id, day, size, actual),
                     lambda: self.release(user_id, day, size))

    def recover(self, files_dir):
        super().recover(files_dir)
        self.db.execute("UPDATE subscriptions SET reserved_bytes = 0, reserved_count = 0")
        self.db.execute("UPDATE jobs SET status = 'interrupted' WHERE status = 'running'")

    # ---------- پیام همگانی ----------
    def create_broadcast(self, target, text, send_at=None):
        """target: all | bot:ID | owners | agents | subscribers | plan:CODE"""
        kind, _, arg = target.partition(":")
        active = "FROM subscriptions s JOIN plans p ON p.id = s.plan_id WHERE s.status = 'active' AND s.expires_at > ?"
        now = int(time.time())
        if kind == "all":
            sql, args = "SELECT bot_id, user_id FROM users", ()
        elif kind == "bot" and arg.isdigit():
            sql, args = "SELECT bot_id, user_id FROM users WHERE bot_id = ?", (int(arg),)
        elif kind == "owners":
            sql, args = "SELECT DISTINCT 0, owner_id FROM bots", ()
        elif kind == "agents":
            sql, args = "SELECT DISTINCT bot_id, referrer_id FROM users WHERE referrer_id IS NOT NULL", ()
        elif kind == "subscribers":
            sql, args = f"SELECT DISTINCT s.bot_id, s.user_id {active}", (now,)
        elif kind == "plan" and arg:
            sql, args = f"SELECT DISTINCT s.bot_id, s.user_id {active} AND p.code = ?", (now, arg)
        else:
            raise core.UserError("مقصد: all | bot:ID | owners | agents | subscribers | plan:CODE")
        with self.tx():
            bid = self.db.execute("INSERT INTO broadcasts (text, send_at) VALUES (?, ?)",
                                  (text, send_at or now)).lastrowid
            n = self.db.execute(f"INSERT INTO deliveries (broadcast_id, bot_id, user_id) SELECT {int(bid)}, * FROM ({sql})",
                                args).rowcount
        return bid, n

    def due_deliveries(self, limit=20):
        return self.q("SELECT d.*, b.text FROM deliveries d JOIN broadcasts b ON b.id = d.broadcast_id "
                      "WHERE d.status = 'pending' AND b.send_at <= ? LIMIT ?", int(time.time()), limit)

    def mark_delivery(self, row, status):
        self.db.execute("UPDATE deliveries SET status = ? WHERE broadcast_id = ? AND bot_id = ? AND user_id = ?",
                        (status, row["broadcast_id"], row["bot_id"], row["user_id"]))

    def finished_broadcasts(self):
        rows = self.q("SELECT b.id, SUM(d.status = 'sent') sent, SUM(d.status = 'failed') failed FROM broadcasts b "
                      "JOIN deliveries d ON d.broadcast_id = b.id WHERE b.reported = 0 GROUP BY b.id "
                      "HAVING SUM(d.status = 'pending') = 0")
        for r in rows:
            self.db.execute("UPDATE broadcasts SET reported = 1 WHERE id = ?", (r["id"],))
        return rows

    # ---------- پشتیبان ----------
    def backup(self, directory, keep=3, extra_files=()):
        os.makedirs(directory, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        path = os.path.join(directory, f"sarfix-{stamp}.db")
        copy = sqlite3.connect(path)
        self.db.backup(copy)
        copy.close()
        for f in extra_files:
            if os.path.exists(f):
                shutil.copy2(f, os.path.join(directory, os.path.basename(f) + ".bak"))
        for old in sorted(n for n in os.listdir(directory) if n.startswith("sarfix-"))[:-keep]:
            os.remove(os.path.join(directory, old))
        return path
