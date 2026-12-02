"""
Mrn_OfficialXForward/caption.py
──────────────────────────
Custom Caption Engine.

Features:
  1. Variable extraction from filename/caption (title, year, season, episode,
     quality, resolution, audio, codec, ott, fps, bitrate, language, sub,
     file_size, duration, height, width, file_name, default_caption, extension)
  2. Word Replace  — "Old:New" rules, applied before variable extraction.
  3. Word Remove   — words stripped out before variable extraction.
  4. Caption Template rendering — {variable} tokens replaced with real values.

Kept as a separate file (like caption.py in other projects) so helper.py /
forward.py don't get bloated — file/folder structure elsewhere is untouched.
"""

import html as _html
import re

# ==================== REGEX PATTERNS ====================

_YEAR_RE       = re.compile(r"\b(19\d{2}|20\d{2})\b")
_SEASON_EP_RE  = re.compile(r"\bS(\d{1,2})\s?E(\d{1,4})\b", re.I)
_SEASON_RE     = re.compile(r"\b(?:S(?:eason)?\s?)(\d{1,2})\b", re.I)
_EPISODE_RE    = re.compile(r"\b(?:E(?:p(?:isode)?)?\s?)(\d{1,4})\b", re.I)
_RESOLUTION_RE = re.compile(r"\b(480p|540p|576p|720p|900p|1080p|1440p|2160p|4k)\b", re.I)
_QUALITY_RE    = re.compile(
    r"\b(HDRip|BRRip|BDRip|BluRay|BD|WEB[-\s]?DL|WEBRip|HDTV|HDTS|HDCAM|"
    r"CAMRip|PreDVD|DVDScr|DVDRip)\b", re.I
)
_AUDIO_RE      = re.compile(
    r"\b(DDP?\s?7\.1|DDP?\s?5\.1|DDP?\s?2\.0|DD\s?5\.1|DD\s?2\.0|"
    r"AAC(?:\d(?:\.\d)?)?|AC-?3|Atmos|TrueHD|Dual[-\s]?Audio|Multi[-\s]?Audio)\b", re.I
)
_CODEC_RE      = re.compile(r"\b(x264|x265|H\.?264|H\.?265|HEVC|AVC|AV1)\b", re.I)
_OTT_RE        = re.compile(
    r"\b(NF|Netflix|AMZN|Amazon|Hotstar|ZEE5|SonyLIV|SunNXT|DSNP|Disney\+?|"
    r"ATVP|AppleTV|JioCinema|MX|Voot)\b", re.I
)
_FPS_RE        = re.compile(r"\b(\d{2,3})\s?FPS\b", re.I)
_BITRATE_RE    = re.compile(r"\b(\d{2,5})\s?kbps\b", re.I)
_SHORTSUB_RE   = re.compile(r"\b(Msub|Esub|Multi[-\s]?Sub)\b", re.I)
_LANGUAGE_WORDS = [
    "Hindi", "English", "Tamil", "Telugu", "Malayalam", "Kannada", "Bengali",
    "Punjabi", "Marathi", "Gujarati", "Urdu", "Multi", "Hin", "Eng",
]
_LANGUAGE_RE = re.compile(r"\b(" + "|".join(_LANGUAGE_WORDS) + r")\b", re.I)

_ALL_MARKER_PATTERNS = [
    _SEASON_EP_RE, _YEAR_RE, _SEASON_RE, _EPISODE_RE, _RESOLUTION_RE,
    _QUALITY_RE, _AUDIO_RE, _CODEC_RE, _OTT_RE, _FPS_RE, _BITRATE_RE,
    _SHORTSUB_RE,
]

VARIABLE_LIST = [
    "file_name", "default_caption", "title", "file_size", "duration",
    "language", "audio", "quality", "resolution", "year", "season",
    "episode", "ott", "lib", "extension", "fps", "bitrate", "shortsub",
    "height", "width",
]


# ==================== HUMAN-READABLE HELPERS ====================

def human_size(num_bytes) -> str:
    if not num_bytes:
        return ""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.2f} {unit}" if unit != "B" else f"{int(size)} {unit}"
        size /= 1024
    return f"{size:.2f} TB"


def human_duration(seconds) -> str:
    if not seconds:
        return ""
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


# ==================== WORD REMOVE / REPLACE ====================

# ✅ FIX: remove-words ab FLEXIBLE match hote hain:
#   • multi-line words (jaise poora "▬▬▬ + Premium plans + link" block) — newline/space ka fark nahi padta
#   • "&" caption HTML mein "&amp;" ban jaata hai — dono match hote hain
#   • link <a href>…</a> ya bold/italic tags ke beech mein ho to bhi match hota hai
#   • emoji ke variation-selector / zero-width chars ignore hote hain
#   • "_" ko separator maana jaata hai (Movie_HDTS_x264 mein HDTS hat jaata hai)
_INVIS      = "\ufe0f\u200b\u200c\u200d\u2060"
_TAG_PAT    = r"<[^>]*>"
_INVIS_RE   = re.compile("[" + _INVIS + "]")
_WS_RE      = re.compile(r"\s+")
_remove_cache: dict = {}


def _word_pattern(word: str, html_mode: bool):
    key = (word, html_mode)
    hit = _remove_cache.get(key)
    if hit is not None:
        return hit or None
    w = _INVIS_RE.sub("", _html.unescape(word) if html_mode else word).strip()
    if not w:
        _remove_cache[key] = False
        return None
    glue = "(?:" + (_TAG_PAT + "|" if html_mode else "") + "[" + _INVIS + "])*"
    ws   = "(?:\\s|" + (_TAG_PAT + "|" if html_mode else "") + "[" + _INVIS + "])+"
    parts = []
    for tok in re.split(r"(\s+)", w):
        if not tok:
            continue
        if tok.isspace():
            parts.append(ws)
            continue
        chars = []
        for ch in tok:
            if html_mode and ch == "&":
                chars.append("(?:&amp;|&)")
            elif html_mode and ch == "<":
                chars.append("(?:&lt;|<)")
            elif html_mode and ch == ">":
                chars.append("(?:&gt;|>)")
            else:
                chars.append(re.escape(ch))
        parts.append(glue.join(chars))
    body = "".join(parts)
    left  = r"(?<![^\W_])" if (w[0].isalnum()) else ""
    right = r"(?![^\W_])" if (w[-1].isalnum()) else ""
    pat = re.compile(left + body + right, re.I)
    _remove_cache[key] = pat
    return pat


_OPEN_TAG_RE = re.compile(r"<(/?)([a-zA-Z][\w-]*)(?:\s[^>]*)?>")


def _balance_tags(html_text: str) -> str:
    """Remove ke baad adhoore/orphan tags ko theek karo, taaki Telegram HTML parse error na de."""
    out, stack, pos = [], [], 0
    for m in _OPEN_TAG_RE.finditer(html_text):
        out.append(html_text[pos:m.start()])
        pos = m.end()
        closing, name = m.group(1) == "/", m.group(2).lower()
        if not closing:
            stack.append(name)
            out.append(m.group(0))
        elif name in stack:
            while stack and stack[-1] != name:       # beech ke khule tags pehle band karo
                out.append(f"</{stack.pop()}>")
            stack.pop()
            out.append(m.group(0))
        # else: orphan closing tag — hata do
    out.append(html_text[pos:])
    while stack:
        out.append(f"</{stack.pop()}>")
    res = "".join(out)
    # khaali tag-pair (<a href=..></a>, <b></b>) saaf karo
    prev = None
    while prev != res:
        prev = res
        res = re.sub(r"<([a-zA-Z][\w-]*)(?:\s[^>]*)?>\s*</\1>", "", res)
    return res


def remove_words_html(html_text: str, words: list) -> str:
    """HTML caption se words/blocks hatao (tags aur &amp; ke saath bhi match hota hai)."""
    if not html_text or not words:
        return html_text
    changed = False
    # lambe (multi-line) words pehle, taaki chhota word bada block na tod de
    for w in sorted((x for x in words if x), key=len, reverse=True):
        pat = _word_pattern(w, True)
        if pat:
            new = pat.sub("", html_text)
            changed = changed or new != html_text
            html_text = new
    if changed:
        html_text = _balance_tags(html_text)
        html_text = re.sub(r"[ \t]{2,}", " ", html_text)
        html_text = re.sub(r"[ \t]+\n", "\n", html_text)
        html_text = re.sub(r"\n{3,}", "\n\n", html_text)
    return html_text


def apply_remove_words(text: str, words: list) -> str:
    if not text or not words:
        return text
    for w in sorted((x for x in words if x), key=len, reverse=True):
        pat = _word_pattern(w, False)
        if pat:
            text = pat.sub("", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return text.strip(" ._-\n")   # ✅ beech ke newlines (\n) ko mat chhedo


def apply_replacements(text: str, rules: list) -> str:
    if not text or not rules:
        return text
    for old, new in rules:
        if not old:
            continue
        text = re.sub(r"(?<!\w)" + re.escape(old) + r"(?!\w)", lambda _m, _n=new: _n, text, flags=re.I)
    return re.sub(r"[ \t]{2,}", " ", text).strip()   # ✅ newlines (\n) ko mat chhedo


# ==================== VARIABLE EXTRACTION ====================

def _search_both(pattern, primary, secondary):
    """Pehle primary text (usually filename) mein dhundo, na mile to secondary (caption) mein."""
    m = pattern.search(primary)
    if m:
        return m
    return pattern.search(secondary)


def _extract_title(working_primary: str) -> str:
    """Sabse pehla marker (year/season/quality/etc) se pehle wala part = title."""
    cut_at = len(working_primary)
    for pattern in _ALL_MARKER_PATTERNS:
        m = pattern.search(working_primary)
        if m and m.start() < cut_at:
            cut_at = m.start()
    title = working_primary[:cut_at]
    title = re.sub(r"[.\-_]+", " ", title)
    title = re.sub(r"\s{2,}", " ", title).strip(" -._")
    return title


def extract_variables(message, replace_rules=None, remove_words=None) -> dict:
    """Message (video/document/audio/animation) se saare caption-variables nikalta hai."""
    media = (
        getattr(message, "document", None) or getattr(message, "video", None) or
        getattr(message, "audio", None) or getattr(message, "animation", None)
    )
    file_name = getattr(media, "file_name", "") or "" if media else ""
    default_caption = message.caption or message.text or ""

    # ✅ FIX: sirf underscore ko space karo, DOT ko preserve rakho — warna "DDP5.1",
    # "x264" jaisi numeric/version patterns (jinme dot zaroori hai) toot jaate hain.
    # Title nikaalte waqt hi dot ko space mein convert karenge.
    working_primary   = (file_name or "").replace("_", " ")
    working_secondary = (default_caption or "").replace("_", " ")

    # ✅ FIX: remove/replace words dono sources pe apply karo
    working_primary   = apply_remove_words(working_primary, remove_words or [])
    working_primary   = apply_replacements(working_primary, replace_rules or [])
    working_secondary = apply_remove_words(working_secondary, remove_words or [])
    working_secondary = apply_replacements(working_secondary, replace_rules or [])

    default_caption_clean = apply_replacements(
        apply_remove_words(default_caption, remove_words or []), replace_rules or []
    )

    # ✅ FIX: agar filename missing hai to secondary(caption) hi primary ban jaaye,
    # taaki title bhi usi se nikle
    if not working_primary:
        working_primary, working_secondary = working_secondary, ""

    variables = {v: "" for v in VARIABLE_LIST}
    variables["file_name"] = file_name
    variables["default_caption"] = default_caption_clean

    se_match = _search_both(_SEASON_EP_RE, working_primary, working_secondary)
    if se_match:
        variables["season"]  = f"S{int(se_match.group(1)):02d}"
        variables["episode"] = f"E{int(se_match.group(2)):02d}"
    else:
        sm = _search_both(_SEASON_RE, working_primary, working_secondary)
        if sm:
            variables["season"] = f"S{int(sm.group(1)):02d}"
        em = _search_both(_EPISODE_RE, working_primary, working_secondary)
        if em:
            variables["episode"] = f"E{int(em.group(1)):02d}"

    ym = _search_both(_YEAR_RE, working_primary, working_secondary)
    if ym:
        variables["year"] = ym.group(1)

    rm = _search_both(_RESOLUTION_RE, working_primary, working_secondary)
    if rm:
        variables["resolution"] = rm.group(1).lower()

    qm = _search_both(_QUALITY_RE, working_primary, working_secondary)
    if qm:
        variables["quality"] = qm.group(1)

    am = _search_both(_AUDIO_RE, working_primary, working_secondary)
    if am:
        variables["audio"] = am.group(1)

    cm = _search_both(_CODEC_RE, working_primary, working_secondary)
    if cm:
        variables["lib"] = cm.group(1)

    om = _search_both(_OTT_RE, working_primary, working_secondary)
    if om:
        variables["ott"] = om.group(1)

    fm = _search_both(_FPS_RE, working_primary, working_secondary)
    if fm:
        variables["fps"] = f"{fm.group(1)}FPS"

    bm = _search_both(_BITRATE_RE, working_primary, working_secondary)
    if bm:
        variables["bitrate"] = f"{bm.group(1)}kbps"

    smb = _search_both(_SHORTSUB_RE, working_primary, working_secondary)
    if smb:
        variables["shortsub"] = smb.group(1)

    lm = _search_both(_LANGUAGE_RE, working_primary, working_secondary)
    if lm:
        variables["language"] = lm.group(1)

    variables["title"] = _extract_title(working_primary)

    if "." in file_name:
        variables["extension"] = file_name.rsplit(".", 1)[-1]

    video = getattr(message, "video", None)
    if video:
        variables["height"]   = str(getattr(video, "height", "") or "")
        variables["width"]    = str(getattr(video, "width", "") or "")
        variables["duration"] = human_duration(getattr(video, "duration", None))
    elif getattr(message, "audio", None):
        variables["duration"] = human_duration(getattr(message.audio, "duration", None))

    file_size = getattr(media, "file_size", None) if media else None
    variables["file_size"] = human_size(file_size)

    return variables


def render_caption(template: str, variables: dict) -> str:
    def _sub(m):
        return str(variables.get(m.group(1), ""))
    text = re.sub(r"\{(\w+)\}", _sub, template)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# ==================== HTML (FORMATTING-PRESERVING) PIPELINE ====================
# Caption ab HTML string ke roop mein banta hai (bold, links, hidden-link/preview, custom emoji,
# blockquote, spoiler, line breaks — sab bache rehte hain). Bhejte waqt ParseMode.HTML use karo.

_TAG_RE   = re.compile(r"(<[^>]*>)")
_HAS_HTML = re.compile(r"</?[a-zA-Z][^>]*>")


def to_html(text: str) -> str:
    """User ka likha footer / template -> HTML.
    Agar usme HTML tags hain to waise hi; warna plain text + simple markdown (**bold**, __italic__,
    ~~strike~~, ||spoiler||, `code`, [text](url)) ko HTML bana do."""
    if not text:
        return ""
    if _HAS_HTML.search(text):
        return text
    t = _html.escape(text, quote=False)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t, flags=re.S)
    t = re.sub(r"__(.+?)__", r"<i>\1</i>", t, flags=re.S)
    t = re.sub(r"~~(.+?)~~", r"<s>\1</s>", t, flags=re.S)
    t = re.sub(r"\|\|(.+?)\|\|", r"<spoiler>\1</spoiler>", t, flags=re.S)
    t = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', t)
    return t


# Pyrogram ka Str.html text ke andar ke  &  <  >  ko escape NAHI karta — to caption mein literal
# "<b>Hi</b>" likha ho to wo asli bold ban jaata. Isliye in teeno ko same-length (1 UTF-16 unit)
# ke private chars se badal ke unparse karte hain, phir sahi HTML entities bana dete hain.
_ESC_MAP  = str.maketrans({"&": "\ue000", "<": "\ue001", ">": "\ue002"})
_UNESC    = (("\ue000", "&amp;"), ("\ue001", "&lt;"), ("\ue002", "&gt;"))


def message_html(message) -> str:
    """Message ka caption/text, apni poori formatting ke saath, SAFE HTML mein."""
    src = getattr(message, "caption", None) or getattr(message, "text", None)
    if not src:
        return ""
    plain = str(src)
    entities = getattr(src, "entities", None)
    if not entities:
        return _html.escape(plain, quote=False)
    try:
        from pyrogram.parser.html import HTML as _PgHTML
        out = _PgHTML.unparse(plain.translate(_ESC_MAP), entities)
        for ch, rep in _UNESC:
            out = out.replace(ch, rep)
        return out
    except Exception:
        h = getattr(src, "html", None)
        return h if h is not None else _html.escape(plain, quote=False)


_ENTITY_RE = re.compile(r"(&#?\w+;)")


def _rules_on_text(seg: str, replace_rules, remove_words) -> str:
    # HTML entities (&amp; &#x27; ...) ko haath nahi lagate, baaki text pe rules lagte hain
    pieces = _ENTITY_RE.split(seg)
    for i in range(0, len(pieces), 2):
        piece = pieces[i]
        for old, new in (replace_rules or []):
            if old:
                piece = re.sub(r"(?<!\w)" + re.escape(old) + r"(?!\w)",
                               lambda _m, _n=new: _n, piece, flags=re.I)
        pieces[i] = piece
    return re.sub(r"[ \t]{2,}", " ", "".join(pieces))


def apply_rules_html(html_text: str, replace_rules=None, remove_words=None) -> str:
    """Replace / remove words sirf text hisse pe (tags ke andar nahi). Link ke href pe sirf
    replace lagta hai, taaki dikhne wala URL aur asli link match rahein. Line breaks safe."""
    if not html_text or not (replace_rules or remove_words):
        return html_text
    html_text = remove_words_html(html_text, remove_words or [])
    if not replace_rules:
        return html_text
    remove_words = None
    parts = _TAG_RE.split(html_text)
    for i, part in enumerate(parts):
        if i % 2 == 0:
            parts[i] = _rules_on_text(part, replace_rules, remove_words)
        elif replace_rules and part[:3].lower() == "<a ":
            parts[i] = re.sub(
                r'(href=")([^"]*)(")',
                lambda m: m.group(1) + _rules_on_text(m.group(2), replace_rules, None) + m.group(3),
                part)
    return "".join(parts)


# ── Title line (pehli line) ki styling: Bold / Italic / Underline / Mono / Strike / Spoiler / Plain ──
CAPTION_STYLES = ("default", "bold", "italic", "underline", "mono", "strike", "spoiler", "plain")
_STYLE_TAGS = {"bold": "b", "italic": "i", "underline": "u", "mono": "code",
               "strike": "s", "spoiler": "spoiler"}
_FMT_TAG_RE = re.compile(
    r"</?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|spoiler|tg-spoiler)(?:\s[^>]*)?>", re.I)


def apply_title_style(html_text: str, style) -> str:
    """Caption ki pehli (title) line pe style lagao. 'default' / None = bilkul mat chhedo.
    Title line ki purani styling pehle hat jaati hai (taaki double na ho); 'plain' = sirf hatao."""
    if not html_text or style in (None, "", "default") or style not in CAPTION_STYLES:
        return html_text
    body = html_text.lstrip("\n")
    lead = html_text[:len(html_text) - len(body)]
    nl = body.find("\n")
    first, rest = (body, "") if nl == -1 else (body[:nl], body[nl:])
    if not first.strip():
        return html_text
    first = _FMT_TAG_RE.sub("", first)
    if style == "plain":
        return lead + first + rest
    tag = _STYLE_TAGS[style]
    return f"{lead}<{tag}>{first}</{tag}>{rest}"


def build_final_caption(message, caption_template: str = "", endtext: str = "",
                         replace_rules=None, remove_words=None, caption_style=None) -> str:
    """Full pipeline: remove/replace words -> template/original -> title style -> + footer.
    ✅ Returns an HTML string (ParseMode.HTML se bhejo) — formatting aur line breaks preserved."""
    variables = extract_variables(message, replace_rules=replace_rules, remove_words=remove_words)
    body = apply_rules_html(message_html(message), replace_rules, remove_words).strip()

    if caption_template:
        v = {k: _html.escape(str(val), quote=False) for k, val in variables.items()}
        # {default_caption}: original caption (formatting ke saath). Caption khaali ho to file name.
        v["default_caption"] = body or _html.escape(str(variables.get("file_name") or ""), quote=False)
        base = render_caption(to_html(caption_template), v)
    else:
        base = body

    # Title style sirf media captions pe (plain text messages ki pehli line ko nahi chhedte)
    if caption_style and not getattr(message, "text", None):
        base = apply_title_style(base, caption_style)

    foot = to_html(endtext)
    if foot:
        base = f"{base}\n\n{foot}".strip() if base else foot
    return base
