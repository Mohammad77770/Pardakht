# -*- coding: utf-8 -*-
"""SARFIX — ساختار دیتابیس و Migration.

قانون‌ها: Migrationها فقط افزایشی‌اند (ستون/جدول/Trigger تازه) تا کد نسخه‌ی قبل روی دیتابیس تازه هم کار کند
و بازگشت = Deploy قبلی. هر نسخه در یک تراکنش اجرا می‌شود و پیش از آن، از دیتابیسِ دارای داده نسخه‌ی
پشتیبانِ بررسی‌شده گرفته می‌شود. اگر پشتیبان سالم نباشد هیچ تغییری اعمال نمی‌شود."""
import os, sqlite3

V1 = """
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
"""

# جدول‌هایی که bot_id دارند؛ مقدار True یعنی -1 (همه‌ی ربات‌ها) هم مجاز است.
TENANT_TABLES = {"users": False, "ledger": False, "subscriptions": False, "purchases": False, "jobs": False,
                 "topups": False, "withdrawals": False, "bot_prices": False, "links": False,
                 "grants": True, "blocks": True}


def _tenant_triggers():
    """جداسازی Tenant در خود دیتابیس: ردیف برای ربات ناموجود ساخته نمی‌شود و به ربات دیگری منتقل نمی‌شود."""
    sql = []
    for table, shared in TENANT_TABLES.items():
        allowed = "(0, -1)" if shared else "(0)"
        unknown = (f"NEW.bot_id NOT IN {allowed} AND NOT EXISTS (SELECT 1 FROM bots WHERE id = NEW.bot_id)")
        sql.append(f"CREATE TRIGGER {table}_tenant_insert BEFORE INSERT ON {table} WHEN {unknown} "
                   "BEGIN SELECT RAISE(ABORT, 'unknown tenant'); END;")
        # مقدار ۰ (پیش‌فرض ستون) یک بار قابل تغییر است: کد نسخه‌ی قبل links.bot_id را پس از INSERT می‌نویسد
        moved = "OLD.bot_id != 0 AND NEW.bot_id != OLD.bot_id" if table == "links" else "NEW.bot_id != OLD.bot_id"
        sql.append(f"CREATE TRIGGER {table}_tenant_update BEFORE UPDATE OF bot_id ON {table} "
                   f"WHEN ({moved}) OR ({unknown}) BEGIN SELECT RAISE(ABORT, 'tenant is immutable'); END;")
    sql.append("CREATE TRIGGER bots_no_delete BEFORE DELETE ON bots "
               "BEGIN SELECT RAISE(ABORT, 'bots are disabled, not deleted'); END;")
    return "\n".join(sql)


V2 = """
CREATE TABLE settings_log (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, old_value TEXT,
  new_value TEXT NOT NULL, actor INTEGER NOT NULL, created_at INTEGER NOT NULL);
""" + _tenant_triggers()

V3 = """
ALTER TABLE users ADD COLUMN first_name TEXT;
ALTER TABLE users ADD COLUMN username TEXT;
ALTER TABLE users ADD COLUMN last_seen INTEGER;
ALTER TABLE users ADD COLUMN notify INTEGER NOT NULL DEFAULT 1;
ALTER TABLE users ADD COLUMN note TEXT;
CREATE TABLE admins (user_id INTEGER PRIMARY KEY, role TEXT NOT NULL, permissions TEXT NOT NULL,
  added_by INTEGER NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
"""

# صف دانلود ماندگار. status همان مقدارهای قبلی می‌ماند (running = در صف یا در حال دریافت؛ phase جدا)
# تا کد نسخه‌ی قبل روی همین دیتابیس کار کند.
V4 = "".join(f"ALTER TABLE jobs ADD COLUMN {c};\n" for c in (
    "chat TEXT", "msg_id INTEGER", "private INTEGER", "link_id INTEGER", "error TEXT", "received INTEGER",
    "total INTEGER", "attempts INTEGER NOT NULL DEFAULT 0", "started_at INTEGER", "finished_at INTEGER",
    "status_msg INTEGER", "phase TEXT")) + """
CREATE INDEX jobs_status ON jobs (status, id);
CREATE TABLE reader_state (label TEXT PRIMARY KEY, disabled INTEGER NOT NULL DEFAULT 0, last_used INTEGER,
  last_ok INTEGER, last_error TEXT, error_at INTEGER);
"""

MIGRATIONS = [V1, V2, V3, V4]


def _has_data(db):
    tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                       "AND name NOT LIKE 'sqlite_%'")]
    return any(db.execute(f'SELECT 1 FROM "{t}" LIMIT 1').fetchone() for t in tables)


def verified_copy(db, target):
    """کپی سازگار از دیتابیس باز؛ پس از integrity_check جای فایل مقصد می‌نشیند."""
    tmp = target + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    copy = sqlite3.connect(tmp)
    try:
        db.backup(copy)
        result = copy.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        copy.close()
    if result != "ok":
        raise RuntimeError(f"backup integrity check failed: {target}")
    os.replace(tmp, target)


def migrate(db, path):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version < len(MIGRATIONS) and path != ":memory:" and _has_data(db):
        verified_copy(db, f"{path}.before-v{len(MIGRATIONS)}")
    for number, script in enumerate(MIGRATIONS[version:], version + 1):
        try:
            db.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;")
        except Exception:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
