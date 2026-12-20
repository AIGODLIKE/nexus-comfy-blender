"""Import policy checks for Resource IO.

``ImportPolicy`` is a normalized view of one window's declared import limits,
independent of which declaration type produced it, so drag, paste, pick, and
directory import all evaluate against the same rules. Per-item size and type
checks stay inline at the call site to preserve the original evaluation order
(size before type) and type narrowing; the batch check lives here because it is
purely a function of counts and totals.
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import ResourceIORejectionCode


@dataclass(frozen=True, slots=True)
class ImportPolicy:
    """Normalized per-window import limits.

    ``accept`` is the allowed mime whitelist, or ``None`` to accept any type --
    zero-declaration import does not restrict by file type.
    """

    accept: frozenset[str] | None
    max_files: int
    max_file_bytes: int
    max_batch_bytes: int


def batch_rejection_code(
    *,
    file_count: int,
    batch_bytes: int,
    policy: ImportPolicy,
) -> ResourceIORejectionCode | None:
    """Return a whole-batch rejection code, or ``None`` when the batch is ok."""

    if file_count > policy.max_files:
        return ResourceIORejectionCode.TOO_MANY_FILES
    if batch_bytes > policy.max_batch_bytes:
        return ResourceIORejectionCode.BATCH_TOO_LARGE
    return None


__all__ = [
    "ImportPolicy",
    "batch_rejection_code",
]
