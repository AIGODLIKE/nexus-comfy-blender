"""Availability probes for the optional Web implementation."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Protocol, cast

from .contracts.availability import (
    WebHelperProcessInfo,
    WebHelperStatus,
    WebRuntimeAvailability,
    WebRuntimeAvailabilityStatus,
    WebRuntimeBlocker,
    WebRuntimeBlockerCode,
    WebRuntimeDiagnostic,
    WebRuntimePackageInfo,
    WebRuntimeProgress,
)
from .contracts.errors import WebRuntimeUnavailableError


class _ExistingWebRuntime(Protocol):
    def probe_availability(self, *, web_root: Path | None = None) -> WebRuntimeAvailability: ...

    def invalidate_availability_cache(self) -> None: ...


class _RuntimeManagerModule(Protocol):
    def get_existing_web_runtime(self) -> _ExistingWebRuntime | None: ...


def _web_root() -> Path:
    return Path(__file__).resolve().parent


def _runtime_manager_if_loaded() -> _RuntimeManagerModule | None:
    module = sys.modules.get(f"{__package__}.runtime.manager")
    if module is None:
        return None
    return cast(_RuntimeManagerModule, module)


def _probe_local_web_runtime_availability() -> WebRuntimeAvailability:
    """Probe only this provider copy without consulting provider routing."""

    manager = _runtime_manager_if_loaded()
    if manager is not None:
        try:
            runtime = manager.get_existing_web_runtime()
            if runtime is not None:
                return runtime.probe_availability(web_root=_web_root())
        except RuntimeError as exc:
            from .runtime.availability.checks.full import web_runtime_unavailable_availability

            return web_runtime_unavailable_availability(exc)
    return _probe_lightweight_web_runtime_availability()


def _probe_lightweight_web_runtime_availability() -> WebRuntimeAvailability:
    """Read static package facts without consulting owner-bound runtime state."""

    from .runtime.availability.checks.lightweight import probe_lightweight_availability

    return probe_lightweight_availability(_web_root())


def probe_web_runtime_availability() -> WebRuntimeAvailability:
    """Return the active provider's neutral availability projection."""

    from . import provider

    try:
        has_control_plane = provider.registry_has_control_plane()
    except RuntimeError as exc:
        return _unavailable_availability(exc)
    if not has_control_plane:
        return _probe_lightweight_web_runtime_availability()
    try:
        result = provider.require_current_provider().call("availability_probe")
    except RuntimeError as exc:
        return _unavailable_availability(exc)
    if not isinstance(result, WebRuntimeAvailability):
        return _unavailable_availability(RuntimeError("Active provider availability payload is invalid."))
    return result


def refresh_local_web_runtime_availability() -> WebRuntimeAvailability:
    """Invalidate only this provider copy's availability cache."""

    manager = _runtime_manager_if_loaded()
    if manager is not None:
        try:
            runtime = manager.get_existing_web_runtime()
            if runtime is not None:
                runtime.invalidate_availability_cache()
        except RuntimeError:
            # The normal probe converts an invalid cross-copy runtime slot into
            # an availability result. Retry detection must keep that same
            # panel-safe behavior instead of leaking the exception to Blender.
            return _probe_local_web_runtime_availability()
    return _probe_local_web_runtime_availability()


def refresh_web_runtime_availability() -> WebRuntimeAvailability:
    """Refresh only the committed active provider's availability."""

    from . import provider

    try:
        has_control_plane = provider.registry_has_control_plane()
    except RuntimeError as exc:
        return _unavailable_availability(exc)
    if not has_control_plane:
        return _probe_lightweight_web_runtime_availability()
    try:
        result = provider.require_current_provider().call("availability_refresh")
    except RuntimeError as exc:
        return _unavailable_availability(exc)
    if not isinstance(result, WebRuntimeAvailability):
        return _unavailable_availability(RuntimeError("Active provider availability payload is invalid."))
    return result


def _unavailable_availability(error: RuntimeError) -> WebRuntimeAvailability:
    from .runtime.availability.checks.full import web_runtime_unavailable_availability

    return web_runtime_unavailable_availability(error)


def require_web_runtime_available() -> None:
    """Raise a clear optional-capability error when Web is unavailable."""

    availability = probe_web_runtime_availability()
    if not availability.available:
        raise WebRuntimeUnavailableError(availability.reason)


__all__ = [
    "WebHelperProcessInfo",
    "WebHelperStatus",
    "WebRuntimeAvailability",
    "WebRuntimeAvailabilityStatus",
    "WebRuntimeBlocker",
    "WebRuntimeBlockerCode",
    "WebRuntimeDiagnostic",
    "WebRuntimePackageInfo",
    "WebRuntimeProgress",
    "probe_web_runtime_availability",
    "refresh_web_runtime_availability",
    "require_web_runtime_available",
]
