# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Public extension-lifecycle entries for add-ons embedding Nexus UI Web."""

from __future__ import annotations


def register_provider() -> None:
    """Register this embedded Nexus Web copy as a provider candidate.

    Call once from the host add-on ``register()``: the copy joins the
    cold-start provider election, and a short stability window runs before the
    winner starts serving. Binding before the election settles raises a
    retryable public error. Idempotent and safe to call repeatedly.
    """

    from .error_reporter import ensure_web_exception_reporter, uninstall_web_exception_reporter

    reporter_installed = ensure_web_exception_reporter()
    try:
        from .provider import defer_until_converged, has_registration_residual, register_deferred
    except ImportError:
        if reporter_installed:
            uninstall_web_exception_reporter()
        raise
    try:
        register_deferred()
        defer_until_converged(lambda: None)
    except RuntimeError:
        if reporter_installed and not has_registration_residual():
            uninstall_web_exception_reporter()
        raise


def unregister_provider() -> None:
    """Withdraw this copy provider candidate from the host add-on ``unregister()``.

    Refuses while this copy is the active provider still serving foreign
    clients; the existing handover flow then keeps ownership until they
    release it.
    """

    from .error_reporter import uninstall_web_exception_reporter
    from .provider import cancel_deferred_start, unregister

    cancel_deferred_start()
    unregister()
    uninstall_web_exception_reporter()


__all__ = [
    "register_provider",
    "unregister_provider",
]
