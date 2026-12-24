# -*- coding: utf-8 -*-
"""SARFIX v0 — ربات مادر: لینک پیام تلگرام ← فایل با Reader ← لینک مستقیم موقت.
اجرا: python sarfix_app.py   (جایگزین reader_setup_bot.py؛ دستورهای مالک آن را هم دارد)
متغیرهای لازم: BOT_TOKEN OWNER_ID API_ID API_HASH TOKEN_ENCRYPTION_KEY PUBLIC_BASE_URL
اختیاری: OPEN_TO_PUBLIC=1  ALLOWED_IDS=1,2  FREE_DAILY_BYTES  MAX_FILE_BYTES  PUBLIC_TTL_HOURS ..."""
import os, re, time, asyncio, logging, secrets, shutil, hashlib, hmac
from urllib.parse import quote
from aiohttp import web
from telegram import Update, InlineKeyboardButton as Btn, InlineKeyboardMarkup
from telegram.ext import (ApplicationBuilder, CommandHandler, MessageHandler, CallbackQueryHandler,
                          ContextTypes, filters)
from telethon.errors import FloodWaitError, ChannelPrivateError, UsernameNotOccupiedError, UsernameInvalidError

import reader_setup_bot as rs
import sarfix_core as core

log = logging.getLogger("sarfix")
GB = 1024 ** 3


class Cfg:
    base_url = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
    port = int(os.environ.get("PORT", "8080"))
    data = rs.DATA
    files_dir = os.path.join(rs.DATA, "files")
    free_daily = int(os.environ.get("FREE_DAILY_BYTES", str(GB)))
    max_file = int(os.environ.get("MAX_FILE_BYTES", str(400 * 1024 ** 2)))     # برای تست؛ بعداً از پنل
    public_ttl = int(float(os.environ.get("PUBLIC_TTL_HOURS", "24")) * 3600)
    private_ttl = int(float(os.environ.get("PRIVATE_TTL_MINUTES", "60")) * 60)
    private_max = int(os.environ.get("PRIVATE_MAX_DOWNLOADS", "2"))
    reset_hour = int(os.environ.get("QUOTA_RESET_HOUR", "0"))
    tz_min = int(os.environ.get("TZ_OFFSET_MIN", "210"))
    max_concurrent = int(os.environ.get("MAX_CONCURRENT", "3"))
    open_public = os.environ.get("OPEN_TO_PUBLIC", "0") == "1"
    allowed = {rs.OWNER_ID} | {int(x) for x in os.environ.get("ALLOWED_IDS", "").split(",") if x.strip().isdigit()}
    unknown_size = 10 * 1024 ** 2
    secret = hmac.new(hashlib.sha256((rs.KEY or "no-key").encode()).digest(), b"sarfix-links", hashlib.sha256).digest()


CFG = Cfg()
os.makedirs(CFG.files_dir, exist_ok=True)
STORE = core.Store(os.path.join(CFG.data, "sarfix.db"))
SEM = asyncio.Semaphore(CFG.max_concurrent)
ACTIVE = set()
_rr = {"i": 0}

REASON_TEXT = {
    "protected": "🔒 این کانال/پیام «محافظت‌شده» است و طبق قوانین سرویس دانلودش ممکن نیست. "
                 "(صاحب کانال می‌تواند موقتاً Restrict Saving Content را خاموش کند.)",
    "private_not_authorized": "🔐 این کانال خصوصی است و هنوز تأیید نشده. فعلاً فقط کانال‌های تأییدشده پشتیبانی می‌شوند.",
}


class UserError(Exception):
    pass


def safe_name(name):
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", name or "file").strip(". ") or "file"
    return name[:120]


def pick_label(labels):
    _rr["i"] = (_rr["i"] + 1) % len(labels)
    return labels[_rr["i"]]


async def process_link(info, uid, cfg, store, reader_cm, resolve, progress=None):
    """منطق اصلی؛ همه‌ی وابستگی‌ها تزریق می‌شوند تا قابل تست باشد."""
    if info["private"] and uid != rs.OWNER_ID:  # پیش از هر تماس Reader؛ وجود پیام هم لو نمی‌رود
        raise UserError(REASON_TEXT["private_not_authorized"])
    async with reader_cm() as c:
        ent = await resolve(c, info)
        # فقط کانال/سوپرگروه؛ وگرنه لینک t.me/<کاربر>/<شماره> گفت‌وگوی خصوصی Reader را می‌خواند
        if not any(getattr(ent, k, False) for k in ("broadcast", "megagroup", "gigagroup")):
            raise UserError("فقط لینک پیامِ کانال‌ها و گروه‌ها پشتیبانی می‌شود.")
        msg = await c.get_messages(ent, ids=info["msg_id"])
        if msg is None:
            raise UserError("پیام پیدا نشد (شماره‌ی پیام اشتباه است یا پاک شده).")
        if not (msg.photo or msg.document) or not msg.file:
            raise UserError("این پیام فایل ندارد (فقط متن است).")
        protected = bool(getattr(ent, "noforwards", False) or getattr(msg, "noforwards", False))
        ok, reason = core.decide_access(is_private=info["private"], protected=protected,
                                        requester_id=uid, owner_id=rs.OWNER_ID, granted=False)
        if not ok:
            raise UserError(REASON_TEXT[reason])
        size = msg.file.size or cfg.unknown_size
        if size > cfg.max_file:
            raise UserError(f"حجم فایل ({core.human_bytes(size)}) بیشتر از سقف مجاز ({core.human_bytes(cfg.max_file)}) است.")
        if size * 1.1 > shutil.disk_usage(cfg.files_dir).free:
            raise UserError("فضای سرور فعلاً کافی نیست؛ کمی بعد دوباره امتحان کن.")
        now = time.time()
        day = core.quota_day(now, cfg.reset_hour, cfg.tz_min)
        if not store.reserve(uid, day, size, cfg.free_daily):
            left = store.remaining(uid, day, cfg.free_daily)
            hrs = core.seconds_to_reset(now, cfg.reset_hour, cfg.tz_min) // 3600
            raise UserError(f"سهمیه‌ی امروزت کافی نیست. باقی‌مانده: {core.human_bytes(left)}؛ "
                            f"حجم این فایل: {core.human_bytes(size)}. تمدید حدود {hrs} ساعت دیگر.")
        name = safe_name(msg.file.name or f"file_{msg.id}{msg.file.ext or ''}")
        path = os.path.join(cfg.files_dir, f"{secrets.token_hex(8)}_{name}")
        try:
            # تلتون ممکن است پسوند به نام اضافه کند؛ مسیر واقعی را برمی‌گرداند
            path = await c.download_media(msg, file=path, progress_callback=progress) or path
            actual = os.path.getsize(path)
        except BaseException:
            store.release(uid, day, size)
            if os.path.exists(path):
                os.remove(path)
            raise
        store.commit(uid, day, size, actual)
    token, th = core.make_token(cfg.secret)
    private = info["private"]
    ttl = cfg.private_ttl if private else cfg.public_ttl
    maxd = cfg.private_max if private else None
    lid = store.add_link(th, uid, path, name, actual, "private_source" if private else "public_source", ttl, maxd)
    return {"url": f"{cfg.base_url}/d/{token}", "link_id": lid, "size": actual, "ttl": ttl, "max": maxd, "name": name}


async def process_with_readers(info, uid, labels, cfg, store, reader, resolve, progress=None):
    """کانال خصوصی: Readerها یکی‌یکی امتحان می‌شوند تا آن‌که عضو است پیدا شود."""
    first = labels.index(pick_label(labels))
    order = labels[first:] + labels[:first]
    if not info["private"]:
        order = order[:1]
    for i, label in enumerate(order):
        try:
            return await process_link(info, uid, cfg, store, lambda: reader(label), resolve, progress)
        except (rs.NoAccess, ChannelPrivateError):
            if i == len(order) - 1:
                raise


def ttl_text(ttl):
    return f"{ttl // 3600} ساعت" if ttl >= 3600 else f"{ttl // 60} دقیقه"


def allowed(uid):
    return CFG.open_public or uid in CFG.allowed


# ---------------- هندلرها ----------------
HELP = ("👋 به SARFIX خوش آمدی!\n\nلینک یک پیام از کانال/گروه تلگرام را بفرست "
        "(مثلاً https://t.me/name/123) تا لینک دانلود مستقیم موقت بگیری.\n"
        "سهمیه‌ی رایگان روزانه: {q}\n/quota — سهمیه‌ی امروز")


async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP.format(q=core.human_bytes(CFG.free_daily)))


async def quota_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    day = core.quota_day(time.time(), CFG.reset_hour, CFG.tz_min)
    left = STORE.remaining(uid, day, CFG.free_daily)
    await update.message.reply_text(f"سهمیه‌ی باقی‌مانده‌ی امروز: {core.human_bytes(left)} از {core.human_bytes(CFG.free_daily)}")


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    msg = update.message
    if not allowed(uid):
        return await msg.reply_text("ربات هنوز برای عموم باز نیست.")
    info = core.parse_link(msg.text)
    if not info:
        if core.parse_invite(msg.text):
            return await msg.reply_text("لینک دعوت پشتیبانی نمی‌شود؛ لینک یک پیام (مثل t.me/name/123) بفرست.")
        return await msg.reply_text("لینک یک پیام تلگرام بفرست. مثال: https://t.me/name/123")
    if uid in ACTIVE:
        return await msg.reply_text("یک دانلود در حال انجام داری؛ صبر کن تمام شود.")
    labels = list(rs.load())
    if not labels or not rs.fernet:
        return await msg.reply_text("سرویس هنوز آماده نیست (Reader ثبت نشده).")
    ACTIVE.add(uid)
    status = await msg.reply_text("🔎 در حال بررسی لینک...")
    last = {"t": 0.0}

    async def progress(done, total):
        if time.time() - last["t"] < 4:
            return
        last["t"] = time.time()
        pct = int(done * 100 / total) if total else 0
        try:
            await status.edit_text(f"⬇️ در حال دریافت... {pct}% ({core.human_bytes(done)})")
        except Exception:
            pass

    try:
        async with SEM:
            res = await process_with_readers(info, uid, labels, CFG, STORE, rs.reader, rs._resolve, progress)
        kb = InlineKeyboardMarkup([[Btn("🚩 گزارش محتوا", callback_data=f"rep:{res['link_id']}")]])
        limit = f"\n🔁 حداکثر {res['max']} بار دانلود" if res["max"] else ""
        await status.edit_text(
            f"✅ آماده شد: {res['name']}\nحجم: {core.human_bytes(res['size'])}\n"
            f"⏳ اعتبار لینک: {ttl_text(res['ttl'])}{limit}\n\n{res['url']}", reply_markup=kb,
            disable_web_page_preview=True)  # پیش‌نمایش تلگرام خودش یک دانلود مصرف می‌کرد
    except UserError as e:
        await status.edit_text(f"❌ {e}")
    except FloodWaitError as e:
        await status.edit_text(f"⏳ تلگرام ربات را موقتاً کند کرده؛ حدود {e.seconds} ثانیه بعد دوباره بفرست.")
    except (UsernameNotOccupiedError, UsernameInvalidError):
        await status.edit_text("❌ کانال پیدا نشد (اسم کانال اشتباه است).")
    except (rs.NoAccess, ChannelPrivateError):
        await status.edit_text("🔐 Reader به این کانال دسترسی ندارد (عضو نیست، خارج یا حذف شده است). "
                               "اگر کانال خودت است، Reader را عضو کن و دوباره لینک را بفرست.")
    except Exception:
        log.exception("process_link failed")
        await status.edit_text("❌ خطای داخلی؛ دوباره امتحان کن. اگر تکرار شد به پشتیبانی بگو.")
    finally:
        ACTIVE.discard(uid)


async def on_report(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    lid = int(q.data.split(":")[1])
    STORE.add_report(lid, q.from_user.id)
    await q.answer("گزارشت ثبت شد؛ بررسی می‌شود.", show_alert=True)
    try:
        await ctx.bot.send_message(rs.OWNER_ID, f"🚩 گزارش لینک #{lid} از کاربر {q.from_user.id}\nحذف: /revoke {lid}")
    except Exception:
        pass


def purge(row):
    try:
        os.remove(row["path"])
    except FileNotFoundError:
        pass
    STORE.mark_deleted(row["id"])


async def revoke_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != rs.OWNER_ID or not ctx.args or not ctx.args[0].isdigit():
        return
    row = STORE.revoke(int(ctx.args[0]))
    if not row:
        return await update.message.reply_text("لینک پیدا نشد.")
    purge(row)
    await update.message.reply_text(f"✅ لینک #{row['id']} باطل و فایل حذف شد.")


# ---------------- سرور فایل ----------------
GONE = {"expired": "لینک منقضی شده است.", "limit": "سقف دفعات دانلود این لینک تمام شده است.",
        "revoked": "این لینک حذف شده است."}


def requested_bytes(request, path):
    """تعداد بایتی که FileResponse برای این درخواست می‌فرستد (همان منطق Range/If-Range خود aiohttp)."""
    st = os.stat(path)
    if_range = request.if_range
    if if_range is not None and st.st_mtime > if_range.timestamp():
        return st.st_size
    try:
        rng = request.http_range
    except ValueError:
        return 0  # 416
    return len(range(*rng.indices(st.st_size)))


async def handle_dl(request: web.Request):
    th = core.token_hash_if_valid(request.match_info["token"], CFG.secret)
    if not th:
        raise web.HTTPNotFound()
    row = STORE.get_link(th)
    nbytes = 0
    if row and request.method != "HEAD" and os.path.exists(row["path"]):
        nbytes = requested_bytes(request, row["path"])
    row, err = STORE.claim_download(th, bool(row) and nbytes == row["size"], nbytes=nbytes,
                                    client=request.headers.get("X-Real-IP") or request.remote or "")
    if err in GONE:
        raise web.HTTPGone(text=GONE[err])
    if err or not os.path.exists(row["path"]):
        raise web.HTTPNotFound()
    return web.FileResponse(row["path"], headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(row["filename"]),
        "Cache-Control": "no-store"})


async def cleanup_loop():
    while True:
        try:
            for row in STORE.expired_links():
                purge(row)
        except Exception:
            log.exception("cleanup failed")
        await asyncio.sleep(600)


def make_web_app():
    web_app = web.Application()
    web_app.router.add_get("/d/{token}", handle_dl)
    web_app.router.add_get("/", health)
    return web_app


async def health(request):
    return web.Response(text="SARFIX ok")


async def post_init(app):
    STORE.recover(CFG.files_dir)
    runner = web.AppRunner(make_web_app(), access_log=None)  # مسیر درخواست شامل توکن دانلود است
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", CFG.port).start()
    app.bot_data["runner"] = runner
    app.bot_data["cleanup"] = asyncio.create_task(cleanup_loop())
    log.info("web server on :%s | base url: %s", CFG.port, CFG.base_url or "(PUBLIC_BASE_URL خالی است!)")


async def post_shutdown(app):
    app.bot_data["cleanup"].cancel()
    await app.bot_data["runner"].cleanup()


def main():
    logging.basicConfig(level=logging.INFO)
    app = (ApplicationBuilder().token(rs.BOT_TOKEN).concurrent_updates(True)
           .post_init(post_init).post_shutdown(post_shutdown).build())
    rs.register(app)  # /genkey /addreader /readers /join /readtest /admins /findcode
    priv = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler(["start", "help"], start, filters=priv))
    app.add_handler(CommandHandler("quota", quota_cmd, filters=priv))
    app.add_handler(CommandHandler("revoke", revoke_cmd, filters=priv))
    app.add_handler(CallbackQueryHandler(on_report, pattern=r"^rep:"))
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND & priv, on_text))
    app.run_polling()


if __name__ == "__main__":
    main()
