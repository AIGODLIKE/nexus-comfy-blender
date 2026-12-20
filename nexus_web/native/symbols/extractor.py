"""DIA extractor orchestration for Windows Blender symbols."""

from __future__ import annotations

import json
import subprocess
import time
from json import JSONDecodeError
from pathlib import Path
from typing import NoReturn, cast

from ...contracts.errors import WebSessionErrorCode
from . import payload as _payload
from . import state
from .cache import _cache_path, _ready_key, _write_cache_atomic
from .fsutil import _path_is_file, _staged_resolver_input, _windows_extended_path
from .models import (
    _EXTRACTOR_BUILD_VERSION,
    SYMBOL_PDB_CANDIDATE_RETRYABLE_CODES,
    BlenderSymbolResolverError,
    SymbolResolutionResult,
    SymbolResolutionStatus,
    SymbolResolverErrorCode,
    _PdbCandidateFailure,
    _ResolverInput,
)
from .payload import JsonObject, JsonValue, SymbolPayloadError
from .payload_config import (
    _cache_payload,
    _config_from_entry,
    _json_int,
    _json_object,
    _json_str,
    _raise_payload_error,
)
from .pdb_dirs import _existing_pdb_dirs

__all__ = [
    "_extract_and_cache",
    "_run_extractor",
]


_EXACT_EXTRACTOR_FAILURE_CODES: dict[str, SymbolResolverErrorCode] = {
    "missing_exe": WebSessionErrorCode.SYMBOL_BLENDER_EXE_NOT_FOUND,
    "missing_rsds": WebSessionErrorCode.SYMBOL_PDB_IDENTITY_MISSING,
    "missing_pdb": WebSessionErrorCode.SYMBOL_PDB_MISSING,
    "pdb_mismatch": WebSessionErrorCode.SYMBOL_PDB_MISMATCH,
    "bad_args": WebSessionErrorCode.SYMBOL_EXTRACTOR_START_FAILED,
}


def _positive_diagnostic_count(raw_payload: JsonObject | None, key: str) -> bool:
    if raw_payload is None:
        return False
    value = raw_payload.get(key)
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _missing_target_failure(
    raw_payload: JsonObject | None,
    *,
    ambiguous_key: str,
    ambiguous_code: SymbolResolverErrorCode,
    missing_code: SymbolResolverErrorCode,
) -> SymbolResolverErrorCode:
    return ambiguous_code if _positive_diagnostic_count(raw_payload, ambiguous_key) else missing_code


def _payload_count_failure(raw_payload: JsonObject | None) -> SymbolResolverErrorCode | None:
    for key, code in (
        ("offset_ambiguous_count", WebSessionErrorCode.SYMBOL_REQUIRED_OFFSET_AMBIGUOUS),
        ("ambiguous_count", WebSessionErrorCode.SYMBOL_REQUIRED_SYMBOL_AMBIGUOUS),
        ("offset_missing_count", WebSessionErrorCode.SYMBOL_REQUIRED_OFFSET_MISSING),
        ("missing_count", WebSessionErrorCode.SYMBOL_REQUIRED_SYMBOL_MISSING),
    ):
        if _positive_diagnostic_count(raw_payload, key):
            return code
    return None


def _extractor_failure_code(raw_code: str | None, raw_payload: JsonObject | None) -> SymbolResolverErrorCode:
    exact_code = _EXACT_EXTRACTOR_FAILURE_CODES.get(raw_code) if raw_code is not None else None
    if exact_code is not None:
        return exact_code
    if raw_code == "missing_required_offsets":
        return _missing_target_failure(
            raw_payload,
            ambiguous_key="offset_ambiguous_count",
            ambiguous_code=WebSessionErrorCode.SYMBOL_REQUIRED_OFFSET_AMBIGUOUS,
            missing_code=WebSessionErrorCode.SYMBOL_REQUIRED_OFFSET_MISSING,
        )
    if raw_code == "missing_required_symbols":
        return _missing_target_failure(
            raw_payload,
            ambiguous_key="ambiguous_count",
            ambiguous_code=WebSessionErrorCode.SYMBOL_REQUIRED_SYMBOL_AMBIGUOUS,
            missing_code=WebSessionErrorCode.SYMBOL_REQUIRED_SYMBOL_MISSING,
        )
    if raw_code == "missing_required_constants" and raw_payload is not None:
        return _payload.constant_failure_code(raw_payload)
    return _payload_count_failure(raw_payload) or WebSessionErrorCode.SYMBOL_EXTRACTOR_FAILED


def _read_extractor_payload(stdout: str) -> JsonObject:
    try:
        payload = json.loads(stdout)
    except JSONDecodeError as exc:
        raise BlenderSymbolResolverError(WebSessionErrorCode.SYMBOL_EXTRACTOR_INVALID_JSON, str(exc)) from exc
    return _json_object(cast(JsonValue, payload), "extractor payload")


def _optional_extractor_payload(stdout: str) -> JsonObject | None:
    return _read_extractor_payload(stdout) if stdout.strip() else None


def _extractor_raw_code(raw_payload: JsonObject) -> str | None:
    raw_code_value = raw_payload.get("error_code")
    return raw_code_value if isinstance(raw_code_value, str) else None


def _extractor_failure_message(raw_payload: JsonObject, fallback: str) -> str:
    if _extractor_raw_code(raw_payload) == "missing_required_constants":
        return _payload.constant_failure_message(raw_payload)
    message_value = raw_payload.get("message")
    return message_value if isinstance(message_value, str) and message_value else fallback


def _raise_extractor_payload_failure(raw_payload: JsonObject, input_data: _ResolverInput, fallback: str) -> NoReturn:
    raw_code = _extractor_raw_code(raw_payload)
    message = _extractor_failure_message(raw_payload, fallback)
    raise BlenderSymbolResolverError(_extractor_failure_code(raw_code, raw_payload), message, input_data.tool_path)


def _validated_extractor_input(input_data: _ResolverInput) -> _ResolverInput:
    input_data = _staged_resolver_input(input_data)
    if not _path_is_file(input_data.tool_path):
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_EXTRACTOR_MISSING,
            str(input_data.tool_path),
            input_data.tool_path,
        )
    if input_data.pdb_dir is None:
        dirs = ", ".join(str(path) for path in input_data.searched_pdb_dirs)
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_PDB_MISSING,
            f"blender.pdb was not found in configured search paths: {dirs}",
            input_data.exe_path,
        )
    return input_data


def _run_extractor(input_data: _ResolverInput) -> JsonObject:
    input_data = _validated_extractor_input(input_data)
    pdb_dir = input_data.pdb_dir
    assert pdb_dir is not None
    command = (
        str(input_data.tool_path),
        "--exe",
        _windows_extended_path(input_data.exe_path),
        "--pdb-dir",
        _windows_extended_path(pdb_dir),
    )
    started = time.perf_counter()
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="backslashreplace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_EXTRACTOR_START_FAILED,
            str(exc),
            input_data.tool_path,
        ) from exc
    try:
        stdout, stderr = process.communicate(timeout=input_data.timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        process.kill()
        stdout, stderr = process.communicate()
        _ = (stdout, stderr)
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_EXTRACTOR_TIMEOUT,
            f"symbol extractor exceeded {int(input_data.timeout_seconds)} seconds",
            input_data.tool_path,
        ) from exc
    elapsed_ms = int(round((time.perf_counter() - started) * 1000))
    raw_payload = _optional_extractor_payload(stdout)
    if raw_payload is not None and raw_payload.get("ok") is not True:
        raw_code = _extractor_raw_code(raw_payload)
        if raw_code in {"missing_required_offsets", "missing_required_constants"}:
            # Raise via _extractor_failure_code instead of handing the failure
            # payload to the cache path: payload_from_extractor collapses every
            # offset failure to "missing", dropping the ambiguous-offset signal.
            # _extractor_failure_code inspects offset_ambiguous_count first, so an
            # ambiguous offset is no longer misreported as a plain missing offset.
            _raise_extractor_payload_failure(raw_payload, input_data, "extractor reported failure")
    if process.returncode != 0:
        message = stderr.strip() or stdout.strip() or f"extractor failed with exit code {process.returncode}"
        if raw_payload is not None:
            _raise_extractor_payload_failure(raw_payload, input_data, message)
        raise BlenderSymbolResolverError(_extractor_failure_code(None, None), message, input_data.tool_path)
    if raw_payload is None:
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_EXTRACTOR_INVALID_JSON,
            "extractor returned empty stdout",
        )
    if raw_payload.get("ok") is not True:
        _raise_extractor_payload_failure(raw_payload, input_data, "extractor reported failure")
    raw_payload["resolver_elapsed_ms"] = elapsed_ms
    return raw_payload


def _input_with_pdb_dir(input_data: _ResolverInput, pdb_dir: Path) -> _ResolverInput:
    return _ResolverInput(
        web_root=input_data.web_root,
        exe_path=input_data.exe_path,
        identity=input_data.identity,
        pdb_dir=pdb_dir,
        searched_pdb_dirs=input_data.searched_pdb_dirs,
        tool_path=input_data.tool_path,
        failure_key=input_data.failure_key,
        timeout_seconds=input_data.timeout_seconds,
        force=input_data.force,
    )


def _candidate_failure_message(failures: tuple[_PdbCandidateFailure, ...]) -> str:
    details = [f"pdb_dir={failure.pdb_dir} code={failure.code} message={failure.message}" for failure in failures]
    return "all candidate blender.pdb files failed: " + "; ".join(details)


def _raise_candidate_failures(failures: tuple[_PdbCandidateFailure, ...], exe_path: Path) -> NoReturn:
    if not failures:
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_PDB_MISSING,
            "no candidate blender.pdb files were tested",
            exe_path,
        )
    non_mismatch = next(
        (failure for failure in failures if failure.code is not WebSessionErrorCode.SYMBOL_PDB_MISMATCH), None
    )
    selected = non_mismatch or failures[-1]
    raise BlenderSymbolResolverError(selected.code, _candidate_failure_message(failures), exe_path)


def _cache_successful_extractor_payload(
    input_data: _ResolverInput,
    raw: JsonObject,
    *,
    started: float,
) -> SymbolResolutionResult:
    raw_guid = _json_str(raw.get("pdb_guid"), "extractor pdb_guid")
    raw_age = _json_int(raw.get("pdb_age"), "extractor pdb_age")
    if raw_guid.upper() != input_data.identity.pdb_guid.upper() or raw_age != input_data.identity.pdb_age:
        raise BlenderSymbolResolverError(
            WebSessionErrorCode.SYMBOL_PDB_MISMATCH,
            "extractor PDB identity does not match blender.exe",
            input_data.exe_path,
        )
    try:
        parsed = _payload.payload_from_extractor(raw, extractor_build_version=_EXTRACTOR_BUILD_VERSION)
    except SymbolPayloadError as exc:
        _raise_payload_error(exc, input_data.tool_path)
    symbols = parsed.symbols
    offsets = parsed.offsets
    constants = parsed.constants
    constant_source = parsed.constant_source
    cache_path = _cache_path(input_data.identity)
    payload = _cache_payload(
        identity=input_data.identity,
        symbols=symbols,
        offsets=offsets,
        constants=constants,
        exe_path=input_data.exe_path,
        pdb_dir=input_data.pdb_dir,
        constant_source=constant_source,
    )
    with state._state_lock:
        selected = state._selected_inputs.get(_ready_key(input_data.identity))
        if input_data.request_serial == 0 or (
            selected is not None and selected.request_serial == input_data.request_serial
        ):
            _write_cache_atomic(cache_path, payload)
    config = _config_from_entry("extract", input_data.identity, payload)
    return SymbolResolutionResult(
        status=SymbolResolutionStatus.READY,
        source=config.source,
        message=f"Blender symbol config resolved from {config.source}.",
        pdb_guid=input_data.identity.pdb_guid,
        pdb_age=input_data.identity.pdb_age,
        pdb_path=input_data.identity.pdb_path,
        blender_exe_path=str(input_data.exe_path),
        searched_pdb_dirs=tuple(str(path) for path in input_data.searched_pdb_dirs),
        elapsed_ms=int(round((time.perf_counter() - started) * 1000)),
        config=config,
    )


def _extract_and_cache(input_data: _ResolverInput) -> SymbolResolutionResult:
    started = time.perf_counter()
    candidate_dirs = _existing_pdb_dirs(input_data.searched_pdb_dirs)
    if not candidate_dirs:
        raw = _run_extractor(input_data)
        return _cache_successful_extractor_payload(input_data, raw, started=started)
    failures: list[_PdbCandidateFailure] = []
    for pdb_dir in candidate_dirs:
        attempt_input = _input_with_pdb_dir(input_data, pdb_dir)
        try:
            raw = _run_extractor(attempt_input)
            return _cache_successful_extractor_payload(attempt_input, raw, started=started)
        except BlenderSymbolResolverError as exc:
            failures.append(_PdbCandidateFailure(pdb_dir=pdb_dir, code=exc.code, message=str(exc)))
            if exc.code not in SYMBOL_PDB_CANDIDATE_RETRYABLE_CODES:
                raise
    _raise_candidate_failures(tuple(failures), input_data.exe_path)
