"""تست پلتفرم: چندربات، جداسازی Tenant، پرداخت، سهمیه، هم‌زمانی، مجوزها، امنیت، Migration و بازیابی.
بخش BotFlow هندلرهای واقعی python-telegram-bot را با یک Bot API ساختگی (بدون شبکه) اجرا می‌کند."""
import asyncio, json, logging, os, sqlite3, tempfile, threading, time, unittest
from contextlib import asynccontextmanager
from unittest import mock

import test_app as base  # متغیرهای محیطی و Reader ساختگی
import sarfix_app as a
import sarfix_bots as bots
import sarfix_core as core
import sarfix_migrations as migrations
import sarfix_platform as platform
import reader_setup_bot as rs
from telegram import Update
from telegram.request import BaseRequest

MB = 1024 ** 2


def fresh():
    return platform.Platform(os.path.join(tempfile.mkdtemp(), "t.db"))


def fund(s, bot_id, uid, amount):
    s.decide_topup(s.request_topup(bot_id, uid, amount, "ref"), True, 1)


def plan(s, code="10g", price=1000, days=30, **fields):
    s.set_plan(code, "price", price)
    s.set_plan(code, "days", days)
    s.set_plan(code, "active", 1)
    for k, v in fields.items():
        s.set_plan(code, k, v)
    return s.plan(code)["id"]


class Money(unittest.TestCase):
    def setUp(self):
        self.s = fresh()
        self.pid = plan(self.s)

    def test_topup_approved_once_and_ledger_immutable(self):
        t = self.s.request_topup(0, 5, 500)
        self.s.decide_topup(t, True, 1)
        with self.assertRaises(core.UserError):
            self.s.decide_topup(t, True, 1)
        self.assertEqual(self.s.balance(0, 5), 500)
        for sql in ("UPDATE ledger SET amount = 9999", "DELETE FROM ledger"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.db.execute(sql)

    def test_buy_is_idempotent_and_needs_funds(self):
        with self.assertRaisesRegex(core.UserError, "موجودی"):
            self.s.buy(0, 5, self.pid, "k0")
        fund(self.s, 0, 5, 2000)
        self.s.buy(0, 5, self.pid, "k1")
        with self.assertRaisesRegex(core.UserError, "قبلاً"):
            self.s.buy(0, 5, self.pid, "k1")
        self.assertEqual(self.s.balance(0, 5), 1000)
        with self.assertRaisesRegex(core.UserError, "قیمت تغییر"):
            self.s.buy(0, 5, self.pid, "k2", expected=900)

    def test_unpriced_plans_are_not_sold(self):
        self.assertEqual([p["code"] for p in self.s.sellable_plans()], ["10g"])
        with self.assertRaises(core.UserError):
            self.s.buy(0, 5, self.s.plan("20g")["id"], "k")

    def test_renew_extends_and_refund_reverses_everything(self):
        self.s.set_setting("ref_levels", "10,5")
        self.s.set_setting("cost_percent", "20")
        bid = self.s.add_bot(100, 999, "child", "enc")
        self.s.set_bot_price(bid, 100, "10g", 1500)
        for uid, ref in ((1001, None), (1002, 1001), (1003, 1002)):
            self.s.seen(bid, uid, ref)
        fund(self.s, bid, 1003, 3000)
        first = self.s.buy(bid, 1003, self.pid, "a", now=10 ** 9)
        self.s.buy(bid, 1003, self.pid, "b", now=10 ** 9)
        ends = [r["expires_at"] for r in self.s.active_subs(bid, 1003, now=10 ** 9)]
        self.assertEqual(ends, [10 ** 9 + 30 * 86400, 10 ** 9 + 60 * 86400])
        # قیمت ۱۵۰۰: سهم مالک ربات ۵۰۰، هزینه ۳۰۰، خالص ۷۰۰؛ دو خرید
        earn = lambda u: self.s.balance(bid, u, "earnings")
        self.assertEqual((earn(100), earn(1002), earn(1001)), (1000, 140, 70))
        self.s.refund(first, 1)
        self.assertEqual((earn(100), earn(1002), earn(1001), self.s.balance(bid, 1003)), (500, 70, 35, 1500))
        self.assertEqual(len(self.s.active_subs(bid, 1003, now=10 ** 9)), 1)
        with self.assertRaises(core.UserError):
            self.s.refund(first, 1)

    def test_referrer_rules(self):
        self.s.seen(0, 1)
        self.s.seen(0, 2, 2)       # خودش
        self.s.seen(0, 3, 777)     # ناشناس
        self.s.seen(0, 4, 1)
        self.s.seen(0, 1, 4)       # کاربر قدیمی معرف نمی‌گیرد (حلقه نمی‌شود)
        self.assertEqual({r["user_id"]: r["referrer_id"] for r in self.s.q("SELECT * FROM users")},
                         {1: None, 2: None, 3: None, 4: 1})
        with self.assertRaises(core.UserError):
            self.s.set_setting("ref_levels", "60,50")

    def test_discount_uses_and_markup_floor(self):
        self.s.db.execute("INSERT INTO discounts (code, percent, max_uses) VALUES ('OFF', 50, 1)")
        fund(self.s, 0, 5, 5000)
        self.s.buy(0, 5, self.pid, "d1", code="OFF")
        self.assertEqual(self.s.balance(0, 5), 4500)
        with self.assertRaisesRegex(core.UserError, "تخفیف"):
            self.s.buy(0, 5, self.pid, "d2", code="OFF")
        bid = self.s.add_bot(100, 999, "child", "enc")
        with self.assertRaisesRegex(core.UserError, "کمتر"):
            self.s.set_bot_price(bid, 100, "10g", 999)

    def test_withdrawal_cannot_exceed_and_reject_returns(self):
        self.s.post(0, 5, "earnings", 100, "x", "x", "x")
        with self.assertRaises(core.UserError):
            self.s.request_withdrawal(0, 5, 101, "card")
        w = self.s.request_withdrawal(0, 5, 100, "card")
        with self.assertRaises(core.UserError):
            self.s.request_withdrawal(0, 5, 1, "card")
        self.s.decide_withdrawal(w, False, 1)
        self.assertEqual(self.s.balance(0, 5, "earnings"), 100)
        with self.assertRaises(core.UserError):
            self.s.decide_withdrawal(w, True, 1)

    def test_two_connections_cannot_double_spend(self):
        path = os.path.join(tempfile.mkdtemp(), "c.db")
        s = platform.Platform(path)
        pid = plan(s)
        fund(s, 0, 5, 1000)
        results = []

        def buy(key):
            other = platform.Platform(path)
            try:
                other.buy(0, 5, pid, key)
                results.append("ok")
            except core.UserError:
                results.append("no")

        threads = [threading.Thread(target=buy, args=(f"t{i}",)) for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((results.count("ok"), results.count("no"), s.balance(0, 5)), (1, 7, 0))


class Tenancy(unittest.TestCase):
    def setUp(self):
        self.s = fresh()
        self.b1 = self.s.add_bot(100, 901, "one", "enc1")
        self.b2 = self.s.add_bot(200, 902, "two", "enc2")

    def test_owner_cannot_touch_another_bot(self):
        plan(self.s)
        for call in (lambda: self.s.own_bot(self.b2, 100), lambda: self.s.set_bot(self.b2, 100, "welcome", "x"),
                     lambda: self.s.set_bot_price(self.b2, 100, "10g", 5000)):
            with self.assertRaises(core.UserError):
                call()
        with self.assertRaises(core.UserError):
            self.s.add_bot(200, 901, "one", "enc")  # ربات ثبت‌شده را نمی‌شود تصاحب کرد

    def test_wallet_subscription_history_are_per_bot(self):
        pid = plan(self.s)
        fund(self.s, self.b1, 5, 1000)
        self.assertEqual((self.s.balance(self.b1, 5), self.s.balance(self.b2, 5)), (1000, 0))
        with self.assertRaises(core.UserError):
            self.s.buy(self.b2, 5, pid, "x")
        self.s.buy(self.b1, 5, pid, "y")
        self.assertEqual((len(self.s.active_subs(self.b1, 5)), len(self.s.active_subs(self.b2, 5))), (1, 0))
        self.s.new_job(self.b1, 5, "d")
        self.assertEqual(self.s.history(self.b2, 5), [])

    def test_bot_limit_is_a_setting(self):
        self.s.set_setting("max_bots_per_user", "1")
        with self.assertRaisesRegex(core.UserError, "سقف"):
            self.s.add_bot(100, 903, "three", "enc")

    def test_grants_scope_and_revocation(self):
        self.s.grant(55, self.b1, 1)
        self.assertEqual((self.s.is_granted(55, self.b1), self.s.is_granted(55, self.b2),
                          self.s.is_granted(55, 0), self.s.is_granted(56, self.b1)), (True, False, False, False))
        lid = self.s.add_link("h", 5, "p", "f", 1, "private_source", 60, 2)
        self.s.db.execute("UPDATE links SET chat_id = 55, bot_id = ? WHERE id = ?", (self.b1, lid))
        self.s.ungrant(55, 1)
        self.assertFalse(self.s.is_granted(55, self.b1))
        self.assertEqual(self.s.claim_download("h", True)[1], "revoked")

    def test_broadcast_targets(self):
        for bid, uid in ((0, 1), (self.b1, 1), (self.b1, 2), (self.b2, 3)):
            self.s.seen(bid, uid)
        self.assertEqual(self.s.create_broadcast("all", "t")[1], 4)
        self.assertEqual(self.s.create_broadcast(f"bot:{self.b1}", "t")[1], 2)
        self.assertEqual(self.s.create_broadcast("owners", "t")[1], 2)
        self.assertEqual(self.s.create_broadcast("subscribers", "t")[1], 0)
        later = self.s.create_broadcast("all", "t", time.time() + 999)[0]
        self.assertNotIn(later, {r["broadcast_id"] for r in self.s.due_deliveries(99)})
        with self.assertRaises(core.UserError):
            self.s.create_broadcast("x'; DROP TABLE users;--", "t")


class Quota(unittest.TestCase):
    def setUp(self):
        self.s = fresh()

    def test_free_allowance_is_not_multiplied_by_child_bots(self):
        b = self.s.add_bot(100, 901, "one", "enc")
        self.s.set_plan("free", "volume_bytes", 10 * MB)
        self.s.begin_usage(0, 5, 8 * MB, a.CFG).commit(8 * MB)
        with self.assertRaisesRegex(core.UserError, "سهمیه"):
            self.s.begin_usage(b, 5, 8 * MB, a.CFG)

    def test_free_count_and_file_limits(self):
        self.s.set_plan("free", "max_downloads", 1)
        self.s.set_plan("free", "max_file_bytes", MB)
        with self.assertRaisesRegex(core.UserError, "سقف مجاز"):
            self.s.begin_usage(0, 5, 2 * MB, a.CFG)
        day = core.quota_day(time.time(), a.CFG.reset_hour, a.CFG.tz_min)
        self.s.begin_usage(0, 5, 10, a.CFG, self.s.new_job(0, 5, day))
        with self.assertRaisesRegex(core.UserError, "تعداد"):
            self.s.begin_usage(0, 5, 10, a.CFG, self.s.new_job(0, 5, day))

    def test_subscription_reserve_release_expiry_and_download_count(self):
        pid = plan(self.s, max_downloads=2, concurrency=3, volume_bytes=10 * MB)
        self.s.set_plan("free", "volume_bytes", 0)
        fund(self.s, 0, 5, 1000)
        self.s.buy(0, 5, pid, "k")
        self.assertEqual(self.s.concurrency(0, 5), 3)
        one, two = self.s.begin_usage(0, 5, 4 * MB, a.CFG), self.s.begin_usage(0, 5, 4 * MB, a.CFG)
        with self.assertRaises(core.UserError):
            self.s.begin_usage(0, 5, MB, a.CFG)        # سقف تعداد با رزروها
        two.release()
        one.commit(3 * MB)
        sub = self.s.active_subs(0, 5)[0]
        self.assertEqual((sub["used_bytes"], sub["reserved_bytes"], sub["downloads"]), (3 * MB, 0, 1))
        with self.assertRaises(core.UserError):
            self.s.begin_usage(0, 5, 8 * MB, a.CFG)    # بیش از حجم باقی‌مانده
        self.s.db.execute("UPDATE subscriptions SET expires_at = 1")
        with self.assertRaises(core.UserError):
            self.s.begin_usage(0, 5, MB, a.CFG)


class Recovery(unittest.TestCase):
    def test_migrates_production_schema_keeping_links(self):
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        old = core.Store(path)  # همان ساختاری که الان روی production است
        old.add_link("h", 1, "p", "f", 10, "public_source", 3600, None)
        old.reserve(1, "d", 5, 100)
        old.db.close()
        s = platform.Platform(path)
        self.assertEqual(s.claim_download("h", True)[1], None)
        self.assertEqual(s.remaining(1, "d", 100), 95)
        self.assertEqual((s.get_link("h")["bot_id"], s.get_link("h")["chat_id"]), (0, None))
        self.assertTrue(os.path.exists(path + ".before-v3"))
        platform.Platform(path)  # اجرای دوباره بی‌اثر است

    def test_backup_restores_money_and_keeps_n(self):
        s, d = fresh(), tempfile.mkdtemp()
        fund(s, 0, 5, 700)
        for i in range(4):
            open(os.path.join(d, f"sarfix-2000010{i}.db"), "w").close()
        path = s.backup(d, keep=2)
        self.assertEqual(platform.Platform(path).balance(0, 5), 700)
        self.assertEqual(len(os.listdir(d)), 2)

    def test_recover_releases_interrupted_jobs(self):
        s = fresh()
        job = s.new_job(0, 5, "d")
        pid = plan(s)
        fund(s, 0, 5, 1000)
        s.buy(0, 5, pid, "k")
        s.begin_usage(0, 5, MB, a.CFG, job)
        s.recover(tempfile.mkdtemp())
        self.assertEqual(s.history(0, 5)[0]["status"], "interrupted")
        self.assertEqual(s.active_subs(0, 5)[0]["reserved_bytes"], 0)


def v1_database():
    """دیتابیسی با ساختار نسخه‌ی ۱ (همان که کد فعلی main می‌سازد) و کمی داده، بدون هیچ لینک."""
    path = os.path.join(tempfile.mkdtemp(), "v1.db")
    with mock.patch.object(migrations, "MIGRATIONS", [migrations.V1]):
        s = platform.Platform(path)
    s.seen(0, 5)
    s.post(0, 5, "wallet", 700, "topup", "t", "t")
    s.db.close()
    return path


def version(path):
    db = sqlite3.connect(path)
    try:
        return db.execute("PRAGMA user_version").fetchone()[0]
    finally:
        db.close()


class Migration(unittest.TestCase):
    def test_v1_with_money_but_no_links_is_backed_up_then_upgraded(self):
        path = v1_database()
        s = platform.Platform(path)
        self.assertEqual((version(path), s.balance(0, 5)), (3, 700))
        self.assertEqual(version(path + ".before-v3"), 1)
        os.remove(path + ".before-v3")
        platform.Platform(path)  # اجرای دوباره: نه Migration، نه پشتیبان تازه
        self.assertFalse(os.path.exists(path + ".before-v3"))

    def test_failed_backup_or_migration_changes_nothing(self):
        path = v1_database()
        with mock.patch.object(migrations, "verified_copy", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                platform.Platform(path)
        self.assertEqual(version(path), 1)
        broken = "CREATE TABLE half (x);\nSELECT * FROM nope;"
        with mock.patch.object(migrations, "MIGRATIONS", [migrations.V1, broken]):
            with self.assertRaises(sqlite3.OperationalError):
                platform.Platform(path)
        self.assertEqual(version(path), 1)
        db = sqlite3.connect(path)
        self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name = 'half'").fetchone())
        db.close()


    def test_v2_production_data_upgrades_to_users_schema(self):
        path = os.path.join(tempfile.mkdtemp(), "v2.db")
        with mock.patch.object(migrations, "MIGRATIONS", [migrations.V1, migrations.V2]):
            old = platform.Platform(path)
        old.seen(0, 5)
        old.db.close()
        s = platform.Platform(path)
        self.assertEqual((version(path), version(path + ".before-v3")), (3, 2))
        self.assertEqual((s.user(0, 5)["notify"], s.permissions(5)), (1, set()))
        s.seen(0, 6)  # همان INSERT نسخه‌ی قبل، برای بازگشت


class TenantGuards(unittest.TestCase):
    def test_database_rejects_unknown_moved_or_deleted_tenant(self):
        s = fresh()
        one, two = s.add_bot(100, 1001, "a", "x"), s.add_bot(200, 1002, "b", "y")
        s.seen(one, 5)
        s.post(one, 5, "wallet", 10, "topup", "r", "i")
        s.block(5)
        s.grant(7, -1, 1)
        for bad in (lambda: s.seen(99, 5), lambda: s.post(99, 5, "wallet", 1, "topup", "r", "i2"),
                    lambda: s.new_job(99, 5, "d"),
                    lambda: s.db.execute("UPDATE users SET bot_id = ? WHERE user_id = 5", (two,)),
                    lambda: s.db.execute("DELETE FROM bots WHERE id = ?", (two,))):
            with self.assertRaises(sqlite3.IntegrityError):
                bad()
        lid = s.add_link("h", 5, "p", "f", 1, "public_source", 60, None, bot_id=one)
        with self.assertRaises(sqlite3.IntegrityError):
            s.db.execute("UPDATE links SET bot_id = ? WHERE id = ?", (two, lid))
        self.assertEqual((s.balance(one, 5), s.balance(two, 5)), (10, 0))

    def test_previous_release_link_write_still_works(self):
        s = fresh()
        one = s.add_bot(100, 1001, "a", "x")
        lid = s.add_link("h", 5, "p", "f", 1, "public_source", 60, None)
        s.db.execute("UPDATE links SET bot_id = ?, chat_id = ? WHERE id = ?", (one, None, lid))
        self.assertEqual(s.get_link("h")["bot_id"], one)


class Settings(unittest.TestCase):
    def test_validation_reset_and_history(self):
        s = fresh()
        self.assertEqual(s.limit("max_file_mb", a.CFG), a.CFG.max_file)
        s.set_setting("max_file_mb", "20", 1)
        self.assertEqual(s.limit("max_file_mb", a.CFG), 20 * MB)
        for key, value in (("max_file_mb", "0"), ("max_concurrent", "11"), ("max_concurrent", "x"),
                           ("open_public", "yes"), ("nope", "1")):
            with self.assertRaises(core.UserError):
                s.set_setting(key, value, 1)
        s.set_setting("max_file_mb", "", 1)
        self.assertEqual(s.limit("max_file_mb", a.CFG), a.CFG.max_file)
        self.assertEqual([(r["old_value"], r["new_value"], r["actor"]) for r in s.q("SELECT * FROM settings_log")],
                         [(None, "20", 1), ("20", "", 1)])


class PanelLimits(unittest.IsolatedAsyncioTestCase):
    async def test_link_ttl_uses_counts_and_size_follow_settings(self):
        store = fresh()
        with mock.patch.object(a, "STORE", store):
            store.set_setting("public_ttl_hours", "2")
            self.assertEqual((await base.run())["ttl"], 7200)
            store.set_setting("private_ttl_minutes", "5")
            store.set_setting("private_max_downloads", "7")
            res = await base.run(private=True)
            self.assertEqual((res["ttl"], res["max"]), (300, 7))
            store.set_plan("free", "max_file_bytes", None)
            store.set_setting("free_daily_mb", "0")
            with self.assertRaisesRegex(a.UserError, "سهمیه"):
                await base.run(uid=9)

    async def test_concurrency_gate_follows_setting(self):
        limit, peak, running = [1], [0], [0]
        gate = a.Gate(lambda: limit[0])

        async def work():
            async with gate:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
                await asyncio.sleep(0.01)
                running[0] -= 1

        await asyncio.gather(*(work() for _ in range(4)))
        self.assertEqual(peak[0], 1)
        limit[0] = 3
        await asyncio.gather(*(work() for _ in range(5)))
        self.assertEqual((peak[0], gate.active), (3, 0))

        holder = asyncio.create_task(work())
        limit[0] = 1
        await asyncio.sleep(0)
        waiter = asyncio.create_task(work())
        await asyncio.sleep(0)
        waiter.cancel()  # لغو در صف نباید ظرفیت را بسوزاند
        await holder
        await asyncio.wait_for(work(), 1)


class FakeTelegram(BaseRequest):
    """به‌جای api.telegram.org: هر درخواست ثبت و پاسخ ساختگی داده می‌شود."""
    calls = []
    http_version = "1.1"

    def __init__(self, *args, **kwargs):
        pass

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    @property
    def read_timeout(self):
        return 5

    async def do_request(self, url, method, request_data=None, **kwargs):
        token, _, name = url.split("/bot", 1)[1].partition("/")
        params = request_data.parameters if request_data else {}
        tg_id = int(token.split(":")[0])
        FakeTelegram.calls.append((tg_id, name, params))
        if name == "getMe":
            result = {"id": tg_id, "is_bot": True, "first_name": "b", "username": f"bot{tg_id}"}
        elif name in ("sendMessage", "editMessageText"):
            result = {"message_id": len(FakeTelegram.calls), "date": int(time.time()),
                      "chat": {"id": params.get("chat_id", 1), "type": "private"}, "text": params.get("text", "")}
        elif name == "getUpdates":
            await asyncio.sleep(0.05)
            result = []
        else:
            result = True
        return 200, json.dumps({"ok": True, "result": result}).encode()


def callbacks(params):
    markup = params.get("reply_markup") or {}
    if isinstance(markup, str):
        markup = json.loads(markup)
    return [b["callback_data"] for row in markup.get("inline_keyboard", []) for b in row if "callback_data" in b]


CHILD_TOKEN = "222222:" + "A" * 35


class BotFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.patches = [mock.patch("telegram._bot.HTTPXRequest", FakeTelegram),
                        mock.patch("telegram.ext._applicationbuilder.HTTPXRequest", FakeTelegram),
                        mock.patch.object(rs, "BOT_TOKEN", "111111:" + "M" * 35)]
        [p.start() for p in self.patches]
        FakeTelegram.calls = []
        store = fresh()
        for module in (a, bots):
            self.patches.append(mock.patch.object(module, "STORE", store))
            self.patches[-1].start()
        self.s = store
        bots._hits.clear()
        self.s.set_setting("open_public", "1")
        self.mother = bots.build(rs.BOT_TOKEN, 0)
        await self.mother.initialize()
        bots.CHILDREN[0] = self.mother
        self.n = 0

    async def asyncTearDown(self):
        for bot_id in [b for b in bots.CHILDREN if b]:
            await bots.stop_child(bot_id)
        bots.CHILDREN.clear()
        await self.mother.shutdown()
        [p.stop() for p in reversed(self.patches)]

    async def say(self, application, uid, text):
        self.n += 1
        message = {"message_id": self.n, "date": int(time.time()), "text": text,
                   "chat": {"id": uid, "type": "private"}, "from": {"id": uid, "is_bot": False, "first_name": "u"}}
        if text.startswith("/"):
            message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        before = len(FakeTelegram.calls)
        await application.process_update(Update.de_json({"update_id": self.n, "message": message}, application.bot))
        return "\n".join(str(p.get("text", "")) for _, _, p in FakeTelegram.calls[before:])

    async def test_create_child_bot_then_it_serves_isolated_tenant(self):
        out = await self.say(self.mother, 100, f"/newbot {CHILD_TOKEN}")
        self.assertIn("روشن است", out)
        self.assertIn("deleteMessage", [c[1] for c in FakeTelegram.calls])
        row = self.s.bot(1)
        self.assertNotIn(CHILD_TOKEN, row["token_enc"])
        self.assertEqual(rs.fernet.decrypt(row["token_enc"].encode()).decode(), CHILD_TOKEN)
        child = bots.CHILDREN[1]
        await self.say(child, 100, "/welcome سلام از ربات من")
        self.assertIn("سلام از ربات من", await self.say(child, 5, "/start"))
        self.assertNotIn("سلام از ربات من", await self.say(self.mother, 5, "/start"))
        self.assertIn("حساب تو نیست", await self.say(child, 5, "/welcome هک"))
        self.assertIn("حساب تو نیست", await self.say(self.mother, 5, "/welcome 1 هک"))
        self.assertEqual(await self.say(child, 1, "/admin"), "")       # مدیریت فقط در ربات مادر
        self.assertEqual(await self.say(self.mother, 5, "/admin"), "")  # و فقط مالک
        self.assertIn("کاربران", await self.say(self.mother, 1, "/admin"))

    async def test_download_through_child_bot_and_private_channel_permission(self):
        await self.say(self.mother, 100, f"/newbot {CHILD_TOKEN}")
        child = bots.CHILDREN[1]

        @asynccontextmanager
        async def reader(label=None):
            yield base.Reader()

        async def resolve(c, info):
            return base.CHANNEL

        with mock.patch.object(rs, "load", lambda: {"reader1": {}}), mock.patch.object(rs, "reader", reader), \
                mock.patch.object(rs, "_resolve", resolve):
            out = await self.say(child, 5, "https://t.me/name/5")
            self.assertIn("/d/", out)
            self.assertIn("تأیید نشده", await self.say(child, 5, "https://t.me/c/777/5"))
            self.assertIn("تأیید نشده", await self.say(child, 1, "https://t.me/c/777/5"))  # مالک در ربات فرزند
            await self.say(self.mother, 1, "/approve https://t.me/c/777/5 1")
            self.assertIn("حداکثر 2 بار", await self.say(child, 5, "https://t.me/c/777/5"))
            self.assertIn("تأیید نشده", await self.say(self.mother, 5, "https://t.me/c/777/5"))  # فقط ربات ۱
        self.assertEqual(self.s.bot_stats(1)["downloads"], 2)
        self.assertEqual([r["status"] for r in self.s.history(0, 5)], ["failed"])  # تاریخچه‌ی ربات‌ها جداست

    async def test_cancel_releases_quota_and_only_by_requester(self):
        started = asyncio.Event()

        class Slow(base.Reader):
            async def download_media(self, msg, file, progress_callback=None):
                started.set()
                await asyncio.sleep(30)

        @asynccontextmanager
        async def reader(label=None):
            yield Slow()

        async def resolve(c, info):
            return base.CHANNEL

        async def press(uid, job):
            self.n += 1
            data = {"update_id": self.n, "callback_query": {
                "id": "1", "chat_instance": "1", "data": f"cancel:{job}",
                "from": {"id": uid, "is_bot": False, "first_name": "u"}}}
            await self.mother.process_update(Update.de_json(data, self.mother.bot))

        with mock.patch.object(rs, "load", lambda: {"reader1": {}}), mock.patch.object(rs, "reader", reader), \
                mock.patch.object(rs, "_resolve", resolve):
            task = asyncio.create_task(self.say(self.mother, 5, "https://t.me/name/5"))
            await asyncio.wait_for(started.wait(), 5)
            self.assertIn("هم‌زمان", await self.say(self.mother, 5, "https://t.me/name/6"))
            job = next(iter(bots.RUNNING))
            await press(6, job)
            self.assertIn(job, bots.RUNNING)
            await press(5, job)
            await asyncio.wait_for(task, 5)
        self.assertEqual(self.s.history(0, 5)[0]["status"], "cancelled")
        self.assertEqual(self.s.one("SELECT reserved_bytes + used_bytes s FROM quota")["s"], 0)

    async def test_block_rate_limit_closed_platform_and_broadcast(self):
        self.s.set_setting("rate_per_minute", "2")
        await self.say(self.mother, 5, "/start")
        await self.say(self.mother, 5, "/start")
        self.assertIn("زیاد", await self.say(self.mother, 5, "/start"))
        await self.say(self.mother, 1, "/block 6")
        self.assertIn("مسدود", await self.say(self.mother, 6, "/start"))
        self.s.set_setting("open_public", "0")
        self.assertIn("باز نیست", await self.say(self.mother, 7, "/start"))
        self.assertIn("برای 0 گیرنده", await self.say(self.mother, 1, "/broadcast agents سلام\nخط دوم"))
        bid, _ = self.s.create_broadcast("bot:0", "خبر")
        await bots.send_due()
        self.assertTrue(any(p.get("chat_id") == 5 and p.get("text") == "خبر" for _, _, p in FakeTelegram.calls))

    async def test_disabled_and_banned_bot(self):
        await self.say(self.mother, 100, f"/newbot {CHILD_TOKEN}")
        await self.say(self.mother, 1, "/ban 1")
        self.assertNotIn(1, bots.CHILDREN)
        self.assertFalse(await bots.start_child(1))
        await self.say(self.mother, 1, "/unban 1")
        self.assertIn(1, bots.CHILDREN)

    async def press(self, application, uid, data):
        """لمس یک دکمه؛ خروجی: (متن پاسخ‌ها، دکمه‌های صفحه‌ی تازه)."""
        self.n += 1
        chat = {"id": uid, "type": "private"}
        query = {"id": str(self.n), "chat_instance": "x", "data": data,
                 "from": {"id": uid, "is_bot": False, "first_name": "u"},
                 "message": {"message_id": self.n, "date": int(time.time()), "chat": chat, "text": "."}}
        before = len(FakeTelegram.calls)
        await application.process_update(
            Update.de_json({"update_id": self.n, "callback_query": query}, application.bot))
        calls = FakeTelegram.calls[before:]
        text = "\n".join(str(p.get("text", "")) for _, _, p in calls)
        return text, [d for _, _, p in calls for d in callbacks(p)]

    async def test_owner_assigns_role_and_permissions_are_enforced(self):
        await self.say(self.mother, 100, "/start")
        self.assertIn("کاربران", await self.say(self.mother, 1, "/admin"))
        self.assertIn("نقش", await self.say(self.mother, 1, "/addadmin 50"))
        self.assertIn("پشتیبانی", (await self.press(self.mother, 1, "adm:role:50:support"))[0])
        self.assertEqual(self.s.permissions(50), {"users.view", "users.note"})

        await self.say(self.mother, 50, "/start")
        self.assertIn("یادداشت ذخیره", await self.say(self.mother, 50, "/note 0 100 خوش‌حساب"))
        self.assertIn("خوش‌حساب", (await self.press(self.mother, 50, "adm:u:0:100"))[0])
        for command in ("/set max_file_mb 1", "/block 100", "/backup", "/pending", "/addplan x y"):
            self.assertIn("مجوز", await self.say(self.mother, 50, command), command)
        for data in ("adm:blk:0:100:1", "adm:staff", "adm:perm:50:settings.manage", "adm:role:50:super_admin",
                     "adm:audit:0", "adm:bogus"):
            self.assertIn("مجوز", (await self.press(self.mother, 50, data))[0], data)
        self.assertEqual((self.s.permissions(50), self.s.is_blocked(0, 100)), ({"users.view", "users.note"}, False))

        await self.press(self.mother, 1, "adm:perm:50:users.block")
        await self.press(self.mother, 50, "adm:blk:0:100:1")
        self.assertTrue(self.s.is_blocked(0, 100))
        self.assertEqual(self.s.one("SELECT actor FROM audit WHERE action = 'block'")["actor"], 50)

        await self.press(self.mother, 1, "adm:delok:50")
        self.assertEqual(await self.say(self.mother, 50, "/finduser 100"), "")
        self.assertEqual((await self.press(self.mother, 50, "adm:users:all:0"))[0], "")

    async def test_strangers_and_child_bots_get_no_admin_access(self):
        await self.say(self.mother, 100, f"/newbot {CHILD_TOKEN}")
        child = bots.CHILDREN[1]
        self.s.set_role(50, "super_admin", 1)
        for application, uid in ((self.mother, 5), (child, 50), (child, 1)):
            self.assertEqual(await self.say(application, uid, "/finduser 100"), "")
            self.assertEqual((await self.press(application, uid, "adm:staff"))[0], "")
        self.assertIn("فقط مالک", await self.say(self.mother, 50, "/addadmin 60"))
        self.assertIn("مجوز", (await self.press(self.mother, 50, "adm:role:60:super_admin"))[0])
        self.assertIsNone(self.s.admin_row(60))

    async def test_staff_cannot_touch_owner_admins_payment_or_own_money(self):
        self.s.set_role(50, "super_admin", 1)
        self.s.set_role(60, "readonly", 1)
        for target in (1, 60, 50):
            self.assertIn("نمی‌توانی", await self.say(self.mother, 50, f"/block {target}"))
            self.assertFalse(self.s.is_blocked(0, target))
        self.assertIn("فقط مالک", await self.say(self.mother, 50, "/set payment_info 6037"))
        self.assertEqual(self.s.setting("payment_info"), "")
        await self.say(self.mother, 50, "/start")
        topup = self.s.request_topup(0, 50, 1000, "r")
        self.assertIn("مدیر دیگری", await self.say(self.mother, 50, f"/ok_topup {topup}"))
        self.assertEqual(self.s.balance(0, 50), 0)
        self.s.set_role(70, "finance", 1)
        await self.say(self.mother, 70, f"/ok_topup {topup}")
        self.assertEqual(self.s.balance(0, 50), 1000)
        pid = self.s.buy(0, 50, plan(self.s), "k")
        self.assertIn("مدیر دیگری", await self.say(self.mother, 50, f"/refund {pid}"))

    async def test_every_button_answers(self):
        """همه‌ی دکمه‌های حساب و پنل را دنبال می‌کند؛ هیچ دکمه‌ای نباید بی‌پاسخ یا خطادار باشد."""
        for uid in range(100, 112):
            await self.say(self.mother, uid, "/start")
        self.s.set_role(50, "admin", 1)
        seen, queue = set(), []
        for command in ("/admin", "/account", "/prefs", "/addadmin 77", bots.ACCOUNT, bots.PREFS):
            before = len(FakeTelegram.calls)
            await self.say(self.mother, 1, command)
            queue += [d for _, _, p in FakeTelegram.calls[before:] for d in callbacks(p)]
        with self.assertNoLogs("telegram.ext.Application", "ERROR"):
            while queue:
                data = queue.pop()
                if data in seen:
                    continue
                seen.add(data)
                before = len(FakeTelegram.calls)
                text, more = await self.press(self.mother, 1, data)
                self.assertIn("answerCallbackQuery", [n for _, n, _ in FakeTelegram.calls[before:]], data)
                self.assertNotIn("❌", text, data)
                self.assertNotIn("دستور نادرست", text, data)
                queue += more
        for prefix in ("adm:users:", "adm:users:all:1", "adm:u:", "adm:blk:", "adm:a:", "adm:perm:", "adm:roles:",
                       "adm:delok:", "adm:audit:", "adm:home", "acc:notify:", "acc:me", "plans"):
            self.assertTrue(any(d.startswith(prefix) for d in seen), prefix)
        self.assertTrue(all(len(d.encode()) <= 64 for d in seen))

    async def test_account_profile_and_broadcast_opt_out(self):
        await self.say(self.mother, 5, "/start")
        await self.say(self.mother, 6, "/start")
        self.assertEqual(self.s.user(0, 5)["first_name"], "u")
        self.assertIn("شناسه: 5", await self.say(self.mother, 5, "/account"))
        await self.press(self.mother, 5, "acc:notify:0")
        self.assertEqual((self.s.user(0, 5)["notify"], self.s.user(0, 6)["notify"]), (0, 1))
        _, n = self.s.create_broadcast("all", "x")
        self.assertEqual([r["user_id"] for r in self.s.due_deliveries()], [6])
        self.assertEqual(n, 1)

    async def test_admin_works_while_bot_is_closed(self):
        self.s.set_setting("open_public", "0")
        self.s.set_role(50, "support", 1)
        self.assertIn("finduser", await self.say(self.mother, 50, "/admin"))
        self.assertIn("باز نیست", await self.say(self.mother, 5, "/account"))

    async def test_settings_commands_are_owner_only_and_logged(self):
        self.assertIn("✅", await self.say(self.mother, 1, "/set max_file_mb 50"))
        self.assertIn("بازه", await self.say(self.mother, 1, "/set max_file_mb 999999"))
        self.assertEqual(await self.say(self.mother, 5, "/set max_file_mb 1"), "")
        self.assertIn("max_file_mb = 50 [1 تا 4096]", await self.say(self.mother, 1, "/settings"))
        self.assertIn("max_file_mb: پیش‌فرض ← 50 · 1", await self.say(self.mother, 1, "/setlog"))
        self.assertEqual(await self.say(self.mother, 5, "/setlog"), "")

    def test_log_redaction(self):
        record = logging.LogRecord("x", 40, "f", 1, "bad token %s", (CHILD_TOKEN,), None)
        self.assertNotIn(CHILD_TOKEN, bots.Redact().format(record))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    unittest.main(verbosity=1)
