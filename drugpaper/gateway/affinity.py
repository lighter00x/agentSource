"""Opaque, deterministic transport identities, separate from data access/session rights."""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5


def affinity_ids(user_id: str, boundary: str, thread: str) -> tuple[str, str]:
    return (
        str(uuid5(NAMESPACE_URL, f"drugpaper:model-session:{user_id}:{boundary}")),
        str(uuid5(NAMESPACE_URL, f"drugpaper:model-thread:{user_id}:{boundary}:{thread}")),
    )
