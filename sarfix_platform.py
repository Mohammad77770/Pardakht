# -*- coding: utf-8 -*-
"""SARFIX — لایه‌ی داده و قواعد کسب‌وکار (بدون تلگرام): Tenant، پلن، دفترکل، اشتراک، معرف،
کانال تأییدشده، تاریخچه، پیام همگانی، Migration و پشتیبان. همه‌ی مبالغ عدد صحیح‌اند.
bot_id=0 ربات مادر است؛ ربات‌های فرزند شناسه‌ی مثبت دارند."""
import os, time, shutil, sqlite3
from contextlib import contextmanager
import sarfix_core as core
import sarfix_migrations as migrations
import sarfix_roles as roles
import sarfix_settings as conf

ALL_BOTS = -1
DAY = 86400

PLAN_FIELDS = {"title", "volume_bytes", "days", "price", "max_downloads", "max_file_bytes", "concurrency", "active"}

class Usage:
    """سهمیه‌ی رزروشده برای یک دانلود؛ دقیقاً یک بار commit یا release شود."""

    def __init__(self, commit, release):
        self.commit, self.release = commit, release


class Platform(core.Store):
    def __init__(self, path=":memory:"):
        super().__init__(path)
        migrations.migrate(self.db, path)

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
        return row["value"] if row else conf.SPECS[key].default

    def set_setting(self, key, value, actor=0):
        """مقدار خالی = برگشت به پیش‌فرض. هر تغییر با مقدار قبلی و تغییردهنده ثبت می‌شود."""
        value = conf.validate(key, value)
        with self.tx():
            row = self.one("SELECT value FROM settings WHERE key = ?", key)
            if value:
                self.db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
            else:
                self.db.execute("DELETE FROM settings WHERE key = ?", (key,))
            self.db.execute("INSERT INTO settings_log (key, old_value, new_value, actor, created_at) VALUES (?,?,?,?,?)",
                            (key, row["value"] if row else None, value, actor, int(time.time())))

    def limit(self, key, cfg):
        """محدودیت مؤثر در واحد پایه (بایت/ثانیه/تعداد): مقدار پنل، وگرنه متغیر محیطی."""
        spec = conf.SPECS[key]
        value = self.setting(key)
        return int(value) * spec.unit if value else getattr(cfg, spec.env)

    @staticmethod
    def _levels(text):
        return conf.levels(text)

    def seen(self, bot_id, user_id, referrer_id=None):
        """معرف فقط در اولین ورود ثبت می‌شود؛ خود-معرفی و معرفِ ناشناس پذیرفته نیست."""
        if referrer_id == user_id or not (referrer_id and self.one(
                "SELECT 1 FROM users WHERE bot_id = ? AND user_id = ?", bot_id, referrer_id)):
            referrer_id = None
        self.db.execute("INSERT OR IGNORE INTO users (bot_id, user_id, referrer_id, created_at) VALUES (?,?,?,?)",
                        (bot_id, user_id, referrer_id, int(time.time())))

    # ---------- حساب کاربر ----------
    def touch(self, bot_id, user_id, first_name, username):
        self.db.execute("UPDATE users SET first_name = ?, username = ?, last_seen = ? "
                        "WHERE bot_id = ? AND user_id = ?",
                        ((first_name or "")[:64], username, int(time.time()), bot_id, user_id))

    def user(self, bot_id, user_id):
        return self.one("SELECT * FROM users WHERE bot_id = ? AND user_id = ?", bot_id, user_id)

    def set_notify(self, bot_id, user_id, value):
        self.db.execute("UPDATE users SET notify = ? WHERE bot_id = ? AND user_id = ?",
                        (int(value), bot_id, user_id))

    def set_note(self, bot_id, user_id, note, actor):
        if not self.db.execute("UPDATE users SET note = ? WHERE bot_id = ? AND user_id = ?",
                               (note[:500] or None, bot_id, user_id)).rowcount:
            raise core.UserError("چنین کاربری ثبت نشده است.")
        self.audit(actor, "note", f"{bot_id}:{user_id}")

    def list_users(self, kind="all", page=0, size=8, now=None):
        """خروجی: (ردیف‌های صفحه، تعداد کل). kind: all | new (۷ روز) | subs | blocked"""
        now = int(now or time.time())
        where, args = {
            "all": ("1", ()),
            "new": ("u.created_at > ?", (now - 7 * DAY,)),
            "subs": ("EXISTS (SELECT 1 FROM subscriptions s WHERE s.bot_id = u.bot_id AND s.user_id = u.user_id "
                     "AND s.status = 'active' AND s.expires_at > ?)", (now,)),
            "blocked": ("EXISTS (SELECT 1 FROM blocks b WHERE b.user_id = u.user_id AND b.bot_id IN (u.bot_id, -1))",
                        ()),
        }[kind]
        total = self.one(f"SELECT COUNT(*) c FROM users u WHERE {where}", *args)["c"]
        return self.q(f"SELECT * FROM users u WHERE {where} ORDER BY u.created_at DESC, u.user_id DESC "
                      "LIMIT ? OFFSET ?", *args, size, page * size), total

    def find_users(self, text):
        text = text.strip().lstrip("@")
        if text.isdecimal():
            return self.q("SELECT * FROM users WHERE user_id = ? LIMIT 20", int(text))
        return self.q("SELECT * FROM users WHERE username = ? COLLATE NOCASE LIMIT 20", text)

    # ---------- مدیران و مجوزها (مالک در این جدول نیست) ----------
    def admin_row(self, user_id):
        return self.one("SELECT * FROM admins WHERE user_id = ?", user_id)

    def permissions(self, user_id):
        row = self.admin_row(user_id)
        return set(row["permissions"].split(",")) & set(roles.PERMISSIONS) if row else set()

    def set_role(self, user_id, role, actor):
        """نقش تازه مجوزها را به پیش‌فرض همان نقش برمی‌گرداند."""
        if role not in roles.ROLES or user_id <= 0:
            raise core.UserError("نقش یا شناسه نامعتبر است.")
        now = int(time.time())
        self.db.execute(
            "INSERT INTO admins (user_id, role, permissions, added_by, created_at, updated_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET role = excluded.role, permissions = excluded.permissions, "
            "updated_at = excluded.updated_at", (user_id, role, ",".join(roles.ROLES[role][1]), actor, now, now))
        self.audit(actor, "role", f"{user_id}={role}")

    def toggle_permission(self, user_id, permission, actor):
        if permission not in roles.PERMISSIONS or not self.admin_row(user_id):
            raise core.UserError("مدیر یا مجوز پیدا نشد.")
        have = self.permissions(user_id) ^ {permission}
        self.db.execute("UPDATE admins SET permissions = ?, updated_at = ? WHERE user_id = ?",
                        (",".join(p for p in roles.PERMISSIONS if p in have), int(time.time()), user_id))
        self.audit(actor, "permission", f"{user_id} {permission}={permission in have}")

    def remove_admin(self, user_id, actor):
        if self.db.execute("DELETE FROM admins WHERE user_id = ?", (user_id,)).rowcount:
            self.audit(actor, "role_removed", user_id)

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

    def ungrant(self, chat_id, actor, keep_user=None):
        """مجوز را برمی‌دارد و لینک‌های صادرشده از آن کانال را (جز لینک‌های keep_user، پیش‌فرض: خود actor) باطل می‌کند."""
        self.db.execute("DELETE FROM grants WHERE chat_id = ?", (chat_id,))
        self.db.execute("UPDATE links SET revoked = 1 WHERE chat_id = ? AND user_id != ?", (chat_id, keep_user or actor))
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
        return (p["volume_bytes"] if p["volume_bytes"] is not None else self.limit("free_daily_mb", cfg),
                p["max_file_bytes"] or self.limit("max_file_mb", cfg), p["max_downloads"])

    def new_job(self, bot_id, user_id, day):
        return self.db.execute("INSERT INTO jobs (bot_id, user_id, day, created_at) VALUES (?,?,?,?)",
                               (bot_id, user_id, day, int(time.time()))).lastrowid

    def finish_job(self, job_id, status, size=0, filename=None, error=None):
        self.db.execute("UPDATE jobs SET status = ?, bytes = ?, filename = ?, error = ?, finished_at = ?, "
                        "phase = NULL WHERE id = ?", (status, size, filename, error, int(time.time()), job_id))

    # ---------- صف دانلود ----------
    JOB_FIELDS = {"chat", "msg_id", "private", "link_id", "error", "received", "total", "attempts",
                  "started_at", "status_msg", "phase"}

    def job(self, job_id):
        return self.one("SELECT * FROM jobs WHERE id = ?", job_id)

    def set_job(self, job_id, **fields):
        if set(fields) - self.JOB_FIELDS:
            raise ValueError(fields)
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE jobs SET {sets} WHERE id = ?", (*fields.values(), job_id))

    def active_jobs(self, bot_id=None, user_id=None):
        """تعداد دانلودهای در صف یا در حال اجرا."""
        if bot_id is None:
            return self.one("SELECT COUNT(*) c FROM jobs WHERE status = 'running'")["c"]
        return self.one("SELECT COUNT(*) c FROM jobs WHERE status = 'running' AND bot_id = ? AND user_id = ?",
                        bot_id, user_id)["c"]

    def jobs_page(self, where="1", args=(), page=0, size=8):
        """where فقط متن ثابت داخل کد است؛ مقدارها در args. خروجی: (ردیف‌ها، تعداد کل)."""
        total = self.one(f"SELECT COUNT(*) c FROM jobs WHERE {where}", *args)["c"]
        return self.q(f"SELECT * FROM jobs WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                      *args, size, page * size), total

    def live_link(self, link_id):
        return self.one("SELECT * FROM links WHERE id = ? AND deleted = 0 AND revoked = 0 AND expires_at > ?",
                        link_id, int(time.time()))

    def live_links(self, bot_id, user_id):
        return self.one("SELECT COUNT(*) c FROM links WHERE bot_id = ? AND user_id = ? AND deleted = 0 "
                        "AND revoked = 0 AND expires_at > ?", bot_id, user_id, int(time.time()))["c"]

    def set_link_token(self, link_id, token_hash):
        """توکن تازه برای همان فایل؛ آدرس قبلی از کار می‌افتد و شمارنده‌ی دریافت‌ها حفظ می‌شود."""
        self.db.execute("UPDATE links SET token_hash = ? WHERE id = ?", (token_hash, link_id))

    # ---------- وضعیت Readerها (نشست‌ها در readers.json می‌مانند) ----------
    def reader_state(self, label):
        return self.one("SELECT * FROM reader_state WHERE label = ?", label)

    def _reader_set(self, label, **fields):
        self.db.execute("INSERT OR IGNORE INTO reader_state (label) VALUES (?)", (label,))
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE reader_state SET {sets} WHERE label = ?", (*fields.values(), label))

    def reader_used(self, label):
        self._reader_set(label, last_used=int(time.time()))

    def reader_ok(self, label):
        self._reader_set(label, last_ok=int(time.time()))

    def reader_failed(self, label, error):
        self._reader_set(label, last_error=error[:100], error_at=int(time.time()))

    def reader_disabled(self, label):
        row = self.reader_state(label)
        return bool(row and row["disabled"])

    def set_reader_disabled(self, label, disabled):
        self._reader_set(label, disabled=int(disabled))

    def forget_reader(self, label):
        self.db.execute("DELETE FROM reader_state WHERE label = ?", (label,))

    def history(self, bot_id, user_id, limit=10):
        return self.q("SELECT * FROM jobs WHERE bot_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
                      bot_id, user_id, limit)

    def begin_usage(self, bot_id, user_id, size, cfg, job_id=None):
        """اول اشتراک‌ها (نزدیک‌ترین انقضا)، وگرنه سهمیه‌ی رایگان روزانه (مشترک بین همه‌ی ربات‌ها،
        تا ساختن ربات فرزند سهمیه‌ی رایگان را تکثیر نکند). رزرو اتمیک است."""
        for s in self.active_subs(bot_id, user_id):
            if size > (s["max_file_bytes"] or self.limit("max_file_mb", cfg)):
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
                "AND status IN ('running','done') AND id != ?", user_id, day, job_id or 0)["c"] >= max_count:
            raise core.UserError("تعداد دانلود رایگان امروز تمام شده است.")
        if not self.reserve(user_id, day, size, daily):
            left = self.remaining(user_id, day, daily)
            hours = core.seconds_to_reset(now, cfg.reset_hour, cfg.tz_min) // 3600
            raise core.UserError(f"سهمیه‌ی امروزت کافی نیست. باقی‌مانده: {core.human_bytes(left)}؛ "
                                 f"حجم این فایل: {core.human_bytes(size)}. تمدید حدود {hours} ساعت دیگر.")
        if job_id:
            self.db.execute("UPDATE jobs SET free = 1, day = ? WHERE id = ?", (day, job_id))
        return Usage(lambda actual: self.commit(user_id, day, size, actual),
                     lambda: self.release(user_id, day, size))

    def recover(self, files_dir):
        super().recover(files_dir)
        self.db.execute("UPDATE subscriptions SET reserved_bytes = 0, reserved_count = 0")
        # کارهایی که لینک پیامشان ثبت شده دوباره وارد صف می‌شوند؛ بقیه (نسخه‌ی قبل) قطع‌شده‌اند
        self.db.execute("UPDATE jobs SET status = 'interrupted' WHERE status = 'running' AND chat IS NULL")
        self.db.execute("UPDATE jobs SET phase = 'queued', free = CASE WHEN link_id IS NULL THEN 0 ELSE free END "
                        "WHERE status = 'running'")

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
            # کاربرانی که دریافت پیام همگانی را خاموش کرده‌اند کنار گذاشته می‌شوند
            n = self.db.execute(
                f"INSERT INTO deliveries (broadcast_id, bot_id, user_id) WITH t(b, u) AS ({sql}) "
                f"SELECT {int(bid)}, b, u FROM t WHERE NOT EXISTS "
                "(SELECT 1 FROM users WHERE users.bot_id = t.b AND users.user_id = t.u AND users.notify = 0)",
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
