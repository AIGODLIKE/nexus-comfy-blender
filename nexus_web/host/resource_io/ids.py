"""Opaque id generation for Resource IO imports and resources."""

from __future__ import annotations

import secrets


def new_import_id() -> str:
    """Return an opaque id shared by every item in one import dispatch."""

    return f"import_{secrets.token_hex(12)}"


def new_item_id() -> str:
    """Return an opaque per-item id for one imported file."""

    return f"item_{secrets.token_hex(12)}"


def new_resource_id() -> str:
    """Return a fresh ledger resource id for one published import."""

    return f"external.{secrets.token_hex(16)}"


__all__ = [
    "new_import_id",
    "new_item_id",
    "new_resource_id",
]
