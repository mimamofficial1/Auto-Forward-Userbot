"""
🖼 Panel — settings screens ke upar image.

• Settings ek PHOTO message hota hai (image + caption + buttons). Har submenu usi message ka caption
  edit karta hai, isliye Back / Next dabane par image kabhi nahi hatti.
• Telegram caption 1024 akshar se zyada nahi leta. Lamba text ho (jaise words ki list) to caption chhota
  karke image ke saath dikhate hain aur "Full Text" button deta hai — poora text naye message mein aata hai.
• Start par wapas jaate waqt image bhi Start wali ho jaati hai (edit_media).
• Image URL se na aaye (host Telegram ko block kare) to bot khud download karke upload karta hai, aur
  pehli baar chalne ke baad file_id yaad rakhta hai — phir URL ki zaroorat nahi.
• Kuch bhi fail ho to settings text message ban kar dikhti hain — menu kabhi band nahi hota.
"""
import io
import logging
import os
import time
import uuid

from pyrogram import Client, filters, enums
from pyrogram.types import InlineKeyboardMarkup, InputMediaPhoto

from Mrn_OfficialXForward import ui
from Mrn_OfficialXForward.ui import btn

logger = logging.getLogger(__name__)
HTML = enums.ParseMode.HTML

SETTINGS_IMAGE = os.environ.get("SETTINGS_IMAGE", "https://i.ibb.co/xKCvRLVG/photo-AQADdx-Nr-Gzbss-FR.jpg")

_file_ids: dict = {}        # image url -> Telegram file_id (pehli baar bhejne ke baad)
_bad_until: dict = {}       # image url -> time tak URL se bhejna band (baar-baar fail na ho)
_full: dict = {}            # token -> poora text ("Full Text" button ke liye)
_FULL_KEEP = 300


# ═══════════════════════ image source ═══════════════════════
async def _download(url: str):
    """URL se image khud download karo (Telegram ka fetcher block ho to bhi chale)."""
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
        async with s.get(url) as r:
            r.raise_for_status()
            data = await r.read()
    if not data or len(data) > 8 * 1024 * 1024:
        raise ValueError("bad image size")
    bio = io.BytesIO(data)
    bio.name = "panel.jpg"
    return bio


def _remember(sent, url: str):
    try:
        if sent and getattr(sent, "photo", None):
            _file_ids[url] = sent.photo.file_id
    except Exception:
        pass


async def _send_photo(message, url: str, caption: str, markup):
    """Photo bhejo: file_id -> URL -> download+upload. Teeno fail hon to exception."""
    last = None
    attempts = []
    if url in _file_ids:
        attempts.append(("id", _file_ids[url]))
    if _bad_until.get(url, 0) < time.time():
        attempts.append(("url", url))
    attempts.append(("upload", None))
    for kind, src in attempts:
        try:
            if kind == "upload":
                src = await _download(url)
            sent = await message.reply_photo(photo=src, caption=caption, parse_mode=HTML, reply_markup=markup)
            _remember(sent, url)
            return sent
        except Exception as e:
            last = e
            logger.warning(f"panel photo via {kind} failed: {type(e).__name__}: {e}")
            if kind == "url":
                _bad_until[url] = time.time() + 600
            if kind == "id":
                _file_ids.pop(url, None)
    raise last


# ═══════════════════════ "Full Text" overflow ═══════════════════════
def _with_full_button(markup, raw_text: str):
    token = uuid.uuid4().hex[:10]
    _full[token] = raw_text
    while len(_full) > _FULL_KEEP:
        _full.pop(next(iter(_full)))
    row = [btn("📄 Full Text", f"pfull:{token}")]
    rows = list(markup.inline_keyboard) if markup else []
    rows.insert(max(len(rows) - 1, 0), row)       # Back/Close wali last row ke upar
    return InlineKeyboardMarkup(rows)


def _fit(text: str, markup):
    """(caption_html, markup) — lamba ho to chhota caption + Full Text button."""
    body = ui.finish(text)
    cap, cut = ui.fit_caption(body)
    if cut:
        markup = _with_full_button(markup, text)
    return cap, markup


@Client.on_callback_query(filters.regex(r"^pfull:(.+)$"))
async def cb_full_text(client, cq):
    raw = _full.get(cq.matches[0].group(1))
    if raw is None:
        return await cq.answer("This text has expired. Open the menu again.", show_alert=True)
    await cq.answer()
    from Mrn_OfficialXForward.helper import send_long
    await send_long(cq.message, raw)


# ═══════════════════════ send / edit ═══════════════════════
async def send_settings(message, text: str, markup=None, image: str = None):
    """Settings panel ko image ke saath bhejo (fail ho to simple text message)."""
    url = image or SETTINGS_IMAGE
    cap, markup2 = _fit(text, markup)
    try:
        return await _send_photo(message, url, cap, markup2)
    except Exception as e:
        logger.error(f"panel: could not send image, falling back to text: {type(e).__name__}: {e}")
        return await message.reply_text(ui.finish(text), parse_mode=HTML, reply_markup=markup,
                                        disable_web_page_preview=True)


async def _quiet(coro):
    try:
        return await coro
    except Exception as e:
        if type(e).__name__ == "MessageNotModified":      # same content dobara — koi baat nahi
            return None
        raise


async def edit_caption(message, text: str, markup=None):
    """Photo message ka caption badlo — image wahi rehti hai."""
    cap, markup2 = _fit(text, markup)
    return await _quiet(message.edit_caption(caption=cap, parse_mode=HTML, reply_markup=markup2))


async def edit_to_image(message, image: str, text: str, markup=None):
    """Photo message ki image + caption dono badlo (jaise settings -> start)."""
    cap, markup2 = _fit(text, markup)
    media_src = _file_ids.get(image, image)
    try:
        return await _quiet(message.edit_media(InputMediaPhoto(media=media_src, caption=cap, parse_mode=HTML),
                                               reply_markup=markup2))
    except Exception as e:
        logger.warning(f"panel edit_media failed ({type(e).__name__}: {e}); editing caption only")
        return await edit_caption(message, text, markup)


async def edit_by_id(client, chat_id: int, msg_id: int, text: str, markup=None, photo: bool = False):
    """chat_id/msg_id se edit (Old Forward ke progress card jaise jagah ke liye)."""
    if photo:
        cap, markup2 = _fit(text, markup)
        return await _quiet(client.edit_message_caption(chat_id, msg_id, cap, parse_mode=HTML, reply_markup=markup2))
    return await _quiet(client.edit_message_text(chat_id, msg_id, ui.finish(text), parse_mode=HTML,
                                                 reply_markup=markup, disable_web_page_preview=True))
