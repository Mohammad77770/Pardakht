# -*- coding: utf-8 -*-
"""SARFIX — موتور دانلود: صف ماندگار، اجرا با Timeout و تلاش دوباره، لغو، وضعیت، ادامه پس از Restart،
لینک مستقیم، و صفحه‌های کاربر و مدیر. جدول jobs صف و هم‌زمان گزارش دسترسی است.
هر دکمه مالکیت یا مجوز را دوباره در سرور بررسی می‌کند."""
import os, time, shutil, asyncio, logging
from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Markup
from telegram.error import TelegramError
from telethon.errors import (FloodWaitError, ChannelPrivateError, ServerError, UsernameNotOccupiedError,
                             UsernameInvalidError)

import reader_setup_bot as rs
import sarfix_bots as b
import sarfix_core as core

log = logging.getLogger("sarfix.downloads")
PAGE = 8
MINUTE = 60          # در تست‌ها کوچک می‌شود
BACKOFF = 5          # ثانیه؛ هر تلاش دو برابر
MAX_FLOOD_WAIT = 60
TRANSIENT = (ConnectionError, TimeoutError, asyncio.TimeoutError, OSError, ServerError)
ICONS = {"done": "✅", "failed": "⛔", "cancelled": "✖️", "running": "⏳", "interrupted": "⚠️"}
NAMES = {"done": "انجام شد", "failed": "ناموفق", "cancelled": "لغو شد", "interrupted": "قطع شد"}


def state(job):
    if job["status"] != "running":
        return NAMES[job["status"]]
    return "در حال دریافت" if job["phase"] == "processing" else "در صف"


def source(job):
    if not job["chat"]:
        return "—"
    return f"t.me/{'c/' if job['private'] else ''}{job['chat']}/{job['msg_id']}"


def info_of(job):
    return {"private": bool(job["private"]), "chat": int(job["chat"]) if job["private"] else job["chat"],
            "msg_id": job["msg_id"]}


def status_buttons(job_id):
    return Markup([[Btn("✖️ لغو", callback_data=f"cancel:{job_id}"),
                    Btn("🔄 وضعیت", callback_data=f"dl:j:{job_id}")]])


async def say(job_id, text, buttons=None):
    """پیام وضعیت همان کار را ویرایش می‌کند؛ خطای تلگرام کار را متوقف نمی‌کند."""
    job = b.STORE.job(job_id)
    application = b.CHILDREN.get(job["bot_id"])
    if application and job["status_msg"]:
        try:
            await application.bot.edit_message_text(text, chat_id=job["user_id"], message_id=job["status_msg"],
                                                    reply_markup=buttons, disable_web_page_preview=True)
        except TelegramError:
            pass


def new_link(link_id):
    token, token_hash = core.make_token(b.CFG.secret)
    b.STORE.set_link_token(link_id, token_hash)
    return f"{b.CFG.base_url}/d/{token}"


def ready_text(row, url):
    left = max(int(row["expires_at"] - time.time()), 60)
    limit = f"\n🔁 حداکثر {row['max_downloads']} بار دانلود" if row["max_downloads"] else ""
    return (f"✅ آماده شد: {row['filename']}\nحجم: {core.human_bytes(row['size'])}\n"
            f"⏳ اعتبار لینک: {b.app_core.ttl_text(left)}{limit}\n\n{url}")


def error_text(e):
    if isinstance(e, core.UserError):
        return str(e)
    if isinstance(e, FloodWaitError):
        return f"تلگرام ربات را موقتاً کند کرده؛ حدود {e.seconds} ثانیه بعد دوباره بفرست."
    if isinstance(e, (UsernameNotOccupiedError, UsernameInvalidError)):
        return "کانال پیدا نشد (اسم کانال اشتباه است)."
    if isinstance(e, (rs.NoAccess, ChannelPrivateError)):
        return "Reader به این کانال دسترسی ندارد (عضو نیست، خارج یا حذف شده است)."
    if isinstance(e, (TimeoutError, asyncio.TimeoutError)):
        return "دریافت فایل بیش از مهلت طول کشید."
    return "خطای داخلی؛ دوباره امتحان کن. اگر تکرار شد به پشتیبانی بگو."


# ---------------- صف و اجرا ----------------
async def enqueue(bot, bot_id, uid, info):
    """همه‌ی بررسی‌ها و ثبت کار بدون await انجام می‌شوند تا دو درخواست هم‌زمان از سقف رد نشوند."""
    store = b.STORE
    active = store.active_jobs(bot_id, uid)
    if active >= store.concurrency(bot_id, uid):
        raise core.UserError("به سقف دانلود هم‌زمان رسیده‌ای؛ صبر کن یکی تمام شود.")
    if store.active_jobs() >= int(store.setting("max_queue_jobs")):
        raise core.UserError("سرور شلوغ است؛ چند دقیقه بعد دوباره بفرست.")
    if store.live_links(bot_id, uid) + active >= int(store.setting("max_active_links")):
        raise core.UserError("تعداد لینک‌های فعالت زیاد است؛ از «دانلودهای من» یکی را حذف کن.")
    if not rs.load() or not rs.fernet:
        raise core.UserError("سرویس هنوز آماده نیست (Reader ثبت نشده).")
    job = store.new_job(bot_id, uid, core.quota_day(time.time(), b.CFG.reset_hour, b.CFG.tz_min))
    store.set_job(job, chat=str(info["chat"]), msg_id=info["msg_id"], private=int(info["private"]), phase="queued")
    try:
        # protect_content: لینک از ربات فرزند فوروارد نشود
        message = await bot.send_message(uid, "🔎 در صف پردازش...", reply_markup=status_buttons(job),
                                         protect_content=bool(bot_id))
    except TelegramError:
        store.finish_job(job, "failed", error="ارسال پیام ممکن نشد")
        return job
    store.set_job(job, status_msg=message.message_id)
    if store.job(job)["status"] == "running":
        spawn(job)
    return job


def spawn(job_id):
    job = b.STORE.job(job_id)
    task = asyncio.create_task(execute(job_id))
    b.RUNNING[job_id] = (job["bot_id"], job["user_id"], task)
    task.add_done_callback(lambda _: b.RUNNING.pop(job_id, None))


async def execute(job_id):
    store = b.STORE
    try:
        while True:
            job = store.job(job_id)
            if job["status"] != "running":
                return
            if job["link_id"]:  # پیش از قطع شدن آماده شده بود: بدون دانلود و کسر دوباره
                row = store.live_link(job["link_id"])
                if not row:
                    raise core.UserError("لینک این دانلود دیگر معتبر نیست.")
                return await finish_ok(job_id, row, new_link(row["id"]))
            try:
                return await attempt(job)
            except Exception as e:
                tries = store.job(job_id)["attempts"]
                wait = BACKOFF * 2 ** (tries - 1)
                if isinstance(e, FloodWaitError) and e.seconds <= MAX_FLOOD_WAIT:
                    wait = e.seconds
                elif not isinstance(e, TRANSIENT):
                    raise
                if tries > int(store.setting("retry_count")) or store.job(job_id)["link_id"]:
                    raise
                log.warning("job %s attempt %s failed: %s", job_id, tries, type(e).__name__)
                store.set_job(job_id, phase="queued")
                await say(job_id, "⏳ خطای موقت؛ دوباره تلاش می‌شود...", status_buttons(job_id))
                await asyncio.sleep(wait)
    except asyncio.CancelledError:
        raise  # وضعیت را cancel() ثبت کرده؛ در خاموش‌شدن سرویس، کار در صف می‌ماند
    except Exception as e:
        if not isinstance(e, (core.UserError, rs.NoAccess, ChannelPrivateError, UsernameNotOccupiedError,
                              UsernameInvalidError)):
            log.error("download job %s failed: %s", job_id, type(e).__name__, exc_info=True)
        text = error_text(e)
        store.finish_job(job_id, "failed", error=text)
        await say(job_id, f"❌ {text}", Markup([[Btn("🔁 تلاش دوباره", callback_data=f"dl:retry:{job_id}")]]))


async def attempt(job):
    store, job_id, bot_id, uid = b.STORE, job["id"], job["bot_id"], job["user_id"]
    last = {"t": 0.0}

    async def progress(done, total):
        if time.time() - last["t"] < 4:
            return
        last["t"] = time.time()
        store.set_job(job_id, received=done, total=total)
        pct = int(done * 100 / total) if total else 0
        await say(job_id, f"⬇️ در حال دریافت... {pct}% ({core.human_bytes(done)} از {core.human_bytes(total)})",
                  status_buttons(job_id))

    priority = 0 if store.active_subs(bot_id, uid) else 1
    async with b.app_core.SEM.slot(priority):
        if store.is_blocked(bot_id, uid):  # ممکن است در زمان انتظار مسدود شده باشد
            raise core.UserError("دسترسی تو مسدود شده است.")
        store.set_job(job_id, phase="processing", started_at=int(time.time()), attempts=job["attempts"] + 1)
        res = await asyncio.wait_for(
            b.app_core.process_with_readers(info_of(job), uid, list(rs.load()), b.CFG, store, rs.reader, rs._resolve,
                                            progress, bot_id=bot_id, job_id=job_id),
            int(store.setting("download_timeout_minutes")) * MINUTE)
    await finish_ok(job_id, store.live_link(res["link_id"]), res["url"])


async def finish_ok(job_id, row, url):
    b.STORE.finish_job(job_id, "done", row["size"], row["filename"])
    await say(job_id, ready_text(row, url), Markup([
        [Btn("📂 جزئیات", callback_data=f"dl:j:{job_id}"),
         Btn("🚩 گزارش محتوا", callback_data=f"rep:{row['id']}")]]))


async def cancel(job_id):
    """True اگر کار فعال بود. سهمیه‌ی رزروشده هنگام توقف کار آزاد می‌شود."""
    job = b.STORE.job(job_id)
    if not job or job["status"] != "running" or job["link_id"]:
        return False
    b.STORE.finish_job(job_id, "cancelled")
    entry = b.RUNNING.get(job_id)
    if entry:
        entry[2].cancel()
    await say(job_id, "✖️ دانلود لغو شد.")
    return True


async def resume():
    """پس از Restart: کارهای ناتمام دوباره در صف می‌روند (دانلود از تلگرام از ابتدا)."""
    store = b.STORE
    for job in store.q("SELECT * FROM jobs WHERE status = 'running' ORDER BY id"):
        job_id, bot_id, uid = job["id"], job["bot_id"], job["user_id"]
        application = b.CHILDREN.get(bot_id)
        staff = bot_id == 0 and b.is_staff(uid)
        if job_id in b.RUNNING:
            continue
        if not application or store.is_blocked(bot_id, uid) or not (staff or b.is_open(uid)):
            store.finish_job(job_id, "interrupted", error="پس از راه‌اندازی دوباره ادامه پیدا نکرد")
            continue
        if not job["link_id"] and job["attempts"] > int(store.setting("retry_count")):
            store.finish_job(job_id, "failed", error="پس از چند تلاش ناتمام ماند")
            continue
        try:
            message = await application.bot.send_message(
                uid, "🔁 سرویس دوباره راه افتاد؛ دانلودت ادامه پیدا می‌کند...",
                reply_markup=status_buttons(job_id), protect_content=bool(bot_id))
            store.set_job(job_id, status_msg=message.message_id)
        except TelegramError:
            pass
        spawn(job_id)


async def shutdown():
    """کارها متوقف می‌شوند ولی در دیتابیس running می‌مانند تا پس از راه‌اندازی ادامه پیدا کنند."""
    tasks = [entry[2] for entry in b.RUNNING.values()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


# ---------------- صفحه‌های کاربر ----------------
def job_line(job):
    size = f" · {core.human_bytes(job['bytes'])}" if job["bytes"] else ""
    return f"{ICONS[job['status']]} #{job['id']} {job['filename'] or source(job)}{size}"


def pager(prefix, page, total):
    nav = []
    if page > 0:
        nav.append(Btn("◀️ جدیدتر", callback_data=f"{prefix}:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(Btn("قدیمی‌تر ▶️", callback_data=f"{prefix}:{page + 1}"))
    return [nav] if nav else []


def list_view(bot_id, uid, page=0):
    rows, total = b.STORE.jobs_page("bot_id = ? AND user_id = ?", (bot_id, uid), page, PAGE)
    if not total:
        return "هنوز دانلودی نداری.", []
    buttons = [[Btn(job_line(j)[:60], callback_data=f"dl:j:{j['id']}")] for j in rows]
    return f"📂 دانلودهای من: {total}", buttons + pager("dl:list", page, total)


def job_lines(job):
    lines = [f"{ICONS[job['status']]} دانلود #{job['id']}: {state(job)}", f"منبع: {source(job)}"]
    if job["filename"]:
        lines.append(f"فایل: {job['filename']} · {core.human_bytes(job['bytes'])}")
    if job["status"] == "running" and job["received"] and job["total"]:
        lines.append(f"پیشرفت: {job['received'] * 100 // job['total']}% "
                     f"({core.human_bytes(job['received'])} از {core.human_bytes(job['total'])})")
    stamp = lambda t: time.strftime("%m-%d %H:%M", time.gmtime(t)) + " UTC"
    lines.append(f"ثبت: {stamp(job['created_at'])}")
    if job["finished_at"]:
        lines.append(f"پایان: {stamp(job['finished_at'])}")
    if job["error"]:
        lines.append(f"علت: {job['error']}")
    return lines


def can_retry(job):
    return bool(job["chat"]) and job["status"] in ("failed", "cancelled", "interrupted")


def job_view(job):
    jid, lines, buttons = job["id"], job_lines(job), []
    if job["status"] == "running":
        buttons.append([Btn("✖️ لغو", callback_data=f"cancel:{jid}"), Btn("🔄 تازه‌سازی", callback_data=f"dl:j:{jid}")])
    elif can_retry(job):
        buttons.append([Btn("🔁 تلاش دوباره", callback_data=f"dl:retry:{jid}")])
    elif job["link_id"]:
        row = b.STORE.live_link(job["link_id"])
        if row:
            used = f" از {row['max_downloads']}" if row["max_downloads"] else ""
            lines.append(f"لینک فعال تا {b.app_core.ttl_text(max(int(row['expires_at'] - time.time()), 60))} دیگر · "
                         f"دریافت‌ها: {row['downloads']}{used}")
            buttons.append([Btn("🔗 لینک تازه", callback_data=f"dl:link:{jid}"),
                            Btn("🗑 حذف لینک", callback_data=f"dl:del:{jid}")])
        else:
            lines.append("لینک دیگر فعال نیست.")
    buttons.append([Btn("↩️ دانلودهای من", callback_data="dl:list:0")])
    return "\n".join(lines), buttons


@b.handler
async def history_cmd(update, ctx):
    from sarfix_users import show
    await show(update, *list_view(b.tenant(ctx), update.effective_user.id))


@b.handler
async def on_download(update, ctx):
    from sarfix_users import show
    q = update.callback_query
    _, action, arg = q.data.split(":")
    bot_id, uid = b.tenant(ctx), update.effective_user.id
    if action == "list":
        return await show(update, *list_view(bot_id, uid, max(0, int(arg))))
    job = b.STORE.job(int(arg))
    if not job or (job["bot_id"], job["user_id"]) != (bot_id, uid):
        return await q.answer("دانلود پیدا نشد.", show_alert=True)
    if action == "retry":
        if not can_retry(job):
            return await q.answer("این دانلود قابل تکرار نیست.", show_alert=True)
        await q.answer()
        return await enqueue(ctx.bot, bot_id, uid, info_of(job))
    if action == "j":
        return await show(update, *job_view(job))
    row = job["link_id"] and b.STORE.live_link(job["link_id"])
    if not row:
        return await q.answer("لینک دیگر فعال نیست.", show_alert=True)
    if action == "link":
        if job["private"] and not (bot_id == 0 and uid == rs.OWNER_ID) \
                and not b.STORE.is_granted(int(job["chat"]), bot_id):
            return await q.answer("مجوز این کانال برداشته شده است.", show_alert=True)
        text = ready_text(row, new_link(row["id"])) + "\n\n(آدرس قبلی دیگر کار نمی‌کند.)"
        return await show(update, text, [[Btn("↩️ بازگشت", callback_data=f"dl:j:{job['id']}")]])
    if action == "del":
        return await show(update, f"لینک و فایل «{row['filename']}» حذف شود؟ مصرف سهمیه برنمی‌گردد.",
                          [[Btn("بله، حذف شود", callback_data=f"dl:delok:{job['id']}")],
                           [Btn("انصراف", callback_data=f"dl:j:{job['id']}")]])
    if action == "delok":
        b.STORE.revoke(row["id"])
        b.app_core.purge(row)
        return await show(update, *job_view(job))
    await q.answer()


# ---------------- صفحه‌های مدیر (ربات مادر) ----------------
FILTERS = {"active": ("فعال", "status = 'running'"), "done": ("موفق", "status = 'done'"),
           "failed": ("ناموفق", "status IN ('failed','interrupted')"), "cancelled": ("لغو", "status = 'cancelled'")}
BACK = [Btn("↩️ بازگشت", callback_data="adm:home")]


def admin_list(kind, page):
    rows, total = b.STORE.jobs_page(FILTERS[kind][1], (), page, PAGE)
    buttons = [[Btn(("• " if k == kind else "") + title, callback_data=f"adm:dl:{k}:0")
                for k, (title, _) in FILTERS.items()]]
    buttons += [[Btn(job_line(j)[:60], callback_data=f"adm:dj:{j['id']}")] for j in rows]
    buttons += pager(f"adm:dl:{kind}", page, total)
    buttons += [[Btn("💾 صف و فضا", callback_data="adm:disk")], BACK]
    return f"📥 دانلودها ({FILTERS[kind][0]}): {total}", buttons


def admin_job(job_id):
    job = b.STORE.job(job_id)
    if not job:
        raise core.UserError("دانلود پیدا نشد.")
    lines = job_lines(job) + [f"کاربر: {job['user_id']} · ربات {job['bot_id']} · تلاش: {job['attempts']}"]
    if job["link_id"]:
        lines.append(f"لینک #{job['link_id']} (ابطال: /revoke {job['link_id']})")
    buttons = []
    if job["status"] == "running":
        buttons.append([Btn("✖️ لغو", callback_data=f"adm:dc:{job_id}"),
                        Btn("🔄 تازه‌سازی", callback_data=f"adm:dj:{job_id}")])
    elif can_retry(job):
        buttons.append([Btn("🔁 تلاش دوباره برای کاربر", callback_data=f"adm:dr:{job_id}")])
    buttons.append([Btn("↩️ دانلودها", callback_data="adm:dl:active:0")])
    return "\n".join(lines), buttons


def disk_view(note=""):
    usage = shutil.disk_usage(b.CFG.files_dir)
    files = [e.stat().st_size for e in os.scandir(b.CFG.files_dir) if e.is_file()]
    queued = b.STORE.one("SELECT COUNT(*) c FROM jobs WHERE status = 'running' AND phase = 'queued'")["c"]
    text = (f"{note}فضای آزاد: {core.human_bytes(usage.free)} از {core.human_bytes(usage.total)}\n"
            f"فایل‌های دانلود: {len(files)} · {core.human_bytes(sum(files))}\n"
            f"در صف: {queued} · در حال دریافت: {b.STORE.active_jobs() - queued}")
    return text, [[Btn("🧹 پاکسازی اکنون", callback_data="adm:clean")],
                  [Btn("↩️ دانلودها", callback_data="adm:dl:active:0")]]


def env_readers():
    return {p.split("=", 1)[0].strip() for p in os.environ.get("READER_BLOBS", "").split(",") if "=" in p}


def readers_view(note=""):
    stamp = lambda t: time.strftime("%m-%d %H:%M", time.gmtime(t)) if t else "—"
    lines, buttons = [note + "🧩 Readerها (زمان‌ها UTC)"], []
    for label in rs.load():
        row = b.STORE.reader_state(label)
        off = bool(row and row["disabled"])
        line = f"{'⛔' if off else '✅'} {label}: {'غیرفعال' if off else 'فعال'}"
        if row:
            line += f"\nآخرین استفاده {stamp(row['last_used'])} · آخرین موفقیت {stamp(row['last_ok'])}"
            if row["last_error"]:
                line += f"\nآخرین خطا {row['last_error']} ({stamp(row['error_at'])})"
        lines.append(line)
        buttons.append([Btn(f"🔌 آزمایش {label}", callback_data=f"adm:rdc:{label}"),
                        Btn("فعال کردن" if off else "غیرفعال کردن", callback_data=f"adm:rdt:{label}:{int(not off)}"),
                        Btn("🗑 حذف", callback_data=f"adm:rdd:{label}")])
    if not buttons:
        lines.append("Readerی ثبت نشده.")
    lines.append("افزودن: /addreader")
    return "\n".join(lines), buttons + [BACK]


ADMIN_ACTIONS = {"dl", "dj", "dc", "dr", "disk", "clean", "rd", "rdc", "rdt", "rdd", "rddok"}


async def admin_action(actor, action, args):
    """مجوز پیش‌تر در sarfix_users.on_admin بررسی شده است. خروجی: (متن، دکمه‌ها)."""
    store = b.STORE
    if action == "dl":
        return admin_list(args[0], max(0, int(args[1])))
    if action == "dj":
        return admin_job(int(args[0]))
    if action == "dc":
        if await cancel(int(args[0])):
            store.audit(actor, "job_cancel", args[0])
        return admin_job(int(args[0]))
    if action == "dr":
        job = store.job(int(args[0]))
        application = job and b.CHILDREN.get(job["bot_id"])
        if not job or not can_retry(job) or not application:
            raise core.UserError("این دانلود الان قابل تکرار نیست.")
        new = await enqueue(application.bot, job["bot_id"], job["user_id"], info_of(job))
        store.audit(actor, "job_retry", f"{job['id']} -> {new}")
        return admin_job(new)
    if action == "disk":
        return disk_view()
    if action == "clean":
        links, orphans = b.app_core.sweep()
        store.audit(actor, "cleanup", f"links={links} files={orphans}")
        return disk_view(f"🧹 حذف شد: {links} لینک منقضی یا باطل، {orphans} فایل بی‌صاحب\n\n")
    if action == "rd":
        return readers_view()
    label = args[0]
    if label not in rs.load():
        return readers_view("Reader پیدا نشد.\n\n")
    if action == "rdc":
        try:
            async def check():
                async with rs.reader(label) as c:
                    await c.get_me()
            await asyncio.wait_for(check(), 30)
        except Exception as e:  # فقط نوع خطا
            store.reader_failed(label, type(e).__name__)
            return readers_view(f"❌ {label}: {type(e).__name__}\n\n")
        store.reader_ok(label)
        return readers_view(f"✅ {label} وصل است.\n\n")
    if action == "rdt":
        store.set_reader_disabled(label, args[1] == "1")
        store.audit(actor, "reader_disabled", f"{label}={args[1]}")
        return readers_view()
    if label in env_readers():
        return readers_view(f"{label} از متغیر READER_BLOBS می‌آید؛ از همان‌جا حذفش کن یا غیرفعالش کن.\n\n")
    if action == "rdd":
        return (f"{label} و نشست ذخیره‌شده‌اش حذف شود؟ برگشت ندارد (باید دوباره /addreader بزنی).",
                [[Btn("بله، حذف شود", callback_data=f"adm:rddok:{label}")], [Btn("انصراف", callback_data="adm:rd")]])
    readers = rs.load()
    del readers[label]
    rs.save(readers)
    store.forget_reader(label)
    store.audit(actor, "reader_removed", label)
    return readers_view(f"{label} حذف شد.\n\n")
