"""Render the bundled Q&A corpus into structure-aware chunks.

One JSON object in, one chunk out. The corpus is already structured, so the
chunk boundary is the entry boundary — no character window is involved. This
module exists separately from ``main`` so the evaluation script and the running
service index exactly the same chunks.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List


def render_item(item: dict) -> str:
    """Render one Q&A entry as a self-contained chunk."""
    blocks = [f"## {item.get('id')} · {item.get('question', '').strip()}"]
    meta = f"Category: {item.get('category', '-')} · Difficulty: {item.get('difficulty', '-')}"
    blocks.append(meta)
    options = item.get("options") or []
    if options:
        letters = "ABCD"
        rendered = "; ".join(
            f"{letters[i] if i < len(letters) else i + 1}) {opt}"
            for i, opt in enumerate(options)
        )
        blocks.append(f"Options: {rendered}")
    blocks.append(f"Answer: {item.get('answer', '')}")
    explanation = item.get("explanation", "")
    if explanation:
        blocks.append(f"Why: {explanation}")
    return "\n".join(blocks)


def load_seed_pieces(path: Path) -> List[str]:
    """Return one rendered chunk per entry, preserving file order."""
    items = json.loads(path.read_text(encoding="utf-8"))
    return [render_item(item) for item in items]
