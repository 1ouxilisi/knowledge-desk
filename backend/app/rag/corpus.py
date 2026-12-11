"""Load the knowledge corpus from a JSON file.

Each entry is one knowledge item: a question, its options, the correct
answer and a short explanation. The same item can later be replaced by
uploaded documents (Markdown / TXT / CSV) without changing the rest of
the pipeline.
"""

import json
from pathlib import Path
from typing import Any, Dict, List


def load_corpus(path: str) -> List[Dict[str, Any]]:
    """Read and validate the corpus JSON file."""
    p = Path(path)
    with p.open("r", encoding="utf-8") as f:
        items = json.load(f)

    cleaned: List[Dict[str, Any]] = []
    for item in items:
        cleaned.append(
            {
                "id": item.get("id"),
                "category": item.get("category", ""),
                "difficulty": item.get("difficulty", ""),
                "question": item.get("question", "").strip(),
                "options": item.get("options", []),
                "answer": item.get("answer", "").strip(),
                "explanation": item.get("explanation", "").strip(),
            }
        )
    return cleaned


def item_to_text(item: Dict[str, Any]) -> str:
    """Combine the fields of an item into one searchable document string."""
    parts = [
        item.get("category", ""),
        item.get("question", ""),
        item.get("answer", ""),
        item.get("explanation", ""),
        " ".join(item.get("options", [])),
    ]
    return " ".join(part for part in parts if part)
