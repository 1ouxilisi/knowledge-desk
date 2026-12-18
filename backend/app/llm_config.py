"""Admin-editable chat LLM settings persisted in SQLite.

Only chat/completion settings are runtime-editable (base URL, model, API key).
Embedding remains deployment-level because changing it requires re-indexing all
workspaces. API keys are never returned to the browser; only masked hints are.
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, Optional

from .config import settings

BASE_URL_KEY = "llm_base_url"
MODEL_KEY = "llm_model"
API_KEY_KEY = "llm_api_key"
_KEYS = (BASE_URL_KEY, MODEL_KEY, API_KEY_KEY)

MAX_BASE_URL = 300
MAX_MODEL = 120
MAX_API_KEY = 500


def _env_defaults() -> Dict[str, str]:
    return {
        "api_key": os.environ.get("RAG_API_KEY", "").strip(),
        "base_url": os.environ.get("RAG_BASE_URL", "https://api.openai.com/v1").strip(),
        "model": os.environ.get("RAG_MODEL", "gpt-4o-mini").strip(),
    }


def _clean(value: str) -> str:
    return (value or "").strip()


def validate(base_url: str, model: str, api_key: Optional[str]) -> tuple[str, str, str]:
    base_url = _clean(base_url).rstrip("/")
    model = _clean(model)
    if not base_url:
        raise ValueError("Base URL 不能为空")
    if len(base_url) > MAX_BASE_URL:
        raise ValueError(f"Base URL 不能超过 {MAX_BASE_URL} 个字符")
    if not (base_url.startswith("https://") or base_url.startswith("http://")):
        raise ValueError("Base URL 必须以 http:// 或 https:// 开头")
    if any(ch.isspace() or ord(ch) < 32 for ch in base_url):
        raise ValueError("Base URL 不能包含空白或控制字符")
    if not model:
        raise ValueError("模型名称不能为空")
    if len(model) > MAX_MODEL:
        raise ValueError(f"模型名称不能超过 {MAX_MODEL} 个字符")
    if any(ord(ch) < 32 for ch in model):
        raise ValueError("模型名称不能包含控制字符")
    key = _clean(api_key or "")
    if key:
        if len(key) > MAX_API_KEY:
            raise ValueError(f"API Key 不能超过 {MAX_API_KEY} 个字符")
        if any(ord(ch) < 32 or ch.isspace() for ch in key):
            raise ValueError("API Key 不能包含空白或控制字符")
    return base_url, model, key


def effective(db) -> Dict[str, Any]:
    """Resolve the effective LLM config: SQLite overrides over env defaults."""
    values = _env_defaults()
    key_source = "env" if values["api_key"] else "none"
    customized = False
    if db is not None:
        try:
            rows = db.query(
                "SELECT key, value FROM settings WHERE key IN (?, ?, ?)", _KEYS
            )
        except Exception:
            rows = []
        stored = {row["key"]: _clean(row["value"]) for row in rows}
        if stored.get(BASE_URL_KEY):
            values["base_url"] = stored[BASE_URL_KEY]
            customized = True
        if stored.get(MODEL_KEY):
            values["model"] = stored[MODEL_KEY]
            customized = True
        if stored.get(API_KEY_KEY):
            values["api_key"] = stored[API_KEY_KEY]
            key_source = "database"
            customized = True
    return {
        **values,
        "key_source": key_source,
        "customized": customized,
    }


def mask_key(api_key: str) -> str:
    if not api_key:
        return ""
    if len(api_key) <= 8:
        return "••••••••"
    return f"••••{api_key[-4:]}"


def payload(db) -> Dict[str, Any]:
    current = effective(db)
    defaults = _env_defaults()
    return {
        "base_url": current["base_url"],
        "model": current["model"],
        "configured": bool(current["api_key"]),
        "has_api_key": bool(current["api_key"]),
        "api_key_masked": mask_key(current["api_key"]),
        "key_source": current["key_source"],
        "customized": current["customized"],
        "default_base_url": defaults["base_url"],
        "default_model": defaults["model"],
        "default_has_api_key": bool(defaults["api_key"]),
        "embedding_model": settings.embedding_model,
        "live_embedding": settings.live_embedding,
        "max_base_url": MAX_BASE_URL,
        "max_model": MAX_MODEL,
    }


def save(db, base_url: str, model: str, api_key: Optional[str] = None) -> None:
    base_url, model, key = validate(base_url, model, api_key)
    pairs = [(BASE_URL_KEY, base_url), (MODEL_KEY, model)]
    if key:
        pairs.append((API_KEY_KEY, key))
    for name, value in pairs:
        db.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (name, value),
        )


def reset(db) -> None:
    db.execute("DELETE FROM settings WHERE key IN (?, ?, ?)", _KEYS)


def probe(
    db,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    timeout: int = 20,
) -> Dict[str, Any]:
    """Send one minimal chat request using draft values or the saved config."""
    current = effective(db)
    raw_url = _clean(base_url) if base_url is not None and _clean(base_url) else current["base_url"]
    raw_model = _clean(model) if model is not None and _clean(model) else current["model"]
    key = _clean(api_key or "") or current["api_key"]
    url, model_name, key = validate(raw_url, raw_model, key)
    if not key:
        return {
            "ok": False,
            "configured": False,
            "latency_ms": 0,
            "model": model_name,
            "base_url": url,
            "reply_preview": "",
            "error": "未配置 API Key（当前为离线提取模式）",
        }
    from .rag.llm import OpenAICompatProvider

    started = time.monotonic()
    try:
        provider = OpenAICompatProvider(url, key, model_name, timeout=timeout)
        reply = provider.chat(
            [{"role": "user", "content": "Reply with OK only."}], temperature=0
        )
        elapsed = int((time.monotonic() - started) * 1000)
        return {
            "ok": True,
            "configured": True,
            "latency_ms": elapsed,
            "model": model_name,
            "base_url": url,
            "reply_preview": (reply or "")[:80],
            "error": "",
        }
    except Exception as exc:  # network, HTTP status, malformed response...
        elapsed = int((time.monotonic() - started) * 1000)
        return {
            "ok": False,
            "configured": True,
            "latency_ms": elapsed,
            "model": model_name,
            "base_url": url,
            "reply_preview": "",
            "error": f"{type(exc).__name__}: {str(exc)[:240]}",
        }


def apply_overrides(db) -> Dict[str, Any]:
    """Apply effective config onto the shared Settings object in place."""
    current = effective(db)
    settings.api_key = current["api_key"]
    settings.base_url = current["base_url"]
    settings.model = current["model"]
    return current