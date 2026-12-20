"""One cooperating coordinator owns a public runtime transaction."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from .file_lock import SystemFileLock
from .install_model import PublicRuntimeInstallError
from .public_runtime import PublicRuntimePackageLayout, validate_runtime_install_tree_path


def runtime_transaction_lock(layout: PublicRuntimePackageLayout) -> SystemFileLock:
    """Return the stable owner lock; it must never be removed or replaced."""
    path = layout.root / "transaction.lock"
    validate_runtime_install_tree_path(path, root=layout.root)
    return SystemFileLock(path, write_diagnostics=False)


@contextmanager
def own_runtime_transaction(layout: PublicRuntimePackageLayout) -> Iterator[None]:
    lock = runtime_transaction_lock(layout)
    if not lock.acquire(blocking=False):
        raise PublicRuntimeInstallError("Another coordinator owns this installation", reason="in_use")
    try:
        yield
    finally:
        lock.release()
