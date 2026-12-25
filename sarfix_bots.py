# -*- coding: utf-8 -*-
"""SARFIX — رابط تلگرام: ربات مادر، ربات‌های فرزند، مدیریت، صف پیام همگانی و پشتیبان‌گیری."""
import os, re, time, shutil, asyncio, logging
from aiohttp import web
from telegram import Bot, Update, InlineKeyboardButton as Btn, InlineKeyboardMarkup, ReplyKeyboardMarkup
from telegram.error import RetryAfter, TelegramError
from telegram.ext import (ApplicationBuilder, CommandHandler, MessageHandler, CallbackQueryHandler,
                          ContextTypes, filters)
from telethon.errors import FloodWaitError, ChannelPrivateError, UsernameNotOccupiedError, UsernameInvalidError

import reader_setup_bot as rs
import sarfix_core as core
import sarfix_app as app_core
import sarfix_roles as roles
import sarfix_settings as conf

log = logging.getLogger("sarfix.bots")
CFG, STORE = app_core.CFG, app_core.STORE
UserError = core.UserError
TOKEN_RE = re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}")
BACKUP_DIR = os.path.join(CFG.data, "backups")

CHILDREN = {}   # bot_id -> Application
RUNNING = {}    # job_id -> (bot_id, user_id, task)
_hits = {}

DOWNLOAD, SUB, WALLET, INVITE, AGENCY, HISTORY, HELP, SUPPORT, MYBOTS, MANAGE = (
    "⬇️ دانلود", "📦 اشتراک من", "💰 کیف پول", "🎁 دعوت دوستان", "🤝 نمایندگی", "🕘 تاریخچه",
    "📖 راهنما", "🆘 پشتیبانی", "🤖 ربات‌های من", "⚙️ مدیریت ربات")
ACCOUNT, PREFS = "👤 حساب من", "🔧 تنظیمات"


class Redact(logging.Formatter):
    """توکن رباتی که در متن خطاها بیاید پیش از نوشتن لاگ پنهان می‌شود."""

    def format(self, record):
        return TOKEN_RE.sub("<token>", super().format(record))


# ---------------- ابزارها ----------------
def tenant(ctx):
    return ctx.bot_data.get("tenant", 0)


def is_open(uid):
    setting = STORE.setting("open_public")
    return (setting == "1" if setting else CFG.open_public) or uid in CFG.allowed


def rate_ok(key, now=None):
    now = now or time.time()
    recent = [t for t in _hits.get(key, []) if now - t < 60]
    ok = len(recent) < int(STORE.setting("rate_per_minute"))
    _hits[key] = recent + [now] if ok else recent
    return ok


def can(uid, permission):
    return uid == rs.OWNER_ID or permission in STORE.permissions(uid)


def is_staff(uid):
    return uid == rs.OWNER_ID or bool(STORE.admin_row(uid))


def admit(bot_id, uid):
    """دلیل رد، یا None."""
    if STORE.is_blocked(bot_id, uid):
        return "دسترسی تو مسدود شده است."
    staff = bot_id == 0 and is_staff(uid)  # مدیران در ربات مادر حتی وقتی برای عموم بسته است
    if not staff and not is_open(uid):
        return "ربات هنوز برای عموم باز نیست."
    if not staff and uid != rs.OWNER_ID and not rate_ok((bot_id, uid)):
        return "درخواست‌ها زیاد است؛ یک دقیقه صبر کن."
    return None


def handler(fn):
    async def wrapped(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        uid = update.effective_user.id
        reason = admit(tenant(ctx), uid)
        if reason:
            if update.callback_query:
                return await update.callback_query.answer(reason, show_alert=True)
            return await update.effective_message.reply_text(reason)
        text = update.message.text if update.message else ""
        ref = re.match(r"/start(?:@\w+)? ref(\d+)$", text or "")
        STORE.seen(tenant(ctx), uid, int(ref.group(1)) if ref else None)
        STORE.touch(tenant(ctx), uid, update.effective_user.first_name, update.effective_user.username)
        try:
            return await fn(update, ctx)
        except UserError as e:
            await update.effective_chat.send_message(f"❌ {e}")
        except (ValueError, IndexError):
            await update.effective_chat.send_message("دستور نادرست است؛ /help")
    return wrapped


def need(permission=None):
    """فقط ربات مادر و مالک یا مدیر دارای مجوز (None = هر مدیر). برای دیگران بی‌پاسخ می‌ماند."""
    def wrap(fn):
        inner = handler(fn)

        async def wrapped(update, ctx):
            uid = update.effective_user.id
            if tenant(ctx) != 0 or not is_staff(uid):
                return
            if permission and not can(uid, permission):
                if update.callback_query:
                    return await update.callback_query.answer("مجوز این کار را نداری.", show_alert=True)
                return await update.effective_message.reply_text("❌ مجوز این کار را نداری.")
            await inner(update, ctx)
        return wrapped
    return wrap


def not_own_money(actor, user_id):
    if actor != rs.OWNER_ID and actor == user_id:
        raise UserError("درخواست مالی خودت را مدیر دیگری باید بررسی کند.")


async def notify_staff(permission, text):
    for uid in [rs.OWNER_ID] + [r["user_id"] for r in STORE.q("SELECT user_id FROM admins")]:
        if can(uid, permission):
            await notify(0, uid, text)


def money(n):
    return f"{n:,} {STORE.setting('currency')}"


def menu(bot_id, uid):
    rows = [[DOWNLOAD, SUB], [WALLET, INVITE], [AGENCY, HISTORY], [ACCOUNT, PREFS], [HELP, SUPPORT]]
    if bot_id == 0:
        rows.append([MYBOTS])
    elif STORE.bot(bot_id)["owner_id"] == uid:
        rows.append([MANAGE])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


async def notify(bot_id, user_id, text):
    application = CHILDREN.get(bot_id)
    if application:
        try:
            await application.bot.send_message(user_id, text)
        except TelegramError:
            pass


# ---------------- کاربر ----------------
@handler
async def start(update, ctx):
    bot_id, uid = tenant(ctx), update.effective_user.id
    welcome = STORE.bot(bot_id)["welcome"] if bot_id else None
    await update.message.reply_text(welcome or "👋 به SARFIX خوش آمدی! لینک یک پیام تلگرام را بفرست تا لینک دانلود "
                                    "مستقیم موقت بگیری.", reply_markup=menu(bot_id, uid))


@handler
async def help_cmd(update, ctx):
    await update.message.reply_text(
        "• لینک پیام بفرست: https://t.me/name/123 یا https://t.me/c/123456/78 (فقط کانال‌های تأییدشده)\n"
        "/account حساب من\n/prefs تنظیمات\n"
        "• محتوای محافظت‌شده دانلود نمی‌شود.\n"
        "/quota اشتراک و سهمیه\n/history تاریخچه\n/wallet کیف پول\n/topup مبلغ کدپیگیری\n/plans خرید پلن\n"
        "/buy کدپلن کدتخفیف\n/invite لینک دعوت\n/agency درآمد و زیرمجموعه‌ها\n/withdraw مبلغ شماره‌کارت")


@handler
async def support(update, ctx):
    await update.message.reply_text(STORE.setting("support") or "پشتیبانی هنوز تنظیم نشده است.")


@handler
async def download_hint(update, ctx):
    await update.message.reply_text("لینک پیام تلگرام را بفرست. مثال: https://t.me/name/123")


@handler
async def quota_cmd(update, ctx):
    bot_id, uid = tenant(ctx), update.effective_user.id
    daily, _, _ = STORE.free_limits(CFG)
    left = STORE.remaining(uid, core.quota_day(time.time(), CFG.reset_hour, CFG.tz_min), daily)
    lines = [f"رایگان امروز: {core.human_bytes(left)} از {core.human_bytes(daily)}"]
    for s in STORE.active_subs(bot_id, uid):
        days = max(0, int((s["expires_at"] - time.time()) / 86400))
        remain = max(0, s["volume_bytes"] - s["used_bytes"] - s["reserved_bytes"])
        lines.append(f"{s['title']}: {core.human_bytes(remain)} باقی‌مانده، {days} روز")
    buttons = InlineKeyboardMarkup([[Btn("🛒 خرید / تمدید / تغییر پلن", callback_data="plans")]])
    await update.message.reply_text("\n".join(lines), reply_markup=buttons)


@handler
async def plans_cmd(update, ctx):
    bot_id = tenant(ctx)
    if update.callback_query:
        await update.callback_query.answer()
    rows = [[Btn(f"{p['title']} · {p['days']} روز · {money(STORE.price_for(bot_id, p))}",
                 callback_data=f"buy:{p['id']}:{STORE.price_for(bot_id, p)}")] for p in STORE.sellable_plans()]
    await update.effective_chat.send_message("پلن را انتخاب کن (از کیف پول پرداخت می‌شود):" if rows else
                                             "فعلاً پلنی برای فروش فعال نیست.",
                                             reply_markup=InlineKeyboardMarkup(rows) if rows else None)


@handler
async def on_buy_button(update, ctx):
    q = update.callback_query
    _, plan_id, price = q.data.split(":")
    bot_id, uid = tenant(ctx), update.effective_user.id
    # کلید یکتا = همان پیام فهرست؛ دو بار زدن دکمه دو بار پول کم نمی‌کند
    STORE.buy(bot_id, uid, int(plan_id), f"btn:{bot_id}:{uid}:{q.message.message_id}:{plan_id}", expected=int(price))
    await q.answer()
    await q.message.reply_text("✅ پلن فعال شد. /quota")


@handler
async def buy_cmd(update, ctx):
    bot_id, uid = tenant(ctx), update.effective_user.id
    plan = STORE.plan(ctx.args[0])
    if not plan:
        raise UserError("پلن پیدا نشد؛ /plans")
    code = ctx.args[1] if len(ctx.args) > 1 else None
    STORE.buy(bot_id, uid, plan["id"], f"cmd:{bot_id}:{uid}:{update.message.message_id}", code=code)
    await update.message.reply_text("✅ پلن فعال شد. /quota")


@handler
async def wallet_cmd(update, ctx):
    bot_id, uid = tenant(ctx), update.effective_user.id
    rows = STORE.q("SELECT * FROM ledger WHERE bot_id = ? AND user_id = ? AND account = 'wallet' "
                   "ORDER BY id DESC LIMIT 8", bot_id, uid)
    lines = [f"موجودی: {money(STORE.balance(bot_id, uid))}"] + [f"{r['amount']:+,}  {r['kind']}" for r in rows]
    info = STORE.setting("payment_info")
    lines.append(f"\nافزایش موجودی:\n{info}\nسپس: /topup مبلغ کدپیگیری" if info else "\nافزایش موجودی هنوز فعال نیست.")
    await update.message.reply_text("\n".join(lines))


@handler
async def topup_cmd(update, ctx):
    if not STORE.setting("payment_info"):
        raise UserError("افزایش موجودی هنوز فعال نیست.")
    bot_id, uid = tenant(ctx), update.effective_user.id
    amount, note = int(ctx.args[0]), " ".join(ctx.args[1:])
    if not note:
        raise UserError("کد پیگیری واریز را هم بنویس: /topup مبلغ کدپیگیری")
    tid = STORE.request_topup(bot_id, uid, amount, note)
    await update.message.reply_text(f"درخواست #{tid} ثبت شد؛ پس از تأیید واریز، موجودی اضافه می‌شود.")
    await notify_staff("finance.approve", f"شارژ #{tid}: {money(amount)} ربات {bot_id} کاربر {uid}\nپیگیری: {note}\n"
                                 f"/ok_topup {tid}  یا  /no_topup {tid}")


@handler
async def invite_cmd(update, ctx):
    me = await ctx.bot.get_me()
    await update.message.reply_text(f"لینک دعوت تو:\nhttps://t.me/{me.username}?start=ref{update.effective_user.id}")


@handler
async def agency_cmd(update, ctx):
    bot_id, uid = tenant(ctx), update.effective_user.id
    subs = STORE.one("SELECT COUNT(*) c FROM users WHERE bot_id = ? AND referrer_id = ?", bot_id, uid)["c"]
    await update.message.reply_text(
        f"زیرمجموعه‌ی مستقیم: {subs}\nدرآمد قابل برداشت: {money(STORE.balance(bot_id, uid, 'earnings'))}\n"
        "درخواست برداشت: /withdraw مبلغ شماره‌کارت")


@handler
async def withdraw_cmd(update, ctx):
    bot_id, uid = tenant(ctx), update.effective_user.id
    amount, destination = int(ctx.args[0]), ctx.args[1]
    wid = STORE.request_withdrawal(bot_id, uid, amount, destination)
    await update.message.reply_text(f"درخواست برداشت #{wid} ثبت شد.")
    await notify_staff("finance.approve", f"برداشت #{wid}: {money(amount)} ربات {bot_id} کاربر {uid} → {destination}\n"
                                 f"/ok_wd {wid} (پس از واریز)  یا  /no_wd {wid}")


@handler
async def history_cmd(update, ctx):
    names = {"done": "✅", "failed": "❌", "cancelled": "✖️", "running": "⏳", "interrupted": "⚠️"}
    rows = STORE.history(tenant(ctx), update.effective_user.id)
    await update.message.reply_text("\n".join(
        f"{names[r['status']]} {r['day']} {r['filename'] or ''} {core.human_bytes(r['bytes']) if r['bytes'] else ''}"
        for r in rows) or "هنوز دانلودی نداری.")


@handler
async def on_link(update, ctx):
    bot_id, uid, msg = tenant(ctx), update.effective_user.id, update.message
    info = core.parse_link(msg.text)
    if not info:
        if core.parse_invite(msg.text):
            raise UserError("لینک دعوت پشتیبانی نمی‌شود؛ لینک یک پیام (مثل t.me/name/123) بفرست.")
        return await msg.reply_text("لینک یک پیام تلگرام بفرست. مثال: https://t.me/name/123")
    if sum(1 for b, u, _ in RUNNING.values() if (b, u) == (bot_id, uid)) >= STORE.concurrency(bot_id, uid):
        raise UserError("به سقف دانلود هم‌زمان رسیده‌ای؛ صبر کن یکی تمام شود.")
    labels = list(rs.load())
    if not labels or not rs.fernet:
        raise UserError("سرویس هنوز آماده نیست (Reader ثبت نشده).")
    job = STORE.new_job(bot_id, uid, core.quota_day(time.time(), CFG.reset_hour, CFG.tz_min))
    RUNNING[job] = (bot_id, uid, asyncio.current_task())
    cancel = InlineKeyboardMarkup([[Btn("✖️ لغو", callback_data=f"cancel:{job}")]])
    status, outcome = None, "failed"
    last = {"t": 0.0}

    async def progress(done, total):
        if time.time() - last["t"] < 4:
            return
        last["t"] = time.time()
        pct = int(done * 100 / total) if total else 0
        try:
            await status.edit_text(f"⬇️ در حال دریافت... {pct}% ({core.human_bytes(done)} از "
                                   f"{core.human_bytes(total)})", reply_markup=cancel)
        except TelegramError:
            pass

    try:
        # protect_content: لینک از ربات فرزند فوروارد نشود
        status = await msg.reply_text("🔎 در صف پردازش...", reply_markup=cancel, protect_content=bool(bot_id))
        async with app_core.SEM:
            res = await app_core.process_with_readers(info, uid, labels, CFG, STORE, rs.reader, rs._resolve,
                                                      progress, bot_id=bot_id, job_id=job)
        outcome = "done"
        STORE.finish_job(job, outcome, res["size"], res["name"])
        kb = InlineKeyboardMarkup([[Btn("🚩 گزارش محتوا", callback_data=f"rep:{res['link_id']}")]])
        limit = f"\n🔁 حداکثر {res['max']} بار دانلود" if res["max"] else ""
        await status.edit_text(
            f"✅ آماده شد: {res['name']}\nحجم: {core.human_bytes(res['size'])}\n"
            f"⏳ اعتبار لینک: {app_core.ttl_text(res['ttl'])}{limit}\n\n{res['url']}",
            reply_markup=kb, disable_web_page_preview=True)
    except asyncio.CancelledError:
        outcome = "cancelled"
        await status.edit_text("✖️ دانلود لغو شد.")
    except UserError as e:
        await status.edit_text(f"❌ {e}")
    except FloodWaitError as e:
        await status.edit_text(f"⏳ تلگرام ربات را موقتاً کند کرده؛ حدود {e.seconds} ثانیه بعد دوباره بفرست.")
    except (UsernameNotOccupiedError, UsernameInvalidError):
        await status.edit_text("❌ کانال پیدا نشد (اسم کانال اشتباه است).")
    except (rs.NoAccess, ChannelPrivateError):
        await status.edit_text("🔐 Reader به این کانال دسترسی ندارد (عضو نیست، خارج یا حذف شده است).")
    except Exception:
        log.exception("download failed")
        await status.edit_text("❌ خطای داخلی؛ دوباره امتحان کن. اگر تکرار شد به پشتیبانی بگو.")
    finally:
        RUNNING.pop(job, None)
        if outcome != "done":
            STORE.finish_job(job, outcome)


@handler
async def on_cancel_button(update, ctx):
    q = update.callback_query
    entry = RUNNING.get(int(q.data.split(":")[1]))
    if not entry or entry[:2] != (tenant(ctx), update.effective_user.id):
        return await q.answer("دانلود فعالی نیست.")
    entry[2].cancel()
    await q.answer("در حال لغو...")


@handler
async def on_report(update, ctx):
    q = update.callback_query
    lid, uid = int(q.data.split(":")[1]), update.effective_user.id
    if not STORE.one("SELECT 1 FROM links WHERE id = ? AND bot_id = ? AND user_id = ?", lid, tenant(ctx), uid):
        return await q.answer("لینک پیدا نشد.")
    STORE.add_report(lid, uid)
    await q.answer("گزارشت ثبت شد؛ بررسی می‌شود.", show_alert=True)
    await notify_staff("downloads.manage", f"🚩 گزارش لینک #{lid} از کاربر {uid}\nحذف: /revoke {lid}")


# ---------------- مدیریت ربات فرزند ----------------
def managed_bot(update, ctx):
    """در ربات مادر آرگومان اول شماره‌ی ربات است؛ در ربات فرزند خود همان ربات. مالکیت همیشه بررسی می‌شود."""
    bot_id, args = tenant(ctx), list(ctx.args)
    if not bot_id:
        bot_id = int(args.pop(0))
    STORE.own_bot(bot_id, update.effective_user.id)
    return bot_id, args


async def bot_panel(update, ctx, row):
    st = STORE.bot_stats(row["id"])
    state = "مسدود توسط مدیریت" if row["banned"] else "فعال" if row["active"] else "غیرفعال"
    text = (f"🤖 #{row['id']} @{row['username']} — {state}\nکاربران: {st['users']} · دانلود: {st['downloads']} · "
            f"مصرف: {core.human_bytes(st['bytes'])}\nفروش: {money(st['sales'])} · درآمد قابل برداشت: "
            f"{money(STORE.balance(row['id'], row['owner_id'], 'earnings'))}")
    kb = InlineKeyboardMarkup([[Btn("خاموش کردن" if row["active"] else "روشن کردن", callback_data=f"tog:{row['id']}")]])
    await update.effective_chat.send_message(text, reply_markup=kb)


@handler
async def mybots(update, ctx):
    if tenant(ctx):
        return
    rows = STORE.q("SELECT * FROM bots WHERE owner_id = ?", update.effective_user.id)
    for row in rows:
        await bot_panel(update, ctx, row)
    await update.message.reply_text(
        "ساخت ربات: توکن را از @BotFather بگیر و بفرست: /newbot توکن\n"
        "/welcome شماره متن\n/price شماره کدپلن قیمت\n/botname شماره نام")


@handler
async def manage(update, ctx):
    if tenant(ctx):
        row = STORE.own_bot(tenant(ctx), update.effective_user.id)
        await bot_panel(update, ctx, row)
        await update.message.reply_text("/welcome متن\n/price کدپلن قیمت\n/botname نام\n/withdraw مبلغ شماره‌کارت")


@handler
async def newbot(update, ctx):
    if tenant(ctx):
        return
    token = ctx.args[0] if ctx.args else ""
    try:
        await update.message.delete()
    except TelegramError:
        pass
    if not TOKEN_RE.fullmatch(token) or not rs.fernet:
        raise UserError("توکن نامعتبر است. شکل درست: /newbot 123456:ABC...")
    try:
        me = await Bot(token).get_me()
    except TelegramError:  # متن خطا شامل توکن است؛ ثبت نمی‌شود
        raise UserError("تلگرام این توکن را نپذیرفت.") from None
    if me.id == int(rs.BOT_TOKEN.split(":")[0]):
        raise UserError("این توکن ربات مادر است.")
    uid = update.effective_user.id
    bot_id = STORE.add_bot(uid, me.id, me.username, rs.fernet.encrypt(token.encode()).decode())
    STORE.audit(uid, "newbot", bot_id)
    ok = await start_child(bot_id)
    await update.effective_chat.send_message(
        f"✅ ربات @{me.username} ثبت شد (#{bot_id})" + (" و روشن است." if ok else "؛ ولی روشن نشد."))


@handler
async def toggle_bot(update, ctx):
    q = update.callback_query
    bot_id, uid = int(q.data.split(":")[1]), update.effective_user.id
    if tenant(ctx) not in (0, bot_id):
        return await q.answer()
    row = STORE.own_bot(bot_id, uid)
    if row["banned"]:
        return await q.answer("این ربات توسط مدیریت مسدود شده است.", show_alert=True)
    STORE.set_bot(bot_id, uid, "active", 0 if row["active"] else 1)
    await q.answer("انجام شد")
    await q.edit_message_text(f"ربات @{row['username']} {'خاموش' if row['active'] else 'روشن'} شد.")
    if row["active"]:
        # ربات نمی‌تواند از داخل هندلر خودش متوقف شود
        asyncio.create_task(stop_child(bot_id))
    else:
        await start_child(bot_id)


@handler
async def welcome_cmd(update, ctx):
    bot_id, _ = managed_bot(update, ctx)
    skip = 1 if tenant(ctx) else 2
    parts = update.message.text.split(None, skip)
    STORE.set_bot(bot_id, update.effective_user.id, "welcome", parts[skip][:1000])
    await update.message.reply_text("✅ پیام خوشامد ذخیره شد.")


@handler
async def price_cmd(update, ctx):
    bot_id, args = managed_bot(update, ctx)
    STORE.set_bot_price(bot_id, update.effective_user.id, args[0], int(args[1]))
    await update.message.reply_text("✅ قیمت ذخیره شد.")


@handler
async def botname_cmd(update, ctx):
    bot_id, args = managed_bot(update, ctx)
    child = CHILDREN.get(bot_id)
    if not child or not args:
        raise UserError("ربات خاموش است یا نام خالی است.")
    await child.bot.set_my_name(" ".join(args)[:64])
    await update.message.reply_text("✅ نام ربات تغییر کرد.")


# ---------------- مدیریت مرکزی ----------------
# (مجوز لازم، متن راهنما)
ADMIN_HELP = (
    ("plans.manage", "/plans_admin · /addplan کد عنوان\n/setplan کد فیلد مقدار  "
                     "(title gb days price max_downloads max_file_mb concurrency active؛ مقدار - یعنی خالی)\n"
                     "/discount کد درصد تعداد"),
    ("finance.refund", "/refund شماره‌ی‌خرید"),
    ("finance.view", "/pending"),
    ("finance.approve", "/ok_topup N · /no_topup N · /ok_wd N · /no_wd N"),
    ("channels.manage", "/approve لینک‌یاشناسه‌ی‌کانال [شماره‌ربات] · /unapprove شناسه · /grants"),
    ("bots.view", "/allbots"),
    ("bots.manage", "/ban N · /unban N"),
    ("users.view", "/finduser شناسه‌یا@نام"),
    ("users.note", "/note شماره‌ربات کاربر متن"),
    ("users.block", "/block کاربر · /unblock کاربر"),
    ("downloads.manage", "/revoke لینک"),
    ("settings.manage", "/set کلید مقدار (بدون مقدار = پیش‌فرض) · /settings · /setlog"),
    ("broadcast.send", "/broadcast مقصد [+دقیقه] متن"),
    ("system.backup", "/backup"),
)


def admin_home(uid):
    """متن و دکمه‌های صفحه‌ی مدیریت؛ فقط چیزهایی که این مدیر مجوزش را دارد."""
    one = lambda sql: STORE.one(sql)[0]
    lines = []
    if can(uid, "reports.view"):
        users = one("SELECT COUNT(DISTINCT user_id) FROM users")
        bots = one("SELECT COUNT(*) FROM bots")
        done = one("SELECT COUNT(*) FROM jobs WHERE status = 'done'")
        volume = one("SELECT COALESCE(SUM(bytes),0) FROM jobs")
        sales = one("SELECT COALESCE(SUM(price),0) FROM purchases WHERE status = 'paid'")
        lines.append(f"کاربران: {users} · ربات‌ها: {bots}\nدانلود موفق: {done} · مصرف: {core.human_bytes(volume)}\n"
                     f"فروش: {money(sales)}\nدر حال دانلود: {len(RUNNING)} · فضای آزاد: "
                     f"{core.human_bytes(shutil.disk_usage(CFG.files_dir).free)}\n")
    lines += [text for permission, text in ADMIN_HELP if can(uid, permission)]
    if uid == rs.OWNER_ID:
        lines.append("/addadmin شناسه\nReaderها: /readers /addreader /join")
    buttons = []
    if can(uid, "users.view"):
        buttons.append([Btn("👥 کاربران", callback_data="adm:users:all:0")])
    if uid == rs.OWNER_ID:
        buttons.append([Btn("🛡 مدیران و مجوزها", callback_data="adm:staff")])
    if can(uid, "audit.view"):
        buttons.append([Btn("🧾 گزارش عملیات", callback_data="adm:audit:0")])
    return "\n".join(lines) or "مجوزی برایت فعال نیست.", InlineKeyboardMarkup(buttons)


@need()
async def admin_cmd(update, ctx):
    text, kb = admin_home(update.effective_user.id)
    await update.message.reply_text(text, reply_markup=kb)


@need("plans.manage")
async def plans_admin(update, ctx):
    await update.message.reply_text("\n\n".join(
        f"{p['code']} «{p['title']}» active={p['active']}\ngb={p['volume_bytes'] and p['volume_bytes'] / 1024**3} "
        f"days={p['days']} price={p['price']} max_downloads={p['max_downloads']} "
        f"max_file_mb={p['max_file_bytes'] and p['max_file_bytes'] // 1024**2} concurrency={p['concurrency']}"
        for p in STORE.q("SELECT * FROM plans ORDER BY id")))


@need("plans.manage")
async def addplan(update, ctx):
    STORE.add_plan(ctx.args[0], " ".join(ctx.args[1:]) or ctx.args[0])
    STORE.audit(update.effective_user.id, "addplan", ctx.args[0])
    await update.message.reply_text("✅")


@need("plans.manage")
async def setplan(update, ctx):
    code, field, raw = ctx.args[0], ctx.args[1], " ".join(ctx.args[2:])
    value = None if raw == "-" else raw
    units = {"gb": ("volume_bytes", 1024 ** 3), "max_file_mb": ("max_file_bytes", 1024 ** 2)}
    if field in units:
        field, unit = units[field]
        value = None if value is None else int(float(value) * unit)
    STORE.set_plan(code, field, value)
    STORE.audit(update.effective_user.id, "setplan", f"{code} {field}={value}")
    await update.message.reply_text("✅")


@need("plans.manage")
async def discount_cmd(update, ctx):
    code, percent, uses = ctx.args[0], int(ctx.args[1]), int(ctx.args[2])
    if not 1 <= percent <= 100:
        raise UserError("درصد بین ۱ و ۱۰۰")
    STORE.db.execute("INSERT OR REPLACE INTO discounts (code, percent, max_uses) VALUES (?,?,?)", (code, percent, uses))
    STORE.audit(update.effective_user.id, "discount", f"{code} {percent}% x{uses}")
    await update.message.reply_text("✅")


@need("finance.refund")
async def refund_cmd(update, ctx):
    purchase = STORE.one("SELECT user_id FROM purchases WHERE id = ?", int(ctx.args[0]))
    if purchase:
        not_own_money(update.effective_user.id, purchase["user_id"])
    row = STORE.refund(int(ctx.args[0]), update.effective_user.id)
    await update.message.reply_text("✅ بازپرداخت شد.")
    await notify(row["bot_id"], row["user_id"], f"خرید شما بازپرداخت شد: {money(row['price'])}")


@need("finance.view")
async def pending_cmd(update, ctx):
    lines = [f"شارژ #{r['id']} ربات {r['bot_id']} کاربر {r['user_id']}: {money(r['amount'])} ({r['note']})"
             for r in STORE.q("SELECT * FROM topups WHERE status = 'pending' LIMIT 20")]
    lines += [f"برداشت #{r['id']} کاربر {r['user_id']}: {money(r['amount'])} → {r['destination']}"
              for r in STORE.q("SELECT * FROM withdrawals WHERE status = 'pending' LIMIT 20")]
    lines += [f"خرید #{r['id']} ربات {r['bot_id']} کاربر {r['user_id']}: {money(r['price'])} {r['status']}"
              for r in STORE.q("SELECT * FROM purchases ORDER BY id DESC LIMIT 10")]
    await update.message.reply_text("\n".join(lines) or "موردی نیست.")


def decision(kind, approve):
    @need("finance.approve")
    async def fn(update, ctx):
        table, decide = ("topups", STORE.decide_topup) if kind == "topup" else ("withdrawals", STORE.decide_withdrawal)
        pending = STORE.one(f"SELECT user_id FROM {table} WHERE id = ?", int(ctx.args[0]))
        if pending:
            not_own_money(update.effective_user.id, pending["user_id"])
        row = decide(int(ctx.args[0]), approve, update.effective_user.id)
        await update.message.reply_text("✅ ثبت شد.")
        word = "تأیید" if approve else "رد"
        await notify(row["bot_id"], row["user_id"],
                     f"{'شارژ کیف پول' if kind == 'topup' else 'برداشت'} {money(row['amount'])} {word} شد.")
    return fn


def chat_id_of(text):
    info = core.parse_link(text)
    if info and info["private"]:
        return info["chat"]
    return int(re.sub(r"^-100", "", text))


@need("channels.manage")
async def approve_cmd(update, ctx):
    chat = chat_id_of(ctx.args[0])
    bot_id = int(ctx.args[1]) if len(ctx.args) > 1 else -1
    STORE.grant(chat, bot_id, update.effective_user.id)
    await update.message.reply_text(
        f"✅ کانال {chat} برای {'همه‌ی ربات‌ها' if bot_id == -1 else f'ربات {bot_id}'} تأیید شد.\n"
        "فقط کانالی را تأیید کن که صاحب یا مدیرش اجازه‌ی استفاده‌ی مشترک داده است.")


@need("channels.manage")
async def unapprove_cmd(update, ctx):
    STORE.ungrant(chat_id_of(ctx.args[0]), update.effective_user.id, keep_user=rs.OWNER_ID)
    await update.message.reply_text("✅ مجوز برداشته و لینک‌های دیگران باطل شد.")


@need("channels.manage")
async def grants_cmd(update, ctx):
    await update.message.reply_text("\n".join(
        f"{g['chat_id']} (ربات {'همه' if g['bot_id'] == -1 else g['bot_id']})"
        for g in STORE.q("SELECT * FROM grants")) or "کانال تأییدشده‌ای نیست.")


@need("bots.view")
async def allbots(update, ctx):
    await update.message.reply_text("\n".join(
        f"#{b['id']} @{b['username']} مالک {b['owner_id']} active={b['active']} banned={b['banned']}"
        for b in STORE.q("SELECT * FROM bots")) or "رباتی نیست.")


def ban(value):
    @need("bots.manage")
    async def fn(update, ctx):
        bot_id = int(ctx.args[0])
        STORE.db.execute("UPDATE bots SET banned = ? WHERE id = ?", (value, bot_id))
        STORE.audit(update.effective_user.id, "ban", f"{bot_id}={value}")
        await (stop_child(bot_id) if value else start_child(bot_id))
        await update.message.reply_text("✅")
    return fn


def set_block(actor, user_id, value):
    """مالک مسدود نمی‌شود؛ مدیر دیگر را فقط مالک مسدود یا آزاد می‌کند."""
    if user_id == rs.OWNER_ID or (actor != rs.OWNER_ID and STORE.admin_row(user_id)):
        raise UserError("این حساب را نمی‌توانی مسدود یا آزاد کنی.")
    STORE.block(user_id, blocked=value)
    STORE.audit(actor, "block", f"{user_id}={value}")


def block(value):
    @need("users.block")
    async def fn(update, ctx):
        set_block(update.effective_user.id, int(ctx.args[0]), value)
        await update.message.reply_text("✅")
    return fn


@need("downloads.manage")
async def revoke_cmd(update, ctx):
    row = STORE.revoke(int(ctx.args[0]))
    if not row:
        raise UserError("لینک پیدا نشد.")
    app_core.purge(row)
    STORE.audit(update.effective_user.id, "revoke", row["id"])
    await update.message.reply_text(f"✅ لینک #{row['id']} باطل و فایل حذف شد.")


@need("settings.manage")
async def set_cmd(update, ctx):
    parts = update.message.text.split(None, 2)
    uid = update.effective_user.id
    if parts[1] == "payment_info" and uid != rs.OWNER_ID:  # مقصد پول کاربران
        raise UserError("راهنمای واریز را فقط مالک تغییر می‌دهد.")
    STORE.set_setting(parts[1], parts[2] if len(parts) > 2 else "", uid)
    STORE.audit(uid, "set", parts[1])
    await update.message.reply_text("✅")


@need("settings.manage")
async def settings_cmd(update, ctx):
    await update.message.reply_text(settings_text())


@need("settings.manage")
async def setlog_cmd(update, ctx):
    rows = STORE.q("SELECT * FROM settings_log ORDER BY id DESC LIMIT 15")
    await update.message.reply_text("\n".join(
        f"{time.strftime('%m-%d %H:%M', time.gmtime(r['created_at']))} UTC · {r['key']}: "
        f"{(r['old_value'] or 'پیش‌فرض')[:40]} ← {(r['new_value'] or 'پیش‌فرض')[:40]} · {r['actor']}"
        for r in rows) or "تغییری ثبت نشده.")


def settings_text():
    lines = []
    for key, spec in conf.SPECS.items():
        value = STORE.setting(key)
        if spec.env:
            default = getattr(CFG, spec.env) / spec.unit
            value = f"{value or f'{default:g}'}{'' if value else ' (پیش‌فرض)'} [{spec.low} تا {spec.high}]"
        lines.append(f"{key} = {value[:200]}\n  {spec.description}")
    return "\n".join(lines)[:4000]


@need("broadcast.send")
async def broadcast_cmd(update, ctx):
    _, target, text = update.message.text.split(None, 2)
    send_at = None
    delay = re.match(r"\+(\d+)\s+", text)
    if delay:
        send_at, text = int(time.time()) + int(delay.group(1)) * 60, text[delay.end():]
    bid, n = STORE.create_broadcast(target, text[:4000], send_at)
    STORE.audit(update.effective_user.id, "broadcast", f"#{bid} {target} n={n}")
    await update.message.reply_text(f"پیام #{bid} برای {n} گیرنده در صف است.")


@need("system.backup")
async def backup_cmd(update, ctx):
    path = backup()
    STORE.audit(update.effective_user.id, "backup", os.path.basename(path))
    await update.message.reply_text(f"✅ {os.path.basename(path)}")


# ---------------- کارهای پس‌زمینه ----------------
def backup():
    return STORE.backup(BACKUP_DIR, extra_files=(rs.FILE,))


async def backup_loop():
    while True:
        try:
            backup()
        except Exception:
            log.exception("backup failed")
        await asyncio.sleep(86400)


async def send_due(limit=20):
    for row in STORE.due_deliveries(limit):
        application = CHILDREN.get(row["bot_id"])
        status = "failed"
        if application and not STORE.is_blocked(row["bot_id"], row["user_id"]):
            try:
                await application.bot.send_message(row["user_id"], row["text"])
                status = "sent"
            except RetryAfter as e:
                await asyncio.sleep(float(getattr(e.retry_after, "total_seconds", lambda: e.retry_after)()))
                return
            except TelegramError:
                pass
        STORE.mark_delivery(row, status)
    for r in STORE.finished_broadcasts():
        await notify(0, rs.OWNER_ID, f"پیام #{r['id']}: موفق {r['sent']}، ناموفق {r['failed']}")


async def broadcast_loop():
    while True:
        try:
            await send_due()
        except Exception:
            log.exception("broadcast failed")
        await asyncio.sleep(1)


# ---------------- ساخت و اجرا ----------------
def add_handlers(application, bot_id):
    import sarfix_users as users  # این ماژول از همین فایل ابزار می‌گیرد
    application.bot_data["tenant"] = bot_id
    priv = filters.ChatType.PRIVATE & filters.UpdateType.MESSAGE
    if bot_id == 0:
        rs.register(application)  # ورود Reader فقط در ربات مادر؛ کد و رمز هرگز به ربات فرزند داده نمی‌شود

    commands = {
        "start": start, "help": help_cmd, "quota": quota_cmd, "plans": plans_cmd, "buy": buy_cmd,
        "wallet": wallet_cmd, "topup": topup_cmd, "invite": invite_cmd, "agency": agency_cmd,
        "withdraw": withdraw_cmd, "history": history_cmd, "welcome": welcome_cmd, "price": price_cmd,
        "botname": botname_cmd, "account": users.account_cmd, "prefs": users.prefs_cmd}
    buttons = {DOWNLOAD: download_hint, SUB: quota_cmd, WALLET: wallet_cmd, INVITE: invite_cmd, AGENCY: agency_cmd,
               HISTORY: history_cmd, HELP: help_cmd, SUPPORT: support, MANAGE: manage,
               ACCOUNT: users.account_cmd, PREFS: users.prefs_cmd}
    if bot_id == 0:
        commands.update({
            "newbot": newbot, "bots": mybots, "admin": admin_cmd, "plans_admin": plans_admin, "addplan": addplan,
            "setplan": setplan, "discount": discount_cmd, "refund": refund_cmd, "pending": pending_cmd,
            "ok_topup": decision("topup", True), "no_topup": decision("topup", False),
            "ok_wd": decision("wd", True), "no_wd": decision("wd", False), "approve": approve_cmd,
            "unapprove": unapprove_cmd, "grants": grants_cmd, "allbots": allbots, "ban": ban(1), "unban": ban(0),
            "block": block(True), "unblock": block(False), "revoke": revoke_cmd, "set": set_cmd,
            "settings": settings_cmd, "setlog": setlog_cmd, "broadcast": broadcast_cmd, "backup": backup_cmd,
            "finduser": users.finduser_cmd, "note": users.note_cmd, "addadmin": users.addadmin_cmd})
        buttons[MYBOTS] = mybots
    for name, fn in commands.items():
        application.add_handler(CommandHandler(name, fn, filters=priv))
    for pattern, fn in ((r"^buy:", on_buy_button), (r"^plans$", plans_cmd), (r"^cancel:", on_cancel_button),
                        (r"^rep:", on_report), (r"^tog:", toggle_bot),
                        (r"^acc:", users.on_account), (r"^adm:", users.on_admin)):
        application.add_handler(CallbackQueryHandler(fn, pattern=pattern))
    for label, fn in buttons.items():
        application.add_handler(MessageHandler(filters.Text([label]) & priv, fn))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & priv, on_link))


def build(token, bot_id):
    application = ApplicationBuilder().token(token).concurrent_updates(True).build()
    add_handlers(application, bot_id)
    return application


async def start_child(bot_id):
    row = STORE.bot(bot_id)
    if not row or not row["active"] or row["banned"] or bot_id in CHILDREN:
        return bot_id in CHILDREN
    try:
        child = build(rs.fernet.decrypt(row["token_enc"].encode()).decode(), bot_id)
        await child.initialize()
        await child.start()
        await child.updater.start_polling()
    except Exception as e:  # فقط نوع خطا؛ متن ممکن است توکن داشته باشد
        log.error("child bot %s failed to start: %s", bot_id, type(e).__name__)
        return False
    CHILDREN[bot_id] = child
    return True


async def stop_child(bot_id):
    child = CHILDREN.pop(bot_id, None)
    if child:
        await child.updater.stop()
        await child.stop()
        await child.shutdown()


async def post_init(application):
    STORE.recover(CFG.files_dir)
    runner = web.AppRunner(app_core.make_web_app(), access_log=None)  # مسیر درخواست شامل توکن دانلود است
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", CFG.port).start()
    CHILDREN[0] = application
    for row in STORE.q("SELECT id FROM bots WHERE active = 1 AND banned = 0"):
        await start_child(row["id"])
    application.bot_data["runner"] = runner
    application.bot_data["tasks"] = [asyncio.create_task(x()) for x in
                                     (app_core.cleanup_loop, backup_loop, broadcast_loop)]
    log.info("web server on :%s | base url: %s | child bots: %s", CFG.port,
             CFG.base_url or "(PUBLIC_BASE_URL خالی است!)", len(CHILDREN) - 1)


async def post_shutdown(application):
    for task in application.bot_data["tasks"]:
        task.cancel()
    CHILDREN.pop(0, None)
    for bot_id in list(CHILDREN):
        await stop_child(bot_id)
    await application.bot_data["runner"].cleanup()


def run():
    for h in logging.getLogger().handlers:
        h.setFormatter(Redact(logging.BASIC_FORMAT))
    mother = (ApplicationBuilder().token(rs.BOT_TOKEN).concurrent_updates(True)
              .post_init(post_init).post_shutdown(post_shutdown).build())
    add_handlers(mother, 0)
    mother.run_polling()
