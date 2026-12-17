"""CSV rendering for the admin audit log."""

from __future__ import annotations

import csv
import io
import time
from typing import Any, Dict, List


def _csv_safe(value: Any) -> str:
    """Keep spreadsheet cells as text even if they start like a formula."""
    text = str(value if value is not None else "").replace("\r\n", "\n").replace("\r", "\n")
    if text[:1] in {"=", "+", "-", "@", "\t"}:
        return "'" + text
    return text


def _when(ts: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (TypeError, ValueError, OverflowError):
        return ""


_AUDIT_COLUMNS = ["at", "user_id", "action", "target", "detail"]


def render_audit_csv(items: List[Dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(_AUDIT_COLUMNS)
    for item in items:
        writer.writerow([
            _csv_safe(_when(item.get("at"))),
            _csv_safe(item.get("user_id") or ""),
            _csv_safe(item.get("action") or ""),
            _csv_safe(item.get("target") or ""),
            _csv_safe(item.get("detail") or ""),
        ])
    return buffer.getvalue()
