"""
📣 Channel Added

Bot ko kisi CHANNEL mein admin banate hi, jisne admin banaya use private chat mein channel ka
naam + ID ka message mil jaata hai (aur route banane ka /set command, copy karne layak).

Yeh file plugin ki tarah apne-aap load hoti hai — koi aur file nahi badli.
"""
import html
import logging

from pyrogram import Client, enums

import config as cfg
from Mrn_OfficialXForward import ui
from Mrn_OfficialXForward.ui import esc, code, screen, kv, quote

logger = logging.getLogger(__name__)
HTML = enums.ParseMode.HTML


def channel_added_text(title: str, chat_id: int) -> str:
    """Message ka text (HTML) — bot ke baaki messages jaisi style mein."""
    return ui.finish(screen(
        "✅", "Bot added as admin",
        quote(kv("Channel", esc(title)) + "\n" + kv("ID", code(chat_id))),
        "Route banane ke liye: " + code(f"/set {chat_id} target"),
    ))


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
                who = f"\n\n<b>Added by · {html.escape(name)} ({adder.id})</b>"
            await _dm(client, owner, text + who)
    except Exception as e:
        logger.warning(f"channel-added handler failed: {type(e).__name__}: {e}")
