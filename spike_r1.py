# آزمایش R1: آیا ربات می‌تواند پیام کانال عمومی تلگرام را بگیرد؟
# اجرا (Colab یا Codespaces؛ api.telegram.org باید در دسترس باشد):
#   pip install requests
#   BOT_TOKEN=... CHAT_ID=... CHANNEL=@نام_کانال MSG_ID=123 python spike_r1.py
# CHAT_ID: آیدی عددی خودت (قبلش به ربات /start بزن). MSG_ID: پیامی با فایل در کانال عمومی.
import os, sys, json, requests

tok, chat = os.environ["BOT_TOKEN"], os.environ["CHAT_ID"]
chan, mid = os.environ["CHANNEL"], int(os.environ["MSG_ID"])
api = os.environ.get("API", "https://api.telegram.org") + f"/bot{tok}/"

def call(method, **p):
    try:
        r = requests.post(api + method, json=p, timeout=60).json()
    except Exception as e:
        return {"ok": False, "description": f"{type(e).__name__}: {e}"}
    return r

me = call("getMe")
print("1) getMe:", "OK @" + me["result"]["username"] if me.get("ok") else me)

fw = call("forwardMessage", chat_id=chat, from_chat_id=chan, message_id=mid)
print("2) forwardMessage:", "OK" if fw.get("ok") else "FAIL → " + str(fw.get("description")))
fid = None
if fw.get("ok"):
    m = fw["result"]
    for kind in ("document", "video", "audio", "voice", "animation", "photo"):
        if kind in m:
            obj = m[kind][-1] if kind == "photo" else m[kind]
            fid = obj["file_id"]
            print(f"   نوع: {kind} | حجم: {obj.get('file_size')} | file_id دارد: بله")
            break
    else:
        print("   پیام فایل ندارد (متن)")

cp = call("copyMessage", chat_id=chat, from_chat_id=chan, message_id=mid)
print("3) copyMessage:", "OK (فقط message_id برمی‌گرداند)" if cp.get("ok") else "FAIL → " + str(cp.get("description")))

if fid:
    gf = call("getFile", file_id=fid)
    print("4) getFile:", "OK" if gf.get("ok") else "FAIL → " + str(gf.get("description")), "(روی سرور ابری سقف ۲۰ مگ است)")

print("\nنتیجه R1:", "عملی ✅ (forward + file_id کار کرد)" if fid else "تأیید نشد ❌ (خروجی بالا را برای من بفرست)")
