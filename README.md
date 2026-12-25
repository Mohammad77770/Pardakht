# SARFIX

پلتفرم دانلود تلگرام: ربات مادر، ربات‌های فرزند کاربران و هسته‌ی مشترک. یک پردازه (`python sarfix_app.py`)،
SQLite و فایل‌ها روی Volume مسیر `/data`، وب‌سرور aiohttp برای لینک دانلود روی `PORT`.

| فایل | کار |
| --- | --- |
| `sarfix_app.py` | تنظیمات، پردازش دانلود، وب‌سرور |
| `sarfix_downloads.py` | صف دانلود، لغو و تلاش دوباره، «دانلودهای من»، پنل دانلود و Reader |
| `sarfix_bots.py` | ربات مادر و فرزند، منوها، مدیریت، پیام همگانی، پشتیبان‌گیری |
| `sarfix_platform.py` | دیتابیس: Tenant، پلن، کیف پول، دفترکل، معرف، مجوز کانال |
| `sarfix_migrations.py` | ساختار دیتابیس، Migration و پشتیبان پیش از آن |
| `sarfix_users.py` | حساب کاربر، پنل کاربران و مدیران |
| `sarfix_roles.py` | نقش‌ها و مجوزها |
| `sarfix_settings.py` | تعریف و اعتبارسنجی تنظیمات |
| `sarfix_core.py` | تحلیل لینک، توکن دانلود، سهمیه‌ی رایگان |
| `reader_setup_bot.py` | ثبت و استفاده از Reader |

## متغیرهای محیطی

الزامی: `BOT_TOKEN`، `OWNER_ID`، `API_ID`، `API_HASH`، `TOKEN_ENCRYPTION_KEY`، `PUBLIC_BASE_URL`.
`TOKEN_ENCRYPTION_KEY` نشست Readerها و توکن ربات‌های فرزند را رمز می‌کند؛ اگر عوض یا گم شود هر دو از دست می‌روند.

اختیاری (پیش‌فرض): `PORT` (8080)، `FREE_DAILY_BYTES` (1 گیگ)، `MAX_FILE_BYTES` (400 مگ)، `PUBLIC_TTL_HOURS` (24)،
`PRIVATE_TTL_MINUTES` (60)، `PRIVATE_MAX_DOWNLOADS` (2)، `MAX_CONCURRENT` (3)، `OPEN_TO_PUBLIC` (0)،
`ALLOWED_IDS`، `QUOTA_RESET_HOUR` (0)، `TZ_OFFSET_MIN` (210).

## راه‌اندازی

1. متغیرها را تنظیم و سرویس را Deploy کنید. وابستگی‌ها در `requirements.txt` است.
2. در ربات مادر `/addreader` و سپس `/readers`.
3. پلتفرم تا وقتی `/set open_public 1` نزنید برای عموم بسته است.

## دستورهای کاربر

`/start /help /quota /plans /buy کد [تخفیف] /wallet /topup مبلغ کدپیگیری /invite /agency /withdraw مبلغ کارت /history`

## دانلودها

دکمه‌ی «🕘 تاریخچه» (`/history`) فهرست «دانلودهای من» است: وضعیت، لغو، تلاش دوباره، لینک تازه (آدرس قبلی از کار می‌افتد)
و حذف لینک. مدیر دارای `downloads.manage` از `/admin` ← «📥 دانلودها» صف، لغو، تلاش دوباره و پاکسازی را دارد.
مالک از «🧩 Readerها» آزمایش اتصال، غیرفعال‌سازی و حذف Reader را دارد؛ افزودن با `/addreader`.

## ربات فرزند

در ربات مادر: توکن را از @BotFather بگیرید و `/newbot TOKEN` بفرستید (پیام توکن پاک می‌شود).
`/bots`، `/welcome شماره متن`، `/price شماره کدپلن قیمت`، `/botname شماره نام`. داخل ربات فرزند شماره لازم نیست و
منوی «⚙️ مدیریت ربات» دارد. قیمت مالک ربات کمتر از قیمت پایه نمی‌شود و تفاوت آن درآمد اوست.

کاربر، اشتراک، کیف پول، تاریخچه، معرف و درآمد هر ربات جداست. سهمیه‌ی رایگان روزانه بین همه‌ی ربات‌ها مشترک است.

## دستورهای مدیر (فقط `OWNER_ID`، فقط ربات مادر)

```
/admin /plans_admin /addplan کد عنوان
/setplan کد فیلد مقدار      title gb days price max_downloads max_file_mb concurrency active  (- یعنی خالی)
/discount کد درصد تعداد    /refund شماره‌خرید
/pending /ok_topup N /no_topup N /ok_wd N /no_wd N
/approve لینک‌یاشناسه [شماره‌ربات]   /unapprove شناسه   /grants
/allbots /ban N /unban N /block کاربر /unblock کاربر /revoke شماره‌لینک
/set کلید مقدار /settings /setlog /finduser /note /addadmin /broadcast مقصد [+دقیقه] متن /backup
/readers /addreader /join
```

مقصد پیام همگانی: `all`، `bot:شماره`، `owners`، `agents`، `subscribers`، `plan:کد`.

کلیدهای `/set`: `open_public`، `cost_percent`، `ref_levels` (مثل `10,5`)، `max_bots_per_user`، `min_withdraw`،
`rate_per_minute`، `payment_info`، `support`، `currency`،
`free_daily_mb`، `max_file_mb`، `public_ttl_hours`، `private_ttl_minutes`، `private_max_downloads`، `max_concurrent`،
`max_queue_jobs` (20)، `download_timeout_minutes` (30)، `retry_count` (2)، `max_active_links` (20).
محدودیت‌های دانلود تا وقتی تنظیم نشده‌اند از متغیر محیطی خوانده می‌شوند؛ `/set کلید` بدون مقدار به پیش‌فرض برمی‌گرداند.

## پلن و پرداخت

پلن‌های `10g 20g 50g 100g` بدون قیمت و غیرفعال ساخته می‌شوند:

```
/setplan 10g price 100000
/setplan 10g days 30
/setplan 10g active 1
/set payment_info شماره کارت و توضیح واریز
```

پرداخت دستی است: کاربر واریز می‌کند و `/topup` می‌فرستد، مالک پس از دیدن واریز `/ok_topup N` می‌زند.
**درگاه آنلاین هنوز وصل نیست.** همه‌ی جابه‌جایی پول در دفترکلِ غیرقابل‌ویرایش ثبت می‌شود.
پورسانت معرف روی خالص حساب می‌شود: قیمت منهای سهم مالک ربات منهای `cost_percent`.

## کانال خصوصی

لینک `t.me/c/...` فقط وقتی کار می‌کند که مالک پلتفرم کانال را با `/approve` تأیید کرده باشد (خود مالک در ربات
مادر استثناست) و Reader عضو کانال باشد. عضویت Reader به‌تنهایی مجوز نیست. فقط کانالی را تأیید کنید که صاحب یا
مدیرش اجازه‌ی استفاده‌ی مشترک داده است. محتوای محافظت‌شده (Restrict Saving Content) دانلود نمی‌شود.
اتصال Reader اختصاصی هر کاربر پیاده نشده است.

صاحب توکن یک ربات فرزند کنترل گفت‌وگوهای آن ربات را دارد و از نظر فنی می‌تواند لینک‌های ارسال‌شده در آن را ببیند.

## پشتیبان‌گیری، Migration و بازگشت

- پیش از هر Migration، از دیتابیسِ دارای داده `/data/sarfix.db.before-vN` ساخته و با `integrity_check` بررسی می‌شود؛
  اگر نشود (مثلاً فضا پر باشد) سرویس بالا نمی‌آید و دیتابیس تغییر نمی‌کند.
- هر روز و با `/backup`: `/data/backups/sarfix-*.db` (سه نسخه) و `readers.json.bak`.
- بازیابی: سرویس را متوقف کنید، نسخه را روی `/data/sarfix.db` کپی کنید (فایل‌های `sarfix.db-wal` و `-shm` را
  پاک کنید) و در صورت نیاز `readers.json.bak` را روی `/data/readers.json`.
- بازگشت کد: Deploy قبلی را دوباره اجرا کنید. Migrationها افزایشی‌اند و کد قبلی روی دیتابیس تازه کار می‌کند؛
  برگرداندن `before-vN` فقط برای خرابی داده است، چون تراکنش‌های بعد از آن را حذف می‌کند.
- این نسخه‌ها روی همان Volume هستند و جای Volume Backup در Railway را نمی‌گیرند.

## محدودیت‌ها

- صف دانلود در دیتابیس است و پس از ری‌استارت ادامه می‌یابد، ولی دریافت فایل از تلگرام از ابتدا انجام می‌شود.
- ربات‌های فرزند در همان پردازه long polling می‌کنند؛ مناسب ده‌ها ربات، نه هزاران. فقط یک Replica.
- بدون انتخاب کیفیت/فرمت، بدون آلبوم، بدون گزارش هزینه‌ی سرور.

## تست

```
pip install -r requirements.txt
for t in test_core test_app test_platform; do python $t.py; done
```

تست‌ها Bot API و Reader ساختگی دارند و جای آزمایش واقعی در تلگرام را نمی‌گیرند.
