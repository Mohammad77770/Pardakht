import sys, os, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import sarfix_core as c

SECRET = b"k" * 32
GB = 1024 ** 3


class T(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(c.parse_link("https://t.me/mychannel/123"), {"private": False, "chat": "mychannel", "msg_id": 123})
        self.assertEqual(c.parse_link("t.me/c/5675326155/2")["chat"], 5675326155)
        self.assertEqual(c.parse_link("https://t.me/c/123/6/45?single")["msg_id"], 45)
        self.assertIsNone(c.parse_link("hello"))
        self.assertEqual(c.parse_invite("https://t.me/+AbC_d-9"), "AbC_d-9")

    def test_token(self):
        tok, h = c.make_token(SECRET)
        self.assertEqual(c.token_hash_if_valid(tok, SECRET), h)
        self.assertIsNone(c.token_hash_if_valid(tok[:-1] + ("0" if tok[-1] != "0" else "1"), SECRET))
        self.assertIsNone(c.token_hash_if_valid(tok, b"x" * 32))
        self.assertIsNone(c.token_hash_if_valid("abc", SECRET))

    def test_policy(self):
        d = lambda **k: c.decide_access(**{**dict(is_private=False, protected=False, requester_id=5, owner_id=1, granted=False), **k})
        self.assertEqual(d(), (True, "public"))
        self.assertEqual(d(protected=True), (False, "protected"))
        self.assertEqual(d(is_private=True), (False, "private_not_authorized"))
        self.assertEqual(d(is_private=True, requester_id=1), (True, "owner"))
        self.assertEqual(d(is_private=True, granted=True), (True, "grant"))
        self.assertEqual(d(is_private=True, requester_id=1, protected=True), (False, "protected"))

    def test_quota_day(self):
        t = time.mktime((2026, 12, 25, 12, 0, 0, 0, 0, 0)) - time.timezone  # 12:00 UTC
        self.assertEqual(c.quota_day(t, 0, 210), "2026-12-25")
        t2 = t - 12 * 3600 - 3 * 3600  # 21:00 UTC روز قبل = 00:30 تهران
        self.assertEqual(c.quota_day(t2 + 24 * 3600 - 0, 0, 210)[:7], "2026-12")
        # قبل از ساعت بازنشانی ۶ صبح هنوز روز قبل است
        local_5am = t - 12 * 3600 + (5 * 3600 - 210 * 60) + 0  # ساعت ۵ صبح تهران همان روز
        self.assertEqual(c.quota_day(local_5am, 6, 210), "2026-12-24")
        self.assertGreater(c.seconds_to_reset(t, 0, 210), 0)
        self.assertLessEqual(c.seconds_to_reset(t, 0, 210), 86400)

    def test_quota_flow(self):
        s = c.Store()
        u, d = 7, "2026-12-25"
        self.assertTrue(s.reserve(u, d, 600 * 1024 ** 2, GB))
        self.assertFalse(s.reserve(u, d, 600 * 1024 ** 2, GB))            # دو دانلود هم‌زمان بیش از سقف
        s.commit(u, d, 600 * 1024 ** 2, 100 * 1024 ** 2)                  # مصرف واقعی کمتر
        self.assertEqual(s.remaining(u, d, GB), GB - 100 * 1024 ** 2)
        self.assertTrue(s.reserve(u, d, 900 * 1024 ** 2, GB))
        s.release(u, d, 900 * 1024 ** 2)                                  # دانلود ناموفق: هیچ کسر نمی‌شود
        self.assertEqual(s.remaining(u, d, GB), GB - 100 * 1024 ** 2)
        self.assertTrue(s.reserve(u, "2026-12-26", GB, GB))               # روز بعد تمدید
        self.assertTrue(s.reserve(8, d, GB, GB))                          # کاربر دیگر مستقل است
        self.assertFalse(s.reserve(u, d, GB, GB))                         # فراتر از باقی‌مانده

    def test_links(self):
        s = c.Store()
        now = 1_000_000
        tok, h = c.make_token(SECRET)
        lid = s.add_link(h, 1, "/x/f", "f.bin", 10, "private_source", 3600, 2, now=now)
        r, e = s.claim_download(h, True, now=now + 10); self.assertEqual(e, None)
        r, e = s.claim_download(h, False, now=now + 11); self.assertEqual(e, None)   # ادامه‌ی Range شمرده نمی‌شود
        r, e = s.claim_download(h, True, now=now + 12); self.assertEqual(e, None)
        r, e = s.claim_download(h, True, now=now + 13); self.assertEqual(e, "limit")  # سقف ۲ بار
        r, e = s.claim_download(h, False, now=now + 4000); self.assertEqual(e, "expired")
        tok2, h2 = c.make_token(SECRET)
        lid2 = s.add_link(h2, 1, "/x/g", "g.bin", 10, "public_source", 3600, None, now=now)
        s.revoke(lid2)
        self.assertEqual(s.claim_download(h2, True, now=now + 1)[1], "revoked")
        self.assertEqual(s.claim_download("nope", True)[1], "not_found")
        ids = {row["id"] for row in s.expired_links(now=now + 5000)}
        self.assertEqual(ids, {lid, lid2})
        s.mark_deleted(lid)
        self.assertEqual({row["id"] for row in s.expired_links(now=now + 5000)}, {lid2})


if __name__ == "__main__":
    unittest.main(verbosity=2)
