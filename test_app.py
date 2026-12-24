"""تست سرتاسری: Reader ساختگی + سرور aiohttp واقعی روی سوکت (بدون تلگرام)."""
import os, tempfile, time, unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

_tmp = tempfile.mkdtemp()
os.environ.update(BOT_TOKEN="1:test", OWNER_ID="1", API_ID="1", API_HASH="x",
                  TOKEN_ENCRYPTION_KEY="A" * 43 + "=", PUBLIC_BASE_URL="http://placeholder")
os.chdir(_tmp)

from aiohttp.test_utils import TestServer, TestClient
import sarfix_app as a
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
        for headers in ({}, {"Range": "bytes=1-"}, {"Range": "bytes=-299999"},
                        {"Range": "bytes=5-6", "If-Range": "Mon, 01 Jan 2001 00:00:00 GMT"}):
            self.assertEqual((await self.get(res, **headers))[0], 410, headers)

    async def test_resume_and_if_range(self):
        res = await run(private=True)
        self.assertEqual((await self.get(res))[0], 200)
        self.assertEqual((await self.get(res, Range="bytes=150000-"))[:2], (206, DATA[150000:]))
        old = {"Range": "bytes=5-6", "If-Range": "Mon, 01 Jan 2001 00:00:00 GMT"}
        self.assertEqual((await self.get(res, **old))[0], 410)  # کل فایل می‌شد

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
