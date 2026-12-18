"""White-label brand settings: env defaults, optional SQLite overrides.

The public login page needs the brand before authentication, so GET /api/brand
is public. Admin edits are stored in the existing ``settings`` table and take
precedence over RAG_BRAND_NAME / RAG_BRAND_TAGLINE until reset.
"""

from __future__ import annotations

import base64
from typing import Any, Dict, Optional, Tuple

from .config import settings
from .db import Database

MAX_NAME = 40
MAX_TAGLINE = 80
MAX_LOGO_BYTES = 512 * 1024

_NAME_KEY = "brand_name"
_TAGLINE_KEY = "brand_tagline"
_LOGO_MIME_KEY = "brand_logo_mime"
_LOGO_DATA_KEY = "brand_logo_data"
_ALL_KEYS = (_NAME_KEY, _TAGLINE_KEY, _LOGO_MIME_KEY, _LOGO_DATA_KEY)


def defaults() -> Dict[str, str]:
    return {"name": settings.brand_name, "tagline": settings.brand_tagline}


def _clean(value: str) -> str:
    return (value or "").strip()


def validate(name: str, tagline: str) -> tuple[str, str]:
    name = _clean(name)
    tagline = _clean(tagline)
    if not name:
        raise ValueError("品牌名不能为空")
    if len(name) > MAX_NAME:
        raise ValueError(f"品牌名不能超过 {MAX_NAME} 个字符")
    if not tagline:
        tagline = settings.brand_tagline
    if len(tagline) > MAX_TAGLINE:
        raise ValueError(f"副标题不能超过 {MAX_TAGLINE} 个字符")
    for label, value in (("品牌名", name), ("副标题", tagline)):
        if any(ord(ch) < 32 for ch in value):
            raise ValueError(f"{label}不能包含换行或控制字符")
    return name, tagline


def get_brand(db: Optional[Database] = None) -> Dict[str, str]:
    result = defaults()
    if db is None:
        return result
    try:
        rows = db.query(
            "SELECT key, value FROM settings WHERE key IN (?, ?)",
            (_NAME_KEY, _TAGLINE_KEY),
        )
    except Exception:
        return result
    for row in rows:
        key, value = row["key"], _clean(row["value"])
        if not value:
            continue
        if key == _NAME_KEY and len(value) <= MAX_NAME:
            result["name"] = value
        elif key == _TAGLINE_KEY and len(value) <= MAX_TAGLINE:
            result["tagline"] = value
    return result


def detect_logo_mime(data: bytes) -> Optional[str]:
    """Only raster formats are accepted; SVG is intentionally rejected (XSS)."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def get_logo(db: Database) -> Optional[Tuple[str, bytes]]:
    try:
        rows = db.query(
            "SELECT key, value FROM settings WHERE key IN (?, ?)",
            (_LOGO_MIME_KEY, _LOGO_DATA_KEY),
        )
    except Exception:
        return None
    values = {row["key"]: row["value"] for row in rows}
    mime = values.get(_LOGO_MIME_KEY, "")
    encoded = values.get(_LOGO_DATA_KEY, "")
    if mime not in {"image/png", "image/jpeg", "image/webp"} or not encoded:
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
    except Exception:
        return None
    if not data or len(data) > MAX_LOGO_BYTES or detect_logo_mime(data) != mime:
        return None
    return mime, data


def set_logo(db: Database, data: bytes) -> None:
    if not data:
        raise ValueError("Logo 文件为空")
    if len(data) > MAX_LOGO_BYTES:
        raise ValueError(f"Logo 不能超过 {MAX_LOGO_BYTES // 1024} KB")
    mime = detect_logo_mime(data)
    if mime is None:
        raise ValueError("Logo 仅支持 PNG、JPEG 或 WebP 图片")
    encoded = base64.b64encode(data).decode("ascii")
    for key, value in ((_LOGO_MIME_KEY, mime), (_LOGO_DATA_KEY, encoded)):
        db.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def clear_logo(db: Database) -> None:
    db.execute("DELETE FROM settings WHERE key IN (?, ?)", (_LOGO_MIME_KEY, _LOGO_DATA_KEY))


def set_brand(db: Database, name: str, tagline: str) -> Dict[str, str]:
    name, tagline = validate(name, tagline)
    for key, value in ((_NAME_KEY, name), (_TAGLINE_KEY, tagline)):
        db.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
    return {"name": name, "tagline": tagline}


def reset_brand(db: Database) -> Dict[str, str]:
    db.execute(
        "DELETE FROM settings WHERE key IN (?, ?, ?, ?)",
        _ALL_KEYS,
    )
    return defaults()


def public_payload(db: Optional[Database]) -> Dict[str, Any]:
    current = get_brand(db)
    has_logo = db is not None and get_logo(db) is not None
    return {
        **current,
        "has_logo": has_logo,
        "logo_url": "/api/brand/logo" if has_logo else "",
    }


def payload(db: Optional[Database]) -> Dict[str, Any]:
    current = get_brand(db)
    has_logo = db is not None and get_logo(db) is not None
    return {
        **current,
        "has_logo": has_logo,
        "logo_url": "/api/brand/logo" if has_logo else "",
        "default_name": settings.brand_name,
        "default_tagline": settings.brand_tagline,
        "max_name": MAX_NAME,
        "max_tagline": MAX_TAGLINE,
        "max_logo_kb": MAX_LOGO_BYTES // 1024,
    }