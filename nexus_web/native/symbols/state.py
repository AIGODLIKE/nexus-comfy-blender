"""Process-local state for Windows Blender symbol resolution."""

from __future__ import annotations

import threading

from .models import SymbolResolutionResult, _CachedIdentity, _ResolverInput

_state_lock = threading.RLock()
_identity_cache: _CachedIdentity | None = None
_ready_results: dict[str, SymbolResolutionResult] = {}
_failure_results: dict[str, SymbolResolutionResult] = {}
_active_tasks: dict[str, threading.Thread] = {}

_selected_inputs: dict[str, _ResolverInput] = {}
_request_serial = 0
