"""Checkpointed embedding prep for large standards (Phase 4).

Runs outside the first match job. Progress is stored as a JSON checkpoint
file under the embedder cache directory so interrupted runs resume.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def _checkpoint_path(standard_id: int, version: int) -> Path:
    base = os.environ.get("DHARA_EMBED_CACHE") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__)))),
        "data",
        "embed_cache",
    )
    Path(base).mkdir(parents=True, exist_ok=True)
    return Path(base) / f"prep_{standard_id}_v{version}.json"


def load_checkpoint(standard_id: int, version: int) -> dict[str, Any]:
    path = _checkpoint_path(standard_id, version)
    if not path.is_file():
        return {"offset": 0, "done": False, "updated_at": None}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"offset": 0, "done": False, "updated_at": None}


def save_checkpoint(standard_id: int, version: int, payload: dict[str, Any]) -> None:
    path = _checkpoint_path(standard_id, version)
    payload = {**payload, "updated_at": time.time()}
    path.write_text(json.dumps(payload), encoding="utf-8")


def prepare_embeddings(
    *,
    standard_id: int,
    version: int,
    search_texts: list[str],
    batch_size: int = 64,
    embed_fn=None,
) -> dict[str, Any]:
    """Advance embedding prep by one batch. Pass ``embed_fn(texts)->vectors``.

    When ``embed_fn`` is None, records checkpoint progress only (dry plumbing).
    """
    state = load_checkpoint(standard_id, version)
    if state.get("done"):
        return {**state, "status": "done"}
    offset = int(state.get("offset") or 0)
    total = len(search_texts)
    if offset >= total:
        state = {"offset": total, "done": True, "total": total}
        save_checkpoint(standard_id, version, state)
        return {**state, "status": "done"}
    batch = search_texts[offset : offset + batch_size]
    if embed_fn is not None and batch:
        embed_fn(batch)
    offset = min(offset + len(batch), total)
    done = offset >= total
    state = {"offset": offset, "done": done, "total": total}
    save_checkpoint(standard_id, version, state)
    return {**state, "status": "done" if done else "in_progress"}
