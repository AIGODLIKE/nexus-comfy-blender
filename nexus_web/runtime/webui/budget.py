"""Request-budget accounting for WebUI action dispatch."""

from __future__ import annotations

import time
from collections.abc import MutableMapping
from dataclasses import dataclass
from typing import TypeAlias, cast

from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state
from .protocol_base import WebUIErrorCode

# 32 concurrent pending requests per document: high enough to cover rapid-fire
# action bursts from animated UI, low enough to prevent a runaway page from
# queueing unbounded work on the host thread.
DEFAULT_PENDING_LIMIT = 32
RATE_WINDOW_SECONDS = 1.0
# 24 requests per second: generous for human-driven interaction, strict enough
# to block a script that fires actions in a tight loop.
RATE_LIMIT_PER_WINDOW = 24
_WEBUI_BUDGET_NAMESPACE = shared_namespace("webui")
_WEBUI_BUDGET_NAME = "request_budgets"


@dataclass(slots=True)
class WebUIRequestBudget:
    pending: int = 0
    window_started_at: float = 0.0
    request_count: int = 0


WebUIRequestBudgetStore: TypeAlias = MutableMapping[str, WebUIRequestBudget]


def webui_request_budget_store() -> WebUIRequestBudgetStore:
    """Return the shared request budget store for action and state requests."""

    raw = get_or_create_owned_state(
        namespace=_WEBUI_BUDGET_NAMESPACE,
        name=_WEBUI_BUDGET_NAME,
        state_kind="runtime.webui.request_budget",
        state_abi=1,
        factory=_new_budget_store,
    )
    if isinstance(raw, MutableMapping):
        return cast(WebUIRequestBudgetStore, raw)
    raise RuntimeError("WebUI request budget shared slot is not a mutable mapping.")


def _new_budget_store() -> object:
    return {}


def discard_client_request_budgets(
    budgets: WebUIRequestBudgetStore,
    *,
    scope_key: str,
) -> None:
    """Discard every request budget owned by a WebUI client."""

    prefix = f"{scope_key}\0"
    for key in tuple(budgets):
        if key.startswith(prefix):
            budgets.pop(key, None)


def discard_request_budgets(
    budgets: WebUIRequestBudgetStore,
    *,
    scope_key: str,
    session_id: str,
    document_id: str | None = None,
) -> None:
    """Discard request budgets owned by a WebUI document or session."""

    if document_id is not None:
        budgets.pop(budget_key(scope_key=scope_key, session_id=session_id, document_id=document_id), None)
        return
    prefix = f"{scope_key}\0{session_id}\0"
    for key in tuple(budgets):
        if key.startswith(prefix):
            budgets.pop(key, None)


def reserve_request(
    budgets: WebUIRequestBudgetStore,
    *,
    scope_key: str,
    session_id: str,
    document_id: str,
) -> WebUIErrorCode | None:
    key = budget_key(scope_key=scope_key, session_id=session_id, document_id=document_id)
    raw_budget = budgets.get(key)
    budget = raw_budget if isinstance(raw_budget, WebUIRequestBudget) else WebUIRequestBudget()
    now = time.monotonic()
    if now - budget.window_started_at >= RATE_WINDOW_SECONDS:
        budget.window_started_at = now
        budget.request_count = 0
    if budget.pending >= DEFAULT_PENDING_LIMIT:
        budgets[key] = budget
        return WebUIErrorCode.RATE_LIMITED
    if budget.request_count >= RATE_LIMIT_PER_WINDOW:
        budgets[key] = budget
        return WebUIErrorCode.RATE_LIMITED
    budget.pending += 1
    budget.request_count += 1
    budgets[key] = budget
    return None


def release_request(
    budgets: WebUIRequestBudgetStore,
    *,
    scope_key: str,
    session_id: str,
    document_id: str,
) -> None:
    key = budget_key(scope_key=scope_key, session_id=session_id, document_id=document_id)
    raw_budget = budgets.get(key)
    if not isinstance(raw_budget, WebUIRequestBudget):
        return
    raw_budget.pending = max(0, raw_budget.pending - 1)


def budget_key(*, scope_key: str, session_id: str, document_id: str) -> str:
    return f"{scope_key}\0{session_id}\0{document_id}"


__all__ = [
    "DEFAULT_PENDING_LIMIT",
    "RATE_LIMIT_PER_WINDOW",
    "RATE_WINDOW_SECONDS",
    "WebUIRequestBudget",
    "WebUIRequestBudgetStore",
    "budget_key",
    "discard_client_request_budgets",
    "discard_request_budgets",
    "release_request",
    "reserve_request",
    "webui_request_budget_store",
]
