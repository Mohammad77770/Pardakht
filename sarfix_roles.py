# -*- coding: utf-8 -*-
"""SARFIX — نقش‌ها و مجوزهای مدیران پلتفرم (فقط ربات مادر).
مالک (OWNER_ID) همه‌ی مجوزها را دارد و در دیتابیس ثبت نمی‌شود. مدیریت نقش‌ها، Reader و راهنمای واریز
فقط با مالک است و قابل واگذاری نیست."""

PERMISSIONS = {
    "users.view": "مشاهده‌ی کاربران",
    "users.block": "مسدودسازی",
    "users.note": "ثبت یادداشت",
    "finance.view": "مشاهده‌ی مالی",
    "finance.approve": "تأیید پرداخت و برداشت",
    "finance.refund": "بازپرداخت",
    "plans.manage": "مدیریت پلن و تخفیف",
    "bots.view": "مشاهده‌ی ربات‌ها",
    "bots.manage": "مسدودکردن ربات‌ها",
    "channels.manage": "مجوز کانال‌ها",
    "downloads.manage": "ابطال لینک‌ها",
    "broadcast.send": "پیام همگانی",
    "reports.view": "مشاهده‌ی آمار",
    "settings.manage": "تنظیمات",
    "audit.view": "گزارش عملیات مدیران",
    "system.backup": "پشتیبان‌گیری",
}

# نقش = (عنوان، مجوزهای پیش‌فرض)؛ مالک می‌تواند مجوز هر مدیر را جداگانه تغییر دهد
ROLES = {
    "super_admin": ("مدیر ارشد", tuple(PERMISSIONS)),
    "admin": ("مدیر", ("users.view", "users.block", "users.note", "finance.view", "plans.manage", "bots.view",
                       "bots.manage", "downloads.manage", "broadcast.send", "reports.view")),
    "finance": ("مدیر مالی", ("users.view", "finance.view", "finance.approve", "finance.refund", "reports.view")),
    "support": ("مدیر پشتیبانی", ("users.view", "users.note")),
    "technical": ("مدیر فنی", ("bots.view", "bots.manage", "downloads.manage", "reports.view", "system.backup")),
    "moderator": ("ناظر", ("users.view", "users.block", "downloads.manage")),
    "readonly": ("فقط مشاهده", ("users.view", "finance.view", "bots.view", "reports.view", "audit.view")),
}
