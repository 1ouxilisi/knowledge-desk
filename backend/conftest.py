"""Test defaults.

Tests exercise the in-memory path: they import ``app.main`` at module scope and
expect a fresh, seeded corpus per run. The persistent path is covered separately
in ``test_persistence.py`` with an explicit temporary database.
"""

import os

os.environ.setdefault("RAG_EPHEMERAL", "1")
os.environ.setdefault("RAG_CROSS_RERANK", "0")