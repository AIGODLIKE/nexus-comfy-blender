"""Helper lease registry for Web sessions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Literal

from ...cef.args import HelperSurfaceLaunch
from ...contracts.availability import (
    TERMINAL_HELPER_STATUSES,
    WebHelperProcessInfo,
    WebHelperStatus,
    WebRuntimePackageInfo,
)
from ...contracts.session import WebSessionInfo
from ...contracts.thread_affinity import assert_main_thread
from ...identity.paths import WebDataScope
from .lifecycle import HelperLifecycle
from .page_faults import PageFault
from .ports import HelperVisibleSessionPort


def _new_session_id_set() -> set[str]:
    return set()


def _new_lease_dict() -> dict[HelperLeaseKey, HelperLease]:
    return {}


def _new_session_lease_dict() -> dict[str, HelperLeaseKey]:
    return {}


def _new_pending_close_dict() -> dict[str, PendingHelperSurfaceClose]:
    return {}


@dataclass(frozen=True, slots=True)
class HelperLeaseKey:
    """Stable helper identity; browser state stays surface-scoped."""

    runtime_id: str
    helper_key: str


@dataclass(slots=True)
class HelperLease:
    """One helper process lease and the sessions currently bound to it."""

    session_ids: set[str]
    lifecycle: HelperLifecycle
    data_scope: WebDataScope
    status: WebHelperProcessInfo


@dataclass(frozen=True, slots=True)
class HelperSessionFailure:
    """A helper failure routed back to one bound session."""

    session_id: str
    message: str


@dataclass(frozen=True, slots=True)
class HelperSessionCloseResult:
    """Result of closing one helper surface from a lease."""

    close_status: Literal["complete", "pending", "terminal"]


@dataclass(frozen=True, slots=True)
class PendingHelperSurfaceClose:
    """One surface retained until OnBeforeClose or helper death is observed."""

    lifecycle: HelperLifecycle
    surface_id: str


@dataclass(slots=True)
class HelperRegistry:
    """Own helper leases and route surface operations by session id."""

    runtime_id: str
    process_token: str | None
    primary_lifecycle: HelperLifecycle
    lifecycle_factory: Callable[[], HelperLifecycle]
    leases: dict[HelperLeaseKey, HelperLease] = field(default_factory=_new_lease_dict)
    session_leases: dict[str, HelperLeaseKey] = field(default_factory=_new_session_lease_dict)
    pending_closes: dict[str, PendingHelperSurfaceClose] = field(default_factory=_new_pending_close_dict)
    stopping_leases: dict[HelperLeaseKey, HelperLease] = field(default_factory=_new_lease_dict)
    primary_lease_key: HelperLeaseKey | None = None

    @classmethod
    def create(
        cls,
        *,
        runtime_id: str,
        process_token: str | None = None,
        primary_lifecycle: HelperLifecycle,
    ) -> HelperRegistry:
        """Create a registry that reuses the existing primary lifecycle first."""

        return cls(
            runtime_id=runtime_id,
            process_token=process_token,
            primary_lifecycle=primary_lifecycle,
            lifecycle_factory=lambda: HelperLifecycle(runtime_id=runtime_id, policy=primary_lifecycle.policy),
        )

    def helper_status(self) -> WebHelperProcessInfo:
        """Return the most relevant helper status for legacy diagnostics."""

        assert_main_thread("HelperRegistry", "helper_status")
        shared_key = HelperLeaseKey(runtime_id=self.runtime_id, helper_key="shared")
        shared_lease = self.leases.get(shared_key)
        if shared_lease is not None:
            shared_lease.status = shared_lease.lifecycle.describe()
            return shared_lease.status
        if self.primary_lease_key is not None:
            primary_lease = self.leases.get(self.primary_lease_key)
            if primary_lease is not None:
                primary_lease.status = primary_lease.lifecycle.describe()
                return primary_lease.status
        return self.primary_lifecycle.describe()

    def start_shared_helper(self, package: WebRuntimePackageInfo) -> WebHelperProcessInfo:
        """Start or reuse the diagnostic shared helper."""

        assert_main_thread("HelperRegistry", "start_shared_helper")
        data_scope = WebDataScope(
            runtime_id=self.runtime_id,
            helper_key="shared",
            browser_state_key="runtime/default",
            process_token=self.process_token,
        )
        lease = self._lease_for_scope(data_scope)
        lease.status = lease.lifecycle.ensure_running(package, data_scope=data_scope)
        return lease.status

    def ensure_for_session(
        self,
        session: WebSessionInfo,
        package: WebRuntimePackageInfo,
        *,
        surface: HelperSurfaceLaunch,
    ) -> WebHelperProcessInfo:
        """Create or reuse the helper for a session and request its browser surface."""

        assert_main_thread("HelperRegistry", "ensure_for_session")
        data_scope = WebDataScope(
            runtime_id=self.runtime_id,
            helper_key=session.helper_key,
            browser_state_key=session.browser_state_key,
            process_token=self.process_token,
        )
        lease = self._lease_for_scope(data_scope)
        helper = lease.lifecycle.ensure_running(package, data_scope=data_scope)
        lease.status = helper
        if helper.status != WebHelperStatus.RUNNING:
            self._drop_empty_failed_lease(lease)
            return helper

        helper = lease.lifecycle.add_surface(
            surface=surface,
            browser_state_key=session.browser_state_key,
        )
        lease.status = helper
        if helper.status != WebHelperStatus.RUNNING:
            self._drop_empty_failed_lease(lease)
            return helper
        if not lease.lifecycle.has_surface(session.surface_id):
            helper = replace(
                helper,
                status=WebHelperStatus.START_FAILED,
                message=lease.status.message,
            )
            if not lease.session_ids:
                self._drop_empty_failed_lease(lease)
            return helper
        lease.session_ids.add(session.session_id)
        self.session_leases[session.session_id] = HelperLeaseKey(
            runtime_id=self.runtime_id,
            helper_key=session.helper_key,
        )
        return helper

    def helper_for_session(self, session_id: str) -> HelperVisibleSessionPort | None:
        """Return the lifecycle bound to a session, if still leased."""

        key = self.session_leases.get(session_id)
        if key is None:
            return None
        lease = self.leases.get(key)
        if lease is None:
            return None
        return lease.lifecycle

    def sync(self) -> tuple[HelperSessionFailure, ...]:
        """Poll helpers and reap asynchronous OnBeforeClose acknowledgements."""

        assert_main_thread("HelperRegistry", "sync")
        failures: list[HelperSessionFailure] = []
        for key, lease in tuple(self.leases.items()):
            lease.status = lease.lifecycle.describe()
            if lease.status.status in TERMINAL_HELPER_STATUSES and lease.status.pid is None:
                failures.extend(self._fail_lease(key, lease, message=lease.status.message, stop=False))
        return tuple(failures)

    def read_page_faults(self) -> tuple[PageFault, ...]:
        return tuple(
            fault
            for lease in (*self.leases.values(), *self.stopping_leases.values())
            for fault in lease.lifecycle.read_page_faults()
        )

    def acknowledge_page_fault(self, fault: PageFault) -> None:
        for lease in (*self.leases.values(), *self.stopping_leases.values()):
            lease.lifecycle.acknowledge_page_fault(fault)

    def close_session(self, session_id: str, *, surface_id: str) -> HelperSessionCloseResult:
        """Begin one surface close and report its current asynchronous fact."""

        assert_main_thread("HelperRegistry", "close_session")
        existing = self.pending_closes.get(session_id)
        if existing is not None:
            existing_status: Literal["pending", "terminal"] = (
                "terminal" if existing.lifecycle.surface_close_exhausted(existing.surface_id) else "pending"
            )
            return HelperSessionCloseResult(close_status=existing_status)
        key = self.session_leases.pop(session_id, None)
        if key is None:
            return HelperSessionCloseResult(close_status="complete")
        lease = self.leases.get(key)
        if lease is None:
            return HelperSessionCloseResult(close_status="complete")
        helper = lease.lifecycle.remove_surface(surface_id)
        lease.status = helper
        lease.session_ids.discard(session_id)
        close_status: Literal["complete", "pending", "terminal"] = "complete"
        if lease.lifecycle.has_surface(surface_id):
            close_status = "pending"
            self.pending_closes[session_id] = PendingHelperSurfaceClose(
                lifecycle=lease.lifecycle,
                surface_id=surface_id,
            )
        return HelperSessionCloseResult(close_status=close_status)

    def poll_session_close(self, session_id: str) -> Literal["complete", "pending", "terminal"]:
        """Return an exact asynchronous close fact without a synchronous status request."""

        pending = self.pending_closes.get(session_id)
        if pending is None:
            return "complete"
        helper = pending.lifecycle.describe()
        if helper.status in TERMINAL_HELPER_STATUSES and helper.pid is None:
            self.pending_closes.pop(session_id, None)
            return "complete"
        if not pending.lifecycle.has_surface(pending.surface_id):
            self.pending_closes.pop(session_id, None)
            return "complete"
        if pending.lifecycle.surface_close_exhausted(pending.surface_id):
            return "terminal"
        return "pending"

    def begin_stop_idle_helpers(self) -> int:
        """Begin non-blocking shutdown of helper leases that no longer own sessions."""

        assert_main_thread("HelperRegistry", "begin_stop_idle_helpers")
        begun = 0
        for key, lease in tuple(self.leases.items()):
            if lease.session_ids:
                continue
            if lease.lifecycle.has_pending_surfaces():
                continue
            lease.status = lease.lifecycle.begin_stop()
            self.stopping_leases[key] = lease
            self._remove_lease(key)
            begun += 1
        return begun

    def poll_stopping_helpers(self) -> int:
        """Finalize non-blocking helper stops; return how many are still in flight."""

        for key, lease in tuple(self.stopping_leases.items()):
            if lease.lifecycle.poll_stop():
                self.stopping_leases.pop(key, None)
        return len(self.stopping_leases)

    def has_stopping_helpers(self) -> bool:
        return bool(self.stopping_leases) or any(
            lease.status.status == WebHelperStatus.STOPPING for lease in self.leases.values()
        )

    def stop_all(self) -> WebHelperProcessInfo:
        """Force-stop every helper lease and clear session bindings."""

        assert_main_thread("HelperRegistry", "stop_all")
        stopped_primary: WebHelperProcessInfo | None = None
        # multiple leases can share the same lifecycle object (e.g. the primary
        # lifecycle reused for the first session); track by id() to avoid
        # calling stop() twice on the same subprocess.
        seen_lifecycle_ids: set[int] = set()
        for lease in tuple(self.leases.values()):
            lifecycle_id = id(lease.lifecycle)
            if lifecycle_id in seen_lifecycle_ids:
                continue
            seen_lifecycle_ids.add(lifecycle_id)
            stopped = lease.lifecycle.stop()
            if lease.lifecycle is self.primary_lifecycle:
                stopped_primary = stopped
        if id(self.primary_lifecycle) not in seen_lifecycle_ids:
            stopped_primary = self.primary_lifecycle.stop()
        for lease in tuple(self.stopping_leases.values()):
            lifecycle_id = id(lease.lifecycle)
            if lifecycle_id in seen_lifecycle_ids:
                continue
            seen_lifecycle_ids.add(lifecycle_id)
            stopped = lease.lifecycle.stop()
            if lease.lifecycle is self.primary_lifecycle:
                stopped_primary = stopped
        self.stopping_leases.clear()
        self.leases.clear()
        self.session_leases.clear()
        self.pending_closes.clear()
        self.primary_lease_key = None
        if stopped_primary is not None:
            return stopped_primary
        return self.primary_lifecycle.describe()

    def _lease_for_scope(self, data_scope: WebDataScope) -> HelperLease:
        key = HelperLeaseKey(runtime_id=self.runtime_id, helper_key=data_scope.helper_key)
        existing = self.leases.get(key)
        if existing is not None:
            return existing
        lifecycle = self._next_lifecycle_for_key(key)
        lease = HelperLease(
            session_ids=_new_session_id_set(),
            lifecycle=lifecycle,
            data_scope=data_scope,
            status=lifecycle.describe(),
        )
        self.leases[key] = lease
        return lease

    def _next_lifecycle_for_key(self, key: HelperLeaseKey) -> HelperLifecycle:
        if self.primary_lease_key is None:
            self.primary_lease_key = key
            return self.primary_lifecycle
        return self.lifecycle_factory()

    def _drop_empty_failed_lease(self, lease: HelperLease) -> None:
        if lease.session_ids:
            return
        for key, candidate in tuple(self.leases.items()):
            if candidate is lease:
                lease.status = lease.lifecycle.stop()
                self._remove_lease(key)
                return

    def _fail_lease(
        self,
        key: HelperLeaseKey,
        lease: HelperLease,
        *,
        message: str,
        stop: bool,
    ) -> tuple[HelperSessionFailure, ...]:
        if stop:
            lease.status = lease.lifecycle.stop()
        failures = tuple(
            HelperSessionFailure(session_id=session_id, message=message) for session_id in lease.session_ids
        )
        for session_id in tuple(lease.session_ids):
            self.session_leases.pop(session_id, None)
        lease.session_ids.clear()
        self._remove_lease(key)
        return failures

    def _remove_lease(self, key: HelperLeaseKey) -> None:
        self.leases.pop(key, None)
        if self.primary_lease_key == key:
            self.primary_lease_key = None


__all__ = [
    "HelperLease",
    "HelperLeaseKey",
    "HelperRegistry",
    "HelperSessionCloseResult",
    "HelperSessionFailure",
    "PendingHelperSurfaceClose",
]
