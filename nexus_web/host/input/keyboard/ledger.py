"""Process-shared keyboard ownership ledger."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

from ....contracts.errors import WebSessionError, ignore_exception
from ....identity.resolution import shared_namespace
from ....runtime.input.keyboard import WebKeyboardCommand, WebKeyboardInputKind
from ....sharing import get_or_create_owned_state
from .port import GatewayWebHostKeyboardPort, WebHostKeyboardPort

_HOST_NAMESPACE = shared_namespace("host")
_KEYBOARD_LEDGER_NAME = "keyboard_ledger"


def _new_key_sets() -> dict[str, frozenset[str]]:
    return {}


@dataclass(slots=True)
class WebHostKeyboardLedger:
    """Process-shared record of currently-down key ownership per session.

    ``pressed_keys`` tracks which ``key_up`` commands are still owed to the
    helper. ``suppressed_keys`` tracks presses claimed locally (for example by
    an active IME, or after helper dispatch failed) whose matching releases
    must also be consumed locally. Every forced-clear path must clear both;
    only ``pressed_keys`` needs synthetic ``key_up`` commands.
    """

    pressed_keys: dict[str, frozenset[str]] = field(default_factory=_new_key_sets)
    suppressed_keys: dict[str, frozenset[str]] = field(default_factory=_new_key_sets)


def get_web_host_keyboard_ledger() -> WebHostKeyboardLedger:
    """Return the process-shared Web host keyboard ledger."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_HOST_NAMESPACE,
            name=_KEYBOARD_LEDGER_NAME,
            state_kind="host.keyboard",
            state_abi=1,
            factory=WebHostKeyboardLedger,
        ),
    )
    if isinstance(raw, WebHostKeyboardLedger):
        return raw
    raise RuntimeError("Nexus Web host keyboard ledger slot is invalid.")


def flush_web_host_keyboard_ledger(
    *,
    session_id: str,
    runtime: WebHostKeyboardPort | None = None,
    ledger: WebHostKeyboardLedger | None = None,
) -> None:
    """Settle every key ownership record for one session.

    Sends a ``key_up`` for each helper-owned key, forgets locally suppressed
    keys, then clears the session's entries. Call this on every path that ends
    a session's ownership of the keyboard without guaranteeing the matching
    releases: losing focus, closing the window, reloading the page, or the
    whole Blender window deactivating.
    """

    active_ledger = get_web_host_keyboard_ledger() if ledger is None else ledger
    keys = active_ledger.pressed_keys.pop(session_id, frozenset())
    active_ledger.suppressed_keys.pop(session_id, None)
    if not keys:
        return
    active_runtime = GatewayWebHostKeyboardPort() if runtime is None else runtime
    for key_name in keys:
        command = WebKeyboardCommand(kind=WebKeyboardInputKind.KEY_UP, payload=key_name)
        try:
            active_runtime.dispatch_keyboard_input(session_id, command)
        except (RuntimeError, WebSessionError) as exc:
            ignore_exception(
                "WebHostKeyboard",
                exc,
                "failed to flush stuck key on forced keyboard ledger clear",
                throttle_key=f"WebHostKeyboard:flush_ledger:{session_id}:{key_name}",
            )


def flush_all_web_host_keyboard_ledgers(
    *,
    runtime: WebHostKeyboardPort | None = None,
    ledger: WebHostKeyboardLedger | None = None,
) -> None:
    """Settle every keyboard ownership record across tracked sessions.

    Used for Blender window deactivation, where the whole process lost input
    focus and no single session is more responsible than another for a stuck
    key.
    """

    active_ledger = get_web_host_keyboard_ledger() if ledger is None else ledger
    session_ids = active_ledger.pressed_keys.keys() | active_ledger.suppressed_keys.keys()
    for session_id in tuple(session_ids):
        flush_web_host_keyboard_ledger(session_id=session_id, runtime=runtime, ledger=active_ledger)


def discard_web_host_keyboard_ledger(
    *,
    session_id: str,
    ledger: WebHostKeyboardLedger | None = None,
) -> None:
    """Forget one dead target's keys without sending commands to it."""

    active_ledger = get_web_host_keyboard_ledger() if ledger is None else ledger
    active_ledger.pressed_keys.pop(session_id, None)
    active_ledger.suppressed_keys.pop(session_id, None)


def reset_web_host_keyboard_ledgers(*, ledger: WebHostKeyboardLedger | None = None) -> None:
    """Atomically forget every local key transaction."""

    active_ledger = get_web_host_keyboard_ledger() if ledger is None else ledger
    active_ledger.pressed_keys.clear()
    active_ledger.suppressed_keys.clear()


def record_keyboard_key_down(ledger: WebHostKeyboardLedger, *, session_id: str, key_name: str) -> None:
    _discard_key(ledger.suppressed_keys, session_id=session_id, key_name=key_name)
    _record_key(ledger.pressed_keys, session_id=session_id, key_name=key_name)


def record_keyboard_suppressed_key(ledger: WebHostKeyboardLedger, *, session_id: str, key_name: str) -> None:
    if not keyboard_ledger_has_key(ledger, session_id=session_id, key_name=key_name):
        _record_key(ledger.suppressed_keys, session_id=session_id, key_name=key_name)


def _record_key(keys_by_session: dict[str, frozenset[str]], *, session_id: str, key_name: str) -> None:
    existing = keys_by_session.get(session_id, frozenset())
    keys_by_session[session_id] = existing | {key_name}


def _discard_key(keys_by_session: dict[str, frozenset[str]], *, session_id: str, key_name: str) -> None:
    existing = keys_by_session.get(session_id)
    if existing is None:
        return
    updated = existing - {key_name}
    if updated:
        keys_by_session[session_id] = updated
    else:
        keys_by_session.pop(session_id, None)


def _has_key(keys_by_session: dict[str, frozenset[str]], *, session_id: str, key_name: str) -> bool:
    return key_name in keys_by_session.get(session_id, frozenset())


def discard_keyboard_key(ledger: WebHostKeyboardLedger, *, session_id: str, key_name: str) -> None:
    _discard_key(ledger.pressed_keys, session_id=session_id, key_name=key_name)


def discard_keyboard_suppressed_key(ledger: WebHostKeyboardLedger, *, session_id: str, key_name: str) -> None:
    _discard_key(ledger.suppressed_keys, session_id=session_id, key_name=key_name)


def keyboard_ledger_has_key(ledger: WebHostKeyboardLedger, *, session_id: str, key_name: str) -> bool:
    return _has_key(ledger.pressed_keys, session_id=session_id, key_name=key_name)


def keyboard_ledger_has_suppressed_key(ledger: WebHostKeyboardLedger, *, session_id: str, key_name: str) -> bool:
    return _has_key(ledger.suppressed_keys, session_id=session_id, key_name=key_name)


__all__ = [
    "WebHostKeyboardLedger",
    "discard_web_host_keyboard_ledger",
    "flush_all_web_host_keyboard_ledgers",
    "flush_web_host_keyboard_ledger",
    "get_web_host_keyboard_ledger",
    "reset_web_host_keyboard_ledgers",
]
