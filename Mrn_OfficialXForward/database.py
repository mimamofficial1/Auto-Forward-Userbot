import time
import config
from motor.motor_asyncio import AsyncIOMotorClient

mongo_client = AsyncIOMotorClient(config.MONGO_URI)
db = mongo_client[config.DB_NAME]

channel_mappings = db['channel_mappings']
userbot_sessions = db['userbot_sessions']
user_settings    = db['user_settings']    # delay, on/off, endtext, filters
admins_col       = db['admins']
banned_col       = db['banned_users']
stats_col        = db['forward_stats']
bot_users_col    = db['bot_users']        # ✅ tracks EVERY user who has started the bot (for broadcast)
target_settings  = db['target_settings']  # ✅ NEW: per-channel overrides of user_settings (one doc per user+target)
forwarded_files  = db['forwarded_files']  # ✅ NEW: duplicate protection — (user, target, file_unique_id)


# ==================== BOT USERS (for broadcast) ====================

async def save_user(user_id: int):
    """Har /start karne wale user ko yahan record karo — broadcast isi list se jaata hai."""
    from datetime import datetime
    await bot_users_col.update_one(
        {"user_id": user_id},
        {"$set": {"user_id": user_id, "last_seen": datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")}},
        upsert=True
    )

async def get_all_user_ids() -> list:
    cursor = bot_users_col.find({}, {"user_id": 1})
    docs = await cursor.to_list(length=None)
    return [d["user_id"] for d in docs if d.get("user_id")]


# ==================== CHANNEL MAPPINGS ====================

async def get_user_mappings(user_id):
    cursor = channel_mappings.find({"user_id": user_id})
    return await cursor.to_list(length=None)

async def get_user_targets(user_id) -> list:
    """[(target_id, title_or_None), ...] — is user ke saare alag-alag target channels."""
    seen = {}
    for m in await get_user_mappings(user_id):
        titles = m.get("target_titles") or {}
        for t in m.get("target_ids", []):
            if t not in seen or (not seen[t] and titles.get(str(t))):
                seen[t] = titles.get(str(t))
    return list(seen.items())

async def get_mapping_by_source(user_id, source_id):
    return await channel_mappings.find_one({"user_id": user_id, "source_id": source_id})

async def add_target_to_source(user_id, source_id, target_id, source_title, target_title):
    existing = await channel_mappings.find_one({"user_id": user_id, "source_id": source_id})
    if existing:
        if target_id not in existing.get('target_ids', []):
            await channel_mappings.update_one(
                {"user_id": user_id, "source_id": source_id},
                {"$push": {"target_ids": target_id},
                 "$set": {"source_title": source_title, f"target_titles.{target_id}": target_title}}
            )
            return "added"
        await channel_mappings.update_one(
            {"user_id": user_id, "source_id": source_id},
            {"$set": {f"target_titles.{target_id}": target_title}})
        return "exists"
    else:
        await channel_mappings.insert_one({
            "user_id": user_id, "source_id": source_id,
            "target_ids": [target_id], "source_title": source_title,
            "target_titles": {str(target_id): target_title}
        })
        return "created"

async def remove_target_from_source(user_id, source_id, target_id):
    result = await channel_mappings.update_one(
        {"user_id": user_id, "source_id": source_id, "target_ids": {"$exists": True}},
        {"$pull": {"target_ids": target_id}}
    )
    if result.modified_count > 0:
        mapping = await channel_mappings.find_one({"user_id": user_id, "source_id": source_id})
        if not mapping or not mapping.get('target_ids'):
            await channel_mappings.delete_one({"user_id": user_id, "source_id": source_id})
        return "removed"
    return "not_found"

async def remove_source(user_id, source_id):
    result = await channel_mappings.delete_one({"user_id": user_id, "source_id": source_id})
    return result.deleted_count > 0

async def get_all_targets_for_source(source_id):
    cursor = channel_mappings.find({"source_id": source_id})
    mappings = await cursor.to_list(length=None)
    return [{"user_id": m['user_id'], "target_ids": m.get('target_ids', [])} for m in mappings]

async def clear_all_mappings(user_id):
    result = await channel_mappings.delete_many({"user_id": user_id})
    return result.deleted_count

async def remove_invalid_target(target_id: int, user_id: int = None):
    """
    Jab CHANNEL_INVALID error lagataar aaye — us target_id ko mappings se automatically remove karo.
    ✅ user_id diya ho to SIRF usi user ka mapping hatta hai (pehle ek user ki failure se
    doosre users ke bhi chalte hue mappings delete ho jaate the).
    """
    import logging
    logger = logging.getLogger(__name__)
    try:
        query = {"target_ids": target_id}
        if user_id is not None:
            query["user_id"] = user_id
        result = await channel_mappings.update_many(query, {"$pull": {"target_ids": target_id}})
        # Agar kisi mapping mein ab koi target nahi bachaa toh woh mapping bhi delete karo
        empty = {"target_ids": {"$size": 0}}
        if user_id is not None:
            empty["user_id"] = user_id
        await channel_mappings.delete_many(empty)
        logger.warning(f"Auto-removed invalid target {target_id} (user={user_id}) from {result.modified_count} mapping(s)")
    except Exception as e:
        logger.error(f"Failed to remove invalid target {target_id}: {e}")


# ==================== USERBOT SESSIONS ====================

# ── Session encryption ────────────────────────────────────────────────────────
# Session string DB mein ENCRYPTED (Fernet/AES) save hoti hai, taaki DB leak hone par bhi
# koi uska account use na kar sake. Key kahan se aati hai:
#   • env SESSION_ENC_KEY (agar set hai), warna
#   • API_HASH se apne-aap bani — koi extra setup nahi chahiye.
# Purani plaintext sessions bot start hote hi apne-aap encrypt ho jaati hain.
_ENC_PREFIX = "enc:v1:"
_fernet = None


def _get_fernet():
    global _fernet
    if _fernet is not None:
        return _fernet or None
    try:
        import os, base64, hashlib
        from cryptography.fernet import Fernet
        secret = os.environ.get("SESSION_ENC_KEY") or str(getattr(config, "API_HASH", "") or "")
        if not secret:
            raise ValueError("no secret available")
        raw = hashlib.pbkdf2_hmac("sha256", secret.encode(), b"silentxforward-session-v1", 200_000)
        _fernet = Fernet(base64.urlsafe_b64encode(raw))
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Session encryption unavailable, storing plain: {e}")
        _fernet = False
    return _fernet or None


def _encrypt_session(value: str) -> str:
    f = _get_fernet()
    if not f or not value or value.startswith(_ENC_PREFIX):
        return value
    return _ENC_PREFIX + f.encrypt(value.encode()).decode()


def _decrypt_session(value):
    if not value or not str(value).startswith(_ENC_PREFIX):
        return value                       # purani plaintext session — as-is
    f = _get_fernet()
    try:
        if not f:
            raise ValueError("encryption key unavailable")
        return f.decrypt(value[len(_ENC_PREFIX):].encode()).decode()
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(
            f"Session decrypt failed (key badla? SESSION_ENC_KEY / API_HASH check karo): {e}")
        return None


def _with_decrypted(doc):
    if doc and doc.get("session_string"):
        doc = dict(doc)
        doc["session_string"] = _decrypt_session(doc["session_string"])
    return doc


async def save_userbot_session(user_id: int, session_string: str, phone: str):
    from datetime import datetime
    session_string = _encrypt_session(session_string)
    await userbot_sessions.update_one(
        {"user_id": user_id},
        {"$set": {"user_id": user_id, "session_string": session_string,
                  "phone": phone, "created_at": datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")}},
        upsert=True
    )

async def get_userbot_session(user_id: int):
    return _with_decrypted(await userbot_sessions.find_one({"user_id": user_id}))

async def delete_userbot_session(user_id: int) -> bool:
    result = await userbot_sessions.delete_one({"user_id": user_id})
    return result.deleted_count > 0

async def get_all_userbot_sessions():
    cursor = userbot_sessions.find({})
    docs = await cursor.to_list(length=None)
    # purani plaintext sessions ko ek baar encrypt kar do (auto-migration)
    if _get_fernet():
        for d in docs:
            ss = d.get("session_string")
            if ss and not str(ss).startswith(_ENC_PREFIX):
                try:
                    await userbot_sessions.update_one(
                        {"_id": d["_id"]}, {"$set": {"session_string": _encrypt_session(ss)}})
                except Exception:
                    pass
    return [_with_decrypted(d) for d in docs]


# ==================== USER SETTINGS ====================

# ✅ NEW — PER-CHANNEL SETTINGS
# Har settings function ka pehla argument ab "key" hai:
#   • int user_id            -> UI mein jo channel abhi chuna hua hai (neeche _scope), warna GLOBAL default
#   • (user_id, None)        -> hamesha GLOBAL default
#   • (user_id, target_id)   -> sirf us channel ki settings (global ke upar override)
# Padhte waqt: global + channel override merge hota hai (channel jeetta hai).
# Likhte waqt: sirf channel override doc mein jaata hai — baaki channels pe asar nahi.
# Lists (filters/replace/...) copy-on-write: channel mein pehli baar edit karo to
# global list ki copy banti hai aur wahi channel ke liye alag ho jaati hai.
_SCOPE_TTL = 900  # seconds: itni der kuch na karo to wapas GLOBAL (taaki purane commands galti se kisi channel pe na lagein)
_scope: dict = {}  # user_id -> (target_id, last_used_monotonic)
_META_KEYS = ("_id", "user_id", "target_id")


def set_scope(user_id: int, target_id):
    """UI ke liye: aage ke saare settings edits is channel pe jaayenge (None = global)."""
    if target_id is None:
        _scope.pop(user_id, None)
    else:
        _scope[user_id] = (target_id, time.monotonic())


def get_scope(user_id: int):
    hit = _scope.get(user_id)
    if not hit:
        return None
    if time.monotonic() - hit[1] > _SCOPE_TTL:
        _scope.pop(user_id, None)
        return None
    _scope[user_id] = (hit[0], time.monotonic())  # use ho raha hai -> timer refresh
    return hit[0]


def _resolve(key):
    if isinstance(key, tuple):
        return key[0], key[1]
    return key, get_scope(key)


async def _get_settings(key) -> dict:
    user_id, target_id = _resolve(key)
    base = await user_settings.find_one({"user_id": user_id}) or {}
    if target_id is None:
        return base
    over = await target_settings.find_one({"user_id": user_id, "target_id": target_id}) or {}
    merged = dict(base)
    for k, v in over.items():
        if k in _META_KEYS:
            continue
        if k == "content_filters":
            merged[k] = {**(base.get("content_filters") or {}), **(v or {})}
        elif k == "remove_words":
            # ✅ FIX: restart ke baad scope global ho jaata hai, global mein add kiye words ko
            # purani channel-override list dabaa deti thi. Ab global + channel dono words lagte hain.
            seen, union = set(), []
            for w in list(base.get("remove_words") or []) + list(v or []):
                if w and w.lower() not in seen:
                    seen.add(w.lower()); union.append(w)
            merged[k] = union
        else:
            merged[k] = v
    return merged

async def _update_settings(key, data: dict):
    user_id, target_id = _resolve(key)
    if target_id is None:
        await user_settings.update_one({"user_id": user_id}, {"$set": data}, upsert=True)
    else:
        await target_settings.update_one(
            {"user_id": user_id, "target_id": target_id}, {"$set": data}, upsert=True)

async def _unset_settings(key, fields: list):
    """Global: field hata do. Channel: None se override karo (warna global value wapas dikhne lagti)."""
    user_id, target_id = _resolve(key)
    if target_id is None:
        await user_settings.update_one({"user_id": user_id}, {"$unset": {f: "" for f in fields}}, upsert=True)
    else:
        await target_settings.update_one(
            {"user_id": user_id, "target_id": target_id}, {"$set": {f: None for f in fields}}, upsert=True)

async def get_override_targets(user_id: int) -> set:
    """Un channels ke ids jinki apni alag settings hain."""
    rows = await target_settings.find({"user_id": user_id}, {"target_id": 1}).to_list(length=None)
    return {r["target_id"] for r in rows}

async def reset_scope(user_id: int, target_id: int) -> bool:
    """Ek channel ki alag settings hata do -> wo wapas global default use karega."""
    r = await target_settings.delete_one({"user_id": user_id, "target_id": target_id})
    return r.deleted_count > 0

# ── Forwarding ON/OFF ──
async def set_forwarding(user_id: int, enabled: bool):
    await _update_settings(user_id, {"forwarding_enabled": enabled})

async def is_forwarding_enabled(user_id: int) -> bool:
    doc = await _get_settings(user_id)
    return doc.get("forwarding_enabled", True)  # default ON

# ── Delay ──
async def set_delay(user_id: int, seconds: float):
    await _update_settings(user_id, {"delay": seconds})

async def get_delay(user_id: int) -> float:
    doc = await _get_settings(user_id)
    return doc.get("delay", 0.1)  # default 0.1s

# ── Keyword Filters ──
async def add_filter(user_id: int, word: str) -> bool:
    doc = await _get_settings(user_id)
    filters_list = doc.get("filters", [])
    word = word.lower().strip()
    if word in filters_list:
        return False
    filters_list.append(word)
    await _update_settings(user_id, {"filters": filters_list})
    return True

async def remove_filter(user_id: int, word: str) -> bool:
    doc = await _get_settings(user_id)
    filters_list = doc.get("filters", [])
    word = word.lower().strip()
    if word not in filters_list:
        return False
    filters_list.remove(word)
    await _update_settings(user_id, {"filters": filters_list})
    return True

async def get_filters(user_id: int) -> list:
    doc = await _get_settings(user_id)
    return doc.get("filters", [])

async def clear_filters(user_id: int):
    """✅ NEW: interactive settings menu ke 'Clear All' button ke liye."""
    await _update_settings(user_id, {"filters": []})

# ── Blacklist Words (jin words wale messages SKIP honge) ──
async def add_blacklist_word(user_id: int, word: str) -> bool:
    doc = await _get_settings(user_id)
    bl = doc.get("blacklist", [])
    word = word.lower().strip()
    if word in bl:
        return False
    bl.append(word)
    await _update_settings(user_id, {"blacklist": bl})
    return True

async def remove_blacklist_word(user_id: int, word: str) -> bool:
    doc = await _get_settings(user_id)
    bl = doc.get("blacklist", [])
    word = word.lower().strip()
    if word not in bl:
        return False
    bl.remove(word)
    await _update_settings(user_id, {"blacklist": bl})
    return True

async def get_blacklist(user_id: int) -> list:
    doc = await _get_settings(user_id)
    return doc.get("blacklist", [])

async def clear_blacklist(user_id: int):
    await _update_settings(user_id, {"blacklist": []})

# ── Custom Content-Type Filters (Forward tag / Text / Doc / Video / Photo / Audio / Sticker) ──
DEFAULT_CONTENT_FILTERS = {
    "forward_tag": False,   # False = copy (no "Forwarded From" tag) — current default behavior
    "text": True,
    "document": True,
    "video": True,
    "photo": True,
    "audio": True,
    "sticker": True,
    "voice": True,
    "video_note": True,
    "animation": True,
    "skip_duplicates": True,   # ✅ NEW: same file (file_unique_id) dobara same target pe post nahi hoga
    "dup_mode": "smart",       # 🧬 Smart Duplicate: file / smart / ultra  (string hai, toggle nahi hota)
    "link_only": False,        # 🔗 Link Only: image post se sirf caption ka link bhejo (Content Types ka toggle)
    "quality_order": False,    # 📶 Quality Order: ek episode ki qualities 240p -> 1080p ek line mein (alag ON/OFF)
    "qo_wait": 10,             # 📶 kitne minute tak baaki qualities ka intezaar (2 / 5 / 10 / 20)
}

async def get_content_filters(user_id: int) -> dict:
    doc = await _get_settings(user_id)
    cf = doc.get("content_filters", {})
    merged = DEFAULT_CONTENT_FILTERS.copy()
    merged.update(cf)
    return merged

async def toggle_content_filter(user_id: int, key: str) -> bool:
    """Toggle karo aur naya (updated) value return karo."""
    if key not in DEFAULT_CONTENT_FILTERS or key in ("dup_mode", "qo_wait"):
        raise ValueError(f"Unknown content filter key: {key}")
    cf = await get_content_filters(user_id)
    cf[key] = not cf[key]
    await _update_settings(user_id, {"content_filters": cf})
    return cf[key]

# ==================== DUPLICATE PROTECTION ====================
# Ek hi file (file_unique_id) do alag sources se aaye to same target pe sirf ek baar post hogi.
# Har (user, target, file) ka ek record banta hai; unique index ki wajah se do sources ek
# saath bhi aayein to sirf ek hi "claim" jeet'ta hai. Purane records DEDUP_TTL_DAYS baad
# apne-aap delete ho jaate hain (DB bada na ho).
DEDUP_TTL_DAYS = 60
_dedup_ready = False


async def _ensure_dedup_index():
    global _dedup_ready
    if _dedup_ready:
        return
    await forwarded_files.create_index(
        [("user_id", 1), ("target_id", 1), ("file_unique_id", 1)], unique=True)
    await forwarded_files.create_index("created_at", expireAfterSeconds=DEDUP_TTL_DAYS * 86400)
    _dedup_ready = True


# 🧬 Smart Duplicate: ek file ki kai fingerprints (FileKey.alts) hoti hain. Sab ek saath claim hoti
# hain — koi bhi ek pehle se mili to file duplicate hai aur jo naye record bane the wo wapas hata diye jaate.
_dup_counter: dict = {}   # user_id -> is run mein kitne duplicate pakde gaye (Old Forward ke progress ke liye)
dup_stats = db['dup_stats']   # (user_id, layer) -> count (file / name / media / title)


def dup_count(user_id: int) -> int:
    return _dup_counter.get(user_id, 0)


async def _count_dup(user_id: int, layer: str):
    _dup_counter[user_id] = _dup_counter.get(user_id, 0) + 1
    try:
        await dup_stats.update_one({"user_id": user_id, "layer": layer},
                                   {"$inc": {"count": 1}}, upsert=True)
    except Exception:
        pass


async def get_dup_stats(user_id: int) -> dict:
    out = {"file": 0, "name": 0, "media": 0, "title": 0}
    try:
        async for row in dup_stats.find({"user_id": user_id}):
            out[row.get("layer", "file")] = row.get("count", 0)
    except Exception:
        pass
    return out


def _fp_keys(file_unique_id) -> list:
    return [str(file_unique_id)] + list(getattr(file_unique_id, "alts", ()) or ())


async def claim_file(user_id: int, target_id: int, file_unique_id: str) -> bool:
    """True = file naya hai (claim ho gaya, forward karo). False = pehle ja chuka hai (skip)."""
    import logging
    from datetime import datetime
    from pymongo.errors import DuplicateKeyError
    from Mrn_OfficialXForward.smartdup import layer_of
    inserted = []
    try:
        await _ensure_dedup_index()
        for key in _fp_keys(file_unique_id):
            try:
                await forwarded_files.insert_one({
                    "user_id": user_id, "target_id": target_id,
                    "file_unique_id": key, "created_at": datetime.utcnow(),
                })
                inserted.append(key)
            except DuplicateKeyError:
                # is layer ne duplicate pakda — jo naye records abhi bane the wo wapas hatao
                for done in inserted:
                    await forwarded_files.delete_one(
                        {"user_id": user_id, "target_id": target_id, "file_unique_id": done})
                await _count_dup(user_id, layer_of(key))
                return False
        return True
    except Exception as e:
        # DB glitch pe forwarding band nahi honi chahiye — fail-open
        logging.getLogger(__name__).warning(f"claim_file failed (allowing forward): {e}")
        return True


async def release_file(user_id: int, target_id: int, file_unique_id: str):
    """Forward fail ho gaya to claim wapas lo, taaki retry mein file skip na ho."""
    for key in _fp_keys(file_unique_id):
        await forwarded_files.delete_one(
            {"user_id": user_id, "target_id": target_id, "file_unique_id": key})


async def forget_files(user_id: int, target_id: int = None) -> int:
    """Yaad rakhi hui files bhool jao (target_id=None -> user ke saare channels)."""
    q = {"user_id": user_id}
    if target_id is not None:
        q["target_id"] = target_id
    res = await forwarded_files.delete_many(q)
    return res.deleted_count


# ── End Text (Footer) ──
async def set_endtext(user_id: int, text: str):
    await _update_settings(user_id, {"endtext": text})

async def remove_endtext(user_id: int):
    await _unset_settings(user_id, ["endtext"])

async def get_endtext(user_id: int) -> str | None:
    doc = await _get_settings(user_id)
    return doc.get("endtext", None)

# ── All settings for a user (used in /status) ──
async def get_all_settings(user_id: int) -> dict:
    return await _get_settings(user_id)

# ==================== CUSTOM CAPTION TEMPLATE ====================

async def set_caption_template(user_id: int, template: str):
    await _update_settings(user_id, {"caption_template": template})

async def get_caption_template(user_id: int) -> str | None:
    doc = await _get_settings(user_id)
    return doc.get("caption_template", None)

async def remove_caption_template(user_id: int):
    await _unset_settings(user_id, ["caption_template"])


# ==================== CAPTION FORMAT (title line style) ====================
CAPTION_STYLES = ("default", "bold", "italic", "underline", "mono", "strike", "spoiler", "plain")

async def get_caption_style(user_id) -> str:
    doc = await _get_settings(user_id)
    style = doc.get("caption_style") or "default"
    return style if style in CAPTION_STYLES else "default"

async def set_caption_style(user_id, style: str):
    if style not in CAPTION_STYLES:
        raise ValueError(f"Unknown caption style: {style}")
    await _update_settings(user_id, {"caption_style": style})


# ==================== WORD REPLACE (Old:New rules) ====================

async def add_replacements(user_id: int, rules: list) -> int:
    """rules = list of (old, new) tuples. Same 'old' (case-insensitive) gets updated."""
    doc = await _get_settings(user_id)
    existing = doc.get("replacements", [])  # list of [old, new]
    lower_keys = {r[0].lower(): i for i, r in enumerate(existing)}
    added = 0
    for old, new in rules:
        old = old.strip()
        new = new.strip()
        if not old:
            continue
        key = old.lower()
        if key in lower_keys:
            existing[lower_keys[key]] = [old, new]
        else:
            existing.append([old, new])
            lower_keys[key] = len(existing) - 1
            added += 1
    await _update_settings(user_id, {"replacements": existing})
    return added

async def remove_replacements(user_id: int, olds: list) -> int:
    doc = await _get_settings(user_id)
    existing = doc.get("replacements", [])
    lower_targets = {o.strip().lower() for o in olds if o.strip()}
    new_list = [r for r in existing if r[0].lower() not in lower_targets]
    removed = len(existing) - len(new_list)
    await _update_settings(user_id, {"replacements": new_list})
    return removed

async def get_replacements(user_id: int) -> list:
    doc = await _get_settings(user_id)
    return [tuple(r) for r in doc.get("replacements", [])]

async def clear_replacements(user_id: int):
    await _update_settings(user_id, {"replacements": []})


# ==================== WORD REMOVE (caption cleanup) ====================

async def _own_remove_words(key) -> list:
    """Sirf us scope ki apni list (global ho to global, channel ho to channel override) — merged nahi."""
    user_id, target_id = _resolve(key)
    if target_id is None:
        doc = await user_settings.find_one({"user_id": user_id}) or {}
    else:
        doc = await target_settings.find_one({"user_id": user_id, "target_id": target_id}) or {}
    return list(doc.get("remove_words") or [])

async def add_remove_words(user_id: int, words: list) -> int:
    own = await _own_remove_words(user_id)
    visible = await get_remove_words(user_id)          # global + channel (duplicate check ke liye)
    lower_existing = {w.lower() for w in visible}
    added = 0
    for w in words:
        w = w.strip()
        if w and w.lower() not in lower_existing:
            own.append(w)
            lower_existing.add(w.lower())
            added += 1
    await _update_settings(user_id, {"remove_words": own})
    return added

async def remove_remove_words(user_id: int, words: list) -> int:
    own = await _own_remove_words(user_id)
    lower_targets = {w.strip().lower() for w in words if w.strip()}
    new_list = [w for w in own if w.lower() not in lower_targets]
    removed = len(own) - len(new_list)
    await _update_settings(user_id, {"remove_words": new_list})
    return removed

async def get_remove_words(user_id: int) -> list:
    doc = await _get_settings(user_id)
    return doc.get("remove_words", [])

async def clear_remove_words(user_id: int):
    await _update_settings(user_id, {"remove_words": []})


# ==================== RESET ALL SETTINGS ====================

async def reset_all_settings(user_id: int):
    """
    ✅ NEW: /reset command ke liye — SAB KUCH default pe wapas: caption
    template, footer/prefix (endtext), filters, replace-rules, remove-words
    AUR source/target channel mappings — sab delete ho jaayenge.
    """
    await user_settings.update_one(
        {"user_id": user_id},
        {
            "$unset": {"caption_template": "", "endtext": "", "caption_style": ""},
            "$set": {"filters": [], "replacements": [], "remove_words": [], "blacklist": [],
                      "content_filters": DEFAULT_CONTENT_FILTERS.copy()},
        },
        upsert=True,
    )
    await target_settings.delete_many({"user_id": user_id})  # ✅ NEW: channel overrides bhi
    await clear_all_mappings(user_id)


# ==================== ADMIN SYSTEM ====================

async def add_admin(owner_id: int, target_user_id: int):
    await admins_col.update_one(
        {"owner_id": owner_id, "admin_id": target_user_id},
        {"$set": {"owner_id": owner_id, "admin_id": target_user_id}},
        upsert=True
    )

async def remove_admin(owner_id: int, target_user_id: int) -> bool:
    result = await admins_col.delete_one({"owner_id": owner_id, "admin_id": target_user_id})
    return result.deleted_count > 0

async def get_admins(owner_id: int) -> list:
    cursor = admins_col.find({"owner_id": owner_id})
    docs = await cursor.to_list(length=None)
    return [d["admin_id"] for d in docs]

async def is_admin(owner_id: int, user_id: int) -> bool:
    if owner_id == user_id:
        return True
    doc = await admins_col.find_one({"owner_id": owner_id, "admin_id": user_id})
    return doc is not None

# ── Ban System ──
async def ban_user(owner_id: int, target_user_id: int):
    await banned_col.update_one(
        {"owner_id": owner_id, "banned_id": target_user_id},
        {"$set": {"owner_id": owner_id, "banned_id": target_user_id}},
        upsert=True
    )

async def unban_user(owner_id: int, target_user_id: int) -> bool:
    result = await banned_col.delete_one({"owner_id": owner_id, "banned_id": target_user_id})
    return result.deleted_count > 0

async def is_banned(owner_id: int, user_id: int) -> bool:
    doc = await banned_col.find_one({"owner_id": owner_id, "banned_id": user_id})
    return doc is not None


# ==================== STATS ====================

async def increment_forward_count(user_id: int, count: int = 1):
    await stats_col.update_one(
        {"user_id": user_id},
        {"$inc": {"total_forwarded": count}},
        upsert=True
    )

async def get_forward_count(user_id: int) -> int:
    doc = await stats_col.find_one({"user_id": user_id})
    return doc.get("total_forwarded", 0) if doc else 0

async def reset_forward_count(user_id: int):
    await stats_col.update_one({"user_id": user_id}, {"$set": {"total_forwarded": 0}}, upsert=True)
