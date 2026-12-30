"""
🧬 Smart Duplicate Check — file ki "fingerprints" banata hai (pure Python, Telegram se koi lena-dena nahi).

Pehle sirf Telegram ka file_unique_id dekha jaata tha, isliye kisi aur channel/bot se dobara upload hui
same movie alag file maani jaati thi. Ab ek file ki kai fingerprints (layers) banti hain:

    (base)  file_unique_id          — bilkul wahi Telegram file                       [mode: file]
    n:      naam + size             — same naam aur same size ki re-upload            [mode: smart]
    m:      size + duration + W×H   — naam badal gaya, par video wahi hai             [mode: smart]
    z:      sirf size (>= 20 MB)    — video ki jagah document bana diya gaya           [mode: smart]
    c:      title+saal+S/E+quality  — alag file, par wahi movie/episode, wahi quality [mode: ultra]

Koi bhi ek layer match ho jaaye to file duplicate maani jaati hai.
"""
import hashlib
import re

MODES = ("file", "smart", "ultra")
DEFAULT_MODE = "smart"

MODE_LABELS = {"file": "📄 File", "smart": "🧠 Smart", "ultra": "🚀 Ultra"}
MODE_INFO = {
    "file":  "Sirf wahi Telegram file dobara nahi jaayegi (purana tarika).",
    "smart": "File + re-uploads: same naam+size, ya same size+duration+resolution.",
    "ultra": "Smart + same movie/episode (title, saal, S/E, quality, source, language), "
             "chahe file alag ho.",
}

BIG_FILE = 20 * 1024 * 1024   # z: layer sirf itni badi files pe lagti hai


class FileKey(str):
    """file_unique_id jaisi hi string, par saath mein extra fingerprints (`alts`) bhi le jaati hai.
    database.claim_file / release_file in sab ko ek saath claim / release karte hain."""
    alts: tuple = ()

    def __new__(cls, base, alts=()):
        obj = super().__new__(cls, base)
        obj.alts = tuple(alts)
        return obj


def layer_of(key: str) -> str:
    """Stats ke liye: kis layer ne duplicate pakda."""
    if key[:2] == "n:":
        return "name"
    if key[:2] in ("m:", "z:"):
        return "media"
    if key[:2] == "c:":
        return "title"
    return "file"


# ─────────────────────────── naam normalize ───────────────────────────
def _h(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:20]


def normalize_name(name: str) -> str:
    """'Movie_Name.2024.720p-GROUP.mkv' -> 'movie name 2024 720p group' (extension, links, @tags hat jaate hain)."""
    s = (name or "").lower().strip()
    s = re.sub(r"\.[a-z0-9]{2,4}$", "", s)               # extension
    s = re.sub(r"https?://\S+|www\.\S+", " ", s)          # links
    s = re.sub(r"@\w+", " ", s)                           # @channel tags
    s = re.sub(r"[\W_]+", " ", s, flags=re.U)             # . _ - [ ] ( ) sab separator
    return re.sub(r"\s+", " ", s).strip()


def name_key(name: str, size) -> str | None:
    norm = normalize_name(name)
    if len(norm) < 3 or not size:
        return None
    return "n:" + _h(f"{norm}|{int(size)}")


def media_key(kind: str, size, duration, width, height) -> str | None:
    if not size:
        return None
    if kind in ("video", "animation", "video_note", "audio", "voice") and (duration or width):
        return "m:" + _h(f"{int(size)}|{int(duration or 0)}|{int(width or 0)}|{int(height or 0)}")
    return None


def size_key(size) -> str | None:
    if size and int(size) >= BIG_FILE:
        return "z:" + _h(str(int(size)))
    return None


# ─────────────────────────── title / quality parse ───────────────────────────
_RES = re.compile(r"(?<![a-z0-9])(2160p|4k|1440p|1080p|720p|576p|540p|480p|360p|288p|240p|216p|180p)(?![a-z0-9])")
_YEAR = re.compile(r"(?<![a-z0-9])(19\d{2}|20\d{2})(?![a-z0-9])")
_SE = (
    re.compile(r"(?<![a-z0-9])s(\d{1,2}) ?e(\d{1,4})(?![a-z0-9])"),
    re.compile(r"(?<![a-z0-9])(\d{1,2})x(\d{2,4})(?![a-z0-9])"),
    re.compile(r"(?<![a-z0-9])season (\d{1,2}) episode (\d{1,4})(?![a-z0-9])"),
)
_EP = (
    re.compile(r"(?<![a-z0-9])ep(?:isode)? ?(\d{1,4})(?![a-z0-9])"),
    re.compile(r"(?<![a-z0-9])e(\d{1,4})(?![a-z0-9])"),
)
_SEASON = re.compile(r"(?<![a-z0-9])s(\d{1,2})(?![a-z0-9])")
_MON = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DATES = (
    (re.compile(r"(?<![a-z0-9])(\d{1,2})(?:st|nd|rd|th)? (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*(?: (\d{4}))?(?![a-z0-9])"),
     lambda m: f"d{m.group(3) or ''}-{m.group(2)}-{int(m.group(1)):02d}"),
    (re.compile(r"(?<![a-z0-9])(20\d{2}) (\d{2}) (\d{2})(?![a-z0-9])"),
     lambda m: f"d{m.group(1)}-{_MON[max(1, min(12, int(m.group(2)))) - 1]}-{int(m.group(3)):02d}"),
    (re.compile(r"(?<![a-z0-9])(\d{2}) (\d{2}) (20\d{2})(?![a-z0-9])"),
     lambda m: f"d{m.group(3)}-{_MON[max(1, min(12, int(m.group(2)))) - 1]}-{int(m.group(1)):02d}"),
)

_SRC = (
    ("cam",    re.compile(r"hd ?cam|cam ?rip|(?<![a-z0-9])cam(?![a-z0-9])")),
    ("ts",     re.compile(r"hd ?ts|hd ?tc|tele ?sync|tele ?cine|(?<![a-z0-9])(?:ts|tc)(?![a-z0-9])")),
    ("scr",    re.compile(r"dvd ?scr|pre ?dvd|(?<![a-z0-9])scr(?![a-z0-9])")),
    ("webdl",  re.compile(r"web ?dl")),
    ("webrip", re.compile(r"web ?rip|(?<![a-z0-9])web(?![a-z0-9])")),
    ("bluray", re.compile(r"blu ?ray|bd ?rip|br ?rip")),
    ("hdrip",  re.compile(r"hd ?rip")),
    ("hdtv",   re.compile(r"hdtv|pdtv")),
    ("dvdrip", re.compile(r"dvd ?rip")),
)

_LANG = {
    "hindi": "hindi", "hin": "hindi", "english": "english", "eng": "english", "tamil": "tamil",
    "telugu": "telugu", "malayalam": "malayalam", "kannada": "kannada", "bengali": "bengali",
    "punjabi": "punjabi", "marathi": "marathi", "gujarati": "gujarati", "urdu": "urdu",
    "korean": "korean", "japanese": "japanese", "chinese": "chinese", "spanish": "spanish",
    "french": "french", "german": "german", "russian": "russian", "arabic": "arabic",
    "turkish": "turkish", "thai": "thai", "indonesian": "indonesian", "dual": "multi", "multi": "multi",
}


def parse_release(name: str) -> dict | None:
    """Naam se title / saal / episode / quality / source / language nikalo.
    Title aur (saal ya episode) dono na mile to None (galat duplicate se bachne ke liye)."""
    clean = normalize_name(name)
    if len(clean) < 3:
        return None

    cuts = []

    # episode / season
    ep = None
    m = next((p.search(clean) for p in _SE if p.search(clean)), None)
    if m:
        ep = f"s{int(m.group(1)):02d}e{int(m.group(2)):02d}"
        cuts.append(m.start())
    else:
        m = next((p.search(clean) for p in _EP if p.search(clean)), None)
        if m:
            ep = f"e{int(m.group(1)):02d}"
            cuts.append(m.start())
        else:
            for pat, fmt in _DATES:                      # daily show: date hi episode hai
                m = pat.search(clean)
                if m:
                    ep = fmt(m)
                    cuts.append(m.start())
                    break
            if not ep:
                m = _SEASON.search(clean)
                if m:
                    ep = f"s{int(m.group(1)):02d}"
                    cuts.append(m.start())

    # quality
    res = None
    m = _RES.search(clean)
    if m:
        res = "2160p" if m.group(1) == "4k" else m.group(1)
        cuts.append(m.start())

    # source
    src = None
    for label, pat in _SRC:
        m = pat.search(clean)
        if m:
            src = label
            cuts.append(m.start())
            break

    # saal — pehla woh saal jiske pehle kuch title ho ("2012 2009 720p" mein 2012 title hai, 2009 saal)
    year = None
    for m in _YEAR.finditer(clean):
        if len(clean[:m.start()].strip()) >= 2:
            year = m.group(1)
            cuts.append(m.start())
            break

    title = clean[:min(cuts)].strip() if cuts else clean
    if len(title) < 2 or not (year or ep):
        return None

    langs = sorted({_LANG[w] for w in clean.split() if w in _LANG})
    return {"title": title, "year": year, "ep": ep, "res": res, "src": src, "langs": langs}


def content_key(name: str) -> str | None:
    info = parse_release(name)
    # quality ya source ka koi nishaan na ho (jaise "IMG_2024.jpg") to wo movie/episode nahi maani jaati
    if not info or not (info["res"] or info["src"]):
        return None
    return "c:" + _h(describe_key(info))


def episode_key(name: str):
    """(key, info) — ek episode ki fingerprint, QUALITY AUR PLATFORM KE BINA (title + episode/date + language).
    Naam mein episode/date ya quality na mile to (None, info). 📶 Quality Order isse episode pehchanta hai."""
    info = parse_release(name)
    if not info or not info["ep"] or not info["res"]:
        return None, info
    return "q:" + _h(f"{info['title']}|{info['ep']}|{'+'.join(info['langs'])}"), info


def describe_key(info: dict) -> str:
    return "|".join([info["title"], info["year"] or "-", info["ep"] or "-", info["res"] or "-",
                     info["src"] or "-", "+".join(info["langs"]) or "-"])


# ─────────────────────────── message -> FileKey ───────────────────────────
_KINDS = ("video", "document", "audio", "animation", "voice", "video_note", "photo")


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def file_key(msg, mode: str = None):
    """Message ki media ka FileKey (base + extra fingerprints). Text/poll/sticker pe None."""
    kind, media = None, None
    for attr in _KINDS:
        got = getattr(msg, attr, None)
        if got:
            kind, media = attr, got
            break
    if media is None:
        return None
    base = getattr(media, "file_unique_id", None)
    if not base:
        return None

    mode = mode if mode in MODES else DEFAULT_MODE
    if mode == "file" or kind == "photo":
        return FileKey(base)

    size = _int(getattr(media, "file_size", 0))
    fname = getattr(media, "file_name", None) or ""
    alts = []

    k = name_key(fname, size)
    if k:
        alts.append(k)
    k = media_key(kind, size, _int(getattr(media, "duration", 0)),
                  _int(getattr(media, "width", 0)), _int(getattr(media, "height", 0)))
    if k:
        alts.append(k)
    if kind in ("video", "document", "audio", "animation"):
        k = size_key(size)
        if k:
            alts.append(k)

    if mode == "ultra" and kind in ("video", "document", "audio", "animation"):
        cap = (getattr(msg, "caption", None) or "").strip().split("\n")[0] if getattr(msg, "caption", None) else ""
        k = content_key(fname) or content_key(cap)
        if k:
            alts.append(k)

    return FileKey(base, alts)


def explain(name: str) -> str:
    """/dupcheck ke liye: naam se kya-kya samjha gaya (plain text lines)."""
    norm = normalize_name(name)
    info = parse_release(name)
    lines = [f"Normalized name: {norm or '-'}"]
    if info:
        lines += [f"Title: {info['title']}", f"Year: {info['year'] or '-'}", f"Episode: {info['ep'] or '-'}",
                  f"Quality: {info['res'] or '-'}", f"Source: {info['src'] or '-'}",
                  f"Language: {', '.join(info['langs']) or '-'}",
                  "Ultra key: " + describe_key(info)]
    else:
        lines.append("Ultra key: not enough info (title + year or episode needed)")
    if info and not (info["res"] or info["src"]):
        lines.append("Note: no quality/source found, so Ultra will not match this name.")
    return "\n".join(lines)
