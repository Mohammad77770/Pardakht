# -*- coding: utf-8 -*-
"""SARFIX — حساب کاربر و پنل کاربران/مدیران/گزارش عملیات. ابزارها و STORE از sarfix_bots گرفته می‌شوند.
هر دکمه‌ی مدیریتی مجوز را دوباره در سرور بررسی می‌کند؛ داده‌ی Callback قابل اعتماد نیست."""
import time
from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup
from telegram.error import BadRequest

import sarfix_bots as b
import sarfix_core as core
import sarfix_downloads as dl
import sarfix_roles as roles

PAGE = 8
FILTERS = {"all": "همه", "new": "جدید", "subs": "اشتراک‌دار", "blocked": "مسدود"}


def date(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(ts)) if ts else "—"


async def show(update, text, buttons):
    """دکمه: همان پیام ویرایش می‌شود؛ دستور: پیام تازه."""
    kb = Markup(buttons) if buttons else None
    q = update.callback_query
    if not q:
        return await update.effective_message.reply_text(text[:4000], reply_markup=kb)
    await q.answer()
    try:
        await q.edit_message_text(text[:4000], reply_markup=kb)
    except BadRequest as e:  # دوبار زدن همان دکمه
        if "not modified" not in str(e).lower():
            raise


# ---------------- حساب من ----------------
def account_view(bot_id, uid):
    u = b.STORE.user(bot_id, uid)
    done = b.STORE.one("SELECT COUNT(*) c, COALESCE(SUM(bytes),0) s FROM jobs "
                       "WHERE bot_id = ? AND user_id = ? AND status = 'done'", bot_id, uid)
    lines = [f"👤 {u['first_name'] or ''}" + (f" (@{u['username']})" if u["username"] else ""),
             f"شناسه: {uid}", f"عضویت: {date(u['created_at'])}",
             f"اشتراک فعال: {len(b.STORE.active_subs(bot_id, uid))}",
             f"دانلود موفق: {done['c']} · {core.human_bytes(done['s'])}",
             f"کیف پول: {b.money(b.STORE.balance(bot_id, uid))}",
             f"درآمد قابل برداشت: {b.money(b.STORE.balance(bot_id, uid, 'earnings'))}"]
    role = b.STORE.admin_row(uid) if bot_id == 0 else None
    if bot_id == 0 and uid == b.rs.OWNER_ID:
        lines.append("نقش: مالک")
    elif role:
        lines.append(f"نقش: {roles.ROLES[role['role']][0]}")
    return "\n".join(lines), [[Btn("🔧 تنظیمات", callback_data="acc:prefs")],
                              [Btn("🛒 پلن‌ها", callback_data="plans")]]


def prefs_view(bot_id, uid):
    on = bool(b.STORE.user(bot_id, uid)["notify"])
    return (f"پیام‌های همگانی: {'روشن' if on else 'خاموش'}\n"
            "اعلان‌های مربوط به خرید و پرداخت خودت همیشه ارسال می‌شوند.",
            [[Btn("خاموش کردن پیام همگانی" if on else "روشن کردن پیام همگانی",
                  callback_data=f"acc:notify:{int(not on)}")],
             [Btn("↩️ بازگشت", callback_data="acc:me")]])


@b.handler
async def account_cmd(update, ctx):
    await show(update, *account_view(b.tenant(ctx), update.effective_user.id))


@b.handler
async def prefs_cmd(update, ctx):
    await show(update, *prefs_view(b.tenant(ctx), update.effective_user.id))


@b.handler
async def on_account(update, ctx):
    """فقط حساب خود فشاردهنده‌ی دکمه؛ شناسه‌ای از Callback خوانده نمی‌شود."""
    parts = update.callback_query.data.split(":")
    bot_id, uid = b.tenant(ctx), update.effective_user.id
    if parts[1] == "notify":
        b.STORE.set_notify(bot_id, uid, parts[2] == "1")
    view = account_view if parts[1] == "me" else prefs_view
    await show(update, *view(bot_id, uid))


# ---------------- کاربران ----------------
def user_button(u):
    name = (u["username"] and "@" + u["username"]) or u["first_name"] or str(u["user_id"])
    return Btn(f"{name} · {u['user_id']} · ربات {u['bot_id']}", callback_data=f"adm:u:{u['bot_id']}:{u['user_id']}")


def users_view(kind, page):
    rows, total = b.STORE.list_users(kind, page, PAGE)
    buttons = [[Btn(("• " if k == kind else "") + title, callback_data=f"adm:users:{k}:0")
                for k, title in FILTERS.items()]]
    buttons += [[user_button(u)] for u in rows]
    nav = []
    if page > 0:
        nav.append(Btn("◀️ قبلی", callback_data=f"adm:users:{kind}:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(Btn("بعدی ▶️", callback_data=f"adm:users:{kind}:{page + 1}"))
    buttons += ([nav] if nav else []) + [[Btn("↩️ بازگشت", callback_data="adm:home")]]
    return (f"👥 کاربران ({FILTERS[kind]}): {total}\nصفحه {page + 1} از {max(1, -(-total // PAGE))}\n"
            "جستجو: /finduser شناسه‌یا@نام", buttons)


def profile_view(actor, bot_id, uid):
    u = b.STORE.user(bot_id, uid)
    if not u:
        raise core.UserError("چنین کاربری ثبت نشده است.")
    blocked = b.STORE.is_blocked(bot_id, uid)
    done = b.STORE.one("SELECT COUNT(*) c, COALESCE(SUM(bytes),0) s FROM jobs "
                       "WHERE bot_id = ? AND user_id = ? AND status = 'done'", bot_id, uid)
    lines = [f"👤 {u['first_name'] or ''}" + (f" (@{u['username']})" if u["username"] else ""),
             f"شناسه: {uid} · ربات {bot_id}",
             f"عضویت: {date(u['created_at'])} · آخرین فعالیت: {date(u['last_seen'])}",
             f"وضعیت: {'مسدود' if blocked else 'فعال'}",
             f"معرف: {u['referrer_id'] or '—'}",
             f"دانلود موفق: {done['c']} · {core.human_bytes(done['s'])}"]
    if b.can(actor, "finance.view"):
        lines.append(f"کیف پول: {b.money(b.STORE.balance(bot_id, uid))} · درآمد: "
                     f"{b.money(b.STORE.balance(bot_id, uid, 'earnings'))}")
    lines += [f"اشتراک: {s['title']} تا {date(s['expires_at'])}" for s in b.STORE.active_subs(bot_id, uid)]
    if u["note"]:
        lines.append(f"یادداشت: {u['note']}")
    if b.can(actor, "users.note"):
        lines.append(f"ثبت یادداشت: /note {bot_id} {uid} متن")
    buttons = []
    if b.can(actor, "users.block") and uid != b.rs.OWNER_ID:
        buttons.append([Btn("رفع مسدودی" if blocked else "مسدود کردن در همه‌ی ربات‌ها",
                            callback_data=f"adm:blk:{bot_id}:{uid}:{int(not blocked)}")])
    buttons.append([Btn("↩️ بازگشت", callback_data="adm:users:all:0")])
    return "\n".join(lines), buttons


@b.need("users.view")
async def finduser_cmd(update, ctx):
    rows = b.STORE.find_users(ctx.args[0])
    await show(update, f"نتیجه: {len(rows)}" if rows else "کاربری پیدا نشد.", [[user_button(u)] for u in rows])


@b.need("users.note")
async def note_cmd(update, ctx):
    parts = update.message.text.split(None, 3)
    b.STORE.set_note(int(parts[1]), int(parts[2]), parts[3] if len(parts) > 3 else "", update.effective_user.id)
    await update.message.reply_text("✅ یادداشت ذخیره شد.")


# ---------------- مدیران و مجوزها (فقط مالک) ----------------
def role_buttons(uid):
    items = [Btn(title, callback_data=f"adm:role:{uid}:{key}") for key, (title, _) in roles.ROLES.items()]
    return [items[i:i + 2] for i in range(0, len(items), 2)]


def staff_view():
    rows = b.STORE.q("SELECT * FROM admins ORDER BY created_at")
    buttons = [[Btn(f"{r['user_id']} · {roles.ROLES[r['role']][0]}", callback_data=f"adm:a:{r['user_id']}")]
               for r in rows]
    buttons.append([Btn("↩️ بازگشت", callback_data="adm:home")])
    return f"🛡 مدیران: {len(rows)}\nافزودن مدیر: /addadmin شناسه‌ی‌تلگرام", buttons


def member_view(uid):
    row = b.STORE.admin_row(uid)
    if not row:
        return staff_view()
    have = b.STORE.permissions(uid)
    buttons = [[Btn(f"{'✅' if p in have else '▫️'} {title}", callback_data=f"adm:perm:{uid}:{p}")]
               for p, title in roles.PERMISSIONS.items()]
    buttons += [[Btn("تغییر نقش", callback_data=f"adm:roles:{uid}"), Btn("حذف مدیر", callback_data=f"adm:del:{uid}")],
                [Btn("↩️ بازگشت", callback_data="adm:staff")]]
    return f"مدیر {uid}\nنقش: {roles.ROLES[row['role']][0]}\nهر مجوز با لمس روشن یا خاموش می‌شود.", buttons


@b.need()
async def addadmin_cmd(update, ctx):
    if update.effective_user.id != b.rs.OWNER_ID:
        return await update.message.reply_text("❌ فقط مالک.")
    uid = int(ctx.args[0])
    if uid <= 0 or uid == b.rs.OWNER_ID:
        raise core.UserError("شناسه‌ی عددی یک کاربر دیگر را بده.")
    await show(update, f"نقش مدیر {uid} را انتخاب کن:", role_buttons(uid))


# ---------------- گزارش عملیات ----------------
def audit_view(page):
    rows = b.STORE.q("SELECT * FROM audit ORDER BY id DESC LIMIT 11 OFFSET ?", page * 10)
    lines = [f"{time.strftime('%m-%d %H:%M', time.gmtime(r['created_at']))} · {r['actor']} · "
             f"{r['action']} {r['detail'][:60]}" for r in rows[:10]]
    nav = []
    if page > 0:
        nav.append(Btn("◀️ جدیدتر", callback_data=f"adm:audit:{page - 1}"))
    if len(rows) > 10:
        nav.append(Btn("قدیمی‌تر ▶️", callback_data=f"adm:audit:{page + 1}"))
    return ("\n".join(lines) or "موردی ثبت نشده.",
            ([nav] if nav else []) + [[Btn("↩️ بازگشت", callback_data="adm:home")]])


# ---------------- مسیریاب دکمه‌های مدیریت ----------------
NEEDS = {"users": "users.view", "u": "users.view", "blk": "users.block", "audit": "audit.view",
         **{a: "downloads.manage" for a in ("dl", "dj", "dc", "dr", "disk", "clean")}}
OWNER_ONLY = {"staff", "a", "role", "roles", "perm", "del", "delok", "rd", "rdc", "rdt", "rdd", "rddok"}


@b.need()
async def on_admin(update, ctx):
    q = update.callback_query
    _, action, *args = q.data.split(":")
    actor = update.effective_user.id
    allowed = (actor == b.rs.OWNER_ID if action in OWNER_ONLY
               else action == "home" or (action in NEEDS and b.can(actor, NEEDS[action])))
    if not allowed:
        return await q.answer("مجوز این کار را نداری.", show_alert=True)
    if action == "home":
        text, kb = b.admin_home(actor)
        return await show(update, text, kb.inline_keyboard)
    if action == "users":
        view = users_view(args[0], max(0, int(args[1])))
    elif action == "u":
        view = profile_view(actor, int(args[0]), int(args[1]))
    elif action == "blk":
        b.set_block(actor, int(args[1]), args[2] == "1")
        view = profile_view(actor, int(args[0]), int(args[1]))
    elif action in dl.ADMIN_ACTIONS:
        view = await dl.admin_action(actor, action, args)
    elif action == "audit":
        view = audit_view(max(0, int(args[0])))
    elif action == "staff":
        view = staff_view()
    elif action == "roles":
        view = (f"نقش تازه‌ی مدیر {int(args[0])} (مجوزها به پیش‌فرض نقش برمی‌گردند):", role_buttons(int(args[0])))
    elif action == "role":
        uid = int(args[0])
        if uid == b.rs.OWNER_ID:
            raise core.UserError("نقش مالک تغییر نمی‌کند.")
        b.STORE.set_role(uid, args[1], actor)
        view = member_view(uid)
    elif action == "perm":
        b.STORE.toggle_permission(int(args[0]), args[1], actor)
        view = member_view(int(args[0]))
    elif action == "del":
        uid = int(args[0])
        view = (f"مدیر {uid} حذف شود؟", [[Btn("بله، حذف شود", callback_data=f"adm:delok:{uid}")],
                                        [Btn("انصراف", callback_data=f"adm:a:{uid}")]])
    elif action == "delok":
        b.STORE.remove_admin(int(args[0]), actor)
        view = staff_view()
    else:  # a
        view = member_view(int(args[0]))
    await show(update, *view)
