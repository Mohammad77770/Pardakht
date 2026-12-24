"""تست سرتاسری: Reader ساختگی + سرور aiohttp واقعی روی سوکت (بدون تلگرام)."""
import os, tempfile, time, unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

_tmp = tempfile.mkdtemp()
os.environ.update(BOT_TOKEN="1:test", OWNER_ID="1", API_ID="1", API_HASH="x",
                  TOKEN_ENCRYPTION_KEY="A" * 43 + "=", PUBLIC_BASE_URL="http://placeholder")
os.chdir(_tmp)

from aiohttp.test_utils import TestServer, TestClient
from telethon.tl.types import Channel, ChatPhotoEmpty
import sarfix_app as a
import reader_setup_bot as rs
import sarfix_core as core

DATA = os.urandom(300_000)
CHANNEL = NS(broadcast=True, noforwards=False)


class Reader:
    def __init__(self, noforwards=False, name="نمونه.bin", ext=".bin", fail=False):
        self.msg = NS(id=5, photo=None, document=True, noforwards=noforwards,
                      file=NS(size=len(DATA), name=name, ext=ext))
        self.fail = fail

    async def get_messages(self, ent, ids):
        return self.msg

    async def download_media(self, msg, file, progress_callback=None):
        if not os.path.splitext(file)[1]:
            file += msg.file.ext
        with open(file, "wb") as f:
            f.write(DATA[:10] if self.fail else DATA)
        if self.fail:
            raise ConnectionError("cut")
        return file


async def run(uid=1, private=False, ent=CHANNEL, reader=None):
    @asynccontextmanager
    async def cm():
        yield reader or Reader()

    async def resolve(c, info):
        return ent

    info = {"private": private, "chat": "x", "msg_id": 5}
    return await a.process_link(info, uid, a.CFG, a.STORE, cm, resolve)


class E2E(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        a.STORE.db.execute("DELETE FROM quota")
        self.http = TestClient(TestServer(a.make_web_app()))
        await self.http.start_server()

    async def asyncTearDown(self):
        await self.http.close()

    async def get(self, res, method="GET", **headers):
        r = await self.http.request(method, res["url"].replace("http://placeholder", ""), headers=headers)
        return r.status, await r.read(), r.headers

    def used(self, uid):
        day = core.quota_day(time.time(), a.CFG.reset_hour, a.CFG.tz_min)
        return a.CFG.free_daily - a.STORE.remaining(uid, day, a.CFG.free_daily)

    async def test_public_download_and_quota(self):
        res = await run()
        status, body, headers = await self.get(res)
        self.assertEqual((status, body), (200, DATA))
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertEqual(self.used(1), len(DATA))
        self.assertEqual((await self.get(res, Range="bytes=100-199"))[:2], (206, DATA[100:200]))

    async def test_private_limit_cannot_be_bypassed(self):
        res = await run(private=True)
        self.assertEqual((await self.get(res, "HEAD"))[0], 200)
        self.assertEqual((await self.get(res))[0], 200)
        self.assertEqual((await self.get(res))[0], 200)
        other = {"X-Real-IP": "203.0.113.9"}
        for headers in ({}, {"Range": "bytes=1-"}, {"Range": "bytes=-299999"},
                        {"Range": "bytes=5-6", "If-Range": "Mon, 01 Jan 2001 00:00:00 GMT"}):
            self.assertEqual((await self.get(res, **headers, **other))[0], 410, headers)
        self.assertEqual((await self.get(res))[0], 410)

    async def test_android_chrome_gets_two_downloads(self):
        res = await run(private=True)
        for _ in range(2):  # الگوی واقعی لاگ: کامل، سپس ادامه از وسط
            self.assertEqual((await self.get(res))[0], 200)
            self.assertEqual((await self.get(res, Range="bytes=120000-"))[:2], (206, DATA[120000:]))
        self.assertEqual((await self.get(res))[0], 410)

    async def test_continuation_is_bounded(self):
        res = await run(private=True)
        await self.get(res)
        await self.get(res)
        codes = [(await self.get(res, Range="bytes=1-"))[0] for _ in range(3)]
        self.assertEqual(codes, [206, 206, 410])

    async def test_resume_and_if_range(self):
        res = await run(private=True)
        self.assertEqual((await self.get(res))[0], 200)
        self.assertEqual((await self.get(res, Range="bytes=150000-"))[:2], (206, DATA[150000:]))
        old = {"Range": "bytes=5-6", "If-Range": "Mon, 01 Jan 2001 00:00:00 GMT"}
        self.assertEqual((await self.get(res, **old))[0], 200)  # کل فایل = دریافت دوم
        self.assertEqual((await self.get(res))[0], 410)

    async def test_expired_revoked_forged(self):
        res, res2 = await run(), await run()
        a.STORE.db.execute("UPDATE links SET expires_at = 1 WHERE id = ?", (res["link_id"],))
        a.STORE.revoke(res2["link_id"])
        self.assertEqual((await self.get(res))[0], 410)
        self.assertEqual((await self.get(res2))[0], 410)
        rows = a.STORE.expired_links()
        for row in rows:
            a.purge(row)
        self.assertFalse(any(os.path.exists(r["path"]) for r in rows))
        self.assertEqual((await self.get(res))[0], 404)
        self.assertEqual((await self.get({"url": "/d/bad.token"}))[0], 404)

    async def test_refusals(self):
        for kw in (dict(ent=NS(noforwards=False)), dict(ent=NS(broadcast=True, noforwards=True)),
                   dict(reader=Reader(noforwards=True)), dict(uid=2, private=True)):
            with self.assertRaises(a.UserError):
                await run(**kw)
        self.assertEqual(self.used(1) + self.used(2), 0)

    async def test_no_extension_and_failed_download(self):
        res = await run(reader=Reader(name="README", ext=".txt"))
        self.assertEqual((await self.get(res))[1], DATA)
        a.STORE.db.execute("DELETE FROM quota")
        with self.assertRaises(ConnectionError):
            await run(reader=Reader(fail=True))
        self.assertEqual(self.used(1), 0)

    async def test_recover_removes_orphans_only(self):
        res = await run()
        orphan = os.path.join(a.CFG.files_dir, "partial")
        open(orphan, "wb").close()
        a.STORE.reserve(1, "2000-01-01", 5, 10)
        a.STORE.recover(a.CFG.files_dir)
        self.assertFalse(os.path.exists(orphan))
        self.assertEqual(a.STORE.remaining(1, "2000-01-01", 10), 10)
        self.assertEqual((await self.get(res))[0], 200)


def channel(cid, left=False, noforwards=False):
    return Channel(id=cid, title="c", photo=ChatPhotoEmpty(), date=None, broadcast=True,
                   left=left, noforwards=noforwards)


class Member(Reader):
    """Reader ساختگی با فهرست گفت‌وگوها؛ _resolve واقعی روی آن اجرا می‌شود."""
    def __init__(self, *channels, deleted=False, **kw):
        super().__init__(**kw)
        self.channels = channels
        if deleted:
            self.msg = None

    async def iter_dialogs(self):
        for ch in self.channels:
            yield NS(entity=ch)


class PrivateChannel(unittest.IsolatedAsyncioTestCase):
    INFO = core.parse_link("https://t.me/c/5675326155/2")

    def setUp(self):
        a.STORE.db.execute("DELETE FROM quota")

    async def fetch(self, readers, uid=1):
        self.opened = []

        @asynccontextmanager
        async def reader(label):
            self.opened.append(label)
            yield readers[label]

        return await a.process_with_readers(self.INFO, uid, list(readers), a.CFG, a.STORE, reader, rs._resolve)

    def used(self):
        return a.STORE.db.execute("SELECT TOTAL(used_bytes + reserved_bytes) FROM quota").fetchone()[0]

    async def test_member_gets_file_with_two_download_limit_and_quota(self):
        other = Member(channel(1))
        member = Member(channel(5675326155))
        for _ in range(2):  # هر نوبت چرخشی باید Reader عضو را پیدا کند
            res = await self.fetch({"reader1": other, "reader2": member})
            self.assertEqual((res["max"], res["ttl"], res["size"]), (2, a.CFG.private_ttl, len(DATA)))
        self.assertEqual(self.used(), 2 * len(DATA))

    async def test_no_membership_left_or_deleted(self):
        for reader in (Member(channel(1)), Member(channel(5675326155, left=True))):
            with self.assertRaises(rs.NoAccess):
                await self.fetch({"reader1": reader})
        with self.assertRaisesRegex(a.UserError, "پیام پیدا نشد"):
            await self.fetch({"reader1": Member(channel(5675326155), deleted=True)})
        self.assertEqual(self.used(), 0)

    async def test_protected_refused(self):
        for reader in (Member(channel(5675326155, noforwards=True)),
                       Member(channel(5675326155), noforwards=True)):
            with self.assertRaisesRegex(a.UserError, "محافظت"):
                await self.fetch({"reader1": reader})
        self.assertEqual(self.used(), 0)

    async def test_public_link_cannot_reach_private_channel(self):
        class C:
            async def get_entity(self, name):
                return channel(9)  # بدون username

        with self.assertRaises(rs.NoAccess):
            await rs._resolve(C(), core.parse_link("https://t.me/name/1"))

    async def test_other_users_never_reach_reader(self):
        with self.assertRaises(a.UserError):
            await self.fetch({"reader1": Member(channel(5675326155))}, uid=2)
        self.assertEqual(self.opened, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
