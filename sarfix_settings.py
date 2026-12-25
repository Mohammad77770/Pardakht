# -*- coding: utf-8 -*-
"""SARFIX — تعریف مرکزی تنظیمات: پیش‌فرض، بازه‌ی مجاز و توضیح. مقدار فعلی در جدول settings است."""
from typing import NamedTuple, Optional
import sarfix_core as core


class Spec(NamedTuple):
    description: str
    default: str = ""               # خالی = پیش‌فرض از متغیر محیطی یا «تنظیم‌نشده»
    low: Optional[int] = None       # اگر low داشته باشد عددی است
    high: Optional[int] = None
    env: str = ""                   # نام ویژگی Cfg برای محدودیت‌هایی که پیش‌فرض‌شان از محیط می‌آید
    unit: int = 1                   # ضریب تبدیل مقدار پنل به واحد پایه


MB = 1024 ** 2

SPECS = {
    "open_public": Spec("باز بودن ربات برای عموم (0/1)؛ خالی = متغیر OPEN_TO_PUBLIC"),
    "cost_percent": Spec("درصد هزینه پیش از محاسبه‌ی پورسانت", "0", 0, 100),
    "ref_levels": Spec("درصد پورسانت سطح‌ها، مثل 10,5؛ خالی = بدون پورسانت"),
    "max_bots_per_user": Spec("سقف ربات فرزند هر کاربر", "3", 0, 1000),
    "min_withdraw": Spec("حداقل برداشت", "0", 0, 10 ** 12),
    "rate_per_minute": Spec("سقف درخواست هر کاربر در دقیقه", "20", 0, 1000),
    "payment_info": Spec("راهنمای واریز؛ تا خالی است شارژ کیف پول غیرفعال است"),
    "support": Spec("متن پشتیبانی"),
    "currency": Spec("واحد پول", "تومان"),
    "free_daily_mb": Spec("سهمیه‌ی رایگان روزانه (مگابایت)؛ volume پلن free مقدم است",
                          low=0, high=1024 * 1024, env="free_daily", unit=MB),
    "max_file_mb": Spec("سقف حجم هر فایل (مگابایت)؛ max_file_mb پلن مقدم است",
                        low=1, high=4096, env="max_file", unit=MB),
    "public_ttl_hours": Spec("اعتبار لینک عمومی (ساعت)", low=1, high=720, env="public_ttl", unit=3600),
    "private_ttl_minutes": Spec("اعتبار لینک خصوصی (دقیقه)", low=1, high=1440, env="private_ttl", unit=60),
    "private_max_downloads": Spec("دفعات دانلود لینک خصوصی", low=1, high=100, env="private_max"),
    "max_queue_jobs": Spec("سقف کل دانلودهای در صف و در حال اجرا؛ بیشتر از آن «سرور شلوغ است»", "20", 1, 500),
    "download_timeout_minutes": Spec("مهلت هر تلاش دانلود (دقیقه)", "30", 1, 600),
    "retry_count": Spec("تلاش دوباره پس از خطای گذرا", "2", 0, 5),
    "max_active_links": Spec("سقف لینک فعال و دانلود جاری هر کاربر", "20", 1, 1000),
    "max_concurrent": Spec("دانلود هم‌زمان کل سرویس", low=1, high=10, env="max_concurrent"),
}


def levels(text):
    try:
        return [int(x) for x in text.split(",") if x.strip()]
    except ValueError:
        raise core.UserError("مثال درست: 10,5")


def validate(key, value):
    """مقدار تمیزشده، یا UserError."""
    spec = SPECS.get(key)
    if not spec:
        raise core.UserError("تنظیم ناشناخته")
    value = str(value).strip()
    if not value:
        return ""
    if key == "open_public" and value not in ("0", "1"):
        raise core.UserError("فقط 0 یا 1")
    if key == "ref_levels":
        parts = levels(value)
        if any(p < 0 for p in parts) or sum(parts) > 100:
            raise core.UserError("مجموع درصدها باید بین ۰ و ۱۰۰ باشد.")
    if spec.low is not None:
        if not value.isdecimal() or not spec.low <= int(value) <= spec.high:
            raise core.UserError(f"عدد نامعتبر؛ بازه‌ی مجاز {spec.low} تا {spec.high}")
        value = str(int(value))
    return value
