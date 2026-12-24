import os
import time
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pymongo import MongoClient
from pyrogram import Client, filters, enums
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from i18n_data import I18N

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ["BOT_TOKEN"]
DB_URL = os.environ["DB_URL"]
ENV_ADMIN = os.environ.get("ADMIN", "").strip()
PORT = int(os.environ.get("PORT", "10000"))

MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB
TMP_DIR = "tmp_work"
os.makedirs(TMP_DIR, exist_ok=True)

mongo = MongoClient(DB_URL)
db_col = mongo["tg_file_manager"]["bot_state"]

DEFAULT_DB = {
    "_id": "main",
    "admin": ENV_ADMIN if ENV_ADMIN else None,
    "ad_url": "https://YOUR-BLOG.blogspot.com/",
    "users": {},
}


def load_db():
    doc = db_col.find_one({"_id": "main"})
    if not doc:
        db_col.insert_one(dict(DEFAULT_DB))
        doc = dict(DEFAULT_DB)
    if ENV_ADMIN and not doc.get("admin"):
        doc["admin"] = ENV_ADMIN
        save_db(doc)
    return doc


def save_db(doc):
    db_col.replace_one({"_id": "main"}, doc, upsert=True)


def get_user_state(uid: str):
    doc = db_col.find_one({"_id": f"user_{uid}"}) or {}
    return doc


def save_user_state(uid: str, updates: dict):
    db_col.update_one({"_id": f"user_{uid}"}, {"$set": updates}, upsert=True)


def get_lang(doc, uid: str) -> str:
    return (doc.get("users", {}).get(uid) or {}).get("lang") or "bn"


def is_admin_user(doc, uid: str) -> bool:
    return str(doc.get("admin") or "") == str(uid)


def start_health_server():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")

        def log_message(self, *args):
            pass

    threading.Thread(target=lambda: HTTPServer(("0.0.0.0", PORT), Handler).serve_forever(), daemon=True).start()


app = Client(
    "file_manager_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    workdir=".",
)


@app.on_message(filters.private & filters.command("start"))
async def cmd_start(client, message):
    uid = str(message.from_user.id)
    now = time.time()
    doc = load_db()
    params = message.command[1].strip() if len(message.command) > 1 else ""

    if uid not in doc["users"]:
        doc["users"][uid] = {
            "name": message.from_user.first_name or "User",
            "refby": None,
            "refs": 0,
            "adfree": 0,
            "adseen": False,
            "lang": None,
        }
        if params and params != uid and params in doc["users"]:
            doc["users"][uid]["refby"] = params
            ref_u = doc["users"][params]
            ref_u["refs"] = ref_u.get("refs", 0) + 1
            ref_u["adfree"] = max(ref_u.get("adfree", 0), now) + 86400
            try:
                await client.send_message(
                    int(params),
                    f"🎉 নতুন একজন আপনার রেফারে যোগ দিয়েছে!\n👥 মোট রেফার: {ref_u['refs']}\n🎁 আরো ১ দিন অ্যাড-মুক্ত",
                )
            except Exception:
                pass
        save_db(doc)

    user = doc["users"][uid]
    lang = get_lang(doc, uid)
    T = I18N[lang]

    if not user.get("adseen"):
        user["adseen"] = True
        save_db(doc)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(T["watch_ad"], url=doc.get("ad_url") or "https://t.me")],
            [InlineKeyboardButton(T["cont"], callback_data="lang")],
        ])
        await message.reply_text(T["welcome_ad"], reply_markup=kb)
    elif not user.get("lang"):
        await show_lang_picker(message)
    else:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(T["btn_menu"], callback_data="menu")]])
        await message.reply_text(T["menu"], reply_markup=kb)


async def show_lang_picker(target):
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("বাংলা", callback_data="setlang bn"),
            InlineKeyboardButton("English", callback_data="setlang en"),
        ],
        [
            InlineKeyboardButton("हिन्दी", callback_data="setlang hi"),
            InlineKeyboardButton("العربية", callback_data="setlang ar"),
        ],
    ])
    text = "🌐 ভাষা বেছে নিন / Choose language / भाषा चुनें / اختر اللغة"
    if hasattr(target, "reply_text"):
        await target.reply_text(text, reply_markup=kb)
    else:
        await target.edit_message_text(text, reply_markup=kb)


@app.on_message(filters.private & filters.command("lang"))
async def cmd_lang(client, message):
    await show_lang_picker(message)


async def send_menu(client, chat_id: int, uid: str):
    doc = load_db()
    T = I18N[get_lang(doc, uid)]
    me = await client.get_me()
    rows = [
        [InlineKeyboardButton(T["post"], callback_data="post")],
        [
            InlineKeyboardButton(T["addch"], callback_data="addch"),
            InlineKeyboardButton(T["mychans"], callback_data="mychans"),
        ],
        [InlineKeyboardButton(T["ref"], callback_data="ref")],
        [InlineKeyboardButton(T["botadmin"], url=f"https://t.me/{me.username}?startchannel&admin=post_messages")],
    ]
    if doc.get("admin") is None:
        rows.append([InlineKeyboardButton(T["setadmin"], callback_data="setadmin")])
    if is_admin_user(doc, uid):
        rows.append([InlineKeyboardButton(T["admin_btn"], callback_data="admin")])
    await client.send_message(chat_id, T["menu"], reply_markup=InlineKeyboardMarkup(rows))


async def send_admin_panel(client, chat_id: int, uid: str):
    doc = load_db()
    T = I18N[get_lang(doc, uid)]
    if not is_admin_user(doc, uid):
        await client.send_message(chat_id, T["admin_only"])
        return
    now = time.time()
    users = doc.get("users", {})
    total_refs = sum(v.get("refs", 0) for v in users.values())
    active = sum(1 for v in users.values() if v.get("adfree", 0) > now)
    top = sorted(users.items(), key=lambda kv: kv[1].get("refs", 0), reverse=True)[:10]
    lines = [f"{i+1}. {v.get('name','User')} — {v.get('refs',0)}" for i, (_, v) in enumerate(top) if v.get("refs", 0) > 0]
    text = T["admin_stats"].format(u=len(users), r=total_refs, a=active, top="\n".join(lines) or T["no_top"])
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(T["adlink_btn"], callback_data="adlink")],
        [InlineKeyboardButton(T["allrefs_btn"], callback_data="allrefs")],
        [InlineKeyboardButton(T["refresh"], callback_data="admin")],
    ])
    await client.send_message(chat_id, text, reply_markup=kb)


@app.on_callback_query()
async def on_callback(client, cb):
    uid = str(cb.from_user.id)
    data = cb.data or ""
    doc = load_db()
    T = I18N[get_lang(doc, uid)]
    ust = get_user_state(uid)

    if data == "lang":
        await show_lang_picker(cb.message)
    elif data.startswith("setlang "):
        lang = data.split(" ", 1)[1].strip()
        if lang in I18N:
            doc["users"].setdefault(uid, {"name": cb.from_user.first_name or "User", "refs": 0, "adfree": 0, "adseen": True})
            doc["users"][uid]["lang"] = lang
            save_db(doc)
            T = I18N[lang]
            await cb.message.reply_text(
                T["lang_set"],
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(T["btn_menu"], callback_data="menu")]]),
            )
    elif data == "menu":
        await send_menu(client, cb.message.chat.id, uid)
    elif data == "setadmin":
        if doc.get("admin") is None:
            doc["admin"] = uid
            save_db(doc)
            await cb.message.reply_text(T["admin_set"])
        else:
            await cb.message.reply_text(T["admin_exists"])
    elif data == "admin":
        await send_admin_panel(client, cb.message.chat.id, uid)
    elif data == "adlink":
        if not is_admin_user(doc, uid):
            await cb.message.reply_text(T["admin_only"])
        else:
            save_user_state(uid, {"state": "adlink"})
            await cb.message.reply_text(T["ad_ask"])
    elif data == "allrefs":
        if not is_admin_user(doc, uid):
            await cb.message.reply_text(T["admin_only"])
        else:
            users = doc.get("users", {})
            lines = [f"{v.get('name','User')} ({k}) — {v.get('refs',0)}" for k, v in sorted(users.items(), key=lambda kv: kv[1].get("refs", 0), reverse=True)]
            await cb.message.reply_text("\n".join(lines[:70]) or T["no_users"])
    elif data == "ref":
        user = doc.get("users", {}).get(uid)
        if not user:
            await cb.message.reply_text(T["ref_need_start"])
        else:
            me = await client.get_me()
            link = f"https://t.me/{me.username}?start={uid}"
            left = round((user.get("adfree", 0) - time.time()) / 86400, 1) if user.get("adfree", 0) > time.time() else 0
            await cb.message.reply_text(T["refer_info"].format(link=link, n=user.get("refs", 0), d=left))
    elif data == "mychans":
        chans = ust.get("channels") or []
        me = await client.get_me()
        lines = []
        for cid, title in chans:
            try:
                bot_m = await client.get_chat_member(cid, me.id)
                you_m = await client.get_chat_member(cid, int(uid))
                if you_m.status in (enums.ChatMemberStatus.OWNER, enums.ChatMemberStatus.ADMINISTRATOR):
                    ok = "✅" if bot_m.status == enums.ChatMemberStatus.ADMINISTRATOR else "⚠️"
                    lines.append(f"{ok} {title}")
            except Exception:
                pass
        await cb.message.reply_text((T["my_chans"] + "\n" + "\n".join(lines)) if lines else T["my_none"])
    elif data == "addch":
        save_user_state(uid, {"state": "channel"})
        await cb.message.reply_text(T["channel_ask"])
    elif data == "rename":
        save_user_state(uid, {"state": "name"})
        await cb.message.reply_text(T["rename_ask"])
    elif data == "cancel":
        cleanup_user_files(uid, ust)
        save_user_state(uid, {"state": "", "file": None, "ready_path": None, "ready_name": None, "selected": []})
        await cb.message.reply_text(T["cancel_done"])
    elif data == "post":
        chans = ust.get("channels") or []
        if not chans:
            await cb.message.reply_text(T["no_channel"])
        else:
            save_user_state(uid, {"selected": []})
            rows = [[InlineKeyboardButton(f"⬜ {title}", callback_data=f"sel {cid}")] for cid, title in chans]
            rows.append([InlineKeyboardButton(T["publish_btn"], callback_data="send")])
            await cb.message.reply_text(T["select_channel"], reply_markup=InlineKeyboardMarkup(rows))
    elif data.startswith("sel "):
        target_id = data.split(" ", 1)[1].strip()
        chans = ust.get("channels") or []
        selected = list(ust.get("selected") or [])
        if target_id in selected:
            selected.remove(target_id)
        else:
            selected.append(target_id)
        save_user_state(uid, {"selected": selected})
        rows = [
            [InlineKeyboardButton(f"{'✅' if str(cid) in selected else '⬜'} {title}", callback_data=f"sel {cid}")]
            for cid, title in chans
        ]
        rows.append([InlineKeyboardButton(T["publish_btn"], callback_data="send")])
        await cb.message.edit_reply_markup(InlineKeyboardMarkup(rows))
    elif data == "send":
        ready = ust.get("ready_path") or (ust.get("file") or {}).get("local_path")
        selected = ust.get("selected") or []
        if not ready:
            await cb.message.reply_text(T["need_file"])
        elif not selected:
            await cb.message.reply_text(T["need_channel"])
        elif is_admin_user(doc, uid):
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(T["publish_btn"], callback_data="publish")]])
            await cb.message.reply_text(T["admin_free"], reply_markup=kb)
        else:
            user = doc.get("users", {}).get(uid) or {}
            ref_active = user.get("adfree", 0) > time.time()
            ref_btn = InlineKeyboardButton(T["refer_post_btn"], callback_data="publish") if ref_active else InlineKeyboardButton(T["refer_get_btn"], callback_data="ref")
            kb = InlineKeyboardMarkup([
                [ref_btn],
                [InlineKeyboardButton(T["ad_post_btn"], callback_data="adpost")],
                [InlineKeyboardButton(T["cancel_btn"], callback_data="cancel")],
            ])
            await cb.message.reply_text(T["pick_method"], reply_markup=kb)
    elif data == "adpost":
        ad_url = doc.get("ad_url") or ""
        if not ad_url:
            save_user_state(uid, {"free": True})
            kb = InlineKeyboardMarkup([[InlineKeyboardButton(T["publish_btn"], callback_data="publish")]])
            await cb.message.reply_text(T["ad_none"], reply_markup=kb)
        else:
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(T["watch_ad"], url=ad_url)],
                [InlineKeyboardButton(T["publish_btn"], callback_data="publish")],
            ])
            await cb.message.reply_text(T["ad_before_post"], reply_markup=kb)
    elif data == "publish":
        user = doc.get("users", {}).get(uid) or {}
        ref_active = user.get("adfree", 0) > time.time()
        free = bool(ust.get("free"))
        if not (free or is_admin_user(doc, uid) or ref_active):
            # Web/Pyrogram-এ tbcads নেই; লিংক থাকলে এক ক্লিকে অনুমোদনের জন্য free flag সেট করা হয়
            save_user_state(uid, {"free": True})
        save_user_state(uid, {"free": False})

        ust = get_user_state(uid)
        file_path = ust.get("ready_path") or (ust.get("file") or {}).get("local_path")
        thumb_path = ust.get("thumb_path")
        selected = ust.get("selected") or []
        chans = ust.get("channels") or []

        if not file_path or not os.path.exists(file_path) or not selected:
            await cb.message.reply_text(T["need_channel"])
            return

        result = ""
        for cid, title in chans:
            if str(cid) in selected:
                try:
                    you_m = await client.get_chat_member(cid, int(uid))
                    if you_m.status in (enums.ChatMemberStatus.OWNER, enums.ChatMemberStatus.ADMINISTRATOR):
                        await client.send_document(
                            chat_id=cid,
                            document=file_path,
                            thumb=thumb_path if (thumb_path and os.path.exists(thumb_path)) else None,
                        )
                        result += f"{T['pub_ok']}{title}\n"
                    else:
                        result += f"❌ {title} ({T['pub_not_admin']})\n"
                except Exception:
                    result += f"❌ {title} ({T['pub_perm']})\n"

        save_user_state(uid, {"selected": []})
        await cb.message.reply_text(result or T["done_none"])

    await cb.answer()


def cleanup_user_files(uid: str, ust: dict):
    folder = os.path.join(TMP_DIR, uid)
    if os.path.exists(folder):
        shutil.rmtree(folder, ignore_errors=True)


@app.on_message(filters.private)
async def on_private_msg(client, message):
    uid = str(message.from_user.id)
    doc = load_db()
    T = I18N[get_lang(doc, uid)]
    ust = get_user_state(uid)
    state = ust.get("state") or ""
    msg_text = (message.text or "").strip()

    # 1. Admin link update
    if state == "adlink" and is_admin_user(doc, uid) and msg_text:
        if msg_text.startswith("http"):
            doc["ad_url"] = msg_text
            save_db(doc)
            save_user_state(uid, {"state": ""})
            await message.reply_text(T["ad_set"])
        else:
            await message.reply_text(T["ad_ask"])
        return

    # 2. Add channel
    if state == "channel":
        cid = None
        if message.forward_from_chat:
            cid = message.forward_from_chat.id
        elif msg_text.startswith("@") or msg_text.startswith("-100"):
            cid = msg_text
        if not cid:
            await message.reply_text(T["channel_ask"])
            return
        try:
            chat = await client.get_chat(cid)
            me = await client.get_me()
            bot_m = await client.get_chat_member(chat.id, me.id)
            you_m = await client.get_chat_member(chat.id, int(uid))
            if bot_m.status != enums.ChatMemberStatus.ADMINISTRATOR:
                await message.reply_text(T["channel_err"])
            elif you_m.status not in (enums.ChatMemberStatus.OWNER, enums.ChatMemberStatus.ADMINISTRATOR):
                await message.reply_text(T["not_admin_ch"])
            else:
                chans = [c for c in (ust.get("channels") or []) if c[0] != chat.id]
                chans.append([chat.id, chat.title])
                save_user_state(uid, {"channels": chans, "state": ""})
                await message.reply_text(T["channel_added"] + chat.title)
        except Exception:
            await message.reply_text(T["channel_err"])
        return

    # 3. Thumbnail photo
    if message.photo:
        user_dir = os.path.join(TMP_DIR, uid)
        os.makedirs(user_dir, exist_ok=True)
        thumb_path = os.path.join(user_dir, "thumb.jpg")
        await message.download(file_name=thumb_path)
        save_user_state(uid, {"thumb_path": thumb_path})
        await message.reply_text(T["thumb_saved"])
        return

    # 4. Media / Document file
    media = message.document or message.video or message.animation or message.audio or message.voice
    if media:
        size = getattr(media, "file_size", 0) or 0
        if size > MAX_FILE_BYTES:
            await message.reply_text(T["too_big"])
            return
        orig_name = getattr(media, "file_name", None) or "file.bin"
        user_dir = os.path.join(TMP_DIR, uid)
        os.makedirs(user_dir, exist_ok=True)
        local_path = os.path.join(user_dir, orig_name)
        status = await message.reply_text(T["posting"])
        await message.download(file_name=local_path)
        save_user_state(uid, {
            "file": {"name": orig_name, "local_path": local_path},
            "ready_path": local_path,
            "state": "",
        })
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(T["rename_btn"], callback_data="rename")],
            [InlineKeyboardButton(T["post"], callback_data="post")],
            [InlineKeyboardButton(T["cancel_btn"], callback_data="cancel")],
        ])
        await status.edit_text(T["file_got"] + orig_name, reply_markup=kb)
        return

    # 5. Rename + re-upload with thumbnail
    if state == "name" and msg_text:
        finfo = ust.get("file") or {}
        old_path = finfo.get("local_path")
        old_name = finfo.get("name") or "file"
        if not old_path or not os.path.exists(old_path):
            await message.reply_text(T["need_file"])
            return
        ext = ("." + old_name.split(".")[-1]) if "." in old_name else ""
        new_name = msg_text
        if ext and not new_name.lower().endswith(ext.lower()):
            new_name += ext
        new_path = os.path.join(TMP_DIR, uid, new_name)
        os.replace(old_path, new_path)
        thumb_path = ust.get("thumb_path")
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(T["post"], callback_data="post")]])
        sent = await client.send_document(
            chat_id=int(uid),
            document=new_path,
            thumb=thumb_path if (thumb_path and os.path.exists(thumb_path)) else None,
            reply_markup=kb,
        )
        save_user_state(uid, {
            "file": {"name": new_name, "local_path": new_path},
            "ready_path": new_path,
            "ready_file_id": sent.document.file_id if sent.document else None,
            "state": "",
        })
        return

    await message.reply_text(T["send_help"])


if __name__ == "__main__":
    start_health_server()
    app.run()
