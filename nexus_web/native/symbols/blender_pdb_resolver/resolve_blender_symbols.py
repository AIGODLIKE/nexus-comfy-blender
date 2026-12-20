from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from json import JSONDecodeError
from pathlib import Path
from typing import NoReturn, cast

TOOL_ROOT = Path(__file__).resolve().parent
REPO_ROOT = TOOL_ROOT.parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from nexus_web.contracts.errors import WebSessionErrorCode  # noqa: E402
from nexus_web.native.symbols import payload as _payload  # noqa: E402
from nexus_web.native.symbols.atomic_json import atomic_write_json  # noqa: E402
from nexus_web.native.symbols.contract import (  # noqa: E402
    EXTRACTOR_BUILD_VERSION as EXTRACTOR_BUILD_VERSION,
)
from nexus_web.native.symbols.contract import (
    REQUIRED_OFFSET_NAMES as REQUIRED_OFFSET_NAMES,
)
from nexus_web.native.symbols.contract import (
    TARGET_SET as TARGET_SET,
)
from nexus_web.native.symbols.contract import cache_filename  # noqa: E402
from nexus_web.native.symbols.fsutil import _cache_dir  # noqa: E402
from nexus_web.native.symbols.payload import (  # noqa: E402
    CACHE_FORMAT_VERSION as CACHE_FORMAT_VERSION,
)
from nexus_web.native.symbols.payload import (
    JsonObject as JsonObject,
)
from nexus_web.native.symbols.payload import (
    JsonValue as JsonValue,
)
from nexus_web.native.symbols.payload import (
    PeRsdsIdentity as PeRsdsIdentity,
)
from nexus_web.native.symbols.payload import (
    SymbolPayloadError as SymbolPayloadError,
)

DEFAULT_TARGET_SET = TARGET_SET
EXTRACTOR_NAME = "blender_symbol_extractor.exe"
EXTRACT_TIMEOUT_SECONDS = 60
DEFAULT_EXTRACTOR_BUILD = EXTRACTOR_BUILD_VERSION
JsonDict = JsonObject
_STRUCTURED_EXTRACTOR_FAILURES = frozenset(
    {
        "missing_required_constants",
        "missing_required_offsets",
        "missing_required_symbols",
    }
)


class ResolverError(RuntimeError):
    """Expected resolver failure reported as a JSON payload."""

    def __init__(self, message: str, code: WebSessionErrorCode | str | None = None) -> None:
        self.code = code.value if isinstance(code, WebSessionErrorCode) else code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class _ResolverRequest:
    exe: Path | None
    pdb_dir: Path | None
    tool_root: Path
    cache_dir: Path
    diagnostic_pdb_path: Path | None
    mode: str
    no_extract: bool


def _raise_payload_error(exc: SymbolPayloadError) -> NoReturn:
    raise ResolverError(exc.message, exc.code.value) from exc


def _json_dict(value: JsonValue, label: str) -> JsonDict:
    try:
        return _payload.json_object(value, label)
    except SymbolPayloadError as exc:
        _raise_payload_error(exc)


def read_pe_rsds(exe: Path) -> PeRsdsIdentity:
    try:
        return _payload.read_pe_rsds(exe)
    except SymbolPayloadError as exc:
        _raise_payload_error(exc)


def read_json(path: Path) -> JsonDict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, JSONDecodeError) as exc:
        raise ResolverError(f"could not read JSON: {path}: {exc}", WebSessionErrorCode.SYMBOL_CONFIG_INVALID) from exc
    return _json_dict(cast(JsonValue, value), str(path))


def write_json(path: Path, payload: JsonDict) -> None:
    try:
        atomic_write_json(path, payload)
    except OSError as exc:
        raise ResolverError(
            f"could not write JSON: {path}: {exc}", WebSessionErrorCode.SYMBOL_CACHE_WRITE_FAILED
        ) from exc


def default_cache_dir() -> Path:
    # Single source of truth for the cache root lives in fsutil so the CLI entry
    # and the host-side resolver address the same directory and env override.
    return _cache_dir()


def cache_path(cache_dir: Path, identity: PeRsdsIdentity, target_set: str) -> Path:
    return cache_dir / cache_filename(
        pdb_guid=identity.pdb_guid,
        pdb_age=identity.pdb_age,
        target_set=target_set,
        extractor_build=DEFAULT_EXTRACTOR_BUILD,
    )


def offsets_from_raw(raw: JsonDict) -> JsonDict:
    try:
        return _payload.offsets_from_raw(raw)
    except SymbolPayloadError as exc:
        _raise_payload_error(exc)


def require_complete_constants(constants: JsonDict) -> JsonDict:
    try:
        return _payload.require_complete_constants(constants)
    except SymbolPayloadError as exc:
        _raise_payload_error(exc)


def write_stdout_json(payload: JsonDict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def emit(
    source: str,
    identity: PeRsdsIdentity,
    symbols: JsonDict,
    offsets: JsonDict,
    constants: JsonDict,
    started: float,
    extra: JsonDict | None = None,
) -> None:
    payload: JsonDict = {
        "ok": True,
        "source": source,
        "resolver_elapsed_ms": int(round((time.perf_counter() - started) * 1000)),
        "pdb_guid": identity.pdb_guid,
        "pdb_age": identity.pdb_age,
        "pdb_path": identity.pdb_path,
        "symbol_count": len(symbols),
        "offset_count": len(offsets),
        "constant_count": len(constants),
        "symbols": symbols,
        "offsets": offsets,
        "constants": constants,
    }
    if extra:
        payload.update(extra)
    write_stdout_json(payload)


def _extractor_command(
    exe: Path | None,
    pdb_dir: Path | None,
    tool_root: Path,
    *,
    pdb_path: Path | None,
) -> list[str]:
    tool = tool_root / EXTRACTOR_NAME
    if pdb_path is not None:
        return [
            str(tool),
            "--pdb-path",
            str(pdb_path),
        ]
    if exe is None or pdb_dir is None:
        raise ResolverError(
            "exe and pdb_dir are required for executable extraction",
            WebSessionErrorCode.SYMBOL_BLENDER_EXE_NOT_FOUND,
        )
    return [
        str(tool),
        "--exe",
        str(exe),
        "--pdb-dir",
        str(pdb_dir),
    ]


def _extractor_stdout_payload(completed: subprocess.CompletedProcess[str]) -> JsonDict | None:
    if not completed.stdout.strip():
        return None
    try:
        payload = json.loads(completed.stdout)
    except JSONDecodeError as exc:
        raise ResolverError(
            f"extractor returned invalid JSON: {exc}",
            WebSessionErrorCode.SYMBOL_EXTRACTOR_INVALID_JSON,
        ) from exc
    return _json_dict(cast(JsonValue, payload), "extractor payload")


def _run_extractor_process(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="backslashreplace",
            timeout=EXTRACT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise ResolverError(
            f"symbol extractor exceeded {EXTRACT_TIMEOUT_SECONDS} seconds",
            WebSessionErrorCode.SYMBOL_EXTRACTOR_TIMEOUT,
        ) from exc
    except OSError as exc:
        raise ResolverError(
            f"could not start symbol extractor: {exc}",
            WebSessionErrorCode.SYMBOL_EXTRACTOR_START_FAILED,
        ) from exc


def _nonzero_extractor_payload(
    completed: subprocess.CompletedProcess[str],
    raw: JsonDict | None,
    *,
    allow_failure_payload: bool,
) -> JsonDict:
    if raw is not None and allow_failure_payload:
        return raw
    if raw is not None:
        error_code = raw.get("error_code")
        if isinstance(error_code, str) and error_code in _STRUCTURED_EXTRACTOR_FAILURES:
            return raw
    message = completed.stderr.strip()
    if not message and raw is not None:
        message = json.dumps(raw, ensure_ascii=False)
    raise ResolverError(message or "extractor failed", WebSessionErrorCode.SYMBOL_EXTRACTOR_FAILED)


def _validated_extractor_payload(
    completed: subprocess.CompletedProcess[str],
    raw: JsonDict | None,
    *,
    allow_failure_payload: bool,
) -> JsonDict:
    if completed.returncode != 0:
        return _nonzero_extractor_payload(completed, raw, allow_failure_payload=allow_failure_payload)
    if raw is None:
        raise ResolverError("extractor returned empty stdout", WebSessionErrorCode.SYMBOL_EXTRACTOR_INVALID_JSON)
    if (
        raw.get("ok") is not True
        and raw.get("error_code") not in _STRUCTURED_EXTRACTOR_FAILURES
        and not allow_failure_payload
    ):
        raise ResolverError(json.dumps(raw, ensure_ascii=False), WebSessionErrorCode.SYMBOL_EXTRACTOR_FAILED)
    return raw


def run_extractor(
    exe: Path | None,
    pdb_dir: Path | None,
    tool_root: Path,
    *,
    pdb_path: Path | None = None,
    allow_failure_payload: bool = False,
) -> JsonDict:
    command = _extractor_command(exe, pdb_dir, tool_root, pdb_path=pdb_path)
    completed = _run_extractor_process(command)
    raw = _extractor_stdout_payload(completed)
    return _validated_extractor_payload(completed, raw, allow_failure_payload=allow_failure_payload)


def emit_failure(error: ResolverError, started: float) -> None:
    message = str(error)
    error_code = error.code or WebSessionErrorCode.SYMBOL_RESOLUTION_FAILED.value
    write_stdout_json(
        {
            "ok": False,
            "error": "ResolverError",
            "error_code": error_code,
            "message": message,
            "resolver_elapsed_ms": int(round((time.perf_counter() - started) * 1000)),
        }
    )


def _emit_diagnostic_pdb_path(diagnostic_pdb_path: Path, tool_root: Path) -> int:
    raw = run_extractor(
        None,
        None,
        tool_root,
        pdb_path=diagnostic_pdb_path,
        allow_failure_payload=True,
    )
    raw["source"] = "pdb_path"
    raw["diagnostic"] = True
    raw["trusted"] = False
    write_stdout_json(raw)
    return 0 if raw.get("ok") is True else 1


def _emit_cached_result(cpath: Path, identity: PeRsdsIdentity, started: float) -> bool:
    if not cpath.is_file():
        return False
    cached = read_json(cpath)
    try:
        _payload.validate_cache_metadata(
            cached,
            cache_format_version=CACHE_FORMAT_VERSION,
            extractor_build_version=DEFAULT_EXTRACTOR_BUILD,
        )
        parsed = _payload.payload_from_entry(cached, identity, label="cache")
    except SymbolPayloadError as exc:
        _raise_payload_error(exc)
    emit("cache", identity, parsed.symbols, parsed.offsets, parsed.constants, started, {"cache": str(cpath)})
    return True


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe")
    parser.add_argument("--pdb-dir")
    parser.add_argument("--tool-root", default=str(TOOL_ROOT))
    parser.add_argument("--cache-dir")
    parser.add_argument("--pdb-path")
    parser.add_argument("--mode", choices=("auto", "identity", "extract"), default="auto")
    parser.add_argument("--no-extract", action="store_true")
    return parser.parse_args()


def _resolver_request(args: argparse.Namespace) -> _ResolverRequest:
    exe_arg = cast(str | None, args.exe)
    exe = Path(exe_arg).resolve() if exe_arg else None
    pdb_dir_arg = cast(str | None, args.pdb_dir)
    return _ResolverRequest(
        exe=exe,
        pdb_dir=Path(pdb_dir_arg).resolve() if pdb_dir_arg else (exe.parent if exe is not None else None),
        tool_root=Path(cast(str, args.tool_root)).resolve(),
        cache_dir=Path(cast(str, args.cache_dir)).resolve() if args.cache_dir else default_cache_dir(),
        diagnostic_pdb_path=Path(cast(str, args.pdb_path)).resolve() if args.pdb_path else None,
        mode=cast(str, args.mode),
        no_extract=cast(bool, args.no_extract),
    )


def _extract_and_emit(request: _ResolverRequest, identity: PeRsdsIdentity, cpath: Path, started: float) -> int:
    if request.exe is None or request.pdb_dir is None:
        raise AssertionError("validated resolver request is incomplete")
    raw = run_extractor(request.exe, request.pdb_dir, request.tool_root)
    extractor_elapsed = raw.get("elapsed_ms")
    extra: JsonDict = {"cache": str(cpath)}
    if isinstance(extractor_elapsed, int):
        extra["extractor_elapsed_ms"] = extractor_elapsed
    try:
        parsed = _payload.payload_from_extractor(raw, extractor_build_version=DEFAULT_EXTRACTOR_BUILD)
        constants = require_complete_constants(parsed.constants)
        cache_payload = _payload.cache_payload(
            identity=identity,
            symbols=parsed.symbols,
            offsets=parsed.offsets,
            constants=constants,
            exe_path=request.exe,
            pdb_dir=request.pdb_dir,
            constant_source=parsed.constant_source,
            cache_format_version=CACHE_FORMAT_VERSION,
            extractor_build_version=DEFAULT_EXTRACTOR_BUILD,
        )
    except SymbolPayloadError as exc:
        _raise_payload_error(exc)
    extra["constant_source"] = parsed.constant_source
    write_json(cpath, cache_payload)
    emit("extract", identity, parsed.symbols, parsed.offsets, constants, started, extra)
    return 0


def _run_request(request: _ResolverRequest, started: float) -> int:
    if request.diagnostic_pdb_path is not None:
        return _emit_diagnostic_pdb_path(request.diagnostic_pdb_path, request.tool_root)
    if request.exe is None or request.pdb_dir is None:
        raise ResolverError(
            "--exe is required unless --pdb-path is used",
            WebSessionErrorCode.SYMBOL_BLENDER_EXE_NOT_FOUND,
        )
    identity = read_pe_rsds(request.exe)
    if request.mode == "identity":
        emit("identity", identity, {}, {}, {}, started)
        return 0
    cpath = cache_path(request.cache_dir, identity, DEFAULT_TARGET_SET)
    if request.mode == "auto" and _emit_cached_result(cpath, identity, started):
        return 0
    if request.no_extract:
        raise ResolverError(
            "no cache entry matched, and extraction is disabled",
            WebSessionErrorCode.SYMBOL_RESOLUTION_FAILED,
        )
    return _extract_and_emit(request, identity, cpath, started)


def main() -> int:
    args = _parse_args()

    started = time.perf_counter()
    request = _resolver_request(args)
    try:
        return _run_request(request, started)
    except ResolverError as exc:
        emit_failure(exc, started)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
