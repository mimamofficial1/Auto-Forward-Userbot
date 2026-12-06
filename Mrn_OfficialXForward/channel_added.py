"""
📣 Channel Added

Bot ko kisi CHANNEL mein admin banate hi, jisne admin banaya use private chat mein channel ka
naam + ID ka message mil jaata hai, aur us message mein likha `/connect <id>` command bhi kaam karta hai.

Yeh file plugin ki tarah apne-aap load hoti hai — koi aur file nahi badli.
"""
import html
import logging
import re
from datetime import datetime

from pyrogram import Client, filters, enums

import config as cfg
from Mrn_OfficialXForward import database
from Mrn_OfficialXForward.forward import chat_display_name
from Mrn_OfficialXForward.helper import send, smart_get_chat
from Mrn_OfficialXForward.ui import esc, code, note, screen, usage, kv, quote

logger = logging.getLogger(__name__)
HTML = enums.ParseMode.HTML

_connected = database.db["connected_channels"]


# ═══════════════════════ bot ko admin banaya gaya ═══════════════════════
def channel_added_text(title: str, chat_id: int) -> str:
    """Message ka text (HTML). Seedha, bina bold/styling ke — jaisa maanga gaya tha."""
    return (
        "Thank you for considering me to use in your channel:\n"
        f"{html.escape(str(title))}!\n"
        "If you want this channel as a source channel make sure to establish a connection "
        f"for future use, you use this command: <code>/connect {chat_id}</code>."
    )


async def _dm(client, user_id: int, text: str) -> bool:
    try:
        await client.send_message(user_id, text, parse_mode=HTML, disable_web_page_preview=True)
        return True
    except Exception as e:     # user ne bot /start nahi kiya / block kiya — Telegram DM nahi karne deta
        logger.info(f"channel-added DM to {user_id} failed: {type(e).__name__}: {e}")
        return False


@Client.on_chat_member_updated()
async def bot_became_admin(client, update):
    try:
        chat, new, old = update.chat, update.new_chat_member, update.old_chat_member
        if not chat or chat.type != enums.ChatType.CHANNEL or not new or not getattr(new, "user", None):
            return
        me = client.me or await client.get_me()
        if new.user.id != me.id:                                      # kisi aur ka status badla
            return
        if new.status != enums.ChatMemberStatus.ADMINISTRATOR:        # admin nahi bana (remove / member)
            return
        if old is not None and old.status == enums.ChatMemberStatus.ADMINISTRATOR:
            return                                                    # sirf permissions badli, dobara message nahi

        title = getattr(chat, "title", None) or str(chat.id)
        text = channel_added_text(title, chat.id)
        adder = update.from_user
        sent = bool(adder and not getattr(adder, "is_bot", False) and await _dm(client, adder.id, text))

        # jisne admin banaya usne bot /start nahi kiya ho to owner ko bata do (warna message kisi ko nahi milta)
        owner = cfg.OWNER_ID
        if not sent and owner and (not adder or adder.id != owner):
            who = ""
            if adder:
                name = f"{adder.first_name or ''} {adder.last_name or ''}".strip() or str(adder.id)
                who = f"\n\nAdded by: {html.escape(name)} ({adder.id})"
            await _dm(client, owner, text + who)
    except Exception as e:
        logger.warning(f"channel-added handler failed: {type(e).__name__}: {e}")


# ═══════════════════════ /connect ═══════════════════════
@Client.on_message(filters.command("connect") & filters.private)
async def cmd_connect(client, message):
    uid = message.from_user.id
    if len(message.command) < 2:
        rows = await _connected.find({"user_id": uid}).sort("connected_at", -1).to_list(length=50)
        if not rows:
            return await send(message, usage(
                "/connect channel", "Saves a channel so you can use it as a source later. Use its ID or @username.",
                "/connect -1001234567890"))
        lines = [f"{esc(r.get('title') or r['chat_id'])}\n{code(r['chat_id'])}" for r in rows]
        return await send(message, screen("🔗", "Connected channels", "\n\n".join(lines),
                                          hint="Use an ID in /set source target to create a route."))

    arg = message.command[1]
    ref = int(arg) if re.fullmatch(r"-?\d+", arg) else arg
    try:
        chat = await smart_get_chat(client, ref, uid)
    except Exception as e:
        return await send(message, note(
            "err", "Channel not accessible",
            "Make sure the bot is an admin there (or your account can see it), then try again.\n" + code(type(e).__name__)))
    if chat.type == enums.ChatType.PRIVATE or chat.type == enums.ChatType.BOT:
        return await send(message, note("warn", "That is not a channel", "Send a channel ID or @username."))

    title = chat_display_name(chat)
    await _connected.update_one(
        {"user_id": uid, "chat_id": chat.id},
        {"$set": {"title": title, "connected_at": datetime.utcnow()}}, upsert=True)
    await send(message, screen(
        "✅", "Channel connected",
        quote(kv("Channel", esc(title)) + "\n" + kv("ID", code(chat.id))),
        hint=f"Create a route with /set {chat.id} target."))
