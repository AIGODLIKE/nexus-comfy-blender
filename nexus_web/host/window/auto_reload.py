"""Watch local Web resource roots and reload settled page changes."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

from ...contracts.errors import WebSessionError, WebSessionErrorCode, ignore_exception
from ...contracts.session import WebSessionInfo, WebSessionStatus
from ...runtime.session.webui.support import local_file_document_key
from ...runtime.source.html_meta import WebWindowHTMLMetaError, read_web_window_hints_strict
from ...runtime.source.resource_resolver import WEB_LOCAL_PAGE_SCHEME, is_local_origin_host
from .auto_reload_scan import (
    AUTO_RELOAD_RETRY_DELAYS_SECONDS,
    AUTO_RELOAD_SCAN_INTERVAL_SECONDS,
    AUTO_RELOAD_SCAN_SLICE_SECONDS,
    AUTO_RELOAD_SETTLE_SECONDS,
    WebAutoReloadRootState,
    close_web_auto_reload_root_scan,
    scan_web_auto_reload_root_slice,
)
from .registry import WebWindowRecord, WebWindowRegistry, get_web_window_registry

AUTO_RELOAD_SCAN_CONTINUE_SECONDS = 0.02

_WindowKey = tuple[str, str, str]


class WebHostAutoReloadRuntimePort(Protocol):
    """Runtime state and cache-bypassing reload operations used by the watcher."""

    def get_session(self, session_id: str) -> WebSessionInfo | None: ...

    def reload_ignore_cache(self, *, plugin_id: str, window_key: str) -> WebSessionInfo: ...


class GatewayWebHostAutoReloadRuntimePort:
    """Default auto-reload port backed by the formal host/runtime gateways."""

    def get_session(self, session_id: str) -> WebSessionInfo | None:
        from ...runtime.gateway.sessions import get_session

        return get_session(session_id)

    def reload_ignore_cache(self, *, plugin_id: str, window_key: str) -> WebSessionInfo:
        from .browser import reload_web_host_browser_ignore_cache

        return reload_web_host_browser_ignore_cache(plugin_id=plugin_id, window_key=window_key)


@dataclass(slots=True)
class _WindowState:
    root: Path
    session_id: str
    last_applied_generation: int
    pending_generation: int | None = None
    pending_document_id: str | None = None
    next_retry_at_monotonic: float = 0.0
    retry_count: int = 0


def _new_root_states() -> dict[Path, WebAutoReloadRootState]:
    return {}


def _new_window_states() -> dict[_WindowKey, _WindowState]:
    return {}


@dataclass(slots=True)
class WebHostAutoReloadState:
    """Process-local timer and snapshot bookkeeping for local page reloads."""

    timer_registered: bool = False
    timer_callback: Callable[[], float | None] | None = None
    roots: dict[Path, WebAutoReloadRootState] = field(default_factory=_new_root_states)
    windows: dict[_WindowKey, _WindowState] = field(default_factory=_new_window_states)
    next_root_index: int = 0


_process_auto_reload_state = WebHostAutoReloadState()


def prepare_web_host_auto_reload(
    record: WebWindowRecord,
    *,
    state: WebHostAutoReloadState | None = None,
    now_monotonic: float | None = None,
) -> None:
    """Start the initial root snapshot before the helper begins loading."""

    root = _auto_reload_root(record)
    if root is None:
        return
    active_state = _process_auto_reload_state if state is None else state
    root_state = active_state.roots.setdefault(root, WebAutoReloadRootState(root=root))
    scan_web_auto_reload_root_slice(
        root_state,
        now_monotonic=time.monotonic() if now_monotonic is None else now_monotonic,
        budget_seconds=AUTO_RELOAD_SCAN_SLICE_SECONDS,
    )


def discard_prepared_web_host_auto_reload(
    record: WebWindowRecord,
    *,
    registry: WebWindowRegistry,
    state: WebHostAutoReloadState | None = None,
) -> None:
    """Drop a failed open's unused pre-scan state without touching live roots."""

    root = _auto_reload_root(record)
    if root is None:
        return
    if any(_auto_reload_root(item) == root for item in registry.list_records()):
        return
    active_state = _process_auto_reload_state if state is None else state
    root_state = active_state.roots.pop(root, None)
    if root_state is not None:
        close_web_auto_reload_root_scan(root_state)


def ensure_web_host_auto_reload_watcher(*, state: WebHostAutoReloadState | None = None) -> None:
    """Install the shared non-persistent watcher timer when needed."""

    active_state = _process_auto_reload_state if state is None else state
    from ...backend import is_timer_registered, register_timer

    callback = active_state.timer_callback
    if active_state.timer_registered and callback is not None:
        try:
            if is_timer_registered(callback):
                return
        except RuntimeError:
            return
        active_state.timer_registered = False
        active_state.timer_callback = None

    def _tick() -> float | None:
        return _auto_reload_timer_tick(active_state)

    try:
        register_timer(_tick, first_interval=AUTO_RELOAD_SCAN_INTERVAL_SECONDS, persistent=False)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostAutoReload",
            exc,
            "failed to register local page auto-reload timer",
            throttle_key="WebHostAutoReload:register_timer",
        )
        return
    active_state.timer_registered = True
    active_state.timer_callback = _tick


def uninstall_web_host_auto_reload_watcher(*, state: WebHostAutoReloadState | None = None) -> None:
    """Unregister the watcher and close every in-progress directory scan."""

    active_state = _process_auto_reload_state if state is None else state
    callback = active_state.timer_callback
    for root_state in tuple(active_state.roots.values()):
        close_web_auto_reload_root_scan(root_state)
    active_state.roots.clear()
    active_state.windows.clear()
    active_state.next_root_index = 0
    active_state.timer_registered = False
    active_state.timer_callback = None
    if callback is None:
        return
    from ...backend import is_timer_registered, unregister_timer

    try:
        if is_timer_registered(callback):
            unregister_timer(callback)
    except RuntimeError as exc:
        ignore_exception(
            "WebHostAutoReload",
            exc,
            "failed to unregister local page auto-reload timer",
            throttle_key="WebHostAutoReload:unregister_timer",
        )


def sync_web_host_auto_reload(
    *,
    registry: WebWindowRegistry,
    runtime: WebHostAutoReloadRuntimePort,
    state: WebHostAutoReloadState,
    now_monotonic: float,
    scan_budget_seconds: float = AUTO_RELOAD_SCAN_SLICE_SECONDS,
) -> bool:
    """Run one reconciliation/scan/dispatch pass; return whether work remains."""

    records = _auto_reload_records(registry)
    if not records:
        _clear_idle_state(state)
        return False
    records_by_key = {_record_key(record): record for record in records}
    _reconcile_windows(records, state=state)
    _remove_unused_roots(state)
    _scan_due_roots(
        state,
        now_monotonic=now_monotonic,
        budget_seconds=scan_budget_seconds,
    )
    _schedule_pending_generations(records_by_key, runtime=runtime, state=state)
    _dispatch_pending_reloads(
        records_by_key,
        runtime=runtime,
        state=state,
        now_monotonic=now_monotonic,
    )
    return True


def _auto_reload_timer_tick(state: WebHostAutoReloadState) -> float | None:
    if not state.timer_registered:
        return None
    active = sync_web_host_auto_reload(
        registry=get_web_window_registry(),
        runtime=GatewayWebHostAutoReloadRuntimePort(),
        state=state,
        now_monotonic=time.monotonic(),
    )
    if not active:
        state.timer_registered = False
        state.timer_callback = None
        return None
    if any(root.scan is not None for root in state.roots.values()):
        return AUTO_RELOAD_SCAN_CONTINUE_SECONDS
    return AUTO_RELOAD_SCAN_INTERVAL_SECONDS


def _auto_reload_records(registry: WebWindowRegistry) -> tuple[WebWindowRecord, ...]:
    return tuple(
        record
        for record in registry.list_records()
        if record.auto_reload and record.session_id is not None and _auto_reload_root(record) is not None
    )


def _scan_due_roots(
    state: WebHostAutoReloadState,
    *,
    now_monotonic: float,
    budget_seconds: float,
) -> None:
    eligible = tuple(
        root_state
        for root_state in state.roots.values()
        if root_state.scan is not None or now_monotonic >= root_state.next_scan_at_monotonic
    )
    if not eligible:
        return
    start = state.next_root_index % len(eligible)
    deadline = time.perf_counter() + max(0.0, budget_seconds)
    processed = 0
    for offset in range(len(eligible)):
        root_state = eligible[(start + offset) % len(eligible)]
        scan_web_auto_reload_root_slice(
            root_state,
            now_monotonic=now_monotonic,
            budget_seconds=max(0.0, deadline - time.perf_counter()),
        )
        processed += 1
        if time.perf_counter() >= deadline:
            break
    state.next_root_index = (start + processed) % len(eligible)


def _reconcile_windows(records: tuple[WebWindowRecord, ...], *, state: WebHostAutoReloadState) -> None:
    live_keys: set[_WindowKey] = set()
    for record in records:
        root = _auto_reload_root(record)
        if root is None:
            continue
        key = _record_key(record)
        live_keys.add(key)
        root_state = state.roots.setdefault(root, WebAutoReloadRootState(root=root))
        window = state.windows.get(key)
        session_id = record.session_id
        if session_id is None:
            continue
        if window is not None and window.root == root and window.session_id == session_id:
            continue
        initial_generation = root_state.generation if root_state.applied_snapshot is not None else -1
        state.windows[key] = _WindowState(
            root=root,
            session_id=session_id,
            last_applied_generation=initial_generation,
        )
    for key in tuple(state.windows):
        if key not in live_keys:
            state.windows.pop(key, None)


def _remove_unused_roots(state: WebHostAutoReloadState) -> None:
    used_roots = {window.root for window in state.windows.values()}
    for root in tuple(state.roots):
        if root in used_roots:
            continue
        root_state = state.roots.pop(root)
        close_web_auto_reload_root_scan(root_state)


def _clear_idle_state(state: WebHostAutoReloadState) -> None:
    for root_state in tuple(state.roots.values()):
        close_web_auto_reload_root_scan(root_state)
    state.roots.clear()
    state.windows.clear()
    state.next_root_index = 0


def _schedule_pending_generations(
    records: dict[_WindowKey, WebWindowRecord],
    *,
    runtime: WebHostAutoReloadRuntimePort,
    state: WebHostAutoReloadState,
) -> None:
    for key, window in state.windows.items():
        root_state = state.roots.get(window.root)
        record = records.get(key)
        if root_state is None or root_state.applied_snapshot is None or record is None:
            continue
        if root_state.generation <= window.last_applied_generation:
            continue
        if window.pending_generation == root_state.generation:
            continue
        session = None if record.session_id is None else runtime.get_session(record.session_id)
        window.pending_generation = root_state.generation
        window.pending_document_id = None if session is None or session.loading else session.document_id
        window.next_retry_at_monotonic = 0.0
        window.retry_count = 0


def _dispatch_pending_reloads(
    records: dict[_WindowKey, WebWindowRecord],
    *,
    runtime: WebHostAutoReloadRuntimePort,
    state: WebHostAutoReloadState,
    now_monotonic: float,
) -> None:
    for key, window in state.windows.items():
        pending_generation = window.pending_generation
        record = records.get(key)
        if pending_generation is None or record is None or now_monotonic < window.next_retry_at_monotonic:
            continue
        session = None if record.session_id is None else runtime.get_session(record.session_id)
        if not _session_can_auto_reload(session, root=window.root):
            continue
        if session is None:
            continue
        if window.pending_document_id is not None and session.document_id != window.pending_document_id:
            _confirm_window_generation(window, pending_generation)
            continue
        if not _entry_allows_reload(record):
            continue
        try:
            result = runtime.reload_ignore_cache(plugin_id=record.plugin_id, window_key=record.window_key)
        except (RuntimeError, WebSessionError) as exc:
            _retry_window_reload(window, now_monotonic=now_monotonic)
            ignore_exception(
                "WebHostAutoReload",
                exc,
                "failed to reload changed local page",
                throttle_key=f"WebHostAutoReload:reload:{record.plugin_id}:{record.window_key}",
            )
            continue
        if result.session_id != session.session_id or not result.loading:
            _retry_window_reload(window, now_monotonic=now_monotonic)
            error_code = (
                WebSessionErrorCode.BROWSER_SESSION_MISMATCH
                if result.session_id != session.session_id
                else WebSessionErrorCode.INVALID_SESSION_REQUEST
            )
            ignore_exception(
                "WebHostAutoReload",
                WebSessionError(
                    error_code,
                    "The helper did not accept the cache-bypassing reload for the target session.",
                ),
                "failed to reload changed local page",
                throttle_key=f"WebHostAutoReload:reload:{record.plugin_id}:{record.window_key}",
            )
            continue
        _confirm_window_generation(window, pending_generation)


def _session_can_auto_reload(session: WebSessionInfo | None, *, root: Path) -> bool:
    return bool(
        session is not None
        and session.status == WebSessionStatus.RUNNING
        and not session.loading
        and not session.hidden
        and _session_current_url_is_local(session)
        and _url_is_under_root(session.current_url, root=root)
    )


def _session_current_url_is_local(session: WebSessionInfo) -> bool:
    """Return whether the session is still on its initial local document.

    The current URL must match the initial local source (same scheme, host, and
    path) so a page that navigated away is never auto-reloaded as if it were the
    local entry.
    """

    source_key = local_file_document_key(session.source.value)
    current_key = local_file_document_key(session.current_url)
    return source_key is not None and source_key == current_key


def _url_is_under_root(url: str | None, *, root: Path) -> bool:
    if not url:
        return False
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme == "file":
        if parts.netloc not in {"", "localhost"}:
            return False
        try:
            current = Path(url2pathname(parts.path)).resolve(strict=False)
            current.relative_to(root)
        except (OSError, ValueError):
            return False
        return True
    if scheme == WEB_LOCAL_PAGE_SCHEME:
        try:
            host = parts.hostname
        except ValueError:
            return False
        if not is_local_origin_host((host or "").lower()):
            return False
        try:
            relative = unquote(parts.path).lstrip("/")
            current = (root / relative).resolve(strict=False)
            current.relative_to(root)
        except (OSError, ValueError):
            return False
        return True
    return False


def _entry_allows_reload(record: WebWindowRecord) -> bool:
    entry = record.local_entry
    if entry is None:
        return False
    try:
        hints = read_web_window_hints_strict(entry)
    except (OSError, WebWindowHTMLMetaError) as exc:
        ignore_exception(
            "WebHostAutoReload",
            exc,
            "changed local page entry is unavailable or has invalid window metadata",
            throttle_key=f"WebHostAutoReload:entry:{record.plugin_id}:{record.window_key}",
        )
        return False
    if record.html_transparent_controls_surface and bool(hints.transparent) != bool(record.html_transparent_at_open):
        ignore_exception(
            "WebHostAutoReload",
            WebSessionError(
                WebSessionErrorCode.INVALID_HTML_META,
                "The local page transparency declaration changed; close and reopen the Web window to rebuild its surface.",
            ),
            "local page auto-reload paused because window transparency changed",
            throttle_key=f"WebHostAutoReload:transparent:{record.plugin_id}:{record.window_key}",
        )
        return False
    return True


def _retry_window_reload(window: _WindowState, *, now_monotonic: float) -> None:
    index = min(window.retry_count, len(AUTO_RELOAD_RETRY_DELAYS_SECONDS) - 1)
    window.retry_count += 1
    window.next_retry_at_monotonic = now_monotonic + AUTO_RELOAD_RETRY_DELAYS_SECONDS[index]


def _confirm_window_generation(window: _WindowState, generation: int) -> None:
    window.last_applied_generation = generation
    window.pending_generation = None
    window.pending_document_id = None
    window.next_retry_at_monotonic = 0.0
    window.retry_count = 0


def _auto_reload_root(record: WebWindowRecord) -> Path | None:
    root = record.source_plan.local_root
    entry = record.local_entry
    if not record.auto_reload or root is None or entry is None:
        return None
    try:
        normalized = root.expanduser().resolve(strict=False)
        entry.resolve(strict=False).relative_to(normalized)
    except (OSError, ValueError):
        return None
    return normalized


def _record_key(record: WebWindowRecord) -> _WindowKey:
    return (record.plugin_id, record.client_key, record.window_key)


__all__ = [
    "AUTO_RELOAD_SCAN_INTERVAL_SECONDS",
    "AUTO_RELOAD_SCAN_SLICE_SECONDS",
    "AUTO_RELOAD_SETTLE_SECONDS",
    "GatewayWebHostAutoReloadRuntimePort",
    "WebHostAutoReloadRuntimePort",
    "WebHostAutoReloadState",
    "discard_prepared_web_host_auto_reload",
    "ensure_web_host_auto_reload_watcher",
    "prepare_web_host_auto_reload",
    "sync_web_host_auto_reload",
    "uninstall_web_host_auto_reload_watcher",
]
