"""
📜 Old Forward  +  🧬 Smart Duplicate menu

Old Forward = source channel ke PURANE messages (history) ko target(s) mein forward karna —
wahi caption / replace / remove-words / footer / filters / duplicate-check ke saath jo live forwarding mein lagte hain.

  • Range: last N · message ID se ID tak · date se date tak · t.me link se
  • Shuru karne se pehle scan + preview (kitne messages, kitna time)
  • Live progress card: Pause / Resume / Stop, ETA, duplicates skipped
  • Job MongoDB mein save hota hai — bot restart ho to wahin se aage chalta hai
  • Albums poore ke poore, order sahi (purane -> naye ya naye -> purane)

Yeh file plugin ki tarah apne-aap load hoti hai (Mrn_OfficialXForward/ ke andar). Settings menu mein
"menu:dup" aur "menu:oldfwd" screens helper._MENU_RENDERERS mein register hoti hain.
"""
import asyncio
import logging
import re
import time
import uuid
from datetime import datetime, timedelta

from pyrogram import Client, filters, enums

import config as cfg
from Mrn_OfficialXForward import database, ui, smartdup, panel
from Mrn_OfficialXForward import forward as fwd
from Mrn_OfficialXForward.ui import esc, code, note, screen, usage, kv, quote, btn, kb, nav
from Mrn_OfficialXForward.logger import send_log

logger = logging.getLogger(__name__)
HTML = enums.ParseMode.HTML

MAX_JOB = 5000            # ek job mein max messages
SCAN_LIMIT = 40000        # date-range scan mein itne messages se zyada nahi padhenge
CHUNK = 100               # ek baar mein itne message fetch (Telegram limit)
UI_EVERY = 4.0            # progress card kitni der mein ek baar update ho
FAIL_STREAK_STOP = 25     # lagataar itne messages fail hon to job ruk jaata hai

SPEEDS = {
    "safe":   ("🐢 Safe",   2.0),
    "normal": ("⚡ Normal", 1.0),
    "fast":   ("🚀 Fast",   None),     # None = user ka apna delay setting
}

_jobs = database.db["old_forward_jobs"]
_runners: dict = {}     # user_id -> Runner
_wiz: dict = {}         # user_id -> wizard state (in-memory; sirf setup ke dauran)
_photo_msgs: set = set()   # (chat_id, msg_id) jo photo (settings panel) messages hain — unka caption edit hota hai


# ═══════════════════════════ range parse ═══════════════════════════
_LINK = re.compile(r"t\.me/(?:c/\d+|[A-Za-z0-9_]{4,})/(\d+)", re.I)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def parse_range(text: str):
    """(range_dict, None) ya (None, error_text).
    Formats: `100` · `last 100` · `500-900` · `500-` · `from 500` · `date 2026-11-01 2026-11-15` · t.me link(s)"""
    t = (text or "").strip()
    if not t:
        return None, "Send a range."

    links = [int(x) for x in _LINK.findall(t)]
    if links:
        if len(links) == 1:
            return {"kind": "ids", "from": links[0], "to": None}, None
        a, b = sorted(links[:2])
        return {"kind": "ids", "from": a, "to": b}, None

    low = t.lower()
    if low.startswith("date"):
        found = _DATE.findall(low)
        if not found:
            return None, "Date format: date 2026-11-01 2026-11-15"
        try:
            d1 = datetime.strptime(found[0], "%Y-%m-%d")
            d2 = (datetime.strptime(found[1], "%Y-%m-%d").replace(hour=23, minute=59, second=59)
                  if len(found) > 1 else datetime.now())
        except ValueError:
            return None, "That date is not valid. Use YYYY-MM-DD."
        if d2 < d1:      # ulta likh diya — palat do
            d1, d2 = d2.replace(hour=0, minute=0, second=0), d1.replace(hour=23, minute=59, second=59)
        return {"kind": "date", "from": d1.isoformat(), "to": d2.isoformat()}, None

    m = re.fullmatch(r"(?:last\s+)?(\d{1,7})", low)
    if m:
        n = int(m.group(1))
        if n < 1:
            return None, "Send a number above 0."
        if n > MAX_JOB:
            return None, f"One job can hold {MAX_JOB:,} messages at most. Send a smaller number."
        return {"kind": "last", "n": n}, None

    m = re.fullmatch(r"(?:from\s+)?(\d+)(?:\s*(?:-|\.\.|to)\s*(\d*)|\s+(\d+))?", low)
    if m:
        a = int(m.group(1))
        b_raw = m.group(2) or m.group(3)
        b = int(b_raw) if b_raw else None
        if b is not None and b < a:
            a, b = b, a
        return {"kind": "ids", "from": a, "to": b}, None

    return None, "I could not read that. Use one of the formats shown above."


def describe_range(r: dict) -> str:
    if r["kind"] == "last":
        return f"Last {r['n']:,} messages"
    if r["kind"] == "ids":
        return f"IDs {r['from']} → {r['to'] if r['to'] else 'latest'}"
    return f"{r['from'][:10]} → {r['to'][:10]}"


# ═══════════════════════════ scan ═══════════════════════════
def _usable(m) -> bool:
    return not (getattr(m, "empty", False) or getattr(m, "service", None))


async def scan_ids(ub, source_id: int, rng: dict):
    """History se message IDs nikalo (newest -> oldest). Returns (ids, info) ya raise ValueError(msg)."""
    ids, dates = [], []
    scanned = 0

    def take(m):
        ids.append(m.id)
        if getattr(m, "date", None):
            dates.append(m.date)

    kind = rng["kind"]
    if kind == "last":
        async for m in ub.get_chat_history(source_id, limit=rng["n"]):
            if _usable(m):
                take(m)
    elif kind == "ids":
        offset = (rng["to"] + 1) if rng.get("to") else 0
        async for m in ub.get_chat_history(source_id, offset_id=offset):
            scanned += 1
            if m.id < rng["from"]:
                break
            if _usable(m):
                take(m)
            if len(ids) > MAX_JOB or scanned > SCAN_LIMIT:
                break
    else:
        d_from = datetime.fromisoformat(rng["from"])
        d_to = datetime.fromisoformat(rng["to"])
        async for m in ub.get_chat_history(source_id, offset_date=d_to):
            scanned += 1
            d = m.date.replace(tzinfo=None) if getattr(m, "date", None) else None
            if d is not None and d < d_from:
                break
            if _usable(m) and (d is None or d <= d_to):
                take(m)
            if len(ids) > MAX_JOB or scanned > SCAN_LIMIT:
                break

    if len(ids) > MAX_JOB:
        raise ValueError(f"This range has more than {MAX_JOB:,} messages. Please narrow it down.")
    if not ids:
        raise ValueError("No messages found in that range.")
    info = {"count": len(ids), "min_id": min(ids), "max_id": max(ids),
            "first_date": min(dates).strftime("%Y-%m-%d") if dates else None,
            "last_date": max(dates).strftime("%Y-%m-%d") if dates else None}
    return ids, info


# ═══════════════════════════ per-target settings ═══════════════════════════
async def _load_target(uid: int, tid: int, own: set) -> dict:
    """Live forwarding jaise hi: is target ki (ya default) saari settings + caption_settings."""
    key = (uid, tid) if tid in own else (uid, None)
    (filters_, blacklist, cf, delay, endtext, template, repl, rem, style) = await asyncio.gather(
        database.get_filters(key), database.get_blacklist(key), database.get_content_filters(key),
        database.get_delay(key), database.get_endtext(key), database.get_caption_template(key),
        database.get_replacements(key), database.get_remove_words(key), database.get_caption_style(key))
    return {
        "filters": filters_, "blacklist": blacklist, "cf": cf, "delay": float(delay or 0),
        "cs": {
            "endtext": endtext or "", "caption_template": template or "",
            "caption_style": style or "default", "replace_rules": repl, "remove_words": rem,
            "forward_tag": cf.get("forward_tag", False), "user_id": uid,
            "skip_duplicates": cf.get("skip_duplicates", True), "dup_mode": cf.get("dup_mode"),
            "link_only": cf.get("link_only", False),
        },
    }


def _speed_delay(speed: str, user_delay: float) -> float:
    fixed = SPEEDS.get(speed, SPEEDS["normal"])[1]
    return float(user_delay or 0) if fixed is None else max(fixed, float(user_delay or 0))


# ═══════════════════════════ progress card ═══════════════════════════
def _bar(done: int, total: int, width: int = 12) -> str:
    pct = 0 if not total else done / total
    full = int(round(pct * width))
    return "▓" * full + "░" * (width - full) + f" {int(pct * 100)}%"


def _fmt_eta(seconds) -> str:
    if seconds is None or seconds < 0:
        return "—"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60:02d}m"


_STATUS_LABEL = {"running": "▶️ Running", "paused": "⏸ Paused", "done": "✅ Finished",
                 "stopped": "⏹ Stopped", "failed": "❌ Failed"}


def job_card(job: dict, rate: float = None) -> str:
    total, done = job["total"], job.get("done", 0)
    lines = [kv("Source", esc(ui.trim(job["source_title"], 34))),
             kv("Target", esc(ui.trim(job["target_label"], 34))),
             kv("Range", esc(job["range_text"]))]
    prog = [f"<code>{_bar(done, total)}</code>",
            kv("Done", f"{done:,} / {total:,}"),
            kv("Delivered", f"{job.get('sent', 0):,}") + "  ·  " + kv("Duplicates", f"{job.get('dups', 0):,}"),
            kv("Failed", f"{job.get('failed', 0):,}")]
    if job.get("filtered"):
        prog.append(kv("Filtered out", f"{job['filtered']:,}"))
    if job["status"] == "running" and rate and rate > 0:
        prog.append(kv("Speed", f"{rate:.1f} msg/s") + "  ·  " + kv("ETA", _fmt_eta((total - done) / rate)))
    if job.get("error"):
        prog.append(kv("Reason", esc(ui.trim(job["error"], 120))))
    return screen("📜", "Old Forward", quote("\n".join(lines)), quote("\n".join(prog)),
                  subtitle=_STATUS_LABEL.get(job["status"], job["status"]))


def job_buttons(job: dict):
    st = job["status"]
    if st == "running":
        return kb([btn("⏸ Pause", "of:pause"), btn("⏹ Stop", "of:stop")], [btn("🔄 Refresh", "of:refresh")], nav())
    if st == "paused":
        return kb([btn("▶️ Resume", "of:resume"), btn("⏹ Stop", "of:stop")], [btn("🔄 Refresh", "of:refresh")], nav())
    return kb([btn("➕ New Old Forward", "of:new")], nav())


# ═══════════════════════════ runner ═══════════════════════════
class Runner:
    def __init__(self, client, job: dict):
        self.client = client
        self.job = job
        self.run_evt = asyncio.Event()
        if job["status"] == "running":
            self.run_evt.set()
        self.stop_flag = False
        self.task = None
        self.chat_id = job.get("chat_id")
        self.msg_id = job.get("msg_id")
        if job.get("photo") and self.chat_id and self.msg_id:
            _photo_msgs.add((self.chat_id, self.msg_id))
        self._last_ui = 0.0
        self._t0 = None
        self._done0 = 0

    # ----- UI -----
    def bind(self, chat_id, msg_id, photo: bool = False):
        self.chat_id, self.msg_id = chat_id, msg_id
        self.job["chat_id"], self.job["msg_id"], self.job["photo"] = chat_id, msg_id, bool(photo)
        if photo:
            _photo_msgs.add((chat_id, msg_id))

    def rate(self):
        if self._t0 is None:
            return None
        el = time.monotonic() - self._t0
        gained = self.job.get("done", 0) - self._done0
        return gained / el if el > 3 and gained > 0 else None

    async def push_ui(self, force=False):
        if not (self.chat_id and self.msg_id):
            return
        now = time.monotonic()
        if not force and now - self._last_ui < UI_EVERY:
            return
        self._last_ui = now
        try:
            await panel.edit_by_id(
                self.client, self.chat_id, self.msg_id, job_card(self.job, self.rate()),
                job_buttons(self.job), photo=(self.chat_id, self.msg_id) in _photo_msgs)
        except Exception as e:      # MessageNotModified / FloodWait / message deleted — job nahi rukta
            logger.debug(f"progress edit skipped: {e}")

    async def save(self, *fields):
        data = {k: self.job.get(k) for k in fields} if fields else {
            k: v for k, v in self.job.items() if k not in ("_id", "ids")}
        data["updated_at"] = datetime.utcnow()
        try:
            await _jobs.update_one({"job_id": self.job["job_id"]}, {"$set": data})
        except Exception as e:
            logger.warning(f"old-forward job save failed: {e}")

    # ----- controls -----
    def start(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._guard())

    async def pause(self):
        self.job["status"] = "paused"
        self.run_evt.clear()
        await self.save("status")
        await self.push_ui(force=True)

    async def resume(self):
        self.job["status"] = "running"
        self.job.pop("error", None)
        self.run_evt.set()
        await self.save("status")
        self.start()
        await self.push_ui(force=True)

    async def stop(self):
        self.stop_flag = True
        self.run_evt.set()           # paused ho to bhi nikal jaaye
        if self.task is None or self.task.done():     # chal hi nahi raha — seedha band
            await self._finish("stopped")

    # ----- main loop -----
    async def _guard(self):
        try:
            await self._run()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("Old forward job crashed")
            self.job["error"] = f"{type(e).__name__}: {e}"
            await self._finish("failed")

    async def _finish(self, status: str):
        self.job["status"] = status
        self.job["finished_at"] = datetime.utcnow()
        await self.save()
        try:
            await _jobs.update_one({"job_id": self.job["job_id"]}, {"$unset": {"ids": ""}})
        except Exception:
            pass
        await self.push_ui(force=True)
        if status != "paused":
            _runners.pop(self.job["user_id"], None)
        if status in ("done", "stopped", "failed"):
            j = self.job
            took = (datetime.utcnow() - j["started_at"]).total_seconds() if j.get("started_at") else 0
            await send_log(self.client, "\n".join([
                "📜 <b>Old Forward " + {"done": "finished", "stopped": "stopped", "failed": "failed"}[status] + "</b>",
                "",
                "<b>User</b> · " + code(j["user_id"]),
                "<b>Source</b> · " + esc(j["source_title"]),
                "<b>Target</b> · " + esc(j["target_label"]),
                "<b>Range</b> · " + esc(j["range_text"]),
                "<b>Done</b> · " + f"{j.get('done', 0):,} / {j['total']:,}",
                "<b>Delivered</b> · " + f"{j.get('sent', 0):,}" + "  <b>Duplicates</b> · " + f"{j.get('dups', 0):,}"
                + "  <b>Failed</b> · " + f"{j.get('failed', 0):,}",
                "<b>Time</b> · " + _fmt_eta(took),
            ]))

    async def _fetch(self, ub, chunk_ids):
        got = await fwd.handle_flood(ub.get_messages, chat_id=self.job["source_id"], message_ids=chunk_ids)
        if not isinstance(got, list):
            got = [got]
        return [m for m in got if m and _usable(m)]

    async def _run(self):
        job = self.job
        uid = job["user_id"]
        ub = fwd.active_userbots.get(uid)
        if not ub or not ub.is_connected:
            job["error"] = "Your account is not connected. Use /login, then press Resume."
            job["status"] = "paused"
            self.run_evt.clear()
            await self.save()
            return await self.push_ui(force=True)

        doc = await _jobs.find_one({"job_id": job["job_id"]}, {"ids": 1})
        ids = (doc or {}).get("ids") or []
        if not ids:
            job["error"] = "Job data is missing."
            return await self._finish("failed")
        index_of = {mid: i for i, mid in enumerate(ids)}
        desc = job.get("order") == "newest"
        tids = job["target_ids"]

        job["status"] = "running"
        self._t0, self._done0 = time.monotonic(), job.get("done", 0)
        await self.save("status")
        await self.push_ui(force=True)

        fail_streak = 0
        pos = job.get("pos", 0)
        while pos < len(ids):
            await self.run_evt.wait()
            if self.stop_flag:
                return await self._finish("stopped")

            chunk = ids[pos:pos + CHUNK]
            msgs = await self._fetch(ub, chunk)
            chunk_end = pos + len(chunk)

            # album beech se na kate: chunk ke aakhir mein adhoora album ho to use agle round ke liye chhod do
            last_chunk = chunk_end >= len(ids)
            if msgs and not last_chunk and getattr(msgs[-1], "media_group_id", None):
                gid = msgs[-1].media_group_id
                tail = [m for m in msgs if getattr(m, "media_group_id", None) == gid]
                if len(tail) < len(msgs):
                    msgs = [m for m in msgs if getattr(m, "media_group_id", None) != gid]
                    chunk_end = min(index_of[m.id] for m in tail if m.id in index_of)

            # is chunk ki settings taaza lo (beech mein edit ho to turant lage)
            try:
                own = await database.get_override_targets(uid)
                tcfg = {t: await _load_target(uid, t, own) for t in tids}
            except Exception as e:
                logger.exception("old-forward: settings load failed")
                job["error"] = f"Could not load settings: {e}"
                return await self._finish("failed")
            delay = _speed_delay(job.get("speed", "normal"), max(c["delay"] for c in tcfg.values()))

            items = fwd._group_albums(msgs)
            if desc:
                items.reverse()

            for item in items:
                await self.run_evt.wait()
                if self.stop_flag:
                    return await self._finish("stopped")

                text = " ".join((m.text or m.caption or "") for m in item).lower()
                dup0 = database.dup_count(uid)

                async def one(tid, item=item, text=text):
                    c = tcfg[tid]
                    if c["filters"] and not any(w in text for w in c["filters"]):
                        return 0, 0
                    if c["blacklist"] and any(w in text for w in c["blacklist"]):
                        return 0, 0
                    sub = [m for m in item if fwd._content_type_allowed(m, c["cf"])]
                    if not sub:
                        return 0, 0
                    ok = await fwd.forward_buffered_messages(
                        self.client, sub, tid, sender_client=ub, msg_delay=0, caption_settings=c["cs"])
                    return len(sub), int(ok or 0)

                results = await asyncio.gather(*[one(t) for t in tids], return_exceptions=True)
                attempted = delivered = errors = 0
                for r in results:
                    if isinstance(r, Exception):
                        errors += len(item)
                        logger.warning(f"old-forward item failed: {type(r).__name__}: {r}")
                    else:
                        attempted += r[0]
                        delivered += r[1]
                dups = database.dup_count(uid) - dup0

                job["sent"] = job.get("sent", 0) + delivered
                job["dups"] = job.get("dups", 0) + dups
                job["failed"] = job.get("failed", 0) + errors + max(0, attempted - delivered - dups)
                if attempted == 0 and not errors:
                    job["filtered"] = job.get("filtered", 0) + len(item)
                job["done"] = job.get("done", 0) + len(item)
                pos = max(pos, max(index_of.get(m.id, pos) for m in item) + 1)   # ids list = processing order
                job["pos"] = min(pos, chunk_end)
                await self.save("sent", "dups", "failed", "filtered", "done", "pos")
                await self.push_ui()

                # lagataar fail ho raha ho (channel hat gaya / permission nahi) to hathoda mat maaro
                if attempted and delivered == 0 and dups == 0:
                    fail_streak += 1
                    if fail_streak >= FAIL_STREAK_STOP:
                        job["error"] = f"{FAIL_STREAK_STOP} messages in a row could not be sent. Check the target channel."
                        return await self._finish("failed")
                elif delivered or dups:
                    fail_streak = 0
                await asyncio.sleep(delay)

            pos = chunk_end
            job["pos"] = pos
            job["done"] = max(job.get("done", 0), min(pos, job["total"]))   # deleted ids bhi progress mein gine jaate hain
            await self.save("pos", "done")

        job["done"] = job["total"]
        await self._finish("done")


# ═══════════════════════════ job helpers ═══════════════════════════
async def _active_job(uid: int):
    return await _jobs.find_one({"user_id": uid, "status": {"$in": ["running", "paused"]}}, {"ids": 0})


async def _last_job(uid: int):
    cur = _jobs.find({"user_id": uid}, {"ids": 0}).sort("started_at", -1).limit(1)
    rows = await cur.to_list(length=1)
    return rows[0] if rows else None


async def _runner_for(client, uid: int):
    r = _runners.get(uid)
    if r:
        return r
    job = await _active_job(uid)
    if not job:
        return None
    r = Runner(client, job)
    _runners[uid] = r
    return r


async def resume_jobs(client):
    """Bot start par: jo jobs 'running' thi unhe wahin se aage chalao; 'paused' wali Resume ka intezaar karti hain."""
    try:
        rows = await _jobs.find({"status": {"$in": ["running", "paused"]}}, {"ids": 0}).to_list(length=None)
    except Exception as e:
        logger.warning(f"old-forward resume failed: {e}")
        return
    for job in rows:
        uid = job["user_id"]
        if uid in _runners:
            continue
        r = Runner(client, job)
        _runners[uid] = r
        if job["status"] == "running":
            logger.info(f"Resuming old-forward job {job['job_id']} for user {uid} at {job.get('pos', 0)}/{job['total']}")
            r.start()


# ═══════════════════════════ screens ═══════════════════════════
def _intro_text() -> str:
    return screen(
        "📜", "Old Forward",
        "Forward the <b>old</b> messages of a source channel — with your caption, replace, remove-words, "
        "footer, filters and duplicate check applied.",
        quote("• Range: last N · message IDs · dates · a t.me link\n"
              "• Scan + preview before anything is sent\n"
              "• Pause / Resume / Stop · live progress\n"
              "• Survives a bot restart — continues where it stopped"),
        hint="Needs your account connected (/login).")


async def _render_old(user_id: int):
    job = await _active_job(user_id) or await _last_job(user_id)
    r = _runners.get(user_id)
    if job and job["status"] in ("running", "paused"):
        return job_card(job, r.rate() if r else None), job_buttons(job)
    if job:
        return job_card(job), job_buttons(job)
    return _intro_text(), kb([btn("➕ New Old Forward", "of:new")], nav())


async def _render_dup(user_id: int):
    from Mrn_OfficialXForward import helper
    cf = await database.get_content_filters(user_id)
    on = cf.get("skip_duplicates", True)
    mode = cf.get("dup_mode") if cf.get("dup_mode") in smartdup.MODES else smartdup.DEFAULT_MODE
    st = await database.get_dup_stats(user_id)
    total = sum(st.values())
    text = screen(
        "🧬", "Smart Duplicate",
        quote(kv("Duplicate check", ui.state(on, "On", "Off")) + "\n" + kv("Mode", smartdup.MODE_LABELS[mode])),
        "\n".join(f"<b>{esc(smartdup.MODE_LABELS[m])}</b> — {esc(smartdup.MODE_INFO[m])}" for m in smartdup.MODES),
        quote(kv("Skipped so far", f"{total:,}") + "\n"
              + kv("Same file", f"{st['file']:,}") + "  ·  " + kv("Name+size", f"{st['name']:,}") + "\n"
              + kv("Same video", f"{st['media']:,}") + "  ·  " + kv("Same title", f"{st['title']:,}")),
        subtitle=await helper._sub(user_id),
        hint="Test a name with /dupcheck <file name>.")
    def mode_btn(m):
        return btn(("✅ " if m == mode else "") + smartdup.MODE_LABELS[m], f"dup:mode:{m}", raw=True)
    markup = kb(
        [btn("🔴 Turn Off" if on else "🟢 Turn On", "dup:toggle")],
        [mode_btn(m) for m in smartdup.MODES],
        [btn("🗑 Forget Remembered Files", "dup:forget")],
        nav(),
    )
    return text, markup


def _register_menus():
    """Settings menu ke "menu:dup" / "menu:oldfwd" ko helper ke router se jodo."""
    from Mrn_OfficialXForward import helper
    helper._MENU_RENDERERS["dup"] = _render_dup
    helper._MENU_RENDERERS["oldfwd"] = _render_old


_register_menus()


async def _edit_ids(client, chat_id, msg_id, text, markup=None):
    try:
        await panel.edit_by_id(client, chat_id, msg_id, text, markup, photo=(chat_id, msg_id) in _photo_msgs)
    except Exception as e:
        logger.debug(f"wizard edit skipped: {e}")


async def _edit_cb(client, cq, text, markup=None):
    if getattr(cq.message, "photo", None):          # settings panel (image) — caption edit hoga
        _photo_msgs.add((cq.message.chat.id, cq.message.id))
    await _edit_ids(client, cq.message.chat.id, cq.message.id, text, markup)


# ═══════════════════════════ commands ═══════════════════════════
@Client.on_message(filters.command("oldforward") & filters.private)
async def cmd_oldforward(client, message):
    uid = message.from_user.id
    text, markup = await _render_old(uid)
    sent = await message.reply_text(ui.finish(text), parse_mode=HTML, reply_markup=markup,
                                    disable_web_page_preview=True)
    r = _runners.get(uid)
    if r and r.job["status"] in ("running", "paused"):
        r.bind(sent.chat.id, sent.id)
        await r.save("chat_id", "msg_id")


@Client.on_message(filters.command("dupcheck") & filters.private)
async def cmd_dupcheck(client, message):
    name = (message.text or "").split(None, 1)[1].strip() if len((message.text or "").split(None, 1)) > 1 else ""
    if not name:
        return await message.reply_text(ui.finish(usage(
            "/dupcheck file name", "Shows how Smart Duplicate reads a file name.",
            "/dupcheck Movie.2024.720p.WEB-DL.Hindi.mkv")), parse_mode=HTML)
    await message.reply_text(ui.finish(screen("🧬", "Dupcheck", quote(esc(smartdup.explain(name))))), parse_mode=HTML)


# ═══════════════════════════ Smart Duplicate callbacks ═══════════════════════════
@Client.on_callback_query(filters.regex(r"^dup:(.+)$"))
async def cb_dup(client, cq):
    uid = cq.from_user.id
    action = cq.matches[0].group(1)

    if action == "toggle":
        on = await database.toggle_content_filter(uid, "skip_duplicates")
        await cq.answer("Duplicate check ON" if on else "Duplicate check OFF")
    elif action.startswith("mode:"):
        mode = action.split(":", 1)[1]
        if mode not in smartdup.MODES:
            return await cq.answer()
        cf = await database.get_content_filters(uid)
        cf["dup_mode"] = mode
        await database._update_settings(uid, {"content_filters": cf})
        await cq.answer(f"Mode: {mode.title()}")
    elif action == "forget":
        from Mrn_OfficialXForward import helper
        await cq.answer()
        scope = await helper._scope_label(client, uid)
        text = screen("🗑", "Forget remembered files",
                      "The bot will forget which files it already sent, so they can be forwarded again.",
                      quote(kv("Applies to", esc(scope))), hint="This cannot be undone.")
        return await _edit_cb(client, cq, text,
                              kb([btn("✅ Yes, forget", "dup:forget_yes"), btn("❌ Cancel", "menu:dup")]))
    elif action == "forget_yes":
        n = await database.forget_files(uid, database.get_scope(uid))
        await cq.answer(f"Forgot {n:,} records")
    else:
        return await cq.answer()

    text, markup = await _render_dup(uid)
    await _edit_cb(client, cq, text, markup)


# ═══════════════════════════ Old Forward wizard ═══════════════════════════
def _range_prompt(state: dict) -> str:
    return screen(
        "📜", "Old Forward · Range",
        quote(kv("Source", esc(ui.trim(state["source_title"], 34))) + "\n"
              + kv("Target", esc(ui.trim(state["target_label"], 34)))),
        "Send what to forward:",
        quote("<code>100</code> — last 100 messages\n"
              "<code>500-900</code> — message IDs 500 to 900\n"
              "<code>500-</code> — from ID 500 up to the latest\n"
              "<code>date 2026-11-01 2026-11-15</code> — by date (server time)\n"
              "or paste a t.me message link (two links = from → to)"),
        hint=f"Up to {MAX_JOB:,} messages in one job.")


def _preview_text(state: dict) -> str:
    info = state["info"]
    n = info["count"]
    est = n * (state["delay_est"] + 0.6)
    dates = f"{info['first_date']} → {info['last_date']}" if info.get("first_date") else "—"
    rows = [kv("Source", esc(ui.trim(state["source_title"], 34))),
            kv("Target", esc(ui.trim(state["target_label"], 34))),
            kv("Range", esc(describe_range(state["range"]))),
            kv("Found", f"{n:,} messages"),
            kv("IDs", f"{info['min_id']} → {info['max_id']}"),
            kv("Dates", dates)]
    opts = [kv("Order", "Oldest first" if state["order"] == "oldest" else "Newest first"),
            kv("Speed", SPEEDS[state["speed"]][0]),
            kv("Duplicates", state["dup_label"]),
            kv("Estimated time", "~" + _fmt_eta(est))]
    return screen("📜", "Old Forward · Preview", quote("\n".join(rows)), quote("\n".join(opts)),
                  hint="Press Start to begin. Files that were already sent are skipped automatically.")


def _preview_buttons(state: dict):
    return kb(
        [btn("▶️ Start", "of:start")],
        [btn("↕️ Order", "of:order"), btn("⏱ Speed", "of:speed")],
        [btn("✏️ Change Range", "of:range"), btn("❌ Cancel", "of:cancel")],
    )


async def _dup_label_for(uid: int, tid: int) -> str:
    own = await database.get_override_targets(uid)
    cf = await database.get_content_filters((uid, tid) if tid in own else (uid, None))
    if not cf.get("skip_duplicates", True):
        return "🔴 Off (files may repeat)"
    mode = cf.get("dup_mode") if cf.get("dup_mode") in smartdup.MODES else smartdup.DEFAULT_MODE
    return "🟢 " + smartdup.MODE_LABELS[mode]


@Client.on_callback_query(filters.regex(r"^of:(.+)$"))
async def cb_old(client, cq):
    uid = cq.from_user.id
    action = cq.matches[0].group(1)
    chat_id, msg_id = cq.message.chat.id, cq.message.id
    is_photo = bool(getattr(cq.message, "photo", None))
    if is_photo:
        _photo_msgs.add((chat_id, msg_id))

    # ---------- job controls ----------
    if action in ("pause", "resume", "stop", "refresh"):
        r = await _runner_for(client, uid)
        if not r:
            await cq.answer("No active job.")
            text, markup = await _render_old(uid)
            return await _edit_cb(client, cq, text, markup)
        r.bind(chat_id, msg_id, is_photo)
        if action == "pause":
            await cq.answer("Paused")
            return await r.pause()
        if action == "resume":
            if r.job["status"] == "running":
                return await cq.answer("Already running.")
            await cq.answer("Resumed")
            return await r.resume()
        if action == "stop":
            await cq.answer("Stopping…")
            return await r.stop()
        await cq.answer()
        await r.save("chat_id", "msg_id", "photo")
        return await r.push_ui(force=True)

    # ---------- wizard ----------
    if action == "cancel":
        _wiz.pop(uid, None)
        await cq.answer("Cancelled")
        text, markup = await _render_old(uid)
        return await _edit_cb(client, cq, text, markup)

    if action == "new":
        ub = fwd.active_userbots.get(uid)
        if not ub or not ub.is_connected:
            await cq.answer()
            return await _edit_cb(client, cq, note("warn", "Account not connected",
                                                  "Old Forward reads history with your account. Use /login first."),
                                  kb(nav("oldfwd")))
        if await _active_job(uid):
            await cq.answer("A job is already active.")
            text, markup = await _render_old(uid)
            return await _edit_cb(client, cq, text, markup)
        mappings = await database.get_user_mappings(uid)
        if not mappings:
            await cq.answer()
            return await _edit_cb(client, cq, note("info", "No routes yet",
                                                  "Add one first with " + code("/set source target") + "."),
                                  kb(nav("oldfwd")))
        _wiz[uid] = {"step": "source", "chat_id": chat_id, "msg_id": msg_id,
                     "sources": [(m["source_id"], m.get("source_title") or str(m["source_id"]),
                                  m.get("target_ids", []), m.get("target_titles") or {}) for m in mappings],
                     "order": "oldest", "speed": "normal"}
        await cq.answer()
        rows = [[btn(ui.trim(f"📥 {t}", 56), f"of:src:{i}", raw=True)]
                for i, (_, t, _, _) in enumerate(_wiz[uid]["sources"][:30])]
        text = screen("📜", "Old Forward · Source", "Which source channel's old messages should be forwarded?",
                      hint="Only your saved routes are listed.")
        return await _edit_cb(client, cq, text, kb(*rows, [btn("❌ Cancel", "of:cancel")]))

    st = _wiz.get(uid)
    if not st:
        await cq.answer("This setup expired. Start again.")
        text, markup = await _render_old(uid)
        return await _edit_cb(client, cq, text, markup)
    st["chat_id"], st["msg_id"] = chat_id, msg_id

    if action.startswith("src:"):
        i = int(action.split(":")[1])
        sid, title, tids, titles = st["sources"][i]
        st.update(source_id=sid, source_title=title, tids=tids, ttitles=titles)
        await cq.answer()
        rows = [[btn(f"🎯 All targets ({len(tids)})", "of:tgt:all")]] if len(tids) > 1 else []
        for j, t in enumerate(tids[:30]):
            rows.append([btn(ui.trim("📺 " + (titles.get(str(t)) or str(t)), 56), f"of:tgt:{j}", raw=True)])
        text = screen("📜", "Old Forward · Target", quote(kv("Source", esc(ui.trim(title, 40)))),
                      "Where should the old messages go?")
        return await _edit_cb(client, cq, text, kb(*rows, [btn("❌ Cancel", "of:cancel")]))

    if action.startswith("tgt:"):
        which = action.split(":")[1]
        if which == "all":
            chosen, label = list(st["tids"]), f"All targets ({len(st['tids'])})"
        else:
            t = st["tids"][int(which)]
            chosen, label = [t], st["ttitles"].get(str(t)) or str(t)
        st.update(target_ids=chosen, target_label=label, step="range")
        await cq.answer()
        return await _edit_cb(client, cq, _range_prompt(st), kb([btn("❌ Cancel", "of:cancel")]))

    if action == "range":
        st["step"] = "range"
        await cq.answer()
        return await _edit_cb(client, cq, _range_prompt(st), kb([btn("❌ Cancel", "of:cancel")]))

    if action in ("order", "speed"):
        if st.get("step") != "preview":
            return await cq.answer()
        if action == "order":
            st["order"] = "newest" if st["order"] == "oldest" else "oldest"
        else:
            keys = list(SPEEDS)
            st["speed"] = keys[(keys.index(st["speed"]) + 1) % len(keys)]
            st["delay_est"] = _speed_delay(st["speed"], st["user_delay"])
        await cq.answer()
        return await _edit_cb(client, cq, _preview_text(st), _preview_buttons(st))

    if action == "start":
        if st.get("step") != "preview":
            return await cq.answer()
        if await _active_job(uid):
            await cq.answer("A job is already active.")
            return
        ids = st["ids"] if st["order"] == "newest" else st["ids"][::-1]      # scan newest->oldest hai
        job = {"job_id": uuid.uuid4().hex[:12], "user_id": uid, "source_id": st["source_id"],
               "source_title": st["source_title"], "target_ids": st["target_ids"],
               "target_label": st["target_label"], "range_text": describe_range(st["range"]),
               "order": st["order"], "speed": st["speed"], "total": len(ids), "pos": 0, "done": 0,
               "sent": 0, "dups": 0, "failed": 0, "filtered": 0, "status": "running",
               "started_at": datetime.utcnow(), "chat_id": chat_id, "msg_id": msg_id, "photo": is_photo, "ids": ids}
        await _jobs.insert_one(dict(job))
        job.pop("ids")
        r = Runner(client, job)
        _runners[uid] = r
        _wiz.pop(uid, None)
        await cq.answer("Started")
        await r.push_ui(force=True)
        return r.start()

    await cq.answer()


# ---------- range text input ----------
def _waiting_for_range(_, __, message):
    return bool(message.from_user) and _wiz.get(message.from_user.id, {}).get("step") == "range"


@Client.on_message(filters.private & filters.text & ~filters.command(["cancel"]) & filters.create(_waiting_for_range))
async def wizard_range_input(client, message):
    uid = message.from_user.id
    st = _wiz.get(uid)
    if not st:
        return
    try:
        await message.delete()
    except Exception:
        pass

    rng, err = parse_range(message.text)
    if err:
        return await _edit_ids(client, st["chat_id"], st["msg_id"],
                               _range_prompt(st) + "\n\n" + note("err", "Invalid range", esc(err)),
                               kb([btn("❌ Cancel", "of:cancel")]))

    ub = fwd.active_userbots.get(uid)
    if not ub or not ub.is_connected:
        _wiz.pop(uid, None)
        return await _edit_ids(client, st["chat_id"], st["msg_id"],
                               note("warn", "Account disconnected", "Use /login and try again."), kb(nav("oldfwd")))

    st["step"] = "scanning"
    await _edit_ids(client, st["chat_id"], st["msg_id"],
                    screen("🔎", "Scanning…", "Reading the channel history. This can take a little while for big ranges."))
    try:
        ids, info = await scan_ids(ub, st["source_id"], rng)
    except ValueError as e:
        st["step"] = "range"
        return await _edit_ids(client, st["chat_id"], st["msg_id"],
                               _range_prompt(st) + "\n\n" + note("err", "Cannot use that range", esc(e)),
                               kb([btn("❌ Cancel", "of:cancel")]))
    except Exception as e:
        logger.warning(f"old-forward scan failed: {type(e).__name__}: {e}")
        st["step"] = "range"
        return await _edit_ids(client, st["chat_id"], st["msg_id"],
                               _range_prompt(st) + "\n\n" + note(
                                   "err", "Could not read this channel",
                                   "Make sure your account is a member and can see the history.\n"
                                   + esc(type(e).__name__)),
                               kb([btn("❌ Cancel", "of:cancel")]))

    first = st["target_ids"][0]
    own = await database.get_override_targets(uid)
    user_delay = float(await database.get_delay((uid, first) if first in own else (uid, None)) or 0)
    st.update(step="preview", range=rng, ids=ids, info=info, user_delay=user_delay,
              delay_est=_speed_delay(st["speed"], user_delay), dup_label=await _dup_label_for(uid, first))
    await _edit_ids(client, st["chat_id"], st["msg_id"], _preview_text(st), _preview_buttons(st))
