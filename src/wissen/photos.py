"""Pictures that lie in the folders of the archive, shown as a gallery.

A picture needs no page: every folder that holds pictures shows them. The files are only ever
read. What the gallery needs (size, date taken) stands in a table of the index, the small
pictures in the data folder; both can be deleted at any time and are made again.

``<Seite>.assets/`` belongs to its page and is left out here, like hidden and special folders.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import threading
import warnings
from pathlib import Path

from PIL import Image, ImageOps

try:                                    # iPhone pictures; without the library they show as "no preview"
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "heic", "heif"}
THUMB_EDGE = 480        # the same sizes as in Augenblick!
PREVIEW_EDGE = 2048
MAX_PIXELS = 150_000_000    # a file can claim any size; more than this is not opened
warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)     # the limit above decides

SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (
    path   TEXT PRIMARY KEY,
    area   TEXT NOT NULL,
    folder TEXT NOT NULL,
    name   TEXT NOT NULL,
    key    TEXT NOT NULL,
    size   INTEGER NOT NULL,
    mtime  INTEGER NOT NULL,
    width  INTEGER NOT NULL,
    height INTEGER NOT NULL,
    taken  TEXT NOT NULL DEFAULT '',
    error  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS photos_place ON photos(area, folder);
CREATE INDEX IF NOT EXISTS photos_key   ON photos(key);
"""

_TAKEN = re.compile(r"(\d{4}):(\d\d):(\d\d)[ T](\d\d:\d\d:\d\d)")


def photo_key(rel: str, size: int, mtime_ns: int) -> str:
    """Names a picture as it is now. The content is not hashed: a folder can hold gigabytes."""
    return hashlib.sha256(f"{rel}\n{size}\n{mtime_ns}".encode()).hexdigest()[:24]


def _open(path: Path) -> Image.Image:
    image = Image.open(path)
    if image.width * image.height > MAX_PIXELS:
        image.close()
        raise ValueError("picture too large")
    return image


def examine(path: Path) -> tuple[int, int, str, str]:
    """``(width, height, taken, error)`` from the head of the file; the size is the one it is shown in."""
    try:
        with _open(path) as image:
            width, height = image.size
            exif = image.getexif()
            if exif.get(0x0112, 1) in (5, 6, 7, 8):
                width, height = height, width
            raw = exif.get_ifd(0x8769).get(0x9003) or exif.get(0x0132) or ""
            m = _TAKEN.match(str(raw))
            return width, height, f"{m[1]}-{m[2]}-{m[3]}T{m[4]}" if m else "", ""
    except Exception as exc:  # noqa: BLE001 - one broken file must not stop the others
        return 0, 0, "", f"{type(exc).__name__}: {exc}"[:200]


def render(path: Path, edge: int, dest: Path) -> None:
    """The picture as a small JPEG the right way up at ``dest``; the original is only read."""
    if dest.exists():               # made for somebody else while this one waited its turn
        return
    with _open(path) as image:
        if image.format == "JPEG":
            image.draft("RGB", (edge, edge))
        # phones take pictures in a wider colour space; without its profile the colours would turn dull
        profile = image.info.get("icc_profile") if image.mode == "RGB" else None
        small = ImageOps.exif_transpose(image)
        small.thumbnail((edge, edge), Image.LANCZOS)
        if small.mode in ("RGBA", "LA", "P"):
            rgba = small.convert("RGBA")
            small = Image.new("RGB", rgba.size, (255, 255, 255))
            small.paste(rgba, mask=rgba.split()[-1])
        elif small.mode != "RGB":
            small = small.convert("RGB")
        out = io.BytesIO()
        small.save(out, "JPEG", quality=82, optimize=True, **({"icc_profile": profile} if profile else {}))
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_bytes(out.getvalue())
    os.replace(tmp, dest)


def is_photo(name: str) -> bool:
    return name.rpartition(".")[2].lower() in IMAGE_EXTS


def cache_path(root: Path, kind: str, key: str) -> Path:
    return root / kind / key[:2] / f"{key}.jpg"


def prune_cache(root: Path, keys: set[str]) -> int:
    """Remove small pictures whose original is gone, moved or changed; returns how many."""
    removed = 0
    for small in root.glob("*/*/*.jpg"):
        if small.stem not in keys:
            small.unlink(missing_ok=True)
            removed += 1
    return removed
