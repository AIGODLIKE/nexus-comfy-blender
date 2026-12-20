"""High-level Windows Blender symbol resolver orchestration."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from ...contracts.errors import WebSessionErrorCode
from . import state
from .cache import _cache_config, _cache_path, _failure_key, _ready_key
from .extractor import _extract_and_cache
from .fsutil import _absolute_path, _tool_root, _windows_extended_path
from .identity import _read_identity_for_process, default_blender_exe_path
from .models import (
    _AUTO_EXTRACT_TIMEOUT_SECONDS,
    _EXTRACTOR_NAME,
    _MANUAL_EXTRACT_TIMEOUT_SECONDS,
    BlenderSymbolResolverError,
    BlenderSymbolsConfig,
    SymbolResolutionDiagnostic,
    SymbolResolutionResult,
    SymbolResolutionStatus,
    SymbolResolverErrorCode,
    _ResolverInput,
)
from .payload import PeRsdsIdentity
from .pdb_dirs import _configured_pdb_dirs, _early_failure_pdb_dirs, _select_pdb_dir, selected_pdb_dir


@dataclass(frozen=True, slots=True)
class _SymbolProbeInputs:
    identity: PeRsdsIdentity
    blender_exe: Path
    searched_pdb_dirs: tuple[Path, ...]


def windows_blender_symbols_required(backend_type: str | None) -> bool:
    """Return whether the active GPU backend needs Blender PDB symbols.

    Blender PDB symbols exist solely to drive the Vulkan native bridge. The
    OpenGL path draws with raw GL and needs none, so symbol resolution is not
    applicable there. A None backend (GPU module not yet queryable) is treated as
    requiring symbols, matching the Vulkan-default load gate. This is the single
    definition of "are Windows Blender symbols needed"; both the resolver probe
    and the bridge loader route their decision through it.
    """

    return backend_type != "OPENGL"


def _stringify_paths(paths: tuple[Path, ...]) -> tuple[str, ...]:
    return tuple(str(path) for path in paths)


def _symbol_identity_text(result: SymbolResolutionResult) -> str | None:
    if result.pdb_guid is None or result.pdb_age is None:
        return None
    return f"{result.pdb_guid}:{result.pdb_age}"


def _symbol_resolution_detail_parts(result: SymbolResolutionResult) -> tuple[str, ...]:
    parts: list[str] = []
    error_code = result.error_code
    if error_code:
        parts.append(f"error_code={error_code.value}")
    identity_text = _symbol_identity_text(result)
    if identity_text is not None:
        parts.append(f"identity={identity_text}")
    if result.searched_pdb_dirs:
        parts.append("searched_pdb_dirs=[" + "; ".join(result.searched_pdb_dirs) + "]")
    selected_identity = (
        PeRsdsIdentity(
            pdb_guid=result.pdb_guid,
            pdb_age=result.pdb_age,
            pdb_path=result.pdb_path or "",
        )
        if result.pdb_guid is not None and result.pdb_age is not None
        else None
    )
    selected = selected_pdb_dir(selected_identity)
    if selected is not None:
        parts.append(f"selected_pdb_dir={selected}")
    if result.blender_exe_path:
        parts.append(f"blender_exe={result.blender_exe_path}")
    return tuple(parts)


def format_symbol_resolution_failure_message(result: SymbolResolutionResult) -> str:
    """Return a single-line failure message with symbol diagnostic context."""

    details = _symbol_resolution_detail_parts(result)
    if not details:
        return result.message
    return " ".join((*details, f"message={result.message}"))


def _result_ready(
    *,
    config: BlenderSymbolsConfig,
    identity: PeRsdsIdentity,
    blender_exe_path: Path | None = None,
    searched_pdb_dirs: tuple[Path, ...] = (),
    warnings: tuple[SymbolResolutionDiagnostic, ...] = (),
    elapsed_ms: int | None = None,
) -> SymbolResolutionResult:
    return SymbolResolutionResult(
        status=SymbolResolutionStatus.READY,
        source=config.source,
        message=f"Blender symbol config resolved from {config.source}.",
        pdb_guid=identity.pdb_guid,
        pdb_age=identity.pdb_age,
        pdb_path=identity.pdb_path,
        blender_exe_path=None if blender_exe_path is None else str(blender_exe_path),
        searched_pdb_dirs=_stringify_paths(searched_pdb_dirs),
        cache_path=_cache_path(identity) if config.source == "cache" else None,
        warnings=warnings,
        elapsed_ms=elapsed_ms,
        config=config,
    )


def _result_failed(
    *,
    identity: PeRsdsIdentity | None,
    code: SymbolResolverErrorCode,
    message: str,
    blender_exe_path: Path | None = None,
    searched_pdb_dirs: tuple[Path, ...] = (),
    cache_path: Path | None = None,
    warnings: tuple[SymbolResolutionDiagnostic, ...] = (),
    elapsed_ms: int | None = None,
    retryable: bool = True,
) -> SymbolResolutionResult:
    return SymbolResolutionResult(
        status=SymbolResolutionStatus.FAILED,
        source="none",
        message=message,
        pdb_guid=identity.pdb_guid if identity is not None else None,
        pdb_age=identity.pdb_age if identity is not None else None,
        pdb_path=identity.pdb_path if identity is not None else None,
        blender_exe_path=None if blender_exe_path is None else str(blender_exe_path),
        searched_pdb_dirs=_stringify_paths(searched_pdb_dirs),
        error_code=code,
        cache_path=cache_path,
        warnings=warnings,
        elapsed_ms=elapsed_ms,
        retryable=retryable,
    )


def _result_not_applicable(backend_type: str | None) -> SymbolResolutionResult:
    return SymbolResolutionResult(
        status=SymbolResolutionStatus.NOT_APPLICABLE,
        source="backend",
        message=(
            "Blender symbol resolution is not required for the "
            f"{backend_type or 'current'} GPU backend (the OpenGL path draws with raw GL)."
        ),
    )


def _result_in_progress(
    identity: PeRsdsIdentity,
    *,
    blender_exe_path: Path | None = None,
    searched_pdb_dirs: tuple[Path, ...],
    warnings: tuple[SymbolResolutionDiagnostic, ...],
) -> SymbolResolutionResult:
    return SymbolResolutionResult(
        status=SymbolResolutionStatus.IN_PROGRESS,
        source="none",
        message=(
            "正在准备 Blender Vulkan 符号，首次使用可能需要几秒到几十秒。请稍后再次打开窗口。 / "
            "Preparing Blender Vulkan symbols. First run may take a few to dozens of seconds. "
            "Please try opening the window again shortly."
        ),
        pdb_guid=identity.pdb_guid,
        pdb_age=identity.pdb_age,
        pdb_path=identity.pdb_path,
        blender_exe_path=None if blender_exe_path is None else str(blender_exe_path),
        searched_pdb_dirs=_stringify_paths(searched_pdb_dirs),
        cache_path=_cache_path(identity),
        warnings=warnings,
        retryable=True,
    )


def _background_resolve(input_data: _ResolverInput) -> None:
    result: SymbolResolutionResult | None = None
    try:
        result = _extract_and_cache(input_data)
    except BlenderSymbolResolverError as exc:
        result = _result_failed(
            identity=input_data.identity,
            code=exc.code,
            message=str(exc),
            blender_exe_path=input_data.exe_path,
            searched_pdb_dirs=input_data.searched_pdb_dirs,
            cache_path=_cache_path(input_data.identity),
        )
    finally:
        with state._state_lock:
            state._active_tasks.pop(input_data.task_key, None)
            selected = state._selected_inputs.get(_ready_key(input_data.identity))
            if selected is not None and selected.request_serial == input_data.request_serial and result is not None:
                if result.status == SymbolResolutionStatus.READY:
                    state._ready_results[_ready_key(input_data.identity)] = result
                    state._failure_results.pop(input_data.failure_key, None)
                else:
                    state._failure_results[input_data.failure_key] = result


def _resolver_input(
    *,
    web_root: Path,
    exe_path: Path,
    identity: PeRsdsIdentity,
    searched_pdb_dirs: tuple[Path, ...],
    force: bool,
    timeout_seconds: float,
) -> _ResolverInput:
    tool_root = _tool_root(web_root)
    tool_path = tool_root / _EXTRACTOR_NAME
    pdb_dir = _select_pdb_dir(searched_pdb_dirs)
    return _ResolverInput(
        web_root=web_root,
        exe_path=exe_path,
        identity=identity,
        pdb_dir=pdb_dir,
        searched_pdb_dirs=searched_pdb_dirs,
        tool_path=tool_path,
        failure_key=_failure_key(
            identity=identity,
            exe_path=exe_path,
            searched_pdb_dirs=searched_pdb_dirs,
            tool_path=tool_path,
            timeout_seconds=timeout_seconds,
        ),
        timeout_seconds=timeout_seconds,
        force=force,
        task_key=_failure_key(
            identity=identity,
            exe_path=exe_path,
            searched_pdb_dirs=searched_pdb_dirs,
            tool_path=tool_path,
            timeout_seconds=0.0,
        ),
    )


def _start_background_resolver(input_data: _ResolverInput) -> None:
    with state._state_lock:
        if input_data.task_key in state._active_tasks:
            return
        thread = threading.Thread(
            target=_background_resolve, args=(input_data,), name="NexusBlenderSymbolResolver", daemon=True
        )
        state._active_tasks[input_data.task_key] = thread
        thread.start()


def clear_windows_blender_symbol_resolution_state() -> None:
    """Clear process-local symbol memory for a manual retry."""

    with state._state_lock:
        state._identity_cache = None
        state._ready_results.clear()
        state._failure_results.clear()
        state._selected_inputs.clear()


def _elapsed_ms(started: float) -> int:
    return int(round((time.perf_counter() - started) * 1000))


def _prepare_symbol_probe(
    exe_path: Path | None,
    *,
    force: bool,
    started: float,
) -> tuple[_SymbolProbeInputs | None, SymbolResolutionResult | None]:
    identity: PeRsdsIdentity | None = None
    blender_exe: Path | None = None
    searched_pdb_dirs: tuple[Path, ...] = ()
    try:
        blender_exe = _absolute_path(exe_path or default_blender_exe_path())
        identity = _read_identity_for_process(blender_exe, force=force)
        searched_pdb_dirs = _configured_pdb_dirs(identity, blender_exe)
    except BlenderSymbolResolverError as exc:
        failed_exe_path = blender_exe if blender_exe is not None else exc.path
        if not searched_pdb_dirs:
            searched_pdb_dirs = _early_failure_pdb_dirs(blender_exe)
        return None, _result_failed(
            identity=identity,
            code=exc.code,
            message=str(exc),
            blender_exe_path=failed_exe_path,
            searched_pdb_dirs=searched_pdb_dirs,
            cache_path=_cache_path(identity) if identity is not None else None,
            elapsed_ms=_elapsed_ms(started),
        )
    return _SymbolProbeInputs(identity, blender_exe, searched_pdb_dirs), None


def _cached_symbol_result(
    inputs: _SymbolProbeInputs,
    *,
    started: float,
) -> tuple[SymbolResolutionResult | None, tuple[SymbolResolutionDiagnostic, ...]]:
    cached, warnings = _cache_config(inputs.identity)
    if cached is None:
        return None, warnings
    result = _result_ready(
        config=cached,
        identity=inputs.identity,
        blender_exe_path=inputs.blender_exe,
        searched_pdb_dirs=inputs.searched_pdb_dirs,
        warnings=warnings,
        elapsed_ms=_elapsed_ms(started),
    )
    with state._state_lock:
        state._ready_results[_ready_key(inputs.identity)] = result
    return result, warnings


def _failure_with_warnings(
    failure: SymbolResolutionResult,
    warnings: tuple[SymbolResolutionDiagnostic, ...],
) -> SymbolResolutionResult:
    return replace(failure, warnings=warnings + failure.warnings) if warnings else failure


def _select_resolver_input(input_data: _ResolverInput) -> tuple[_ResolverInput, SymbolResolutionResult | None]:
    # Selection and cache invalidation share the caller's state lock.
    key = _ready_key(input_data.identity)
    state._request_serial += 1
    input_data = replace(input_data, request_serial=state._request_serial)
    previous = state._selected_inputs.get(key)
    if previous is not None:
        state._failure_results.pop(previous.failure_key, None)
    state._selected_inputs[key] = input_data
    state._ready_results.pop(key, None)
    state._failure_results.pop(input_data.failure_key, None)
    if input_data.force:
        try:
            Path(_windows_extended_path(_cache_path(input_data.identity))).unlink(missing_ok=True)
        except OSError as exc:
            failed = _result_failed(
                identity=input_data.identity,
                code=WebSessionErrorCode.SYMBOL_CACHE_WRITE_FAILED,
                message=str(exc),
                blender_exe_path=input_data.exe_path,
                searched_pdb_dirs=input_data.searched_pdb_dirs,
                cache_path=_cache_path(input_data.identity),
            )
            state._failure_results[input_data.failure_key] = failed
            return input_data, failed
    return input_data, None


def _probe_or_start_extractor(
    web_root: Path,
    inputs: _SymbolProbeInputs,
    *,
    force: bool,
    manual: bool,
    warnings: tuple[SymbolResolutionDiagnostic, ...],
) -> SymbolResolutionResult:
    input_data = _resolver_input(
        web_root=web_root,
        exe_path=inputs.blender_exe,
        identity=inputs.identity,
        searched_pdb_dirs=inputs.searched_pdb_dirs,
        force=force,
        timeout_seconds=_MANUAL_EXTRACT_TIMEOUT_SECONDS if manual else _AUTO_EXTRACT_TIMEOUT_SECONDS,
    )
    key = _ready_key(inputs.identity)
    with state._state_lock:
        selected = state._selected_inputs.get(key)
        if not force and selected is not None and selected.task_key == input_data.task_key:
            failure = state._failure_results.get(selected.failure_key)
            if failure is not None:
                return _failure_with_warnings(failure, warnings)
        if input_data.task_key in state._active_tasks:
            if (
                selected is None
                or selected.task_key != input_data.task_key
                or selected.failure_key in state._failure_results
            ):
                # A superseded task only finishes; a fresh request starts after it exits.
                _, failed = _select_resolver_input(input_data)
                if failed is not None:
                    return failed
            return _result_in_progress(
                inputs.identity,
                blender_exe_path=inputs.blender_exe,
                searched_pdb_dirs=inputs.searched_pdb_dirs,
                warnings=warnings,
            )
        if not force:
            ready = state._ready_results.get(key)
            if ready is not None:
                return ready
            cached, cache_warnings = _cached_symbol_result(inputs, started=time.perf_counter())
            warnings += cache_warnings
            if cached is not None:
                return cached
        input_data, failed = _select_resolver_input(input_data)
        if failed is not None:
            return failed
        _start_background_resolver(input_data)
    return _result_in_progress(
        inputs.identity,
        blender_exe_path=inputs.blender_exe,
        searched_pdb_dirs=inputs.searched_pdb_dirs,
        warnings=warnings,
    )


def probe_windows_blender_symbol_resolution(
    web_root: Path,
    exe_path: Path | None = None,
    *,
    force: bool = False,
    manual: bool = False,
) -> SymbolResolutionResult:
    """Probe or start current Blender symbol resolution without blocking the UI."""

    # Deferred import keeps the GPU module behind the backend boundary.
    from ...backend import current_gpu_backend_type

    backend_type = current_gpu_backend_type()
    if not windows_blender_symbols_required(backend_type):
        return _result_not_applicable(backend_type)

    started = time.perf_counter()
    inputs, terminal_result = _prepare_symbol_probe(exe_path, force=force, started=started)
    if terminal_result is not None:
        return terminal_result
    if inputs is None:
        raise AssertionError("symbol probe preparation returned no result")
    return _probe_or_start_extractor(web_root, inputs, force=force, manual=manual, warnings=())


def resolve_windows_blender_symbol_config(web_root: Path, exe_path: Path | None = None) -> BlenderSymbolsConfig:
    """Return the complete Windows bridge symbol configuration for this Blender process."""

    result = probe_windows_blender_symbol_resolution(web_root, exe_path)
    if result.status == SymbolResolutionStatus.READY and result.config is not None:
        return result.config
    if result.status == SymbolResolutionStatus.NOT_APPLICABLE:
        # The bridge loader never configures Vulkan symbols on the OpenGL backend;
        # reaching here means a caller asked for symbols that the active backend
        # does not use, so fail clearly rather than with a generic resolution error.
        raise BlenderSymbolResolverError(WebSessionErrorCode.SYMBOLS_NOT_APPLICABLE, result.message)
    if result.status == SymbolResolutionStatus.IN_PROGRESS:
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_RESOLUTION_IN_PROGRESS,
            result.message,
            Path(result.cache_path) if result.cache_path is not None else None,
        )
    raise BlenderSymbolResolverError(
        result.error_code or WebSessionErrorCode.SYMBOL_RESOLUTION_FAILED,
        format_symbol_resolution_failure_message(result),
        Path(result.cache_path) if result.cache_path is not None else None,
    )
