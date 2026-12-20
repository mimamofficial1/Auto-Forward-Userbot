"""
Mrn_OfficialXForward/ui.py
────────────────────
The whole look & feel of the bot lives here: one set of typography helpers,
one button style, and every static page (start, guide, about, prompts).
Handlers only assemble these pieces, so the bot always speaks with one voice.
(Translating or restyling the bot = editing this file.)

Style rules
  • Every screen:  icon + bold title, a divider, then content.
  • One icon per idea:  ✅ done · ⚠️ attention · ❌ problem · ℹ️ info · ▶️/⏸ state.
  • User-supplied text is always HTML-escaped (esc / code) — it can never break a message.
  • Buttons: one emoji + Title Case, two per row at most, Back / Close at the bottom.
"""
import html
import re

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

BRAND = "Prime Forward"
VERSION = "3.1"
DIV = "━━━━━━━━━━━━━━━━━━━━"

LINK_BOT = "https://t.me/Prime_Forwards_Bot"
LINK_CHANNEL = "https://t.me/Mrn_Officialx"
LINK_DEV = "https://t.me/mimam_officialx"
LINK_MAINTAINER = "https://t.me/Dark_of_Danger"

_ICONS = {"ok": "✅", "warn": "⚠️", "err": "❌", "info": "ℹ️", "on": "▶️", "off": "⏸️", "stop": "🚫", "lock": "🔒"}


# ═══════════════════════════ typography ═══════════════════════════
# • Buttons use ꜱᴍᴀʟʟ ᴄᴀᴘꜱ (only a–z letters change; emoji, digits and symbols stay).
# • Every message the bot sends is BOLD (finish() / bold_all()); code values stay monospace.

_SMALLCAPS = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ",
)


def sc(text: str) -> str:
    """Small-caps style for button labels."""
    return text.translate(_SMALLCAPS)


_BQ = re.compile(r"(<blockquote>.*?</blockquote>)", re.S)
_B_TAGS = re.compile(r"</?b>")


def _bold_segment(seg: str) -> str:
    seg = _B_TAGS.sub("", seg)  # avoid <b><b>…</b></b>
    m = re.match(r"^(\s*)(.*?)(\s*)$", seg, re.S)
    lead, core, tail = m.group(1), m.group(2), m.group(3)
    return f"{lead}<b>{core}</b>{tail}" if core else seg


def bold_all(text: str) -> str:
    """Make a whole HTML message bold. Block quotes are bolded inside; nothing is nested twice."""
    out = []
    for part in _BQ.split(text):
        if part.startswith("<blockquote>"):
            out.append("<blockquote>" + _bold_segment(part[len("<blockquote>"):-len("</blockquote>")]) + "</blockquote>")
        else:
            out.append(_bold_segment(part))
    return "".join(out)


# ═══════════════════════════ font styles ═══════════════════════════
# finish() ab poore bot ka font badalta hai. Sirf a–z letters badalte hain — <code>/<pre> (ID, commands,
# user ke words), links, @username, /commands, emoji, digits aur HTML tags jaise ke taise rehte hain.
#   smallcaps (default)  Sᴇᴛᴛɪɴɢs — pehla bada akshar rehta hai, baaki small caps
#   boldsans             𝗦𝗲𝘁𝘁𝗶𝗻𝗴𝘀
#   serifbold            𝐒𝐞𝐭𝐭𝐢𝐧𝐠𝐬
#   script               𝓢𝓮𝓽𝓽𝓲𝓷𝓰𝓼
#   plain                purana tarika (poora message bold)
import os


def _alphabet(upper_start: int, lower_start: int) -> dict:
    table = {}
    for i in range(26):
        table[ord("A") + i] = chr(upper_start + i)
        table[ord("a") + i] = chr(lower_start + i)
    return table


_MATH_STYLES = {
    "boldsans":  _alphabet(0x1D5D4, 0x1D5EE),
    "serifbold": _alphabet(0x1D400, 0x1D41A),
    "script":    _alphabet(0x1D4D0, 0x1D4EA),
}
FONTS = {"smallcaps": "Small Caps", "boldsans": "Bold Sans", "serifbold": "Bold Serif",
         "script": "Script", "plain": "Plain Bold"}
_font = os.environ.get("BOT_FONT", "smallcaps").lower()
if _font not in FONTS:
    _font = "smallcaps"


def get_font() -> str:
    return _font


def set_font(name: str) -> bool:
    global _font
    if name not in FONTS:
        return False
    _font = name
    return True


_TOKEN = re.compile(r"(<[^>]*>|&#?\w+;)")
_WORD = re.compile(r"[A-Za-z]+")
_CMD_IN_CHUNK = re.compile(r"(?<![A-Za-z])/[A-Za-z]")


def _sc_word(w: str) -> str:
    if len(w) > 1 and w.isupper():          # ID, URL, OK — jaise hain waise
        return w
    if w[0].isupper():
        return w[0] + w[1:].translate(_SMALLCAPS)
    return w.translate(_SMALLCAPS)


def _style_chunk(chunk: str, font: str) -> str:
    # technical tokens ko mat chhedo: /command, @user, #tag, links, snake_case, 720p / v2.7.1 jaise digits wale
    if chunk[0] in "/@#" or "://" in chunk or "t.me" in chunk or "www." in chunk or "_" in chunk:
        return chunk
    if any(c.isdigit() for c in chunk) or _CMD_IN_CHUNK.search(chunk):
        return chunk
    if font == "smallcaps":
        return _WORD.sub(lambda m: _sc_word(m.group()), chunk)
    table = _MATH_STYLES[font]
    return chunk.translate(table)


def stylize(html_text: str, font: str = None) -> str:
    """HTML message ke text hisse ko chuna hua font do; tags, entities, <code> aur <pre> ko chhodo."""
    font = font or _font
    if font == "plain" or font not in FONTS:
        return html_text
    out, skip = [], 0
    for part in _TOKEN.split(html_text):
        if not part:
            continue
        if part[0] == "<":
            m = re.match(r"</?\s*([A-Za-z-]+)", part)
            if m and m.group(1).lower() in ("code", "pre"):
                skip = max(0, skip + (-1 if part.startswith("</") else 1))
            out.append(part)
        elif part[0] == "&" and part.endswith(";"):
            out.append(part)
        elif skip:
            out.append(part)
        else:
            out.append(re.sub(r"\S+", lambda m: _style_chunk(m.group(), font), part))
    return "".join(out)


def finish(text: str) -> str:
    """The one call every outgoing UI message goes through."""
    if _font == "plain":
        return bold_all(text)
    return stylize(text)


def font_sample(font: str) -> str:
    return stylize("<b>Settings</b> · Forwarding is On", font) if font != "plain" else bold_all("Settings · Forwarding is On")


# ═══════════════════════════ photo captions (1024-char limit) ═══════════════════════════
CAPTION_LIMIT = 1000     # Telegram: 1024 — thoda margin
_VOID_OR_CLOSE = re.compile(r"</?([A-Za-z-]+)")


def plain_len(html_text: str) -> int:
    """Telegram caption kitne UTF-16 units ka maanta hai (tags nahi, entities 1 akshar)."""
    s = html.unescape(re.sub(r"<[^>]*>", "", html_text))
    return len(s.encode("utf-16-le")) // 2


def fit_caption(html_text: str, limit: int = CAPTION_LIMIT):
    """(caption, was_cut). Lamba ho to tags ko sahi band karte hue '…' tak kaat deta hai."""
    if plain_len(html_text) <= limit:
        return html_text, False
    out, stack, used = [], [], 0
    for part in _TOKEN.split(html_text):
        if not part:
            continue
        if part[0] == "<":
            m = _VOID_OR_CLOSE.match(part)
            if m:
                name = m.group(1).lower()
                if part.startswith("</"):
                    if name in stack:
                        while stack and stack.pop() != name:
                            pass
                else:
                    stack.append(name)
            out.append(part)
            continue
        if part[0] == "&" and part.endswith(";"):
            if used + 1 > limit - 1:
                break
            out.append(part); used += 1
            continue
        take = []
        for ch in part:
            w = 2 if ord(ch) > 0xFFFF else 1
            if used + w > limit - 1:
                break
            take.append(ch); used += w
        out.append("".join(take))
        if len(take) < len(part):
            break
    out.append("…")
    # jo tags khule reh gaye unhe band karo
    closers = []
    opened = []
    for part in _TOKEN.split("".join(out)):
        if part and part[0] == "<":
            m = _VOID_OR_CLOSE.match(part)
            if m:
                n = m.group(1).lower()
                if part.startswith("</"):
                    if n in opened:
                        while opened and opened.pop() != n:
                            pass
                else:
                    opened.append(n)
    closers = "".join(f"</{n}>" for n in reversed(opened))
    return "".join(out) + closers, True


# ═══════════════════════════ text primitives ═══════════════════════════

def esc(value) -> str:
    """Escape anything that came from a user, a chat title or an exception."""
    return html.escape(str(value), quote=False)


def code(value) -> str:
    return f"<code>{esc(value)}</code>"


def head(icon: str, title: str, subtitle: str = None) -> str:
    out = f"{icon} <b>{esc(title)}</b>"
    if subtitle:
        out += f"\n<i>{esc(subtitle)}</i>"
    return f"{out}\n{DIV}"


def screen(icon: str, title: str, *blocks: str, subtitle: str = None, hint: str = None) -> str:
    """Header + content blocks (blank line between them) + optional italic hint."""
    parts = [head(icon, title, subtitle)]
    parts += [b for b in blocks if b]
    if hint:
        parts.append(f"<i>{esc(hint)}</i>")
    return "\n\n".join(parts)


def note(kind: str, title: str, detail: str = None) -> str:
    """Short result message: ok / warn / err / info / on / off / stop."""
    out = f"{_ICONS[kind]} <b>{esc(title)}</b>"
    if detail:
        out += f"\n{detail}"
    return out


def usage(command: str, what: str, example: str = None) -> str:
    out = f"ℹ️ <b>Usage</b>\n{code(command)}\n\n{what}"
    if example:
        out += f"\n\n<b>Example</b>\n{code(example)}"
    return out


def link(label: str, url: str) -> str:
    return '<a href="' + url + '">' + esc(label) + "</a>"


def kv(label: str, value) -> str:
    return f"<b>{esc(label)}</b> · {value}"


def bullets(items, mono: bool = True) -> str:
    return "\n".join(f"• {code(i) if mono else esc(i)}" for i in items)


def numbered(items, mono: bool = True) -> str:
    return "\n".join(f"{n}. {code(i) if mono else esc(i)}" for n, i in enumerate(items, 1))


def quote(text: str) -> str:
    return f"<blockquote>{text}</blockquote>"


def state(on: bool, yes: str = "On", no: str = "Off") -> str:
    return f"🟢 {yes}" if on else f"🔴 {no}"


def steps(current: int, total: int = 3) -> str:
    dots = "".join("●" if i < current else "○" for i in range(total))
    return f"<b>Step {current} of {total}</b>  {dots}"


def trim(text: str, n: int = 60) -> str:
    text = str(text)
    return text if len(text) <= n else text[: n - 1] + "…"


# ═══════════════════════════ buttons ═══════════════════════════

def btn(label: str, data: str, raw: bool = False) -> InlineKeyboardButton:
    """raw=True keeps the label untouched (use it for chat names and other user data)."""
    return InlineKeyboardButton(label if raw else sc(label), callback_data=data)


def ubtn(label: str, url: str, raw: bool = False) -> InlineKeyboardButton:
    return InlineKeyboardButton(label if raw else sc(label), url=url)


def kb(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([list(r) for r in rows if r])


def nav(back: str = "main", label: str = "⬅️ Back") -> list:
    """Standard bottom row of every sub-screen."""
    return [btn(label, f"menu:{back}"), btn("✖️ Close", "menu:close")]


# ═══════════════════════════ start / about ═══════════════════════════

START_TEXT = (
    f"🎬 <b>{BRAND}</b>\n"
    "<i>Premium auto-forwarding for Telegram channels</i>\n"
    f"{DIV}\n\n"
    "Move content from any channel to yours as a clean copy — no “Forwarded from” tag.\n\n"
    "<b>What you get</b>\n"
    "• Multi-source to multi-target routing\n"
    "• Separate settings for every channel\n"
    "• Captions, footers, filters and word rules\n"
    "• Albums, bulk uploads, duplicate protection\n"
    "• Automatic FloodWait handling and retries\n\n"
    "<b>Quick start</b>\n"
    "<b>1.</b> /login — connect your account\n"
    "<b>2.</b> /set — link a source and a target\n"
    "<b>3.</b> /settings — customize each channel\n\n"
    + quote("Maintained by " + link("Dark of Danger", LINK_MAINTAINER) + "  ·  Created by " + link("Muzaffar", LINK_DEV))
)


def start_buttons() -> InlineKeyboardMarkup:
    return kb(
        [btn("⚙️ Settings", "go:settings"), btn("📖 Guide", "go:help")],
        [btn("🔑 Connect Account", "go:login"), btn("ℹ️ About", "go:about")],
        [ubtn("📢 Updates", LINK_CHANNEL), ubtn("👤 Developer", LINK_DEV)],
    )


ABOUT_TEXT = screen(
    "ℹ️", f"About {BRAND}",
    quote(
        kv("Bot", link(BRAND, LINK_BOT)) + "\n"
        + kv("Created by", link("Muzaffar", LINK_DEV)) + "\n"
        + kv("Maintained by", link("Dark of Danger", LINK_MAINTAINER)) + "\n"
        + kv("Version", VERSION + " · Stable") + "\n"
        + kv("Stack", "Python · Pyrogram · MongoDB")
    ),
    "<b>Capabilities</b>\n"
    "✔ Multi-source → multi-target routing\n"
    "✔ Per-channel settings and pause/resume\n"
    "✔ Whitelist / blacklist, replace and remove words\n"
    "✔ Custom caption templates and footer\n"
    "✔ All media types, albums and video covers\n"
    "✔ Userbot login, admin tools and a log channel",
)


def about_buttons() -> InlineKeyboardMarkup:
    return kb([ubtn("📢 Updates", LINK_CHANNEL), ubtn("👤 Developer", LINK_DEV)],
              [btn("⬅️ Back", "menu:back"), btn("✖️ Close", "menu:close")])


# ═══════════════════════════ guide (/help) ═══════════════════════════

_GUIDE = {
    "start": ("🚀", "Getting Started", (
        "<b>1.</b> /login — connect your Telegram account (needed for private channels)\n"
        "<b>2.</b> /set <code>source target</code> — link two channels (IDs or @usernames)\n"
        "<b>3.</b> /settings — pick a channel and fine-tune it\n"
        "<b>4.</b> /status — see everything at a glance\n\n"
        "<i>Open both channels once in your Telegram app before running /set.</i>")),
    "channels": ("🗂", "Channels", (
        "/set <code>source target</code> — create a route\n"
        "/list — show all routes\n"
        "/remove_target <code>source target</code> — remove one target\n"
        "/remove_source <code>source</code> — remove a source\n"
        "/clear — remove every route")),
    "filters": ("🔍", "Filters", (
        "<b>Whitelist</b> — only messages containing the word are forwarded\n"
        "/addfilter · /whitelist <code>word</code>\n"
        "/remfilter · /remove_whitelist <code>word</code>\n"
        "/listfilters\n\n"
        "<b>Blacklist</b> — messages containing the word are skipped\n"
        "/blacklist <code>word</code>\n"
        "/remove_blacklist <code>word</code>\n"
        "/listblacklist\n\n"
        "<b>Content types</b> — /customfilters (text, video, photo, GIFs, skip duplicates, forward tag…)")),
    "caption": ("📝", "Caption & Footer", (
        "<b>Caption template</b>\n"
        "/setcaption <code>template</code> · /showcaption · /delcaption\n\n"
        "<b>Footer</b>\n"
        "/endtext <code>text</code> · /remendtext · /listendtext\n\n"
        "<i>Tip: /setcaption without text lists every variable.</i>")),
    "words": ("🔁", "Word Rules", (
        "<b>Replace</b>\n"
        "/addreplace <code>Old:New | Old2:New2</code>\n"
        "/remreplace <code>Old</code> · /listreplace · /clearreplace\n\n"
        "<b>Remove</b>\n"
        "/addremoveword <code>Word1 | Word2</code>\n"
        "/remremoveword <code>Word</code> · /listremovewords · /clearremovewords")),
    "control": ("🎛", "Control", (
        "/on · /off — resume or pause forwarding\n"
        "/setdelay <code>seconds</code> — delay between messages\n"
        "/skip — clear pending buffers\n"
        "/status · /count · /resetcount\n"
        "/reset — wipe all settings and routes\n\n"
        "<i>Settings apply to the channel chosen in /settings. "
        "With nothing chosen they apply to every channel.</i>")),
    "account": ("🔑", "Account", (
        "/login — connect your account\n"
        "/session — view the connection\n"
        "/logout — disconnect\n"
        "/cancel — stop a login in progress")),
    "admin": ("👑", "Admin", (
        "/broadcast <code>text</code> — message all users (or reply to a message)\n"
        "/ban · /unban <code>user_id</code>\n"
        "/addadmin · /removeuser <code>user_id</code> — owner only")),
}


def guide_home(staff: bool = False):
    topics = [k for k in _GUIDE if k != "admin" or staff]
    rows, row = [], []
    for k in topics:
        icon, name, _ = _GUIDE[k]
        row.append(btn(f"{icon} {name}", f"help:{k}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([btn("⚙️ Open Settings", "go:settings")])
    rows.append(nav("back"))
    text = screen("📖", "Guide", "Choose a topic to see its commands.",
                  hint="Everything is also available as buttons in /settings.")
    return text, kb(*rows)


def guide_page(topic: str, staff: bool = False):
    if topic not in _GUIDE or (topic == "admin" and not staff):
        return guide_home(staff)
    icon, name, body = _GUIDE[topic]
    return screen(icon, name, body), kb([btn("⬅️ Guide", "help:home"), btn("✖️ Close", "menu:close")])


# ═══════════════════════════ caption variables / prompts ═══════════════════════════

CAPTION_VARS_TEXT = screen(
    "📝", "Caption Template",
    "Build your caption from the variables below.",
    "<b>Variables</b>\n"
    "<code>{file_name}</code> · original file name\n"
    "<code>{default_caption}</code> · original caption\n"
    "<code>{title}</code> · title (before year / season / quality)\n"
    "<code>{file_size}</code> · file size\n"
    "<code>{duration}</code> · video duration\n"
    "<code>{language}</code> · language found in the caption\n"
    "<code>{audio}</code> · audio type (DDP5.1, AAC2.0)\n"
    "<code>{quality}</code> · quality (HDRip, BluRay)\n"
    "<code>{resolution}</code> · resolution (480p, 1080p)\n"
    "<code>{year}</code> · year\n"
    "<code>{season}</code> · season (S01)\n"
    "<code>{episode}</code> · episode (E01)\n"
    "<code>{ott}</code> · platform (NF, AMZN)\n"
    "<code>{lib}</code> · codec (x264, x265)\n"
    "<code>{extension}</code> · file extension\n"
    "<code>{fps}</code> · frame rate\n"
    "<code>{bitrate}</code> · audio bitrate\n"
    "<code>{shortsub}</code> · subtitles (Msub / Esub)\n"
    "<code>{height}</code> · <code>{width}</code> · video size",
    "<b>Example</b>\n<code>/setcaption &lt;b&gt;{title}&lt;/b&gt; [{year}] {resolution}</code>",
)

INPUT_PROMPTS = {
    "delay":             "Send the new delay in seconds (0 – 60).\n\n<b>Example</b>\n<code>0.5</code>",
    "filter_add":        "Send the word to <b>add to the whitelist</b>.\nOnly messages containing it will be forwarded.",
    "filter_rem":        "Send the word to <b>remove from the whitelist</b>.",
    "blacklist_add":     "Send the word to <b>add to the blacklist</b>.\nMessages containing it will be skipped.",
    "blacklist_rem":     "Send the word to <b>remove from the blacklist</b>.",
    "footer_set":        "Send the new <b>footer text</b>.",
    "caption_set":       CAPTION_VARS_TEXT + "\n\n<b>Now send your template.</b>",
    "replace_add":       "Send replace rules as <code>Old:New</code>.\nSeparate several rules with <code>|</code>.\n\n<b>Example</b>\n<code>Day:Night | You:Me</code>",
    "replace_rem":       "Send the <b>old word</b> whose rule should be removed.\nSeparate several with <code>|</code>.",
    "remword_add":       "Send the words to <b>strip from captions</b>.\nSeparate several with <code>|</code>.\n\n<b>Example</b>\n<code>Hdts | Hdcam</code>",
    "remword_rem":       "Send the words to <b>stop removing</b>.\nSeparate several with <code>|</code>.",
    "mapping_set":       "Send the <b>source</b> and the <b>target</b> (ID or @username) separated by a space.\n\n<b>Example</b>\n<code>-1001234567890 -1009876543210</code>",
    "mapping_remtarget": "Send the <b>source</b> and the <b>target</b> to unlink, separated by a space.",
    "mapping_remsource": "Send the <b>source</b> (ID or @username) to remove completely.",
    "admin_add":         "Send the <b>user ID</b> to make an admin.",
    "admin_ban":         "Send the <b>user ID</b> to ban.",
    "admin_unban":       "Send the <b>user ID</b> to unban.",
}

CAPTION_STYLE_LABELS = {
    "default": "Default", "bold": "Bold", "italic": "Italic", "underline": "Underline",
    "mono": "Mono", "strike": "Strike", "spoiler": "Spoiler", "plain": "Plain",
}

_STYLE_PREVIEW_TAG = {"bold": "b", "italic": "i", "underline": "u", "mono": "code",
                      "strike": "s", "spoiler": "spoiler"}


def style_preview(style: str) -> str:
    """Menu mein dikhane ke liye title line ka namuna."""
    sample = "Show Name S01E01 - 1080p"
    tag = _STYLE_PREVIEW_TAG.get(style)
    return f"<{tag}>{sample}</{tag}>" if tag else sample


CF_LABELS = {
    "forward_tag": "Forward Tag",
    "text":        "Text",
    "document":    "Documents",
    "video":       "Videos",
    "photo":       "Photos",
    "audio":       "Audio",
    "sticker":     "Stickers",
    "voice":       "Voice",
    "video_note":  "Video Notes",
    "animation":   "GIFs",
    "skip_duplicates": "Skip Duplicates",
    "link_only":    "Link Only",
}

RESET_WARN_TEXT = screen(
    "⚠️", "Reset Everything",
    "This permanently deletes:\n"
    "• caption template and footer\n"
    "• whitelist, blacklist, replace and remove words\n"
    "• every per-channel setting\n"
    "• <b>all source and target routes</b>",
    "<b>This cannot be undone.</b>",
)

ACCESS_DENIED_OWNER = note("stop", "Access denied", "This command is available to the bot owner only.")
ACCESS_DENIED_STAFF = note("stop", "Access denied", "This command is available to the owner and admins only.")
BANNED_TEXT = note("stop", "Access suspended",
                   "Your account is restricted from using this bot.\nIf you think this is a mistake, contact the owner.")
