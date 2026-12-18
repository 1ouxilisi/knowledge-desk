"""White-label brand settings: env defaults, optional SQLite overrides.

The public login page needs the brand before authentication, so GET /api/brand
is public. Admin edits are stored in the existing ``settings`` table and take
precedence over RAG_BRAND_NAME / RAG_BRAND_TAGLINE until reset.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from .config import settings
from .db import Database

MAX_NAME = 40
MAX_TAGLINE = 80

_NAME_KEY = "brand_name"
_TAGLINE_KEY = "brand_tagline"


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
    db.execute("DELETE FROM settings WHERE key IN (?, ?)", (_NAME_KEY, _TAGLINE_KEY))
    return defaults()


def payload(db: Optional[Database]) -> Dict[str, Any]:
    current = get_brand(db)
    return {
        **current,
        "default_name": settings.brand_name,
        "default_tagline": settings.brand_tagline,
        "max_name": MAX_NAME,
        "max_tagline": MAX_TAGLINE,
    }