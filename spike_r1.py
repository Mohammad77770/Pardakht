# آزمایش R1 (نسخه‌ی ۲ با عیب‌یابی): آیا ربات می‌تواند پیام کانال عمومی تلگرام را بگیرد؟
# متغیرها: BOT_TOKEN, CHAT_ID, CHANNEL (@name), MSG_ID
import os, requests

tok, chat = os.environ["BOT_TOKEN"], os.environ["CHAT_ID"]
chan, mid = os.environ["CHANNEL"].strip(), int(os.environ["MSG_ID"])
api = os.environ.get("API", "https://api.telegram.org") + f"/bot{tok}/"

def call(method, **p):
    try:
        return requests.post(api + method, json=p, timeout=60).json()
    except Exception as e:
        return {"ok": False, "description": f"{type(e).__name__}: {e}"}

me = call("getMe")
print("1) getMe:", "OK @" + me["result"]["username"] if me.get("ok") else me)

gc = call("getChat", chat_id=chan)
if gc.get("ok"):
    r = gc["result"]
    print(f"2) getChat: OK | نوع: {r.get('type')} | عنوان: {r.get('title')} | محتوای محافظت‌شده: {r.get('has_protected_content', False)}")
else:
    print("2) getChat: FAIL →", gc.get("description"), "(کانال عمومی نیست یا اسمش اشتباه است)")

fid, used = None, None
for m in [mid] + [mid + d for d in (-1, 1, -2, 2, 3, -3)]:
    fw = call("forwardMessage", chat_id=chat, from_chat_id=chan, message_id=m)
    if not fw.get("ok"):
        print(f"3) forwardMessage id={m}: FAIL → {fw.get('description')}")
        continue
    msg = fw["result"]
    kind = next((k for k in ("document", "video", "audio", "voice", "animation", "photo") if k in msg), None)
    if kind:
        obj = msg[kind][-1] if kind == "photo" else msg[kind]
        fid, used = obj["file_id"], m
        print(f"3) forwardMessage id={m}: OK | نوع: {kind} | حجم: {obj.get('file_size')}")
        break
    print(f"3) forwardMessage id={m}: OK ولی پیام فایل ندارد (متن)")

if fid:
    gf = call("getFile", file_id=fid)
    print("4) getFile:", "OK" if gf.get("ok") else "FAIL → " + str(gf.get("description")), "(روی سرور ابری سقف ۲۰ مگ است)")
print("\nنتیجه R1:", "عملی ✅ (forward + file_id کار کرد)" if fid else "تأیید نشد ❌ (خروجی بالا را برای من بفرست)")
