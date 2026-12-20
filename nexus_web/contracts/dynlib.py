"""Shared dynamic-library loading helpers for ctypes boundaries."""

from __future__ import annotations

import ctypes
from collections.abc import Callable, Sequence
from ctypes.util import find_library
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeGuard

from .errors import ignore_exception

_DOMAIN = "web.contracts.dynlib"


@dataclass(frozen=True, slots=True)
class _LoadFailure:
    attempted: tuple[str, ...]
    last_error: str | None


class _WinDllLoaderPort(Protocol):
    def LoadLibrary(self, name: str) -> ctypes.CDLL: ...


# Cache successful loads only; failures stay uncached so a later call can retry
# after the missing runtime/library becomes available without restarting Blender.
_cdll_cache: dict[tuple[str, ...], ctypes.CDLL] = {}
_windll_cache: dict[str, ctypes.CDLL] = {}


def _on_ignored(category: str, exc: BaseException, message: str) -> None:
    ignore_exception(
        category,
        exc,
        message,
        throttle_key="WebDynlibLoader:on_ignored:fallback",
    )


def _is_win_dll_loader_port(value: object) -> TypeGuard[_WinDllLoaderPort]:
    return callable(getattr(value, "LoadLibrary", None))


def _normalize_candidates(candidates: Sequence[str | None]) -> tuple[str, ...]:
    normalized: list[str] = []
    for candidate in candidates:
        if candidate is None:
            continue
        stripped = candidate.strip()
        if stripped:
            normalized.append(stripped)
    return tuple(normalized)


def _is_explicit_library_target(candidate: str) -> bool:
    lowered = candidate.lower()
    return "/" in candidate or "\\" in candidate or lowered.endswith((".dll", ".dylib")) or ".so" in lowered


def _expand_candidate(candidate: str) -> tuple[str, ...]:
    if _is_explicit_library_target(candidate):
        return (candidate,)

    expanded: list[str] = []
    resolved = find_library(candidate)
    if resolved is not None:
        stripped = resolved.strip()
        if stripped:
            expanded.append(stripped)
    if candidate not in expanded:
        expanded.append(candidate)
    return tuple(expanded)


def _build_attempt_list(candidates: tuple[str, ...]) -> tuple[str, ...]:
    attempts: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        for expanded in _expand_candidate(candidate):
            if expanded in seen:
                continue
            attempts.append(expanded)
            seen.add(expanded)
    return tuple(attempts)


def _summarize_exception(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _build_required_error(*, domain: str, tag: str, attempted: tuple[str, ...], last_error: str | None) -> RuntimeError:
    attempts_repr = ", ".join(attempted) if attempted else "<none>"
    error_repr = last_error or "<none>"
    return RuntimeError(
        f"[{domain} loader] failed to load dynamic library tag={tag}; attempted=[{attempts_repr}]; cause={error_repr}"
    )


def _load_cdll_with_attempts(
    attempted: tuple[str, ...],
    *,
    on_ignored: Callable[[str, BaseException, str], None],
) -> ctypes.CDLL | _LoadFailure:
    if not attempted:
        return _LoadFailure(attempted=(), last_error="ValueError: no usable candidates")

    last_error: str | None = None
    for target in attempted:
        try:
            return ctypes.CDLL(target)
        except OSError as exc:
            on_ignored("ExceptionPolicy", exc, "recoverable fallback path")
            last_error = _summarize_exception(exc)
        except AttributeError as exc:
            on_ignored("ExceptionPolicy", exc, "recoverable fallback path")
            last_error = _summarize_exception(exc)

    return _LoadFailure(attempted=attempted, last_error=last_error)


def _load_windll_once(
    name: str,
    *,
    on_ignored: Callable[[str, BaseException, str], None],
) -> ctypes.CDLL | _LoadFailure:
    attempted = (f"windll.{name}",)
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return _LoadFailure(attempted=attempted, last_error="AttributeError: ctypes.windll is unavailable")
    if not _is_win_dll_loader_port(windll):
        return _LoadFailure(attempted=attempted, last_error="TypeError: ctypes.windll lacks LoadLibrary")
    try:
        return windll.LoadLibrary(name)
    except OSError as exc:
        on_ignored("ExceptionPolicy", exc, "recoverable fallback path")
        return _LoadFailure(attempted=attempted, last_error=_summarize_exception(exc))
    except AttributeError as exc:
        on_ignored("ExceptionPolicy", exc, "recoverable fallback path")
        return _LoadFailure(attempted=attempted, last_error=_summarize_exception(exc))


def load_cdll_candidates(
    candidates: Sequence[str | None],
    *,
    required: bool,
    tag: str,
    domain: str,
    on_ignored: Callable[[str, BaseException, str], None],
) -> ctypes.CDLL | None:
    """Load the first usable C dynamic library candidate."""

    normalized = _normalize_candidates(candidates)
    cached = _cdll_cache.get(normalized)
    if cached is None:
        result = _load_cdll_with_attempts(_build_attempt_list(normalized), on_ignored=on_ignored)
        if isinstance(result, _LoadFailure):
            if required:
                raise _build_required_error(
                    domain=domain,
                    tag=tag,
                    attempted=result.attempted,
                    last_error=result.last_error,
                )
            return None
        _cdll_cache[normalized] = result
        return result

    return cached


def load_windll(
    name: str,
    *,
    required: bool,
    tag: str,
    domain: str,
    on_ignored: Callable[[str, BaseException, str], None],
) -> ctypes.CDLL | None:
    """Load one Windows DLL through the shared ctypes loader."""

    normalized = name.strip()
    if not normalized:
        failure = _LoadFailure(attempted=(), last_error="ValueError: empty windll name")
        if required:
            raise _build_required_error(
                domain=domain,
                tag=tag,
                attempted=failure.attempted,
                last_error=failure.last_error,
            )
        return None

    cached = _windll_cache.get(normalized)
    if cached is None:
        result = _load_windll_once(normalized, on_ignored=on_ignored)
        if isinstance(result, _LoadFailure):
            if required:
                raise _build_required_error(
                    domain=domain,
                    tag=tag,
                    attempted=result.attempted,
                    last_error=result.last_error,
                )
            return None
        _windll_cache[normalized] = result
        return result

    return cached


def load_cdll_path(path: Path, *, required: bool, tag: str) -> ctypes.CDLL | None:
    """Load a concrete library path through the shared loader boundary."""

    return load_cdll_candidates((str(path),), required=required, tag=tag, domain=_DOMAIN, on_ignored=_on_ignored)


__all__ = ["load_cdll_candidates", "load_cdll_path", "load_windll"]
