"""
📶 Quality Order — ek episode ki saari qualities 240p → 360p → 480p → 720p → 1080p ek line mein.

Problem: source par qualities ulta-pulta upload hoti hain aur alag episodes aapas mein mix ho jaate hain
(Pushpa 240p, Mehak 360p, Pushpa 360p, Mehak 720p ...). Is mode mein:

  1. Episode ki file aate hi roki jaati hai (episode = show ka naam + S01E05 ya date + language).
  2. Saari qualities aa jaayein to sorted order mein ek saath jaati hain. "Saari" ka matlab platform ki list:
        JHS (JSTAR)  240 · 360 · 480 · 720 · 1080
        SLIV         240 · 360 · 540 · 720 · 1080
        ZEE5         360 · 480 · 540/576 · 720 · 1080
        SNXT         180 · 216 · 288 · 360 · 540/576 · 720 · 1080
        DP           360 · 480 · 720 · 1080   — SAKHT: 1080p tak poori list aaye tabhi episode jaata hai;
                     sirf 720p tak aaye to NAHI jaata (1080p ka intezaar, 6 ghante tak). 240p band;
                     360/480/720 do baar aayein (do sets se) to BADI file jaati hai.
        AMZN, NF     AUTO — koi fixed list nahi; bot us show ki qualities khud seekhta hai
  3. Kuch quality na aaye to wait time (2/5/10/20 min) ke baad jitni aayi utni sorted order mein jaati hain.
     AUTO / pehchan mein na aaye wale platform: pichhle episodes se seekhi hui qualities poori aate hi bhej di
     jaati hain; pehli baar (ya seekhi list poori na ho) to 2 min tak nayi quality na aaye tab.
  4. Episodes ek ke baad ek: jo episode pehle aaya wahi pehle poora jaata hai, phir agla.

Jin messages mein episode/date + quality na mile (movies, text, photo, albums) wo turant, pehle jaise forward hote hain.
Roki hui files MongoDB mein likhi rehti hain — bot restart ho to wapas uthake bhej di jaati hain.
ON/OFF alag button se (settings -> 📶 Quality Order), har channel ka apna ya global (scope ke hisaab se).
"""
import asyncio
import logging
import time
from datetime import datetime

from pyrogram import Client, filters, enums

from Mrn_OfficialXForward import database, ui, smartdup
from Mrn_OfficialXForward import forward as fwd
from Mrn_OfficialXForward.ui import esc, screen, kv, quote, btn, kb, nav, usage

logger = logging.getLogger(__name__)
HTML = enums.ParseMode.HTML

WAITS = (2, 5, 10, 20)          # minutes
SETTLE_UNKNOWN = 120            # platform na pehchana ho: itni der nayi quality na aaye to bhej do (seconds)

SETTLE_DONE = 30                # AMZN / NF: seekhi hui qualities aa gayi to itni der aur (extra files ke liye)

_S240 = frozenset({216, 240, 288})
_S540 = frozenset({540, 576})
PLATFORMS = {
    "JHS":  [[{240}, {360}, {480}, {720}, {1080}]],
    "SLIV": [[{240}, {360}, _S540, {720}, {1080}]],
    "ZEE5": [[{360}, {480}, _S540, {720}, {1080}]],
    "SNXT": [[{180}, {216}, {288}, {360}, _S540, {720}, {1080}]],
    "DP":   [[{360}, {480}, {720}, {1080}]],
}
STRICT = ("DP",)            # in platforms ka episode poori list aaye tabhi jaata hai, adhoora kabhi nahi
PARK_MAX = 6 * 3600         # strict episode ka 1080p jaisi quality ke liye maximum intezaar (seconds)
BLOCKED = {                 # is platform ki ye qualities kabhi forward nahi hoti (Quality Order ON ho tab)
    "DP": {240},
}
AUTO = ("AMZN", "NF")        # fixed list nahi — qualities khud seekhta hai
_ALIASES = {"jhs": "JHS", "jstar": "JHS", "jiohotstar": "JHS", "sliv": "SLIV", "sonyliv": "SLIV",
            "zee5": "ZEE5", "snxt": "SNXT", "dp": "DP",
            "amzn": "AMZN", "amazon": "AMZN", "nf": "NF", "netflix": "NF"}
_MEDIA = ("video", "document", "animation")

_col = database.db["quality_hold"]
_learn = database.db["quality_learn"]       # {_id: "PLATFORM|show"} -> heights jo is show mein aati rahi hain


# ═══════════════════════════ pehchan ═══════════════════════════
def platform_of(name: str):
    for tok in smartdup.normalize_name(name).split():
        if tok in _ALIASES:
            return _ALIASES[tok]
    return None


def _slot_text(slot) -> str:
    return "/".join(str(x) for x in sorted(slot))


def pattern_text(pattern) -> str:
    return " · ".join(_slot_text(s) for s in pattern)


def is_complete(platform, heights: set, learned=None) -> bool:
    if PLATFORMS.get(platform):
        return any(all(slot & heights for slot in pattern) for pattern in PLATFORMS[platform])
    return bool(learned) and set(learned) <= heights        # AUTO: seekhi hui list poori ho gayi


def _fsize(m) -> int:
    for a in _MEDIA:
        media = getattr(m, a, None)
        if media:
            try:
                return int(getattr(media, "file_size", 0) or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def _fid(m) -> str:
    for a in _MEDIA:
        media = getattr(m, a, None)
        if media:
            return getattr(media, "file_unique_id", None) or f"msg{m.id}"
    return f"msg{m.id}"


def missing(platform, heights: set) -> str:
    """Sabse kam bachi hui list (dikhane ke liye): '720 · 1080'."""
    best = None
    for pattern in PLATFORMS.get(platform, []):
        lack = [_slot_text(s) for s in pattern if not (s & heights)]
        if best is None or len(lack) < len(best):
            best = lack
    return " · ".join(best) if best else "?"


def identify(msg):
    """(episode_key, height, platform, info) ya None — None ka matlab: is message ko roka nahi jaayega."""
    if getattr(msg, "media_group_id", None):
        return None                                   # albums ko mat todo
    media = next((getattr(msg, a, None) for a in _MEDIA if getattr(msg, a, None)), None)
    if not media:
        return None
    name = getattr(media, "file_name", None) or ""
    cap = (getattr(msg, "caption", None) or "").strip().split("\n")[0]
    for candidate in (name, cap):
        key, info = smartdup.episode_key(candidate) if candidate else (None, None)
        if key:
            return key, int(info["res"].rstrip("p")), platform_of(name) or platform_of(cap), info
    return None


# ═══════════════════════════ roka hua group ═══════════════════════════
class Group:
    def __init__(self, uid, tid, key, info, wait_s, client, sender, delay, cs, first=None):
        self.uid, self.tid, self.key, self.info = uid, tid, key, info
        self.wait_s, self.client, self.sender, self.delay, self.cs = wait_s, client, sender, delay, cs
        self.items = []                      # [(height, message)]
        self.first = first or time.time()
        self.last = time.time()
        self.platform = None
        self.learned = frozenset()
        self.changed = asyncio.Event()
        self.ready = False
        self.immediate = False
        self.parked = False          # strict: wait time ke baad bhi poora nahi — lane se hata kar intezaar
        self.task = None


class Lane:
    """Ek (user, target) ki line: groups arrival order mein, ek ke baad ek."""
    def __init__(self):
        self.groups = []
        self.lock = asyncio.Lock()


_lanes: dict = {}
_groups: dict = {}


def _lane(uid, tid) -> Lane:
    return _lanes.setdefault((uid, tid), Lane())


def _learn_id(platform, title) -> str:
    return f"{platform or 'unknown'}|{title}"


async def _load_learned(platform, title) -> frozenset:
    if PLATFORMS.get(platform):
        return frozenset()
    try:
        doc = await _learn.find_one({"_id": _learn_id(platform, title)})
        return frozenset(int(x) for x in (doc or {}).get("heights", []))
    except Exception:
        return frozenset()


async def _remember(g: Group, heights):
    """AUTO / unknown platform: is show mein jo qualities aayin unhe yaad rakho (list sirf badhti hai)."""
    if PLATFORMS.get(g.platform) or not heights:
        return
    try:
        await _learn.update_one({"_id": _learn_id(g.platform, g.info["title"])},
                                {"$addToSet": {"heights": {"$each": sorted(heights)}}}, upsert=True)
    except Exception as e:
        logger.warning(f"quality learn save failed: {e}")


async def _save(g: Group, h: int, m):
    try:
        await _col.insert_one({"user_id": g.uid, "target_id": g.tid, "source_id": m.chat.id, "msg_id": m.id,
                               "key": g.key, "height": h, "first_ts": g.first, "created_at": datetime.utcnow()})
    except Exception as e:
        logger.warning(f"quality hold save failed: {e}")


async def _forget(g: Group, m):
    try:
        await _col.delete_one({"user_id": g.uid, "target_id": g.tid, "source_id": m.chat.id, "msg_id": m.id})
    except Exception:
        pass


async def _hold(uid, tid, ident, m, client, sender, delay, cs, wait_s, persist=True, immediate=False, first=None):
    key, h, plat, info = ident
    gk = (uid, tid, key)
    g = _groups.get(gk)
    if g is None:
        g = Group(uid, tid, key, info, wait_s, client, sender, delay, cs, first=first)
        _groups[gk] = g
        _lane(uid, tid).groups.append(g)
        g.task = asyncio.create_task(_run(g))
    g.items.append((h, m))
    g.last = time.time()
    if g.platform is None and plat:
        g.platform = plat
    if len(g.items) == 1 or not g.learned:
        g.learned = await _load_learned(g.platform, g.info["title"])
    g.immediate = g.immediate or immediate
    if persist:
        await _save(g, h, m)
    g.changed.set()


async def _run(g: Group):
    """Group kab tak ruke: poori list aa gayi ya wait khatam — phir 'ready'.
    STRICT platform (DP): adhoora kabhi nahi bhejta — poori list ka intezaar (PARK_MAX tak), warna chhod deta hai."""
    discard = False
    try:
        while True:
            g.changed.clear()
            now = time.time()
            heights = {h for h, _ in g.items}
            if g.immediate or (g.platform not in AUTO and is_complete(g.platform, heights, g.learned)):
                break
            if g.platform in STRICT:
                if now >= g.first + PARK_MAX:
                    discard = True
                    break
                if not g.parked and now >= g.first + g.wait_s:
                    await _park(g)                       # peeche wale episodes na ruken
                deadline = g.first + (PARK_MAX if g.parked else g.wait_s)
            else:
                deadline = g.first + g.wait_s
                if not PLATFORMS.get(g.platform):
                    # AUTO: pehle wali saari qualities aa chuki hon to sirf thoda rukna hai
                    done = g.platform in AUTO and is_complete(g.platform, heights, g.learned)
                    deadline = min(deadline, g.last + (SETTLE_DONE if done else SETTLE_UNKNOWN))
                if now >= deadline:
                    break
            try:
                await asyncio.wait_for(g.changed.wait(), timeout=max(0.5, deadline - now))
            except asyncio.TimeoutError:
                pass
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("quality-order group wait failed")
        discard = g.platform in STRICT
    lane = _lane(g.uid, g.tid)
    if discard:
        await _discard(g, lane)
    elif g.parked:                                       # poori list aa gayi — apne block mein ek saath bhejo
        _groups.pop((g.uid, g.tid, g.key), None)
        async with lane.lock:
            await _send(g)
    else:
        g.ready = True
        await _pump(lane)


async def _park(g: Group):
    """Strict episode wait time tak poora nahi hua: lane se hatao taaki baaki episodes na ruken, intezaar jaari."""
    lane = _lane(g.uid, g.tid)
    g.parked = True
    if g in lane.groups:
        lane.groups.remove(g)
    logger.info(f"quality-order: parked {g.info['title']} {g.info['ep']} — have {sorted({h for h, _ in g.items})}")
    await _pump(lane)


async def _discard(g: Group, lane: Lane):
    """Strict episode ki poori list kabhi nahi aayi — kuch nahi bheja; DB saaf; log mein ek line."""
    if g in lane.groups:
        lane.groups.remove(g)
    _groups.pop((g.uid, g.tid, g.key), None)
    have = sorted({h for h, _ in g.items})
    for _h, m in g.items:
        await _forget(g, m)
    logger.info(f"quality-order: dropped {g.info['title']} {g.info['ep']} — only {have} arrived")
    try:
        from Mrn_OfficialXForward.logger import send_log
        await send_log(g.client, f"📶 <b>Quality Order</b>\n<b>Not sent</b> · {g.info['title']} {g.info['ep']}\n"
                                 f"<b>Arrived</b> · {' '.join(str(h) for h in have)}p\n<b>Missing</b> · "
                                 f"{missing(g.platform, set(have))}p")
    except Exception as e:
        logger.debug(f"discard log skipped: {e}")
    await _pump(lane)


async def _pump(lane: Lane):
    """Jo episode poora ho gaya use turant bhejo — pehle wale adhoore episode ka intezaar nahi.
    Ek baar mein ek hi episode jaata hai, isliye episodes aapas mein mix nahi hote."""
    async with lane.lock:
        while True:
            g = next((x for x in lane.groups if x.ready), None)
            if g is None:
                break
            lane.groups.remove(g)
            _groups.pop((g.uid, g.tid, g.key), None)
            await _send(g)


async def _send(g: Group):
    # ek quality ek hi baar: DP ke do sets mein 360/480/720 dono mein aate hain — BADI file jaati hai
    # (360–1080 wala set, 240–720 wale set se bada hota hai); barabar ho to jo pehle aayi.
    keep = []
    if g.platform in AUTO:
        # AMZN / NF: ek hi quality (720p / 1080p) ki 2-3 alag files hoti hain — sab jaati hain.
        # Sirf bilkul wahi file (same file_unique_id) dobara aaye to chhodte hain.
        ids = set()
        for h, m in g.items:
            fid = _fid(m)
            if fid in ids:
                await _forget(g, m)
                continue
            ids.add(fid)
            keep.append((h, m))
    else:
        best = {}
        for h, m in g.items:
            if h not in best or _fsize(m) > _fsize(best[h]):
                best[h] = m
        for h, m in g.items:
            if best[h] is m and all(m is not k for _, k in keep):
                keep.append((h, m))
            else:
                logger.info(f"quality-order: dropping extra {h}p of {g.info['title']} {g.info['ep']}")
                await _forget(g, m)
    seen = {h for h, _ in keep}
    items = sorted(keep, key=lambda x: (x[0], _fsize(x[1]), x[1].id))   # 240p -> 1080p, same quality: chhoti pehle
    logger.info(f"quality-order: sending {g.info['title']} {g.info['ep']} -> {[h for h, _ in items]}")
    await _remember(g, seen)
    for h, m in items:
        try:
            await fwd.forward_buffered_messages(g.client, [m], g.tid, sender_client=g.sender,
                                                msg_delay=0, caption_settings=g.cs)
        except Exception as e:
            logger.warning(f"quality-order send failed ({g.info['title']} {h}p): {type(e).__name__}: {e}")
        finally:
            await _forget(g, m)
        await asyncio.sleep(g.delay)


async def submit(client, payload, chat_id, sender_client, msg_delay, cs):
    """forward.py ka forward_target yahan bhejta hai (jab Quality Order ON ho). Episode wali files rokti hai,
    baaki turant forward. Return: abhi turant forward hui messages ki ginti."""
    uid = cs.get("user_id")
    wait_s = max(1.0, float(cs.get("qo_wait") or 10) * 60)
    passthrough = []
    for m in payload:
        ident = identify(m)
        if ident is None:
            passthrough.append(m)
            continue
        if ident[1] in BLOCKED.get(ident[2], ()):                # jaise DP ki 240p: forward hi nahi hoti
            logger.info(f"quality-order: {ident[2]} {ident[1]}p is switched off — skipped ({ident[3]['title']} {ident[3]['ep']})")
            continue
        await _hold(uid, chat_id, ident, m, client, sender_client, msg_delay, cs, wait_s)
    if not passthrough:
        return 0
    return await fwd.forward_buffered_messages(client, passthrough, chat_id, sender_client=sender_client,
                                               msg_delay=msg_delay, caption_settings=cs)


def release_user(uid: int) -> int:
    """Quality Order OFF hone par roki hui files turant (sorted) bhej do."""
    n = 0
    for (u, _t, _k), g in list(_groups.items()):
        if u != uid:
            continue
        g.immediate = True                              # OFF = feature band: jo ruka hai sab (sorted) chala jaata hai
        g.changed.set()
        n += len(g.items)
    return n


def waiting(uid: int):
    rows = []
    for (u, _t, _k), g in _groups.items():
        if u != uid:
            continue
        heights = {h for h, _ in g.items}
        rows.append((g.first, g, heights))
    rows.sort(key=lambda r: r[0])
    return [(g.info["title"], g.info["ep"], sorted(hs), g.platform, hs) for _, g, hs in rows]


async def resume_held(client):
    """Bot start par: restart se pehle roki hui files wapas uthao aur sorted bhej do."""
    try:
        rows = await _col.find({}).to_list(length=None)
    except Exception as e:
        logger.warning(f"quality-hold resume failed: {e}")
        return
    if not rows:
        return
    from Mrn_OfficialXForward import oldforward
    rows.sort(key=lambda r: r.get("first_ts", 0))
    by = {}
    for r in rows:
        by.setdefault((r["user_id"], r["target_id"], r["source_id"]), []).append(r)
    restored = 0
    for (uid, tid, sid), docs in by.items():
        ub = fwd.active_userbots.get(uid)
        if not ub or not ub.is_connected:
            logger.warning(f"quality-hold: account of {uid} not connected, dropping {len(docs)} held files")
            for d in docs:
                await _col.delete_one({"_id": d["_id"]})
            continue
        try:
            got = await fwd.handle_flood(ub.get_messages, chat_id=sid, message_ids=[d["msg_id"] for d in docs])
            got = {m.id: m for m in (got if isinstance(got, list) else [got]) if m and not getattr(m, "empty", False)}
            own = await database.get_override_targets(uid)
            cfg_t = await oldforward._load_target(uid, tid, own)
        except Exception as e:
            logger.warning(f"quality-hold resume for {uid}->{tid} failed: {e}")
            continue
        for d in docs:
            m = got.get(d["msg_id"])
            ident = identify(m) if m else None
            if ident is None:
                await _col.delete_one({"_id": d["_id"]})
                continue
            strict = ident[2] in STRICT          # adhoora DP seedha 'parked': aage ke episodes ko na roke
            await _hold(uid, tid, ident, m, client, ub, cfg_t["delay"], cfg_t["cs"], 0.5 if strict else 60,
                        persist=False, immediate=not strict, first=d.get("first_ts"))
            restored += 1
    if restored:
        logger.info(f"quality-order: restored {restored} held files after restart")


# ═══════════════════════════ menu ═══════════════════════════
async def _render_qo(user_id: int):
    from Mrn_OfficialXForward import helper
    cf = await database.get_content_filters(user_id)
    on = bool(cf.get("quality_order", False))
    wait = cf.get("qo_wait") if cf.get("qo_wait") in WAITS else 10
    plat_lines = []
    for name, patterns in PLATFORMS.items():
        for p in patterns:
            plat_lines.append(f"{name}{' (JSTAR)' if name == 'JHS' else ''} · {pattern_text(p)}")
    plat_lines.append("AMZN · NF · auto (learns each show's qualities)")
    blocks = [
        quote(kv("Quality Order", ui.state(on, "On", "Off")) + "\n" + kv("Wait up to", f"{wait} min")),
        "Files of one episode go together in a line, <b>240p → 1080p</b>. A complete episode does not wait for an "
        "incomplete one. When every quality of the platform has arrived, sending starts at once; "
        "if some never come, it starts after the wait time. A quality that comes twice is sent once (AMZN / NF: every different file is sent).",
        quote(esc("\n".join(plat_lines))),
        "DP: sent only when 360, 480, 720 and 1080 have all arrived. If 1080p is missing (only up to 720p), "
        "it is NOT sent — it keeps waiting up to 6 hours for 1080p. 240p is switched off. If a quality comes twice, "
        "the bigger file is sent.",
    ]
    w = waiting(user_id)
    if w:
        lines = []
        for title, ep, hs, plat, hset in w[:5]:
            lack = missing(plat, hset) if PLATFORMS.get(plat) else "auto"
            lines.append(f"{title} {ep}\n  have {' '.join(str(h) for h in hs)} · need {lack}")
        blocks.append(quote(kv("Waiting now", f"{len(w)} episode(s)") + "\n" + esc("\n".join(lines))))
    text = screen("📶", "Quality Order", *blocks, subtitle=await helper._sub(user_id),
                  hint="Test a name with /qcheck <file name>.")

    def wbtn(m):
        return btn(("✅ " if m == wait else "") + f"{m} min", f"qo:wait:{m}")

    markup = kb([btn("🔴 Turn Off" if on else "🟢 Turn On", "qo:toggle")],
                [wbtn(m) for m in WAITS], nav())
    return text, markup


def _register_menu():
    from Mrn_OfficialXForward import helper
    helper._MENU_RENDERERS["qo"] = _render_qo


_register_menu()


@Client.on_callback_query(filters.regex(r"^qo:(.+)$"))
async def cb_qo(client, cq):
    from Mrn_OfficialXForward.oldforward import _edit_cb
    uid = cq.from_user.id
    action = cq.matches[0].group(1)
    if action == "toggle":
        on = await database.toggle_content_filter(uid, "quality_order")
        if on:
            await cq.answer("Quality Order ON")
        else:
            n = release_user(uid)
            await cq.answer("Quality Order OFF" + (f" — sending {n} waiting file(s)" if n else ""))
    elif action.startswith("wait:"):
        try:
            minutes = int(action.split(":", 1)[1])
        except ValueError:
            return await cq.answer()
        if minutes not in WAITS:
            return await cq.answer()
        cf = await database.get_content_filters(uid)
        cf["qo_wait"] = minutes
        await database._update_settings(uid, {"content_filters": cf})
        await cq.answer(f"Wait up to {minutes} min")
    else:
        return await cq.answer()
    text, markup = await _render_qo(uid)
    await _edit_cb(client, cq, text, markup)


@Client.on_message(filters.command("qcheck") & filters.private)
async def cmd_qcheck(client, message):
    parts = (message.text or "").split(None, 1)
    name = parts[1].strip() if len(parts) > 1 else ""
    if not name:
        return await message.reply_text(ui.finish(usage(
            "/qcheck file name", "Shows how Quality Order reads a file name.",
            "/qcheck Show.S01E05.Episode.Name.360p.SLIV.WEB-DL.Hindi.mkv")), parse_mode=HTML)
    key, info = smartdup.episode_key(name)
    if not key:
        lines = ["Not touched — no episode/date + quality found, so it is forwarded straight away."]
    else:
        plat = platform_of(name)
        lines = [f"Show: {info['title']}", f"Episode: {info['ep']}", f"Quality: {info['res']}",
                 f"Language: {', '.join(info['langs']) or '-'}", f"Platform: {plat or 'not recognised'}"]
        if PLATFORMS.get(plat):
            lines.append("Expected: " + "  |  ".join(pattern_text(p) for p in PLATFORMS[plat]))
            if plat in STRICT:
                lines.append("Strict: the episode is sent only when the whole list has arrived.")
            if info["res"] and int(info["res"].rstrip("p")) in BLOCKED.get(plat, ()):
                lines.append(f"{info['res']} is switched off for {plat}: this file is NOT sent.")
        elif plat in AUTO:
            lines.append("Expected: auto — learned from this show's earlier episodes.")
        else:
            lines.append(f"Sent {SETTLE_UNKNOWN // 60} min after the last quality arrives.")
    await message.reply_text(ui.finish(screen("📶", "Qcheck", quote(esc("\n".join(lines))))), parse_mode=HTML)
