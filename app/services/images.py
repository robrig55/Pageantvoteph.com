"""Image uploads: validate with Pillow, save a cropped/resized WebP per style (transparency kept).

Stored value is "<folder>/<uuid>.webp"; a style URL is /media/<folder>/<uuid>_<style>.webp.
Keys saved before 2026-12-08 have no extension ("<folder>/<uuid>") and point at <uuid>_<style>.jpg files.
"""
from __future__ import annotations

import io
import uuid
from urllib.parse import quote

from fastapi import UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError

from ..config import settings

MAX_BYTES = 15 * 1024 * 1024

# style -> (width, height, mode) ; "crop" fills exactly (legacy '#'), "fit" shrinks to fit (legacy '>')
STYLES = {
    "pageant_header": {"original": (2400, 2400, "fit"), "cropped": (1000, 521, "crop")},
    "pageant_thumb": {"original": (2000, 2000, "fit"), "cropped": (1000, 1000, "crop"), "small": (250, 250, "crop")},
    "photo": {"full": (1638, 2048, "crop"), "medium": (600, 600, "fit"), "regular": (290, 400, "crop"),
              "thumb": (250, 250, "fit"), "small": (145, 200, "crop")},
    "pageant_logo": {"original": (400, 400, "fit")},
    "content": {"original": (1600, 1600, "fit"), "cropped": (470, 245, "crop")},
    "banner": {"original": (2400, 1400, "fit")},
    "card": {"original": (1200, 1200, "fit")},
    "upload": {"original": (1600, 1600, "fit")},
    "deposit": {"original": (1800, 1800, "fit")},
}
DEFAULTS = {
    "pageant_header": "/static/img/default_header.jpg",
    "pageant_thumb": "/static/img/default_thumb.jpg",
}


class ImageError(ValueError):
    pass


async def save(upload: UploadFile | None, kind: str) -> str | None:
    if upload is None or not upload.filename:
        return None
    data = await upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ImageError("Image is too large (15 MB max).")
    return save_bytes(data, kind)


def save_bytes(data: bytes, kind: str) -> str:
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError) as e:
        raise ImageError("That file isn't a supported image.") from e
    img = ImageOps.exif_transpose(img)
    img = img.convert("RGBA" if _has_alpha(img) else "RGB")
    stem = f"{kind}/{uuid.uuid4().hex}"
    folder = settings.media_dir / kind
    folder.mkdir(parents=True, exist_ok=True)
    for style, (w, h, mode) in STYLES[kind].items():
        out = ImageOps.fit(img, (w, h), Image.Resampling.LANCZOS) if mode == "crop" else _shrink(img, w, h)
        out.save(settings.media_dir / f"{stem}_{style}.webp", "WEBP", quality=85, method=6)
    return f"{stem}.webp"


def _has_alpha(img: Image.Image) -> bool:
    return img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)


def _split(key: str) -> tuple[str, str]:
    """'photo/abc.webp' -> ('photo/abc', 'webp'); older 'photo/abc' -> ('photo/abc', 'jpg')."""
    return (key[:-5], "webp") if key.endswith(".webp") else (key, "jpg")


def _shrink(img: Image.Image, w: int, h: int) -> Image.Image:
    copy = img.copy()
    copy.thumbnail((w, h), Image.Resampling.LANCZOS)
    return copy


# Styles the old Paperclip setup generated, per folder (anything else falls back to the closest one)
LEGACY_STYLES = {
    "pageants/headers": {"original", "cropped"},
    "pageants/banners": {"original", "cropped"},
    "pageants/thumbs": {"original", "cropped"},
    "photos/images": {"original", "full", "medium", "regular", "thumb", "small"},
    "contents/images": {"original", "cropped"},
}
LEGACY_FALLBACK = {"small": "cropped", "full": "original", "regular": "original", "medium": "original"}


def _legacy_url(key: str, style: str) -> str:
    """'legacy:photos/images/000/000/582/{style}/a.jpg' -> /system/photos/images/000/000/582/full/a.jpg"""
    path = key[len("legacy:"):]
    folder = "/".join(path.split("/")[:2])
    allowed = LEGACY_STYLES.get(folder, {"original"})
    if style not in allowed:
        style = LEGACY_FALLBACK.get(style, "original")
        if style not in allowed:
            style = "original"
    head, _, name = path.replace("{style}", style).rpartition("/")
    return f"/system/{head}/{quote(name)}"


def url(key: str | None, style: str = "original", default: str | None = None) -> str | None:
    if not key:
        return default
    if key.startswith("legacy:"):
        return _legacy_url(key, style)
    if key.startswith(("http://", "https://", "/")):
        return key
    stem, ext = _split(key)
    return f"/media/{stem}_{style}.{ext}"


def delete(key: str | None) -> None:
    if not key or "/" not in key or key.startswith(("http", "/")):
        return
    kind = key.split("/")[0]
    stem, ext = _split(key)
    for style in STYLES.get(kind, {}):
        (settings.media_dir / f"{stem}_{style}.{ext}").unlink(missing_ok=True)
