"""
🔤 Font — poore bot ka font /font se badlo (sirf owner). Choice MongoDB mein save hoti hai,
bot restart par bhi wahi font rehta hai. Pehli baar ka default: Small Caps (env BOT_FONT se bhi set ho sakta hai).
"""
import logging

from pyrogram import Client, filters, enums

import config as cfg
from Mrn_OfficialXForward import database, ui
from Mrn_OfficialXForward.ui import btn, kb

logger = logging.getLogger(__name__)
HTML = enums.ParseMode.HTML
_col = database.db["bot_style"]


async def load_font():
    """bot.py Bot.start() se bulaya jaata hai: saved font wapas lagao."""
    doc = await _col.find_one({"_id": "font"})
    if doc and ui.set_font(doc.get("key", "")):
        logger.info(f"Bot font: {ui.get_font()}")


def _text() -> str:
    current = ui.get_font()
    lines = [ui.finish(ui.head("🔤", "Font")), ""]
    for key, name in ui.FONTS.items():
        mark = "✅ " if key == current else ""
        lines.append(f"{mark}<b>{name}</b>\n{ui.font_sample(key)}\n")
    lines.append(ui.finish("<i>Tap a style to use it everywhere in the bot.</i>"))
    return "\n".join(lines)


def _markup():
    current = ui.get_font()
    rows = [[btn(("✅ " if k == current else "") + n, f"font:{k}")] for k, n in ui.FONTS.items()]
    return kb(*rows, [btn("✖️ Close", "menu:close")])


def _is_owner(user_id: int) -> bool:
    return bool(cfg.OWNER_ID) and user_id == cfg.OWNER_ID


@Client.on_message(filters.command("font") & filters.private)
async def cmd_font(client, message):
    if not _is_owner(message.from_user.id):
        return await message.reply_text(ui.finish("⛔ <b>Only the owner can change the font.</b>"), parse_mode=HTML)
    await message.reply_text(_text(), parse_mode=HTML, reply_markup=_markup(), disable_web_page_preview=True)


@Client.on_callback_query(filters.regex(r"^font:(.+)$"))
async def cb_font(client, cq):
    if not _is_owner(cq.from_user.id):
        return await cq.answer("Only the owner can do this.", show_alert=True)
    key = cq.matches[0].group(1)
    if not ui.set_font(key):
        return await cq.answer()
    await _col.update_one({"_id": "font"}, {"$set": {"key": key}}, upsert=True)
    await cq.answer("Font changed ✅")
    try:
        await cq.message.edit_text(_text(), parse_mode=HTML, reply_markup=_markup(), disable_web_page_preview=True)
    except Exception as e:
        logger.debug(f"font menu edit skipped: {e}")
