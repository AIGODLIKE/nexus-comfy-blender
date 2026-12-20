"""Web-owned exception reporter installed behind the unified error seam.

``contracts.errors`` exposes an injectable reporter slot; this module is the
implementation each registered framework copy installs into it. Without it the
seam falls back to ``stderr``, which Blender does not surface to the user.

The reporter aggregates structured reports into a small, thread-safe, bounded
store keyed by throttle key, so a failure that recurs every frame coalesces into
one counted record instead of flooding any sink. The examples N-panel reads the
latest user-facing record to show it to the user.

Web-owned and intentionally Blender-free (no ``bpy``): it only mutates an
in-memory store and never blocks, so it is safe to call from any thread on the
hot draw path. It must not route to Core.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from .contracts.errors import report_exception, set_exception_reporter

# Bound the store so an unexpected high-cardinality throttle key (one embedding
# volatile data) cannot grow it without limit; stable call-site keys stay well
# under this.
_STORE_CAPACITY = 128
# Severity used by ``ignore_exception``; these are counted but kept out of the
# user-facing surface so routine, safe-to-ignore noise never masquerades as a
# real error in the panel.
_IGNORABLE_SEVERITY = "ignorable"


@dataclass(frozen=True, slots=True)
class WebErrorRecord:
    """One coalesced exception report retained for the user-facing surface."""

    category: str
    severity: str
    message: str
    count: int
    seq: int


class _WebExceptionReporter:
    """Thread-safe, bounded, aggregating exception sink.

    Aggregation by key is the throttle: repeats of the same call site collapse
    into one record with a bumped ``count`` instead of N records, which is what
    keeps the hot draw path cheap and the panel readable.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: dict[str, WebErrorRecord] = {}
        self._seq = 0

    def __call__(
        self,
        category: str,
        exc: BaseException,
        message: str,
        *,
        severity: str,
        capture_stack: bool | None,
        throttle_key: str | None,
        widget: object | None,
    ) -> None:
        # capture_stack/widget satisfy the reporter contract; the panel surface
        # needs only the coalesced category/message/severity, so a deep stack and
        # a widget handle are deliberately not retained here.
        del capture_stack, widget
        key = throttle_key or f"{category}:{type(exc).__name__}"
        with self._lock:
            self._seq += 1
            previous = self._records.get(key)
            count = 1 if previous is None else previous.count + 1
            self._records[key] = WebErrorRecord(
                category=category,
                severity=severity,
                message=message,
                count=count,
                seq=self._seq,
            )
            if previous is None and len(self._records) > _STORE_CAPACITY:
                oldest_key = min(self._records, key=lambda item: self._records[item].seq)
                del self._records[oldest_key]

    def latest_user_facing(self) -> WebErrorRecord | None:
        with self._lock:
            candidates = [record for record in self._records.values() if record.severity != _IGNORABLE_SEVERITY]
            if not candidates:
                return None
            return max(candidates, key=lambda record: record.seq)


_active_reporter: _WebExceptionReporter | None = None
_install_lock = threading.Lock()


def ensure_web_exception_reporter() -> bool:
    """Install the Web-owned reporter once; return whether this call installed it."""

    global _active_reporter
    with _install_lock:
        if _active_reporter is not None:
            return False
        reporter = _WebExceptionReporter()
        set_exception_reporter(reporter)
        _active_reporter = reporter
        return True


def install_web_exception_reporter() -> None:
    """Install the Web-owned reporter behind the unified error seam."""

    global _active_reporter
    with _install_lock:
        reporter = _WebExceptionReporter()
        set_exception_reporter(reporter)
        _active_reporter = reporter


def uninstall_web_exception_reporter() -> None:
    """Remove the Web-owned reporter and restore the stderr fallback path."""

    global _active_reporter
    with _install_lock:
        set_exception_reporter(None)
        _active_reporter = None


def report_web_registration_cleanup_error(exc: RuntimeError, *, action: str) -> None:
    """Report a root registration residue while the reporter is still owned."""

    report_exception(
        "ExtensionRegistration",
        exc,
        f"Nexus Web extension {action} remains incomplete.",
        throttle_key=f"ExtensionRegistration:{action.replace(' ', '_')}",
    )


def latest_user_facing_error() -> str | None:
    """Return a compact summary of the most recent user-facing Web error.

    ``None`` when no reporter is installed or no user-facing error has occurred.
    Safe to call from panel draw code; it only reads the in-memory store.
    """

    reporter = _active_reporter
    if reporter is None:
        return None
    record = reporter.latest_user_facing()
    if record is None:
        return None
    suffix = f" (×{record.count})" if record.count > 1 else ""
    return f"[{record.category}] {record.message}{suffix}"


__all__ = [
    "WebErrorRecord",
    "ensure_web_exception_reporter",
    "install_web_exception_reporter",
    "latest_user_facing_error",
    "report_web_registration_cleanup_error",
    "uninstall_web_exception_reporter",
]
