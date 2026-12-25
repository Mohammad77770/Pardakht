# -*- coding: utf-8 -*-
"""SARFIX v0 — ربات مادر: لینک پیام تلگرام ← فایل با Reader ← لینک مستقیم موقت.
اجرا: python sarfix_app.py   (جایگزین reader_setup_bot.py؛ دستورهای مالک آن را هم دارد)
هندلرهای ربات (مادر و فرزند) در sarfix_bots.py و قواعد داده در sarfix_platform.py است.
متغیرهای لازم: BOT_TOKEN OWNER_ID API_ID API_HASH TOKEN_ENCRYPTION_KEY PUBLIC_BASE_URL
اختیاری: OPEN_TO_PUBLIC=1  ALLOWED_IDS=1,2  FREE_DAILY_BYTES  MAX_FILE_BYTES  PUBLIC_TTL_HOURS ..."""
import os, re, sys, time, asyncio, logging, secrets, shutil, hashlib, hmac, heapq, itertools
from contextlib import asynccontextmanager
from urllib.parse import quote
from aiohttp import web
from telethon.errors import ChannelPrivateError, FloodWaitError

import reader_setup_bot as rs
import sarfix_core as core
import sarfix_platform as platform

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
STORE = platform.Platform(os.path.join(CFG.data, "sarfix.db"))


class Gate:
    """سقف دانلود هم‌زمان کل سرویس؛ مقدار هر بار خوانده می‌شود تا تغییر از پنل بدون ری‌استارت اثر کند.
    صف اولویت‌دار است: عدد کوچک‌تر زودتر، و در اولویت برابر به ترتیب ورود."""

    def __init__(self, limit):
        self.limit, self.active, self._cond = limit, 0, asyncio.Condition()
        self._waiting, self._seq = [], itertools.count()

    async def acquire(self, priority=1):
        key = (priority, next(self._seq))
        async with self._cond:
            heapq.heappush(self._waiting, key)
            try:
                await self._cond.wait_for(lambda: self._waiting[0] == key and self.active < self.limit())
                self.active += 1
            finally:  # لغو در صف هم باید نوبت را آزاد کند
                self._waiting.remove(key)
                heapq.heapify(self._waiting)
                self._cond.notify_all()

    async def release(self):
        self.active -= 1  # پیش از await تا لغو هم‌زمان، ظرفیت را گم نکند
        async with self._cond:
            self._cond.notify_all()

    @asynccontextmanager
    async def slot(self, priority=1):
        await self.acquire(priority)
        try:
            yield
        finally:
            await self.release()

    async def __aenter__(self):
        await self.acquire()

    async def __aexit__(self, *exc):
        await self.release()


SEM = Gate(lambda: STORE.limit("max_concurrent", CFG))
_rr = {"i": 0}
INFLIGHT = {}  # مسیر فایل در حال دریافت -> حجم اعلام‌شده

REASON_TEXT = {
    "protected": "🔒 این کانال/پیام «محافظت‌شده» است و طبق قوانین سرویس دانلودش ممکن نیست. "
                 "(صاحب کانال می‌تواند موقتاً Restrict Saving Content را خاموش کند.)",
    "private_not_authorized": "🔐 این کانال خصوصی است و هنوز تأیید نشده. فعلاً فقط کانال‌های تأییدشده پشتیبانی می‌شوند.",
}


UserError = core.UserError


def safe_name(name):
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", name or "file").strip(". ") or "file"
    return name[:120]


def pick_label(labels):
    _rr["i"] = (_rr["i"] + 1) % len(labels)
    return labels[_rr["i"]]


async def process_link(info, uid, cfg, store, reader_cm, resolve, progress=None, bot_id=0, job_id=None):
    """منطق اصلی؛ همه‌ی وابستگی‌ها تزریق می‌شوند تا قابل تست باشد."""
    # مالک فقط در ربات مادر دسترسی ویژه دارد (دارنده‌ی توکن ربات فرزند چت‌های آن را کنترل می‌کند)
    is_owner = bot_id == 0 and uid == rs.OWNER_ID
    granted = info["private"] and store.is_granted(info["chat"], bot_id)
    if info["private"] and not (is_owner or granted):  # پیش از هر تماس Reader؛ وجود پیام هم لو نمی‌رود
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
                                        requester_id=uid, owner_id=rs.OWNER_ID if is_owner else None,
                                        granted=granted)
        if not ok:
            raise UserError(REASON_TEXT[reason])
        size = msg.file.size or cfg.unknown_size
        if size > max(store.limit("max_file_mb", cfg), store.free_limits(cfg)[1], max((x["max_file_bytes"] or 0 for x in store.active_subs(bot_id, uid)), default=0)):
            raise UserError(f"حجم فایل ({core.human_bytes(size)}) بیشتر از سقف مجاز است.")
        # حجمی که دانلودهای در جریان هنوز ننوشته‌اند هم کنار گذاشته می‌شود
        pending = sum(max(n - (os.path.getsize(p) if os.path.exists(p) else 0), 0) for p, n in INFLIGHT.items())
        if size * 1.1 > shutil.disk_usage(cfg.files_dir).free - pending:
            raise UserError("فضای سرور فعلاً کافی نیست؛ کمی بعد دوباره امتحان کن.")
        usage = store.begin_usage(bot_id, uid, size, cfg, job_id)
        name = safe_name(msg.file.name or f"file_{msg.id}{msg.file.ext or ''}")
        path = os.path.join(cfg.files_dir, f"{secrets.token_hex(8)}_{name}")
        key = path
        INFLIGHT[key] = size
        try:
            # تلتون ممکن است پسوند به نام اضافه کند؛ مسیر واقعی را برمی‌گرداند
            path = await c.download_media(msg, file=path, progress_callback=progress) or path
            actual = os.path.getsize(path)
            # مجوز ممکن است در حین دریافت لغو شده باشد
            if info["private"] and not (is_owner or store.is_granted(info["chat"], bot_id)):
                raise UserError(REASON_TEXT["private_not_authorized"])
        except BaseException:
            INFLIGHT.pop(key, None)
            usage.release()
            if os.path.exists(path):
                os.remove(path)
            raise
        usage.commit(actual)
    try:
        token, th = core.make_token(cfg.secret)
        private = info["private"]
        ttl = store.limit("private_ttl_minutes" if private else "public_ttl_hours", cfg)
        maxd = store.limit("private_max_downloads", cfg) if private else None
        lid = store.add_link(th, uid, path, name, actual, "private_source" if private else "public_source", ttl, maxd,
                             bot_id=bot_id, chat_id=info["chat"] if private else None)
        if job_id:  # از این به بعد اجرای دوباره‌ی همین کار، دوباره دانلود و کسر نمی‌کند
            store.set_job(job_id, link_id=lid)
    finally:
        INFLIGHT.pop(key, None)
    return {"url": f"{cfg.base_url}/d/{token}", "link_id": lid, "size": actual, "ttl": ttl, "max": maxd, "name": name}


async def process_with_readers(info, uid, labels, cfg, store, reader, resolve, progress=None, **tenant):
    """Readerهای فعال یکی‌یکی امتحان می‌شوند تا آن‌که عضو و سالم است پیدا شود."""
    labels = [x for x in labels if not store.reader_disabled(x)]
    if not labels:
        raise UserError("Reader فعالی نیست؛ به پشتیبانی بگو.")
    first = labels.index(pick_label(labels))
    order = labels[first:] + labels[:first]
    for i, label in enumerate(order):
        @asynccontextmanager
        async def cm(label=label):
            store.reader_used(label)
            async with reader(label) as c:
                yield c

        try:
            res = await process_link(info, uid, cfg, store, cm, resolve, progress, **tenant)
            store.reader_ok(label)
            return res
        except (rs.NoAccess, ChannelPrivateError):  # مشکل عضویت است، نه خرابی Reader
            if i == len(order) - 1:
                raise
        except (RuntimeError, FloodWaitError, ConnectionError, KeyError) as e:
            store.reader_failed(label, type(e).__name__)
            if i == len(order) - 1:
                raise


def ttl_text(ttl):
    return f"{ttl // 3600} ساعت" if ttl >= 3600 else f"{ttl // 60} دقیقه"


def purge(row):
    try:
        os.remove(row["path"])
    except FileNotFoundError:
        pass
    STORE.mark_deleted(row["id"])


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


def sweep():
    """لینک‌های منقضی و باطل و فایل‌های بی‌صاحب حذف می‌شوند. خروجی: (تعداد لینک، تعداد فایل بی‌صاحب)."""
    expired = STORE.expired_links()
    for row in expired:
        purge(row)
    keep = {os.path.abspath(r["path"]) for r in STORE.q("SELECT path FROM links WHERE deleted = 0")}
    busy = [os.path.abspath(p) for p in INFLIGHT]
    orphans = 0
    for entry in os.scandir(CFG.files_dir):
        path = os.path.abspath(entry.path)
        if entry.is_file() and path not in keep and not any(path.startswith(p) for p in busy):
            os.remove(path)
            orphans += 1
    return len(expired), orphans


async def cleanup_loop():
    while True:
        try:
            sweep()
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


def main():
    sys.modules["sarfix_app"] = sys.modules[__name__]  # تا sarfix_bots همین نمونه (STORE و SEM) را ببیند
    import sarfix_bots
    sarfix_bots.run()


if __name__ == "__main__":
    main()
