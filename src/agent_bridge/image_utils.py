"""Image utilities for compressing large inline images.

Codex sends images as ``data:image/...;base64,...`` data URLs inside the
request body.  High-resolution screenshots or photos can produce multi-megabyte
base64 payloads.  Some upstream gateways reject these oversized requests with a
``401``/``413`` error or silently drop the connection.

This module provides :func:`compress_data_url` which decodes an inline image,
optionally downscales it to a maximum dimension, and re-encodes it as JPEG (or
PNG for images with transparency) at a configurable quality level.  The result
is a much smaller data URL that is far less likely to trigger upstream limits.

If Pillow is not installed, or the data URL cannot be decoded, the original
data URL is returned unchanged so the proxy degrades gracefully.
"""

from __future__ import annotations

import base64
import logging
import re
from io import BytesIO

logger = logging.getLogger(__name__)

# Matches  data:image/<format>;base64,<data>
_DATA_URL_RE = re.compile(r"^data:image/([a-zA-Z+]+);base64,(.+)$", re.DOTALL)

# Formats that may have transparency and should stay PNG.
_TRANSPARENT_FORMATS = frozenset({"png", "webp"})

# Don't bother compressing tiny images.
_MIN_COMPRESS_BYTES = 50_000  # 50 KB base64 threshold


def is_data_url_image(url: str) -> bool:
    """Return True if *url* is an inline base64 image data URL."""
    return isinstance(url, str) and url.startswith("data:image/") and ";base64," in url


def compress_data_url(
    url: str,
    *,
    max_dim: int = 2048,
    quality: int = 85,
) -> str:
    """Compress an inline base64 image data URL.

    Parameters
    ----------
    url:
        A ``data:image/...;base64,...`` string.  Non-data-URL values are
        returned unchanged.
    max_dim:
        Maximum width or height in pixels.  Images larger than this are
        proportionally downscaled.
    quality:
        JPEG quality (1-100).  Ignored for PNG output.

    Returns
    ----------
    A (possibly smaller) data URL string.  When compression fails or Pillow is
    unavailable, the original *url* is returned.
    """
    if not is_data_url_image(url):
        return url

    # Skip compression for already-small images.
    if len(url) < _MIN_COMPRESS_BYTES:
        return url

    match = _DATA_URL_RE.match(url)
    if not match:
        return url

    source_format = match.group(1).lower()
    b64_data = match.group(2)

    try:
        image_bytes = base64.b64decode(b64_data)
    except Exception:
        logger.warning("Failed to base64-decode inline image; forwarding as-is")
        return url

    try:
        from PIL import Image
    except ImportError:
        logger.debug("Pillow not installed; image compression disabled")
        return url

    try:
        img = Image.open(BytesIO(image_bytes))
    except Exception:
        logger.warning("Failed to decode inline image; forwarding as-is")
        return url

    # Downscale if either dimension exceeds max_dim.
    original_size = (img.width, img.height)
    if max(img.width, img.height) > max_dim:
        ratio = max_dim / max(img.width, img.height)
        new_size = (max(1, int(img.width * ratio)), max(1, int(img.height * ratio)))
        img = img.resize(new_size, Image.LANCZOS)

    # Decide output format: keep PNG for transparency, JPEG otherwise.
    has_alpha = img.mode in ("RGBA", "LA", "P") or source_format in _TRANSPARENT_FORMATS
    if has_alpha:
        out_format = "PNG"
        out_mime = "image/png"
        save_kwargs: dict = {}
        # Flatten palette mode for PNG saving.
        if img.mode == "P":
            img = img.convert("RGBA")
    else:
        out_format = "JPEG"
        out_mime = "image/jpeg"
        if img.mode != "RGB":
            img = img.convert("RGB")
        save_kwargs = {"quality": quality, "optimize": True}

    buf = BytesIO()
    img.save(buf, format=out_format, **save_kwargs)
    compressed_bytes = buf.getvalue()

    new_b64 = base64.b64encode(compressed_bytes).decode("ascii")
    new_url = f"data:{out_mime};base64,{new_b64}"

    original_decoded_len = len(image_bytes)
    new_len = len(compressed_bytes)
    logger.info(
        "Compressed inline image: %s %s -> %s, %d -> %d bytes (%.0f%% of original)",
        source_format,
        original_size,
        out_format,
        original_decoded_len,
        new_len,
        (new_len / original_decoded_len * 100) if original_decoded_len else 0,
    )

    # Safety check: if compression made it bigger, return the original.
    if len(new_url) >= len(url):
        return url

    return new_url
