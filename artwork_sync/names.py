"""Everything that interprets a name lives here."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
# Files only by their contents, so a renamed file can't reach other decoders.
IMAGE_FORMATS = ("JPEG", "PNG", "WEBP")

_FOLDER = re.compile(r"^(?P<title>.+?) \((?P<year>\d{4})\)(?P<tags>(?: ?\{[^{}]*\})*)$")
_TMDB = re.compile(r"\{tmdb-(\d+)\}", re.I)
_REGION = re.compile(r" \(?(?:US|UK|AU|Australia)\)?$")


def is_litter(name: str) -> bool:
    """Files that Finder and Windows leave behind when someone opens a folder."""
    return name.startswith("._") or name.lower() in (".ds_store", "thumbs.db", "desktop.ini")


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def key(text: str) -> str:
    """Reduce a title to letters and digits so spelling variants compare equal."""
    text = unicodedata.normalize("NFKD", text.replace("&", "and"))
    return "".join(c for c in text.lower() if c.isalnum())


def without_region(title: str) -> str:
    return _REGION.sub("", title)


@dataclass(frozen=True)
class FolderName:
    title: str
    year: int | None
    tmdb: int | None = None
    edition: bool = False


def parse_folder(name: str) -> FolderName:
    name = nfc(name)
    m = _FOLDER.match(name)
    if not m:
        return FolderName(name, None)
    tmdb = _TMDB.search(m["tags"])
    return FolderName(
        m["title"], int(m["year"]),
        int(tmdb[1]) if tmdb else None, "{edition-" in m["tags"].lower(),
    )


@dataclass(frozen=True)
class Artwork:
    title: str
    year: int | None  # None means a collection
    role: str | None  # Kometa file name without extension; None if unknown
    ignored: bool = False  # recognised, but Kometa has no use for it


def _role(text: str) -> tuple[str | None, bool]:
    text = text.strip()
    if not text:
        return "poster", False
    simple = {"backdrop": "background", "background": "background", "logo": "logo",
              "square art": "square_art"}
    if text.lower() in simple:
        return simple[text.lower()], False
    if text.lower() == "thumb":
        return None, True
    m = re.fullmatch(
        r"(?:Season (?P<season>\d+)|(?P<specials>Specials)|S(?P<s>\d+) ?E(?P<e>\d+))"
        r"(?P<backdrop> - Backdrop)?(?P<thumb> - Thumb)?", text, re.I)
    if not m:
        return None, False
    if m["thumb"]:
        return None, True
    if m["specials"]:
        role = "Season00"
    elif m["season"]:
        role = f"Season{int(m['season']):02d}"
    else:
        role = f"S{int(m['s']):02d}E{int(m['e']):02d}"
    return role + ("_background" if m["backdrop"] else ""), False


def parse_artwork(stem: str) -> Artwork:
    """Interpret an image name such as "Title (2020) - Season 1 - Backdrop"."""
    stem = nfc(stem).strip()
    m = re.match(r"^(?P<title>.+) [(\[](?P<year>\d{4})[)\]](?: - (?P<rest>.+))?$", stem)
    if m:
        role, ignored = _role(m["rest"] or "")
        return Artwork(m["title"], int(m["year"]), role, ignored)

    m = re.match(r"^(?P<title>.+) Collection(?: - (?P<rest>.+))?$", stem)
    if m:
        role, ignored = _role(m["rest"] or "")
        return Artwork(m["title"], None, role, ignored)

    # No year and not called a collection: only split off a known ending.
    m = re.match(r"^(?P<title>.+?) - (?P<rest>(?:Backdrop|Logo|Square Art|Thumb|Season \d+|Specials|S\d+ ?E\d+).*)$", stem, re.I)
    if m:
        role, ignored = _role(m["rest"])
        return Artwork(m["title"], None, role, ignored)
    return Artwork(stem, None, "poster")


def safe_folder(name: str) -> str:
    """Validate a folder name typed by a person or returned by an API."""
    name = nfc(name).strip()
    if (not name or name.startswith(".") or "/" in name or "\\" in name
            or any(ord(c) < 32 for c in name) or len(name.encode()) > 240):
        raise ValueError(f"not a usable folder name: {name!r}")
    return name
