import asyncio
import hashlib
import html as _html
import logging
import os
import re
import time
from collections import defaultdict
from pyrogram import Client, filters, enums
from pyrogram.types import InputMediaPhoto, InputMediaVideo, InputMediaAudio, InputMediaDocument
from pyrogram.errors import (FloodWait, RPCError, ChannelInvalid, ChannelPrivate, ChatAdminRequired,
                             PeerIdInvalid, BadRequest, MediaCaptionTooLong, MessageTooLong,
                             Forbidden, Unauthorized)
from Mrn_OfficialXForward import database
from Mrn_OfficialXForward import caption as caption_engine
from Mrn_OfficialXForward import smartdup
from Mrn_OfficialXForward.cover_copy import has_cover, copy_with_cover, COVER_SUPPORTED
import config as cfg

# ================= CONFIG =================
SINGLE_WAIT     = 0.3    # ⚡ Normal message ke baad itni der koi naya na aaye to forward
ALBUM_WAIT      = 0.8    # ⚡ Album ke items aate rehte hain — thoda zyada ruko taaki album poora ho
BUFFER_DELAY    = ALBUM_WAIT
MAX_BUFFER_WAIT = 3.0    # ⚡ Lagataar aate messages ko bhi max itni der se zyada nahi rokna
BUFFER_POLL     = 0.1    # ⚡ Kitni baar check karein ki ab forward kar sakte hain
QUEUE_WORKERS   = 5      # ⚡ pehle 3
TARGET_CONCURRENCY = 8   # ⚡ pehle 3 — zyada targets ek saath
MSG_DELAY       = 0.1
TARGET_DELAY    = 0.0    # ⚡ pehle 0.15 — ab worker agle batch ke liye turant free
MAX_RETRIES     = 3
NET_RETRIES     = 7      # network/server error pe ~1 minute tak koshish
# ⏳ Download-bots video upload karke ~3s BAAD edit karke cover lagate hain. Isliye bina-cover wale
# video ko itni der (max) rok ke rakhte hain; edit aate hi turant forward. 0 = band.
# Hosting Variables mein COVER_WAIT=... se badal sakte ho.
COVER_WAIT      = float(os.environ.get("COVER_WAIT", "10"))
# ==========================================

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

message_queue  = asyncio.Queue()
message_buffer = defaultdict(list)
buffer_tasks   = {}
buffer_timers  = {}   # ✅ NEW: tracks last message time per chat
_buffer_errors = defaultdict(int)   # source -> lagataar processing failures
_cover_wait: dict[int, dict[int, float]] = {}   # chat_id -> {msg_id: deadline} (cover ka intezaar)
_title_cache: dict[int, str] = {}   # ⚡ source chat ka naam — har batch pe get_chat network call nahi

# Dedup tracker
seen_message_ids: dict[int, set] = defaultdict(set)

# ✅ FIX: ek hi glitch pe mapping delete nahi hogi ab — sirf itni baar
# LAGATAAR real failure hone ke baad hi target DB se remove hoga.
_invalid_target_strikes: dict = defaultdict(int)   # key = (user_id, target_id)
_strike_last: dict = {}
STRIKE_LIMIT = 5
STRIKE_GAP   = 60   # ek hi batch ke kai messages ek "strike" hi gine jaate hain (sirf 60s mein 1)


def _sk(cs, chat_id):
    """Strike key: alag-alag users ke alag counter (ek user ki failure doosre ko na chhue)."""
    return ((cs or {}).get("user_id"), chat_id)

# ✅ FIX: (writer_id, chat_id) pairs jinka peer already resolve ho chuka hai —
# taaki har message pe dobara resolve na karna pade.
_resolved_peers: set[tuple[int, int]] = set()

_bot_client = None

# ==================== USERBOT REGISTRY ====================
active_userbots: dict[int, Client] = {}


# ✅ NEW: private chats ke liye — har incoming PM pe DB query na ho, isliye chhota cache.
_PRIVATE_SOURCE_TTL = 10  # seconds (/set ke baad max itni der mein naya source pakad liya jaata hai)
_private_source_cache: dict[int, tuple[float, bool]] = {}


async def _is_private_source(chat_id: int) -> bool:
    now = asyncio.get_event_loop().time()
    hit = _private_source_cache.get(chat_id)
    if hit and hit[0] > now:
        return hit[1]
    try:
        is_source = bool(await database.get_all_targets_for_source(chat_id))
    except Exception:
        logger.exception(f"Source lookup failed for private chat {chat_id}")
        return False
    _private_source_cache[chat_id] = (now + _PRIVATE_SOURCE_TTL, is_source)
    if len(_private_source_cache) > 2000:
        _private_source_cache.clear()
    return is_source


def chat_display_name(chat) -> str:
    """Channels/groups have a title; a private chat (e.g. a bot) only has a name."""
    title = getattr(chat, "title", None)
    if title:
        return title
    name = " ".join(x for x in (getattr(chat, "first_name", None), getattr(chat, "last_name", None)) if x)
    return name or getattr(chat, "username", None) or str(getattr(chat, "id", ""))


def _is_duplicate(chat_id: int, message_id: int) -> bool:
    if message_id in seen_message_ids[chat_id]:
        return True
    seen_message_ids[chat_id].add(message_id)
    if len(seen_message_ids[chat_id]) > 500:
        seen_message_ids[chat_id] = set(sorted(seen_message_ids[chat_id])[-500:])
    return False


async def start_single_userbot(user_id: int, session_string: str) -> Client:
    old = active_userbots.get(user_id)
    if old:
        try:
            await old.stop()
        except Exception:
            pass

    ub = Client(
        name=f"ub_{user_id}",
        api_id=cfg.API_ID,
        api_hash=cfg.API_HASH,
        session_string=session_string,
        in_memory=True,
        no_updates=False,
    )
    await ub.start()
    active_userbots[user_id] = ub
    _register_userbot_handler(ub, user_id)

    me = await ub.get_me()
    logger.info(f"✅ Userbot started: user_id={user_id} → @{me.username} ({me.first_name})")

    # ✅ FIX: session in_memory=True hai, isliye restart/redeploy pe Pyrogram ka
    # peer cache (access_hash waghera) khaali ho jaata hai. Agar forwarding
    # turant shuru ho gayi (target ka peer resolve hone se pehle), Pyrogram
    # false ChannelInvalid/PeerIdInvalid de deta tha aur mapping galti se DB
    # se delete ho jaati thi. Start hote hi dialogs load karke cache warm karo.
    try:
        async for _ in ub.get_dialogs():
            pass
        logger.info(f"✅ Peer cache warmed for user_id={user_id}")
    except Exception as e:
        logger.warning(f"Dialog warm-up failed for user_id={user_id}: {e}")

    return ub


def _register_userbot_handler(ub: Client, user_id: int):
    @ub.on_message(
        filters.channel &
        (filters.video | filters.document | filters.photo |
         filters.audio | filters.animation | filters.text |
         filters.sticker | filters.voice | filters.video_note |
         filters.poll | filters.location | filters.contact)
    )
    async def userbot_forward_content(client, message):
        try:
            cid = message.chat.id
            if _is_duplicate(cid, message.id):
                return

            # ✅ FIX: bot-side handler jaisa hi _handle_incoming_message use karo,
            # taaki buffer_timers bhi update ho (pehle yeh missing tha — isliye
            # userbot se aane wale bulk/album forwards debounce wait ke bina
            # jaldi cut ho jaate the aur messages skip ho sakte the).
            _handle_incoming_message(cid, message, source_client=client)
        except Exception:
            logger.exception(f"Userbot handler error for user {user_id}")

    # ✅ NEW: private chats — e.g. another bot's PM with this account. Only
    # INCOMING messages (what the bot sends you, not what you type to it), and
    # only from chats that are actually set as a source, so the rest of your
    # private chats are ignored without being buffered.
    @ub.on_message(
        filters.private & filters.incoming &
        (filters.video | filters.document | filters.photo |
         filters.audio | filters.animation | filters.text |
         filters.sticker | filters.voice | filters.video_note |
         filters.poll | filters.location | filters.contact)
    )
    async def userbot_forward_private(client, message):
        try:
            cid = message.chat.id
            if not await _is_private_source(cid):
                return
            if _is_duplicate(cid, message.id):
                return
            _handle_incoming_message(cid, message, source_client=client)
        except Exception:
            logger.exception(f"Userbot private handler error for user {user_id}")

    @ub.on_edited_message(
        (filters.channel | (filters.private & filters.incoming)) &
        (filters.video | filters.document | filters.photo |
         filters.audio | filters.animation | filters.text |
         filters.sticker | filters.voice | filters.video_note |
         filters.poll | filters.location | filters.contact)
    )
    async def userbot_edited_content(client, message):
        try:
            _handle_edited_message(message.chat.id, message)
        except Exception:
            logger.exception(f"Userbot edited-handler error for user {user_id}")

    logger.info(f"✅ Userbot handler registered for user_id={user_id}")


async def restore_all_userbots():
    sessions = await database.get_all_userbot_sessions()
    logger.info(f"Restoring {len(sessions)} userbot session(s)...")
    for doc in sessions:
        uid = doc.get("user_id")
        ss  = doc.get("session_string")
        if not uid or not ss:
            continue
        try:
            await start_single_userbot(uid, ss)
        except Exception as e:
            logger.error(f"Failed to restore userbot for user {uid}: {e}")
    logger.info(f"✅ Userbots restored: {len(active_userbots)}")


async def stop_all_userbots():
    for uid, ub in list(active_userbots.items()):
        try:
            await ub.stop()
        except Exception as e:
            logger.warning(f"Error stopping userbot {uid}: {e}")
    active_userbots.clear()


# ================= FLOOD HANDLER =================
async def handle_flood(func, **kwargs):
    errors = floods = 0
    while True:
        try:
            return await func(**kwargs)
        except FloodWait as e:
            # FloodWait failure nahi hai — ruko aur dobara bhejo (pehle 3 baar ke baad message gum)
            floods += 1
            if floods > 30:
                raise
            logger.warning(f"FloodWait: sleeping {e.value}s")
            await asyncio.sleep(e.value + 1)
        except (BadRequest, Forbidden, Unauthorized, ChannelInvalid, ChannelPrivate, ChatAdminRequired):
            raise   # permanent error: retry se fayda nahi
        except Exception as e:
            errors += 1
            if errors >= NET_RETRIES:
                raise
            logger.warning(f"Send failed ({type(e).__name__}: {e}), retry {errors}/{NET_RETRIES}")
            await asyncio.sleep(min(2 ** (errors - 1), 30))


_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)


def _clean_url(u: str) -> str:
    u = u.rstrip(".,;:!?\"'»”’")
    for close, opening in ((")", "("), ("]", "[")):
        while u.endswith(close) and u.count(close) > u.count(opening):
            u = u[:-1]
    return u


def _caption_links(msg) -> list:
    """Caption ke saare links (plain text + hyperlink entities), bina repeat ke, order mein."""
    urls = []
    cap = getattr(msg, "caption", None)
    if cap:
        urls += [_clean_url(u) for u in _URL_RE.findall(str(cap))]
        for e in (getattr(msg, "caption_entities", None) or []):
            u = getattr(e, "url", None)
            if u:
                urls.append(u)
    out = []
    for u in urls:
        if u and u not in out:
            out.append(u)
    return out


def _pick_links(msg, urls: list) -> list:
    """DangalPlay (DP) post: HLS (.m3u8) URL nahi bhejte, sirf Watch Link (dangalplay.com)."""
    cap = str(getattr(msg, "caption", None) or "").lower()
    watch = [u for u in urls if re.match(r"https?://(?:[\w-]+\.)*dangalplay\.com(?:/|$)", u, re.I)]
    if not watch and "dangalplay" not in cap:
        return urls                                   # DP post nahi — pehle jaisa
    return watch or [u for u in urls if ".m3u8" not in u.lower()]


def _is_link_post(msg) -> bool:
    """🔗 Link Only: image (photo) post jiske caption mein link ho."""
    return bool(getattr(msg, "photo", None)) and bool(_caption_links(msg))


async def _send_links(client, item, chat_id, sender_client, cs) -> int:
    """🔗 Image post se sirf link(s) text message ki tarah bhejo (Telegram khud link preview bana deta hai)."""
    urls = []
    for m in item:
        for u in _pick_links(m, _caption_links(m)):
            if u not in urls:
                urls.append(u)
    if not urls:
        return 0
    writer = sender_client if sender_client else client
    uid = cs.get("user_id")
    claim = None
    if uid and cs.get("skip_duplicates"):          # wahi link dobara us channel mein nahi
        claim = "l:" + hashlib.sha1("\n".join(urls).encode("utf-8")).hexdigest()[:20]
        if not await database.claim_file(uid, chat_id, claim):
            return 0
    # ✅ FIX: footer (endtext) link-only message pe bhi lagao. Link pehle aata hai, footer uske neeche —
    # isliye Telegram ka link preview image-post ke link se hi banta hai (footer ke link se nahi).
    footer = caption_engine.to_html(cs.get("endtext", "") or "")
    plain_text = "\n".join(urls)
    try:
        await _ensure_peer_resolved(writer, chat_id)
        sent = False
        if footer:
            html_text = "\n".join(_html.escape(u, quote=False) for u in urls) + "\n\n" + footer
            try:
                await handle_flood(
                    writer.send_message,
                    chat_id=chat_id,
                    text=html_text,
                    parse_mode=enums.ParseMode.HTML,
                    disable_web_page_preview=False,
                )
                sent = True
            except MessageTooLong:
                logger.warning(f"Link+footer too long for {chat_id} — sending link without footer")
        if not sent:
            await handle_flood(
                writer.send_message,
                chat_id=chat_id,
                text=plain_text,
                parse_mode=enums.ParseMode.DISABLED,    # URL mein _ * jaise akshar format na ban jaayen
                disable_web_page_preview=False,
            )
    except Exception:
        if claim:
            await database.release_file(uid, chat_id, claim)
        raise
    _invalid_target_strikes.pop(_sk(cs, chat_id), None)
    return 1


def _content_type_allowed(msg, content_filters: dict) -> bool:
    """
    ✅ NEW: 'Custom Filters' — content-type ke hisaab se allow/block.
    Jo type disabled hai (toggle OFF), uska message forward nahi hoga.
    Jin types ka koi toggle nahi hai (poll, location, contact, voice,
    video_note, animation) — woh hamesha allowed rahenge.
    """
    if content_filters.get("link_only") and _is_link_post(msg):
        return True                                  # Link Only ON: link wali image post Photos OFF hone par bhi aati hai
    if getattr(msg, "sticker", None):
        return content_filters.get("sticker", True)
    if getattr(msg, "voice", None):
        return content_filters.get("voice", True)
    if getattr(msg, "video_note", None):
        return content_filters.get("video_note", True)
    if getattr(msg, "animation", None):
        return content_filters.get("animation", True)
    if getattr(msg, "document", None):
        return content_filters.get("document", True)
    if getattr(msg, "video", None):
        return content_filters.get("video", True)
    if getattr(msg, "photo", None):
        return content_filters.get("photo", True)
    if getattr(msg, "audio", None):
        return content_filters.get("audio", True)
    if getattr(msg, "text", None):
        return content_filters.get("text", True)
    return True


async def _ensure_peer_resolved(writer, chat_id: int) -> bool:
    """
    ✅ FIX: copy_message se pehle target ka peer resolve/cache karo. Isse
    false ChannelInvalid/PeerIdInvalid errors rukte hain jo sirf isliye aate
    hain kyunki userbot ne abhi tak us chat ko "dekha" nahi (khaaskar
    restart ke turant baad, kyunki session in_memory hai).
    """
    key = (id(writer), chat_id)
    if key in _resolved_peers:
        return True
    try:
        await writer.get_chat(chat_id)
        _resolved_peers.add(key)
        return True
    except PeerIdInvalid:
        try:
            async for dialog in writer.get_dialogs():
                if dialog.chat.id == chat_id:
                    _resolved_peers.add(key)
                    return True
        except Exception as e:
            logger.warning(f"Dialog scan failed while resolving {chat_id}: {e}")
        return False
    except Exception as e:
        logger.warning(f"get_chat failed while resolving {chat_id}: {e}")
        return False


# ================= COPY (keeps the video cover) =================
async def _copy_keep_cover(writer, chat_id, from_chat_id, message_id, src=None, caption=None):
    """Drop-in for writer.copy_message(...).

    copy_message re-sends a video by file_id and silently DROPS its Telegram
    cover. A video that carries a cover is therefore sent through
    copy_with_cover instead. Every other message (and every failure of the
    cover path) goes through the normal copy_message, exactly as before.
    """
    # Last chance: video bina cover dikhe to live message ek baar dobara le lo — agar bot ne
    # edit karke cover laga diya ho (hamare paas purani copy ho sakti hai) to wo mil jayega.
    if src is not None and COVER_WAIT > 0 and getattr(src, "video", None) and not has_cover(src):
        try:
            fresh = await writer.get_messages(from_chat_id, message_id)
            if fresh is not None and has_cover(fresh):
                src = fresh
        except Exception:
            pass
    if src is not None and has_cover(src):
        try:
            # file_ids only work for the account that fetched the message
            fetched = src if getattr(src, "_client", None) is writer \
                else await writer.get_messages(from_chat_id, message_id)
            if has_cover(fetched):
                sent = await copy_with_cover(fetched, chat_id, caption=caption)
                if sent is not None:
                    return sent
        except (FloodWait, ChannelInvalid, ChannelPrivate, ChatAdminRequired, PeerIdInvalid):
            raise  # handled by handle_flood / the callers, same as copy_message errors
        except Exception as e:
            logger.warning(f"[COVER] cover copy failed, forwarding without cover: {type(e).__name__}: {e}")
    kwargs = dict(chat_id=chat_id, from_chat_id=from_chat_id, message_id=message_id)
    if caption is not None:
        kwargs["caption"] = caption
        kwargs["parse_mode"] = enums.ParseMode.HTML   # caption HTML hai — formatting + line breaks safe
    return await writer.copy_message(**kwargs)


# ================= DUPLICATE PROTECTION =================
def _file_unique_id(msg, mode=None):
    """Message ki media ka FileKey (file_unique_id + 🧬 Smart Duplicate ki extra fingerprints).
    Text / poll / location / sticker pe None — unpe duplicate check nahi lagta."""
    return smartdup.file_key(msg, mode)


async def forward_single_message(client, message, chat_id, sender_client=None, caption_settings: dict = None):
    cs = caption_settings or {}
    uid = cs.get("user_id")
    fuid = _file_unique_id(message, cs.get("dup_mode")) if (uid and cs.get("skip_duplicates")) else None

    if fuid:
        pre = cs.get("_claims")
        claimed = pre[message.id] if (pre is not None and message.id in pre) \
            else await database.claim_file(uid, chat_id, fuid)
        if not claimed:
            logger.info(f"Duplicate file skipped msg_id={message.id} -> {chat_id} (user {uid})")
            return False

    ok = False
    try:
        ok = await _forward_single_message(client, message, chat_id, sender_client, caption_settings)
        return ok
    finally:
        if fuid and not ok:
            try:
                await database.release_file(uid, chat_id, fuid)
            except Exception:
                pass


# ================= SINGLE FORWARD =================
async def _forward_single_message(client, message, chat_id, sender_client=None, caption_settings: dict = None):
    writer = sender_client if sender_client else client
    final_caption = None  # ✅ fallback paths bhi footer/caption use kar sakein
    cs = caption_settings or {}
    try:
        # ✅ FIX: forward karne se pehle peer resolve karo
        await _ensure_peer_resolved(writer, chat_id)

        # ✅ NEW: "Forward tag" ON hai toh asli forward karo ("Forwarded From"
        # tag ke saath) — is mode mein caption customization possible nahi
        # hai (Telegram forward_messages caption change allow nahi karta),
        # isliye seedha original message forward ho jaata hai.
        if cs.get("forward_tag"):
            await handle_flood(
                writer.forward_messages,
                chat_id=chat_id,
                from_chat_id=message.chat.id,
                message_ids=message.id,
            )
            _invalid_target_strikes.pop(_sk(cs, chat_id), None)
            return True

        has_customization = bool(
            cs.get("caption_template") or cs.get("endtext") or
            cs.get("replace_rules") or cs.get("remove_words") or
            (cs.get("caption_style") or "default") != "default"
        )

        final_caption = None
        if has_customization:
            try:
                final_caption = caption_engine.build_final_caption(
                    message,
                    caption_template=cs.get("caption_template", ""),
                    endtext=cs.get("endtext", ""),
                    replace_rules=cs.get("replace_rules"),
                    remove_words=cs.get("remove_words"),
                    caption_style=cs.get("caption_style"),
                )
            except Exception:
                logger.exception("Caption engine failed, falling back to original caption")
                final_caption = None

        # ✅ FIX: remove-words ke baad text message poora khaali ho gaya — original text bhejne se
        # hatane wale words leak ho jaate the. Bhejne ko kuch bacha hi nahi, to skip.
        if has_customization and final_caption == "" and getattr(message, "text", None):
            return True

        # ✅ Plain TEXT message — copy_message text pe caption ignore kar deta hai, isliye
        # footer / template / replace rules yahan send_message se lagte hain (HTML = formatting safe).
        if final_caption and getattr(message, "text", None):
            wpp = getattr(message, "web_page_preview", None)
            kw = {}
            if getattr(wpp, "invert_media", False):
                kw["invert_media"] = True
            await handle_flood(
                writer.send_message,
                chat_id=chat_id,
                text=final_caption,
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=not wpp,
                reply_markup=message.reply_markup,
                **kw,
            )
            _invalid_target_strikes.pop(_sk(cs, chat_id), None)
            return True

        # ✅ FIX: remove-words se caption poora khaali ho jaye ("") to bhi wahi (khaali) bhejo —
        # pehle `if final_caption:` False hota tha aur ORIGINAL caption (words ke saath) chala jaata tha.
        if final_caption or (has_customization and final_caption == "" and getattr(message, "caption", None)):
            await handle_flood(
                _copy_keep_cover,
                writer=writer,
                chat_id=chat_id,
                from_chat_id=message.chat.id,
                message_id=message.id,
                src=message,
                caption=final_caption,
            )
        else:
            await handle_flood(
                _copy_keep_cover,
                writer=writer,
                chat_id=chat_id,
                from_chat_id=message.chat.id,
                message_id=message.id,
                src=message,
            )
        _invalid_target_strikes.pop(_sk(cs, chat_id), None)
        return True

    except (MediaCaptionTooLong, MessageTooLong) as e:
        # ✅ Footer/template ki wajah se caption Telegram ki limit (1024 / 4096) se bada ho gaya —
        # message gum hone se behtar hai: original caption ke saath bhej do.
        logger.warning(f"Caption too long for {chat_id} ({type(e).__name__}) — sending original caption instead")
        try:
            await handle_flood(
                _copy_keep_cover,
                writer=writer,
                chat_id=chat_id,
                from_chat_id=message.chat.id,
                message_id=message.id,
                src=message,
            )
            return True
        except Exception:
            logger.exception(f"Original-caption fallback also failed -> {chat_id}")
            return False

    except PeerIdInvalid as e:
        # ✅ FIX: yeh zyadatar TRANSIENT hota hai (peer cache miss, khaaskar
        # restart ke baad) — mapping delete NAHI karna, bas is baar skip karo,
        # agli baar peer resolve ho jaayega aur forward chalne lagega.
        logger.warning(f"PeerIdInvalid for {chat_id} (transient, mapping safe): {e}")
        return False

    except (ChannelInvalid, ChannelPrivate) as e:
        # ✅ FIX: ek hi baar fail hone pe turant delete nahi karte — pehle bot
        # client se fallback try karo, phir strike count badhao. Sirf
        # STRIKE_LIMIT baar LAGATAAR real failure hone ke baad hi target DB
        # se remove hoga — isse ek transient glitch pe mapping gayab nahi hogi.
        logger.warning(f"Channel invalid/private for {chat_id}: {e}")
        if sender_client and sender_client != client:
            try:
                await handle_flood(
                    _copy_keep_cover,
                    writer=client,
                    chat_id=chat_id,
                    from_chat_id=message.chat.id,
                    message_id=message.id,
                    src=message,
                    caption=final_caption,
                )
                _invalid_target_strikes.pop(_sk(cs, chat_id), None)
                return True
            except Exception:
                pass

        key = _sk(cs, chat_id)
        now = time.monotonic()
        if now - _strike_last.get(key, 0) >= STRIKE_GAP:    # ek batch ke kai messages = 1 strike
            _strike_last[key] = now
            _invalid_target_strikes[key] += 1
        if _invalid_target_strikes[key] >= STRIKE_LIMIT:
            logger.warning(f"{chat_id} (user {key[0]}) failed {STRIKE_LIMIT}x lagataar — ab DB se remove kar rahe hain.")
            try:
                await database.remove_invalid_target(chat_id, user_id=key[0])
            except Exception as db_err:
                logger.error(f"DB cleanup failed for {chat_id}: {db_err}")
            _invalid_target_strikes.pop(key, None)
            _strike_last.pop(key, None)
        return False

    except ChatAdminRequired as e:
        # Bot admin nahi — log karo, retry mat karo
        logger.warning(f"Bot not admin in {chat_id}: {e}")
        return False

    except Exception:
        logger.exception(f"Forward failed msg_id={getattr(message, 'id', None)} -> {chat_id}")
        if sender_client and sender_client != client:
            try:
                await handle_flood(
                    _copy_keep_cover,
                    writer=client,
                    chat_id=chat_id,
                    from_chat_id=message.chat.id,
                    message_id=message.id,
                    src=message,
                    caption=final_caption,
                )
                return True
            except Exception:
                logger.exception(f"Bot fallback also failed -> {chat_id}")
        return False


# ================= ALBUM (MEDIA GROUP) =================
def _group_albums(messages):
    """Sorted messages -> list of items. Item = [msg] (single) ya [m1, m2, ...] (album, max 10)."""
    items, groups = [], {}
    for m in sorted(messages, key=lambda m: m.id):
        gid = getattr(m, "media_group_id", None)
        if gid and (getattr(m, "photo", None) or getattr(m, "video", None) or
                    getattr(m, "audio", None) or getattr(m, "document", None)):
            if gid not in groups:
                groups[gid] = []
                items.append(groups[gid])
            groups[gid].append(m)
        else:
            items.append([m])
    out = []
    for it in items:
        for i in range(0, len(it), 10):   # Telegram album limit = 10
            out.append(it[i:i + 10])
    return out


async def forward_album(client, album, chat_id, sender_client=None, caption_settings: dict = None) -> int:
    """Album ko ek group ke roop mein forward karo. Caption/footer pehle item pe lagta hai
    (Telegram album ka caption wahi dikhata hai). Kuch bhi fail ho to har message alag bhej deta hai.
    Returns: kitne messages gaye."""
    cs = caption_settings or {}
    writer = sender_client if sender_client else client
    uid = cs.get("user_id")
    dedup = bool(uid and cs.get("skip_duplicates"))

    # Duplicate files hatao (har file ka alag claim)
    async def _yes():
        return True
    fuids = [_file_unique_id(m, cs.get("dup_mode")) if dedup else None for m in album]
    results = await asyncio.gather(*[
        database.claim_file(uid, chat_id, f) if f else _yes() for f in fuids])
    keep, claims = [], {}
    for m, fuid, ok_claim in zip(album, fuids, results):
        if not ok_claim:
            logger.info(f"Duplicate file skipped in album msg_id={m.id} -> {chat_id} (user {uid})")
            continue
        keep.append(m)
        if fuid:
            claims[m.id] = fuid

    async def _release(msg_ids=None):
        for mid, fu in list(claims.items()):
            if msg_ids is None or mid in msg_ids:
                try:
                    await database.release_file(uid, chat_id, fu)
                except Exception:
                    pass
                claims.pop(mid, None)

    if not keep:
        return 0
    if len(keep) == 1:                      # album mein ek hi file bachi — normal path
        await _release()
        return 1 if await forward_single_message(client, keep[0], chat_id,
                                                 sender_client=sender_client,
                                                 caption_settings=caption_settings) else 0

    try:
        await _ensure_peer_resolved(writer, chat_id)
        from_chat = keep[0].chat.id

        if cs.get("forward_tag"):
            await handle_flood(writer.forward_messages, chat_id=chat_id,
                               from_chat_id=from_chat, message_ids=[m.id for m in keep])
            _invalid_target_strikes.pop(_sk(cs, chat_id), None)
            return len(keep)

        # file_id sirf usi account ke liye valid hai jisne message fetch kiya — writer se fresh lo
        if all(getattr(m, "_client", None) is writer for m in keep):
            fresh = keep
        else:
            ids = {m.id for m in keep}
            got = await handle_flood(writer.get_media_group, chat_id=from_chat, message_id=keep[0].id)
            fresh = [m for m in got if m.id in ids]
            if len(fresh) != len(keep):
                raise ValueError("album fetch mismatch")

        cap_msg = next((m for m in fresh if m.caption), fresh[0])
        caption = None
        if (cs.get("caption_template") or cs.get("endtext") or cs.get("replace_rules") or
                cs.get("remove_words") or (cs.get("caption_style") or "default") != "default"):
            try:
                caption = caption_engine.build_final_caption(
                    cap_msg,
                    caption_template=cs.get("caption_template", ""),
                    endtext=cs.get("endtext", ""),
                    replace_rules=cs.get("replace_rules"),
                    remove_words=cs.get("remove_words"),
                    caption_style=cs.get("caption_style"),
                )
            except Exception:
                logger.exception("Caption engine failed for album, using original caption")
        if caption is None:
            caption = caption_engine.message_html(cap_msg) if cap_msg.caption else ""

        media = []
        for i, m in enumerate(fresh):
            cap = caption if i == 0 else ""
            spoiler = bool(getattr(m, "has_media_spoiler", False))
            if m.photo:
                media.append(InputMediaPhoto(m.photo.file_id, caption=cap, has_spoiler=spoiler, parse_mode=enums.ParseMode.HTML))
            elif m.video:
                media.append(InputMediaVideo(m.video.file_id, caption=cap, has_spoiler=spoiler, parse_mode=enums.ParseMode.HTML))
            elif m.audio:
                media.append(InputMediaAudio(m.audio.file_id, caption=cap, parse_mode=enums.ParseMode.HTML))
            elif m.document:
                media.append(InputMediaDocument(m.document.file_id, caption=cap, parse_mode=enums.ParseMode.HTML))
            else:
                raise ValueError("unsupported album item")

        await handle_flood(writer.send_media_group, chat_id=chat_id, media=media)
        _invalid_target_strikes.pop(_sk(cs, chat_id), None)
        return len(keep)

    except Exception as e:
        # Album fail hua — har message alag bhejo (puraana, bharosemand tareeka).
        # Claims rakhte hain (file ja rahi hai), dedup dobara nahi lagana; jo fail ho uska claim wapas.
        logger.warning(f"Album send failed ({type(e).__name__}: {e}) -> per-message fallback")
        cs2 = dict(cs, skip_duplicates=False)
        sent = 0
        for m in keep:
            ok = False
            try:
                ok = await forward_single_message(client, m, chat_id,
                                                  sender_client=sender_client, caption_settings=cs2)
            except Exception:
                logger.exception(f"Album fallback failed msg_id={m.id} -> {chat_id}")
            if ok:
                sent += 1
            else:
                await _release({m.id})
            await asyncio.sleep(MSG_DELAY)
        return sent


# ================= BUFFER FORWARD =================
async def forward_buffered_messages(client, messages, chat_id, sender_client=None,
                                     msg_delay: float = MSG_DELAY, caption_settings: dict = None):
    success = 0
    items = _group_albums(messages)

    # ⚡ Duplicate-claims ek saath (parallel) — har message ke liye alag DB round-trip nahi
    cs = caption_settings or {}
    if cs.get("user_id") and cs.get("skip_duplicates"):
        fu = {it[0].id: _file_unique_id(it[0], cs.get("dup_mode")) for it in items
              if len(it) == 1 and not (cs.get("link_only") and _is_link_post(it[0]))}
        fu = {i: f for i, f in fu.items() if f}
        if len(fu) > 1:
            res = await asyncio.gather(*[database.claim_file(cs["user_id"], chat_id, f) for f in fu.values()])
            caption_settings = dict(cs, _claims=dict(zip(fu.keys(), res)))

    for idx, item in enumerate(items):
        try:
            if cs.get("link_only") and any(_is_link_post(m) for m in item):
                success += await _send_links(client, item, chat_id, sender_client, cs)
            elif len(item) > 1:
                # ✅ NEW: album ek saath, ek hi group mein jaata hai
                success += await forward_album(client, item, chat_id,
                                               sender_client=sender_client,
                                               caption_settings=caption_settings)
            else:
                ok = await forward_single_message(client, item[0], chat_id,
                                                 sender_client=sender_client,
                                                 caption_settings=caption_settings)
                if ok:
                    success += 1
        except Exception:
            logger.exception(f"Error forwarding buffered msg -> {chat_id}")
        if idx < len(items) - 1:
            await asyncio.sleep(msg_delay)
    return success


# ================= QUEUE WORKER =================
_bg_tasks = set()
_source_locks: dict = {}
_log_lock = asyncio.Lock()   # log channel pe ek time mein ek hi message (flood se bachne ke liye)


def _spawn(coro):
    t = asyncio.create_task(coro)
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)


def _src_lock(source_id, user_id):
    key = (source_id, user_id)
    lock = _source_locks.get(key)
    if lock is None:
        if len(_source_locks) > 2000:
            _source_locks.clear()
        lock = _source_locks[key] = asyncio.Lock()
    return lock


async def _post_forward(client, user_id, succeeded, msg_count, source_title, source_id, final_failed):
    """⚡ Count update + log channel messages — background mein, worker ko rokte nahi."""
    from Mrn_OfficialXForward.logger import log_forward_success, log_forward_failed
    if succeeded and user_id:
        try:
            await database.increment_forward_count(user_id, len(succeeded) * msg_count)
        except Exception:
            pass
    async with _log_lock:
        for tid in succeeded:
            try:
                await log_forward_success(client, source_title, source_id, tid, msg_count)
            except Exception:
                pass
        for tid, err in final_failed:
            try:
                await log_forward_failed(client, source_id, tid, msg_count, err)
            except Exception:
                pass


async def process_queue(client):

    sem = asyncio.Semaphore(TARGET_CONCURRENCY)

    async def forward_target(chat_id, payload, ftype, sender_client, msg_delay, caption_settings):
        async with sem:
            if ftype == "buffered":
                if caption_settings.get("quality_order"):      # 📶 episode ki files roko, 240p -> 1080p line mein bhejo
                    from Mrn_OfficialXForward import qualityorder
                    return await qualityorder.submit(client, payload, chat_id, sender_client, msg_delay, caption_settings)
                return await forward_buffered_messages(
                    client, payload, chat_id,
                    sender_client=sender_client,
                    msg_delay=msg_delay,
                    caption_settings=caption_settings
                )
            return await forward_single_message(
                client, payload, chat_id,
                sender_client=sender_client,
                caption_settings=caption_settings
            )

    while True:
        try:
            payload, targets, ftype, retry_count, sender_client, source_info = await message_queue.get()

            user_id          = source_info.get("user_id")
            msg_delay        = source_info.get("delay", MSG_DELAY)
            caption_settings = {
                "endtext": source_info.get("endtext", "") or "",
                "caption_template": source_info.get("caption_template", "") or "",
                "caption_style": source_info.get("caption_style", "default") or "default",
                "replace_rules": source_info.get("replace_rules") or [],
                "remove_words": source_info.get("remove_words") or [],
                "forward_tag": source_info.get("forward_tag", False),
                "user_id": user_id,
                "skip_duplicates": source_info.get("skip_duplicates", False),
                "dup_mode": source_info.get("dup_mode"),
                "quality_order": source_info.get("quality_order", False),
                "qo_wait": source_info.get("qo_wait", 10),
                "link_only": source_info.get("link_only", False),
            }
            failed        = []
            succeeded     = []

            tasks = [
                forward_target(tid, payload, ftype, sender_client, msg_delay, caption_settings)
                for tid in targets
            ]
            # ⚡ Same source ke batches order mein chalen (alag source/user parallel hi chalte hain)
            async with _src_lock(source_info.get("id", 0), user_id):
                results = await asyncio.gather(*tasks, return_exceptions=True)

            msg_count    = len(payload) if isinstance(payload, list) else 1
            source_id    = source_info.get("id", 0)
            source_title = source_info.get("title", str(source_id))

            for tid, res in zip(targets, results):
                if isinstance(res, Exception):
                    logger.error(f"Exception forwarding to {tid}: {res}")
                    failed.append((tid, str(res)))
                elif res is False or res == 0:
                    # False = channel invalid ya already handled — retry nahi
                    pass
                else:
                    succeeded.append(tid)

            final_failed = []
            if failed:
                failed_tids = [f[0] for f in failed]
                if retry_count < MAX_RETRIES:
                    await message_queue.put((payload, failed_tids, ftype, retry_count + 1,
                                            sender_client, source_info))
                else:
                    final_failed = failed

            _spawn(_post_forward(client, user_id, succeeded, msg_count,
                                 source_title, source_id, final_failed))

            message_queue.task_done()
            if TARGET_DELAY:
                await asyncio.sleep(TARGET_DELAY)

        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Unexpected error in queue worker — continuing")
            await asyncio.sleep(1)


# ================= WATCHDOG =================
async def worker_watchdog(client):
    while True:
        try:
            await asyncio.sleep(10)
            tasks = getattr(client, "_queue_tasks", {})
            for key, t in list(tasks.items()):
                if t.done():
                    exc = t.exception() if not t.cancelled() else None
                    logger.warning(f"Worker {key} died (exc={exc}), restarting...")
                    tasks[key] = asyncio.create_task(process_queue(client))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Watchdog error")


# ================= CATCH-UP SCANNER =================
# Telegram ka update kabhi-kabhi aata hi nahi (reconnect / restart). Ye har SCAN_INTERVAL
# second source check karta hai aur jo message handler tak pahucha hi nahi, use forward karta hai.
SCAN_INTERVAL = int(os.environ.get("SCAN_INTERVAL", "60"))          # 0 = band
SCAN_MAX_AGE  = int(os.environ.get("SCAN_MAX_AGE", str(6 * 3600)))  # isse purane message nahi bhejte
SCAN_MIN_AGE  = 30       # naye message ko pehle live handler se aane ka time do
SCAN_LIMIT    = 500      # ek round mein ek source se max itne
_SCAN_KINDS   = ("text", "video", "document", "photo", "audio", "animation", "sticker",
                 "voice", "video_note", "poll", "location", "contact")


async def _scan_source(source_id: int, bot):
    col = database.db["scan_cursor"]
    reader = None
    for mp in await database.get_all_targets_for_source(source_id):
        ub = active_userbots.get(mp.get("user_id"))
        if ub and ub.is_connected:
            reader = ub
            break
    doc = await col.find_one({"_id": source_id})
    cursor = (doc or {}).get("last_id")

    if cursor is None:       # pehli baar: purani history nahi bhejni, yahin se nazar rakho
        start = max(seen_message_ids.get(source_id) or [0])
        if not start and reader:
            async for m in reader.get_chat_history(source_id, limit=1):
                start = m.id
        if start:
            await col.update_one({"_id": source_id}, {"$set": {"last_id": start}}, upsert=True)
        return

    if reader:
        found = []
        async for m in reader.get_chat_history(source_id, limit=SCAN_LIMIT):
            if m.id <= cursor:
                break
            found.append(m)
        found.reverse()
    else:                    # bot history nahi padh sakta, par ID se message le sakta hai
        if source_id > 0:
            return
        found = await bot.get_messages(source_id, list(range(cursor + 1, cursor + 201)))
        reader = bot

    now, last = time.time(), cursor
    for m in found:
        if not m or getattr(m, "empty", False):
            continue
        age = now - m.date.timestamp() if getattr(m, "date", None) else SCAN_MIN_AGE
        if age < SCAN_MIN_AGE:
            break            # cursor isse aage nahi badhega, agle round mein dekhenge
        last = m.id
        if age > SCAN_MAX_AGE or (source_id > 0 and getattr(m, "outgoing", False)):
            continue
        if not any(getattr(m, k, None) for k in _SCAN_KINDS):
            continue
        if _is_duplicate(source_id, m.id):
            continue
        logger.warning(f"[SCAN] missed msg {m.id} from {source_id} — forwarding now")
        _handle_incoming_message(source_id, m, source_client=reader)

    if last != cursor:
        await col.update_one({"_id": source_id}, {"$set": {"last_id": last}}, upsert=True)


async def scan_missed(bot):
    while True:
        await asyncio.sleep(SCAN_INTERVAL)
        try:
            sources = await database.channel_mappings.distinct("source_id")
        except Exception as e:
            logger.warning(f"[SCAN] source list failed: {e}")
            continue
        for source_id in sources:
            try:
                await _scan_source(source_id, bot)
            except FloodWait as e:
                await asyncio.sleep(e.value + 1)
            except Exception as e:
                logger.warning(f"[SCAN] {source_id} failed: {type(e).__name__}: {e}")
            await asyncio.sleep(1)


# ================= START / STOP =================
async def start_processor(client):
    tasks = {}
    for i in range(QUEUE_WORKERS):
        tasks[f"worker_{i}"] = asyncio.create_task(process_queue(client))
    tasks["watchdog"] = asyncio.create_task(worker_watchdog(client))
    logger.info(f"{QUEUE_WORKERS} queue workers + watchdog started")
    return tasks

async def start_forwarder(client):
    global _bot_client
    _bot_client = client
    if getattr(client, "_queue_tasks", None):
        return
    import pyrogram
    logger.info(f"Pyrofork {pyrogram.__version__} | keep video cover: "
                f"{'YES' if COVER_SUPPORTED else 'NO (needs pyrofork>=2.3.60)'}")
    await restore_all_userbots()
    client._queue_tasks = await start_processor(client)
    if SCAN_INTERVAL > 0:
        client._scan_task = asyncio.create_task(scan_missed(client))
        logger.info(f"Missed-message scanner started (every {SCAN_INTERVAL}s)")

async def stop_forwarder(client, timeout: float = 5.0):
    if getattr(client, "_scan_task", None):
        client._scan_task.cancel()
    tasks = getattr(client, "_queue_tasks", {}) or {}
    for t in tasks.values():
        t.cancel()
    try:
        await asyncio.wait_for(message_queue.join(), timeout=timeout)
    except Exception:
        pass
    await stop_all_userbots()
    client._queue_tasks = {}


# ================= BUFFER PROCESSOR =================
async def process_buffered_messages(source_chat_id, source_client=None):
    """
    ✅ DEBOUNCE FIX:
    Jab tak naye messages aa rahe hain — wait karo.
    Jab BUFFER_DELAY seconds tak koi naya message na aaye
    tabhi saare collected messages forward karo.
    Isse bulk messages mein koi bhi skip nahi hoga.
    """
    cancelled = False
    messages = None
    queued = False
    try:
        loop = asyncio.get_event_loop()
        started = loop.time()
        forced = False
        while True:
            await asyncio.sleep(BUFFER_POLL)
            now = loop.time()
            # ⚡ Album chal raha ho to ALBUM_WAIT, warna sirf SINGLE_WAIT ruko
            buf = message_buffer.get(source_chat_id)
            need = ALBUM_WAIT if (buf and getattr(buf[-1], "media_group_id", None)) else SINGLE_WAIT
            quiet = now - buffer_timers.get(source_chat_id, 0) >= need
            capped = now - started >= MAX_BUFFER_WAIT
            if quiet or capped:
                # Sabse pehla message cover ka intezaar kar raha ho to ruko (order na bigde);
                # deadline (COVER_WAIT) pe apne-aap chhoot jaata hai.
                if not buf or _first_waiting_index(source_chat_id, buf, now) > 0:
                    forced = capped and not quiet
                    break

        messages = message_buffer.pop(source_chat_id, None)
        buffer_timers.pop(source_chat_id, None)

        back_cover, back_album = [], []
        if messages:
            # Jo video abhi bhi cover ka wait kar raha hai (aur uske baad ke messages) agle round ke liye rok lo
            n_ready = _first_waiting_index(source_chat_id, messages, loop.time())
            messages, back_cover = messages[:n_ready], messages[n_ready:]

        # Cap pe flush hua aur sabse naya message abhi-abhi aaya album ka hissa hai —
        # to us album ko agle round tak rok lo, taaki album beech se na kate.
        if messages and forced:
            gid = getattr(messages[-1], "media_group_id", None)
            if gid:
                back_album = [m for m in messages if getattr(m, "media_group_id", None) == gid]
                messages = [m for m in messages if getattr(m, "media_group_id", None) != gid]

        back = back_album + back_cover
        if back:
            message_buffer[source_chat_id] = back + message_buffer.get(source_chat_id, [])
            buffer_timers[source_chat_id] = loop.time()

        if not messages:
            return
        waiting = _cover_wait.get(source_chat_id)
        if waiting:
            for m in messages:
                waiting.pop(m.id, None)

        # Deduplicate by message ID
        seen = set()
        unique_messages = []
        for m in messages:
            if m.id not in seen:
                seen.add(m.id)
                unique_messages.append(m)
        messages = unique_messages

        logger.info(f"Processing {len(messages)} buffered msgs from {source_chat_id}")

        # ✅ Album ke saare items ek hi text maane jaate hain (caption sirf pehle item pe hota hai) —
        # warna whitelist/blacklist lagne par baaki items gum ho jaate the aur album tut jaata tha.
        _group_text = {}
        for m in messages:
            gid = getattr(m, "media_group_id", None)
            if gid:
                _group_text[gid] = _group_text.get(gid, "") + " " + (m.text or m.caption or "")

        def _msg_text(m):
            gid = getattr(m, "media_group_id", None)
            return (_group_text[gid] if gid else (m.text or m.caption or "")).lower()

        source_title = _title_cache.get(source_chat_id, str(source_chat_id))
        if source_chat_id not in _title_cache and source_client:
            try:
                chat = await source_client.get_chat(source_chat_id)
                source_title = chat_display_name(chat)
                if len(_title_cache) > 500:
                    _title_cache.clear()
                _title_cache[source_chat_id] = source_title
            except Exception:
                pass

        mappings = await database.get_all_targets_for_source(source_chat_id)
        for mapping in mappings:
            targets = mapping.get("target_ids", [])
            user_id = mapping.get("user_id")
            if not targets:
                continue

            # Global pause (/off) sab channels ko roke rakhta hai
            if user_id and not await database.is_forwarding_enabled((user_id, None)):
                logger.info(f"Forwarding OFF for user {user_id}, skipping")
                continue

            # ✅ NEW: PER-CHANNEL SETTINGS — jin channels ki apni alag settings hain unka
            # alag job banta hai; baaki (default settings wale) pehle ki tarah ek saath jaate hain.
            try:
                own = await database.get_override_targets(user_id) if user_id else set()
            except Exception:
                logger.exception("Could not load per-channel settings; using default settings")
                own = set()
            groups = []
            plain = [t for t in targets if t not in own]
            if plain:
                groups.append((plain, (user_id, None) if user_id else None))
            for t in targets:
                if t in own:
                    groups.append(([t], (user_id, t)))

            for group_targets, key in groups:
                label = f"user {user_id}" + (f"/channel {group_targets[0]}" if key and key[1] is not None else "")

                if key and key[1] is not None and not await database.is_forwarding_enabled(key):
                    logger.info(f"Forwarding OFF for {label}, skipping")
                    continue

                # ⚡ Saari settings ek saath (parallel) laao — pehle 8 DB calls ek-ek karke hoti thi
                async def _const(v):
                    return v
                (user_filters, user_blacklist, content_filters, msg_delay, endtext,
                 caption_template, replace_rules, remove_words, caption_style) = await asyncio.gather(
                    database.get_filters(key) if key else _const([]),
                    database.get_blacklist(key) if key else _const([]),
                    database.get_content_filters(key) if key else _const(database.DEFAULT_CONTENT_FILTERS),
                    database.get_delay(key) if key else _const(MSG_DELAY),
                    database.get_endtext(key) if key else _const(None),
                    database.get_caption_template(key) if key else _const(None),
                    database.get_replacements(key) if key else _const([]),
                    database.get_remove_words(key) if key else _const([]),
                    database.get_caption_style(key) if key else _const("default"),
                )
                if user_filters:
                    filtered_messages = []
                    for msg in messages:
                        text = _msg_text(msg)
                        if any(w in text for w in user_filters):
                            filtered_messages.append(msg)
                    if not filtered_messages:
                        logger.info(f"All messages filtered out for {label}")
                        continue
                    messages_to_send = filtered_messages
                else:
                    messages_to_send = messages

                # ✅ NEW: Blacklist — in words wale messages skip ho jaayenge
                if user_blacklist:
                    messages_to_send = [
                        msg for msg in messages_to_send
                        if not any(w in _msg_text(msg) for w in user_blacklist)
                    ]
                    if not messages_to_send:
                        logger.info(f"All messages blacklisted for {label}")
                        continue

                # ✅ NEW: Custom Filters — content-type ke hisaab se allow/block
                messages_to_send = [msg for msg in messages_to_send if _content_type_allowed(msg, content_filters)]
                if not messages_to_send:
                    logger.info(f"All messages blocked by content-type filter for {label}")
                    continue


                sender = source_client
                if user_id and user_id in active_userbots:
                    ub = active_userbots[user_id]
                    if ub.is_connected:
                        sender = ub

                source_info = {
                    "id": source_chat_id,
                    "title": source_title,
                    "user_id": user_id,
                    "delay": msg_delay,
                    "endtext": endtext or "",
                    "caption_template": caption_template or "",
                    "caption_style": caption_style or "default",
                    "replace_rules": replace_rules,
                    "remove_words": remove_words,
                    "forward_tag": content_filters.get("forward_tag", False),
                    "skip_duplicates": content_filters.get("skip_duplicates", True),
                    "dup_mode": content_filters.get("dup_mode"),
                    "quality_order": content_filters.get("quality_order", False),
                    "qo_wait": content_filters.get("qo_wait", 10),
                    "link_only": content_filters.get("link_only", False),
                }

                await message_queue.put((messages_to_send.copy(), group_targets, "buffered", 0, sender, source_info))
                queued = True
                _buffer_errors.pop(source_chat_id, None)
                logger.info(f"Queued {len(messages_to_send)} msgs from {source_chat_id} -> {len(group_targets)} targets ({label})")

    except asyncio.CancelledError:
        # Messages buffer mein safe hain — lost nahi honge
        cancelled = True
        logger.debug(f"Buffer task cancelled for {source_chat_id}")
        raise
    except Exception:
        logger.exception("Unexpected error in buffer processor")
        # DB/network glitch: abhi tak kuch queue nahi hua to messages wapas buffer mein (max 5 baar)
        if messages and not queued:
            _buffer_errors[source_chat_id] += 1
            if _buffer_errors[source_chat_id] <= 5:
                await asyncio.sleep(2 * _buffer_errors[source_chat_id])
                message_buffer[source_chat_id] = messages + message_buffer.get(source_chat_id, [])
            else:
                _buffer_errors.pop(source_chat_id, None)
                logger.error(f"Dropping msg ids {[m.id for m in messages]} from {source_chat_id} after 5 retries")
    finally:
        buffer_tasks.pop(source_chat_id, None)
        # FIX: processing ke DAURAAN aaye messages buffer mein reh jaate the aur agle message
        # tak atke rehte the. Buffer mein kuch bacha hai to turant naya task.
        if not cancelled and message_buffer.get(source_chat_id):
            buffer_timers.setdefault(source_chat_id, asyncio.get_event_loop().time())
            buffer_tasks[source_chat_id] = asyncio.create_task(
                process_buffered_messages(source_chat_id, source_client=source_client)
            )


def _first_waiting_index(cid, messages, now):
    """Pehle us message ka index jo abhi cover ka intezaar kar raha hai (nahi hai to len)."""
    waiting = _cover_wait.get(cid)
    if not waiting:
        return len(messages)
    for i, m in enumerate(messages):
        dl = waiting.get(m.id)
        if dl is not None:
            if dl > now:
                return i
            waiting.pop(m.id, None)      # intezaar khatam — jaisa hai waisa bhejo
    return len(messages)


def _handle_edited_message(cid: int, message):
    """Edit aaya: agar ye message abhi forward nahi hua (buffer mein hai) to uski NAYI copy
    (cover/caption ke saath) rakh lo. Jo pehle hi forward ho chuka, use dobara nahi bhejte."""
    buf = message_buffer.get(cid)
    if not buf:
        return
    for i, m in enumerate(buf):
        if m.id == message.id:
            buf[i] = message
            if has_cover(message):
                _cover_wait.get(cid, {}).pop(message.id, None)
            return


def _handle_incoming_message(cid: int, message, source_client):
    """
    ✅ DEBOUNCE HELPER:
    Har naye message pe:
    1. Buffer mein add karo
    2. Timer update karo (last message time)
    3. Agar task already chal raha hai — rehne do (cancel mat karo!)
    4. Agar task nahi hai ya khatam ho gaya — naya banao
    """
    message_buffer[cid].append(message)
    # Timer update — last message time record karo
    now = asyncio.get_event_loop().time()
    buffer_timers[cid] = now
    # Bina cover ka video — cover wala edit aane tak (max COVER_WAIT) rukna hai
    if COVER_WAIT > 0 and getattr(message, "video", None) and not has_cover(message):
        _cover_wait.setdefault(cid, {})[message.id] = now + COVER_WAIT

    existing_task = buffer_tasks.get(cid)
    if existing_task and not existing_task.done():
        # Task chal raha hai — woh khud debounce loop mein wait karega
        return

    # Naya task banao
    buffer_tasks[cid] = asyncio.create_task(
        process_buffered_messages(cid, source_client=source_client)
    )


# ================= EDITED MESSAGES (cover wala edit) =================
@Client.on_edited_message(
    filters.channel &
    (filters.video | filters.document | filters.photo |
     filters.audio | filters.animation | filters.text |
     filters.sticker | filters.voice | filters.video_note |
     filters.poll | filters.location | filters.contact)
)
async def forward_edited_content(client, message):
    try:
        _handle_edited_message(message.chat.id, message)
    except Exception:
        logger.exception("Bot edited-handler error")


# ================= BOT MESSAGE LISTENER =================
@Client.on_message(
    filters.channel &
    (filters.video | filters.document | filters.photo |
     filters.audio | filters.animation | filters.text |
     filters.sticker | filters.voice | filters.video_note |
     filters.poll | filters.location | filters.contact)
)
async def forward_content(client, message):
    try:
        cid = message.chat.id
        if _is_duplicate(cid, message.id):
            return
        _handle_incoming_message(cid, message, source_client=client)
    except Exception:
        logger.exception("Bot handler error")
