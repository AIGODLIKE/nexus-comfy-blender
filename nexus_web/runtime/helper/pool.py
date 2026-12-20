"""Process-level Nexus UI Web helper ownership."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from typing import TypeGuard

from ...contracts.availability import WebHelperProcessInfo
from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state
from .lifecycle import HelperLifecycle
from .registry import HelperRegistry

_POOL_NAMESPACE = shared_namespace("runtime")
_POOL_NAME = "helper_pool"


def _process_token() -> str:
    return f"process_{os.getpid()}_{uuid.uuid4().hex}"


@dataclass(slots=True)
class WebHelperPool:
    """Own helper processes for one active provider generation.

    The pool is held in an owner-tagged slot, so it can outlive a WebRuntime
    facade during a file switch without crossing a provider generation.
    """

    process_id: int
    process_token: str
    primary_lifecycle: HelperLifecycle
    last_reuse_reason: str = "not_started"

    @classmethod
    def create(cls, *, runtime_id: str) -> WebHelperPool:
        process_id = os.getpid()
        return cls(
            process_id=process_id,
            process_token=_process_token(),
            primary_lifecycle=HelperLifecycle(runtime_id=runtime_id),
        )

    def begin_runtime(self, runtime_id: str) -> HelperRegistry:
        """Create the helper registry for the process-singleton WebRuntime."""

        return HelperRegistry.create(
            runtime_id=runtime_id,
            process_token=self.process_token,
            primary_lifecycle=self.primary_lifecycle,
        )

    def helper_status(self) -> WebHelperProcessInfo:
        """Return current process-level helper status."""

        return self.primary_lifecycle.describe()

    def stop_all(self) -> WebHelperProcessInfo:
        """Stop every helper owned by this pool."""

        self.last_reuse_reason = "manual_stop"
        return self.primary_lifecycle.stop()


_process_helper_pool: WebHelperPool | None = None


def _is_helper_pool(value: object) -> TypeGuard[WebHelperPool]:
    return (
        hasattr(value, "process_id")
        and hasattr(value, "process_token")
        and hasattr(value, "primary_lifecycle")
        and callable(getattr(value, "begin_runtime", None))
        and callable(getattr(value, "helper_status", None))
        and callable(getattr(value, "stop_all", None))
    )


def _module_pool(*, runtime_id: str) -> WebHelperPool:
    global _process_helper_pool
    if _process_helper_pool is None or _process_helper_pool.process_id != os.getpid():
        _process_helper_pool = WebHelperPool.create(runtime_id=runtime_id)
    return _process_helper_pool


def get_process_helper_pool(*, runtime_id: str) -> WebHelperPool:
    """Return the active provider generation's helper pool."""

    global _process_helper_pool
    raw = get_or_create_owned_state(
        namespace=_POOL_NAMESPACE,
        name=_POOL_NAME,
        state_kind="runtime.helper.pool",
        state_abi=1,
        factory=lambda: WebHelperPool.create(runtime_id=runtime_id),
    )
    if not _is_helper_pool(raw):
        raise RuntimeError("Nexus UI Web helper pool shared slot is invalid.")
    pool = raw
    # the shared slot survives a fork but the PID won't match the child --
    # fall back to a fresh module-local pool so forked workers don't share
    # the parent's helper process and lifetime.
    if pool.process_id != os.getpid():
        return _module_pool(runtime_id=runtime_id)
    _process_helper_pool = pool
    return pool


__all__ = ["WebHelperPool", "get_process_helper_pool"]
