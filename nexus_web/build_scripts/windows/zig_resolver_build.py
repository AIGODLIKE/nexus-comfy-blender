"""Pinned Zig resolver build driver.

Builds the pure-Zig blender_symbol_extractor from the pinned toolchain and
vendored Zydis, then audits the artifact. Shared by verify_native_compile
(verification builds) and install_local_runtime (delivery builds). The
driver never probes for MSVC, Windows SDK, CMake, Ninja, or a system
Zig; every build input is pinned by zig/toolchain.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict, cast

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from nexus_web.build_scripts._shared.repo import write_line as _write  # noqa: E402
from nexus_web.build_scripts._shared.runtime_inputs import input_digest, resolver_input_files  # noqa: E402
from nexus_web.build_scripts.windows.zig_resolver_artifact import (  # noqa: E402
    EXPECTED_IMPORT_DLLS as _EXPECTED_IMPORT_DLLS,
)
from nexus_web.build_scripts.windows.zig_resolver_artifact import (
    audit_artifact as _audit_artifact,
)
from nexus_web.build_scripts.windows.zig_resolver_errors import ResolverBuildError  # noqa: E402
from nexus_web.build_scripts.windows.zig_tree_identity import (  # noqa: E402
    ZigTreeIdentityError,
    tree_content_identity,
)

_RESOLVER_ROOT = _REPO_ROOT / "nexus_web" / "native" / "symbols" / "blender_pdb_resolver"
_ZIG_PROJECT_ROOT = _RESOLVER_ROOT / "zig"
_TOOLCHAIN_JSON = _ZIG_PROJECT_ROOT / "toolchain.json"
_EXTRACTOR_NAME = "blender_symbol_extractor.exe"


@dataclass(frozen=True, slots=True)
class ResolverBuildResult:
    exe_path: Path
    proof_path: Path
    sha256: str
    size: int
    imported_dlls: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ZigIdentity:
    version: str
    exe_path: Path
    exe_sha256: str
    lib_dir: Path
    std_dir: Path
    lib_file_count: int
    lib_content_sha256: str


class _ZigToolchainEntry(TypedDict):
    version: str
    filename: str
    url: str
    exe_size: int
    exe_sha256: str
    lib_file_count: int
    lib_content_sha256: str


class _ZydisFileEntry(TypedDict):
    size: int
    sha256: str


class _ZydisToolchainEntry(TypedDict):
    files: dict[str, _ZydisFileEntry]


class _Toolchain(TypedDict):
    zig: _ZigToolchainEntry
    zydis: _ZydisToolchainEntry


def _load_toolchain() -> _Toolchain:
    try:
        raw: object = json.loads(_TOOLCHAIN_JSON.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResolverBuildError(f"toolchain.json unreadable: {_TOOLCHAIN_JSON}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ResolverBuildError("toolchain.json must be a schema-1 object")
    payload = cast(dict[str, object], raw)
    if payload.get("schema") != 1:
        raise ResolverBuildError("toolchain.json must be a schema-1 object")
    zig_raw = payload.get("zig")
    zydis_raw = payload.get("zydis")
    if not isinstance(zig_raw, dict) or not isinstance(zydis_raw, dict):
        raise ResolverBuildError("toolchain.json is missing Zig or Zydis identity")
    zig = cast(dict[str, object], zig_raw)
    zydis = cast(dict[str, object], zydis_raw)
    zig_types: dict[str, type[object]] = {
        "version": str,
        "filename": str,
        "url": str,
        "exe_size": int,
        "exe_sha256": str,
        "lib_file_count": int,
        "lib_content_sha256": str,
    }
    if any(not isinstance(zig.get(name), expected_type) for name, expected_type in zig_types.items()):
        raise ResolverBuildError("toolchain.json contains an invalid Zig identity")
    files_raw = zydis.get("files")
    if not isinstance(files_raw, dict) or not files_raw:
        raise ResolverBuildError("toolchain.json contains an invalid Zydis identity")
    files = cast(dict[str, object], files_raw)
    for entry_raw in files.values():
        if not isinstance(entry_raw, dict):
            raise ResolverBuildError("toolchain.json contains an invalid Zydis file identity")
        entry = cast(dict[str, object], entry_raw)
        if not isinstance(entry.get("size"), int) or not isinstance(entry.get("sha256"), str):
            raise ResolverBuildError("toolchain.json contains an invalid Zydis file identity")
    return cast(_Toolchain, payload)


def _zig_exe(toolchain: _Toolchain) -> Path:
    filename = toolchain["zig"]["filename"]
    if not filename.endswith(".zip"):
        raise ResolverBuildError(f"unexpected Zig filename in toolchain.json: {filename}")
    tree_name = filename[: -len(".zip")]
    exe = _REPO_ROOT / "Zig" / tree_name / "zig.exe"
    if not exe.is_file():
        raise ResolverBuildError(
            f"pinned Zig toolchain is missing: {exe}\n"
            f"adopt Zig {toolchain['zig']['version']} per toolchain.json (url: {toolchain['zig']['url']})"
        )
    return exe


def _verify_zig_identity(exe: Path, toolchain: _Toolchain) -> ZigIdentity:
    _reject_zig_environment_overrides()
    expected_entry = toolchain["zig"]
    actual_size = exe.stat().st_size
    actual_sha256 = _sha256(exe)
    if actual_size != expected_entry["exe_size"] or actual_sha256 != expected_entry["exe_sha256"]:
        raise ResolverBuildError(
            "pinned Zig executable identity drifted "
            f"(size {actual_size} vs {expected_entry['exe_size']}, "
            f"sha256 {actual_sha256} vs {expected_entry['exe_sha256']})"
        )
    version, lib_dir, std_dir = _run_and_verify_zig_identity(exe, expected_entry["version"])
    lib_file_count, lib_content_sha256 = _tree_content_identity(lib_dir)
    if lib_file_count != expected_entry["lib_file_count"] or lib_content_sha256 != expected_entry["lib_content_sha256"]:
        raise ResolverBuildError(
            "pinned Zig library tree identity drifted "
            f"(files {lib_file_count} vs {expected_entry['lib_file_count']}, "
            f"sha256 {lib_content_sha256} vs {expected_entry['lib_content_sha256']})"
        )
    return ZigIdentity(
        version=version,
        exe_path=exe.resolve(),
        exe_sha256=actual_sha256,
        lib_dir=lib_dir,
        std_dir=std_dir,
        lib_file_count=lib_file_count,
        lib_content_sha256=lib_content_sha256,
    )


def _reject_zig_environment_overrides() -> None:
    for name in (
        "ZIG_LIB_DIR",
        "ZIG_BUILD_RUNNER",
        "ZIG_VERBOSE_LINK",
        "ZIG_VERBOSE_CC",
        "ZIG_LOCAL_CACHE_DIR",
        "ZIG_GLOBAL_CACHE_DIR",
    ):
        if os.environ.get(name):
            raise ResolverBuildError(f"environment override {name} is not allowed for the official resolver build")


def _run_and_verify_zig_identity(exe: Path, expected_version: str) -> tuple[str, Path, Path]:
    try:
        version_proc = subprocess.run(
            [str(exe), "version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            cwd=_REPO_ROOT,
        )
        env_proc = subprocess.run(
            [str(exe), "env"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            cwd=_REPO_ROOT,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ResolverBuildError(f"cannot run pinned zig: {exc}") from exc
    version = version_proc.stdout.strip()
    if version_proc.returncode != 0 or version != expected_version:
        raise ResolverBuildError(f"pinned zig reports version {version!r}, expected {expected_version!r}")
    if env_proc.returncode != 0:
        raise ResolverBuildError(f"pinned zig env failed: {env_proc.stderr.strip()}")
    zig_exe = _zig_env_path(env_proc.stdout, "zig_exe")
    lib_dir = _zig_env_path(env_proc.stdout, "lib_dir")
    std_dir = _zig_env_path(env_proc.stdout, "std_dir")
    expected_root = exe.parent.resolve()
    if zig_exe.resolve() != exe.resolve():
        raise ResolverBuildError(f"zig env reports a different executable: {zig_exe}")
    for label, path in (("lib_dir", lib_dir), ("std_dir", std_dir)):
        resolved = path.resolve()
        if not resolved.is_dir() or not resolved.is_relative_to(expected_root):
            raise ResolverBuildError(f"zig env {label} escapes the pinned distribution: {path}")
    if std_dir.resolve() != (lib_dir / "std").resolve():
        raise ResolverBuildError(f"zig env std_dir is not the pinned lib/std directory: {std_dir}")
    return version, lib_dir.resolve(), std_dir.resolve()


def _zig_env_path(output: str, field: str) -> Path:
    prefix = f'.{field} = "'
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if line.startswith(prefix) and line.endswith('",'):
            encoded = line[len(prefix) : -2]
            try:
                value = cast(str, json.loads(f'"{encoded}"'))
            except json.JSONDecodeError as exc:
                raise ResolverBuildError(f"zig env field {field} is malformed") from exc
            path = Path(value)
            return path if path.is_absolute() else _REPO_ROOT / path
    raise ResolverBuildError(f"zig env omitted required field {field}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tree_content_identity(root: Path) -> tuple[int, str]:
    try:
        return tree_content_identity(root)
    except ZigTreeIdentityError as exc:
        raise ResolverBuildError(str(exc)) from exc


def _verify_vendored_zydis(toolchain: _Toolchain) -> None:
    for name, expected in toolchain["zydis"]["files"].items():
        path = _ZIG_PROJECT_ROOT / "vendor" / "zydis" / name
        if not path.is_file():
            raise ResolverBuildError(f"vendored Zydis file is missing: {path}")
        size = path.stat().st_size
        digest = _sha256(path)
        if size != expected["size"] or digest != expected["sha256"]:
            raise ResolverBuildError(
                f"vendored Zydis file {name} drifted (size {size} vs {expected['size']}, "
                f"sha256 {digest} vs {expected['sha256']}); update toolchain.json intentionally"
            )


def _resolver_source_identity() -> dict[str, object]:
    files = resolver_input_files(_REPO_ROOT)
    if not files:
        raise ResolverBuildError("resolver source inventory is empty")
    return {"content_sha256": input_digest(files), "file_count": len(files), "files": dict(files)}


def _verify_generated_targets() -> None:
    generator = _ZIG_PROJECT_ROOT / "tools" / "generate_targets.py"
    try:
        proc = subprocess.run(
            [sys.executable, str(generator), "--check"],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ResolverBuildError(f"generated target reconciliation could not complete: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise ResolverBuildError(f"generated resolver targets are stale: {detail[-3000:]}")


def _run_zig_build(zig: Path, build_root: Path) -> Path:
    global_cache = build_root / "zig-global"
    local_cache = build_root / "zig-local"
    prefix = build_root / "zig-out"
    env = dict(os.environ)
    env["ZIG_GLOBAL_CACHE_DIR"] = str(global_cache)
    env["ZIG_LOCAL_CACHE_DIR"] = str(local_cache)
    command = [str(zig), "build", "--prefix", str(prefix)]
    proc = subprocess.run(
        command,
        cwd=_ZIG_PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    if proc.returncode != 0:
        raise ResolverBuildError(f"zig build failed ({proc.returncode}):\n{proc.stderr[-4000:]}")
    exe = prefix / "bin" / _EXTRACTOR_NAME
    if not exe.is_file():
        raise ResolverBuildError(f"zig build did not produce {exe}")
    return exe


def _proof_sections(proof: dict[str, object]) -> tuple[dict[str, object], ...]:
    artifact = proof.get("artifact")
    build = proof.get("build")
    reproducible = proof.get("reproducible_builds")
    source = proof.get("source")
    toolchain_proof = proof.get("toolchain")
    if not all(isinstance(item, dict) for item in (artifact, build, reproducible, source, toolchain_proof)):
        raise ResolverBuildError("resolver build proof is missing a required identity section")
    return tuple(cast(dict[str, object], item) for item in (artifact, build, reproducible, source, toolchain_proof))


def _validate_proof_artifact(exe: Path, proof: dict[str, object], sections: tuple[dict[str, object], ...]) -> None:
    artifact, build, reproducible, _, _ = sections
    try:
        actual_hash = _sha256(exe)
        actual_size = exe.stat().st_size
    except OSError as exc:
        raise ResolverBuildError(f"resolver executable is unreadable: {exe}: {exc}") from exc
    if artifact.get("sha256") != actual_hash or artifact.get("size") != actual_size:
        raise ResolverBuildError("resolver build proof does not match the executable")
    if reproducible.get("count") != 2 or reproducible.get("sha256") != actual_hash:
        raise ResolverBuildError("resolver build proof does not establish two identical builds")
    expected_build = {
        "cpu_baseline": "x86_64_v2",
        "optimize": "ReleaseSafe",
        "target": "x86_64-windows-gnu",
    }
    if any(build.get(key) != value for key, value in expected_build.items()):
        raise ResolverBuildError("resolver build proof does not identify the required target configuration")
    imports = proof.get("imports")
    if not isinstance(imports, list):
        raise ResolverBuildError("resolver build proof does not contain the exact import identity")
    import_names: list[str] = []
    for name in cast(list[object], imports):
        if not isinstance(name, str):
            raise ResolverBuildError("resolver build proof does not contain the exact import identity")
        import_names.append(name)
    if len(import_names) != len(_EXPECTED_IMPORT_DLLS) or {name.lower() for name in import_names} != set(
        _EXPECTED_IMPORT_DLLS
    ):
        raise ResolverBuildError("resolver build proof does not contain the exact import identity")


def _validate_proof_inputs(sections: tuple[dict[str, object], ...]) -> None:
    _, _, _, source, toolchain_proof = sections
    current_source = _resolver_source_identity()
    if source != current_source:
        raise ResolverBuildError("resolver build proof does not match the current source inputs")
    pinned = _load_toolchain()
    zig_exe = _zig_exe(pinned).resolve(strict=True)
    expected_lib = (zig_exe.parent / "lib").resolve(strict=True)
    expected_std = (expected_lib / "std").resolve(strict=True)
    actual_lib_file_count, actual_lib_content_sha256 = _tree_content_identity(expected_lib)
    if (
        toolchain_proof.get("zig_version") != pinned["zig"]["version"]
        or toolchain_proof.get("zig_exe") != str(zig_exe)
        or toolchain_proof.get("zig_exe_sha256") != pinned["zig"]["exe_sha256"]
        or toolchain_proof.get("lib_dir") != str(expected_lib)
        or toolchain_proof.get("std_dir") != str(expected_std)
        or toolchain_proof.get("lib_file_count") != pinned["zig"]["lib_file_count"]
        or toolchain_proof.get("lib_content_sha256") != pinned["zig"]["lib_content_sha256"]
        or actual_lib_file_count != pinned["zig"]["lib_file_count"]
        or actual_lib_content_sha256 != pinned["zig"]["lib_content_sha256"]
        or toolchain_proof.get("zydis") != pinned["zydis"]["files"]
    ):
        raise ResolverBuildError("resolver build proof does not match the pinned toolchain identity")


def validate_resolver_build_proof(exe: Path, proof_path: Path) -> None:
    try:
        raw: object = json.loads(proof_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResolverBuildError(f"resolver build proof is unreadable: {proof_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ResolverBuildError("resolver build proof must be a JSON object")
    proof = cast(dict[str, object], raw)
    if type(proof.get("schema_version")) is not int or proof["schema_version"] != 2:
        raise ResolverBuildError("resolver build proof has an unsupported schema")
    sections = _proof_sections(proof)
    _validate_proof_artifact(exe, proof, sections)
    _validate_proof_inputs(sections)


def build_resolver(*, cache_root: Path, output: Path, proof_path: Path) -> ResolverBuildResult:
    """Build twice in isolation, prove reproducibility, and audit the artifact."""
    cache_root = cache_root.resolve()
    output = output.resolve()
    proof_path = proof_path.resolve()
    toolchain = _load_toolchain()
    _verify_generated_targets()
    zig = _zig_exe(toolchain)
    zig_identity = _verify_zig_identity(zig, toolchain)
    _verify_vendored_zydis(toolchain)
    source_identity = _resolver_source_identity()
    cache_root.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(prefix="resolver-build-a-", dir=cache_root) as first_dir,
        tempfile.TemporaryDirectory(prefix="resolver-build-b-", dir=cache_root) as second_dir,
    ):
        first_exe = _run_zig_build(zig, Path(first_dir))
        second_exe = _run_zig_build(zig, Path(second_dir))
        first_bytes = first_exe.read_bytes()
        second_bytes = second_exe.read_bytes()
        if first_bytes != second_bytes:
            raise ResolverBuildError(
                "two isolated ReleaseSafe builds are not byte-for-byte reproducible "
                f"({_sha256(first_exe)} != {_sha256(second_exe)})"
            )
        imported = _audit_artifact(first_exe)
        second_imported = _audit_artifact(second_exe)
        if imported != second_imported:
            raise ResolverBuildError("reproducible builds reported different import ordering")
        if _resolver_source_identity() != source_identity:
            raise ResolverBuildError("resolver source inputs changed during the reproducibility build")
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(first_exe, output)
    _audit_artifact(output)
    final_sha = _sha256(output)
    proof = {
        "schema_version": 2,
        "artifact": {"path": str(output), "sha256": final_sha, "size": output.stat().st_size},
        "build": {
            "command": [str(zig_identity.exe_path), "build", "--prefix", "<isolated-prefix>"],
            "cpu_baseline": "x86_64_v2",
            "optimize": "ReleaseSafe",
            "target": "x86_64-windows-gnu",
        },
        "imports": list(imported),
        "reproducible_builds": {"count": 2, "sha256": final_sha},
        "source": source_identity,
        "toolchain": {
            "lib_dir": str(zig_identity.lib_dir),
            "lib_content_sha256": zig_identity.lib_content_sha256,
            "lib_file_count": zig_identity.lib_file_count,
            "std_dir": str(zig_identity.std_dir),
            "zig_exe": str(zig_identity.exe_path),
            "zig_exe_sha256": zig_identity.exe_sha256,
            "zig_version": zig_identity.version,
            "zydis": toolchain["zydis"]["files"],
        },
    }
    proof_path.parent.mkdir(parents=True, exist_ok=True)
    proof_path.write_text(json.dumps(proof, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    validate_resolver_build_proof(output, proof_path)
    return ResolverBuildResult(
        exe_path=output,
        proof_path=proof_path,
        sha256=final_sha,
        size=output.stat().st_size,
        imported_dlls=tuple(imported),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-root", required=True, type=Path, help="cache root for zig caches and zig-out prefix")
    parser.add_argument("--output", required=True, type=Path, help="final extractor exe path")
    parser.add_argument("--proof", required=True, type=Path, help="resolver reproducibility/build proof JSON")
    args = parser.parse_args(argv)
    try:
        result = build_resolver(cache_root=args.cache_root, output=args.output, proof_path=args.proof)
    except ResolverBuildError as exc:
        _write(f"未验证原因: {exc}")
        return 2
    _write(
        json.dumps(
            {
                "exe": str(result.exe_path),
                "proof": str(result.proof_path),
                "sha256": result.sha256,
                "size": result.size,
                "imported_dlls": list(result.imported_dlls),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
