"""Freeze the actual inputs of a local macOS native build."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from nexus_web.build_scripts._shared.runtime_inputs import freeze_runtime_inputs, input_digest, repository_paths
from nexus_web.build_scripts.generators.release_version import read_manifest_release_version
from nexus_web.cef.version_config import MACOS_CEF_PLATFORM_KEY, load_cef_build_config
from nexus_web.contracts.json import JSONValue, is_object_mapping, stable_json_file_text
from nexus_web.runtime.availability.package.file_operations import sha256_file
from nexus_web.runtime.availability.package.macos_identity import MacOSRuntimeIdentityExpectation

_GENERATED_CHECK = """
import sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
from nexus_web.build_scripts.generators import embedded_sources, helper_protocols, native_contracts, release_version
release_version.assert_release_version_current(repo_root=root)
checks = (embedded_sources.generated_sources_are_current,
          helper_protocols.helper_protocol_outputs_are_current,
          native_contracts.native_contract_headers_are_current)
if not all(check() for check in checks):
    raise SystemExit(2)
import json
from dataclasses import asdict
from nexus_web.runtime.availability.package.macos_identity import expected_macos_runtime_identity
print(json.dumps(asdict(expected_macos_runtime_identity())))
"""
_OVERRIDES = (
    "CC",
    "CXX",
    "OBJC",
    "OBJCXX",
    "CFLAGS",
    "CXXFLAGS",
    "CPPFLAGS",
    "LDFLAGS",
    "OBJCFLAGS",
    "OBJCXXFLAGS",
    "ARCHFLAGS",
    "SDKROOT",
    "MACOSX_DEPLOYMENT_TARGET",
    "CMAKE_TOOLCHAIN_FILE",
    "CMAKE_PREFIX_PATH",
    "CPATH",
    "C_INCLUDE_PATH",
    "CPLUS_INCLUDE_PATH",
    "LIBRARY_PATH",
    "CCC_OVERRIDE_OPTIONS",
    *(f"CMAKE_{language}_{kind}_LAUNCHER" for language in ("C", "CXX", "OBJCXX") for kind in ("COMPILER", "LINKER")),
)
BUILD_RECORD_NAME = "nexus_macos_build_inputs.json"


@dataclass(frozen=True, slots=True)
class MacOSToolchain:
    cc: Path
    cxx: Path
    sdk: Path
    sdk_version: str
    cmake: Path
    ninja: Path


@dataclass(frozen=True, slots=True)
class MacOSBuildInputs:
    toolchain: MacOSToolchain
    native_sha256: str
    package_sha256: str
    verification_sha256: str
    external: tuple[tuple[str, str], ...]
    config: str
    source_identity: str
    source_manifest_sha256: str
    framework_version: str
    compatibility: MacOSRuntimeIdentityExpectation
    external_materials: tuple[tuple[str, str], ...] = ()

    @property
    def native_identity(self) -> str:
        return input_digest((("source", self.native_sha256), ("config", self.config), *self.external))

    def payload(self) -> dict[str, JSONValue]:
        return {
            "schema_version": 1,
            "platform": "macos",
            "arch": "arm64",
            "config": self.config,
            "native_identity": self.native_identity,
            "native_inputs_sha256": self.native_sha256,
            "package_inputs_sha256": self.package_sha256,
            "verification_inputs_sha256": self.verification_sha256,
            "sdk_version": self.toolchain.sdk_version,
            "source_identity": self.source_identity,
            "source_manifest_sha256": self.source_manifest_sha256,
            "framework_version": self.framework_version,
            "cef_version": self.compatibility.cef_version,
            "chromium_version": self.compatibility.chromium_version,
            "web_protocol": self.compatibility.web_protocol,
            "bridge_abi": self.compatibility.bridge_abi,
            "external_inputs": dict(self.external),
            "external_materials": dict(self.external_materials),
        }


def assert_macos_generated_sources_current(repo_root: Path) -> MacOSRuntimeIdentityExpectation:
    """Read the target checkout in a fresh interpreter, including its Python values."""
    with tempfile.TemporaryDirectory(prefix="nexus-macos-generated-") as pycache:
        result = subprocess.run(
            (sys.executable, "-I", "-B", "-X", f"pycache_prefix={pycache}", "-c", _GENERATED_CHECK, str(repo_root)),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    if result.returncode:
        raise ValueError("macOS generated outputs are stale or cannot be checked from the target source.")
    values: object = json.loads(result.stdout)
    if not is_object_mapping(values):
        raise ValueError("Cannot read macOS build compatibility from the target source.")
    cef, chromium, protocol, abi = (
        values.get(key) for key in ("cef_version", "chromium_version", "web_protocol", "bridge_abi")
    )
    if not isinstance(cef, str) or not isinstance(chromium, str) or type(protocol) is not int or type(abi) is not int:
        raise ValueError("Invalid macOS build compatibility in the target source.")
    return MacOSRuntimeIdentityExpectation(cef, chromium, protocol, abi)


def _tool_output(*command: str) -> str:
    result = subprocess.run(command, capture_output=True, text=True, check=True, timeout=30)
    return result.stdout.strip()


def selected_macos_toolchain() -> MacOSToolchain:
    overrides = tuple(name for name in _OVERRIDES if os.environ.get(name))
    if overrides:
        raise ValueError("Unrecorded macOS compiler overrides are not supported: " + ", ".join(overrides))
    cmake, ninja = shutil.which("cmake"), shutil.which("ninja")
    if cmake is None or ninja is None:
        raise ValueError("macOS native builds require CMake and Ninja.")
    return MacOSToolchain(
        cc=Path(_tool_output("xcrun", "--sdk", "macosx", "--find", "clang")).resolve(strict=True),
        cxx=Path(_tool_output("xcrun", "--sdk", "macosx", "--find", "clang++")),
        sdk=Path(_tool_output("xcrun", "--sdk", "macosx", "--show-sdk-path")).resolve(strict=True),
        sdk_version=_tool_output("xcrun", "--sdk", "macosx", "--show-sdk-version"),
        cmake=Path(cmake).resolve(strict=True),
        ninja=Path(ninja).resolve(strict=True),
    )


def _tree_digest(root: Path) -> str:
    """Hash canonical files and link targets without traversing directory aliases."""
    if not root.exists():
        raise ValueError(f"macOS build input is missing: {root}")
    root = root.resolve(strict=True)
    entries: list[tuple[str, str]] = []
    paths = root.rglob("*") if root.is_dir() else (root,)
    for path in paths:
        relative = path.relative_to(root).as_posix() if path != root else root.name
        if path.is_symlink():
            if not path.resolve(strict=True).is_relative_to(root):
                raise ValueError(f"macOS build input link resolves outside its recorded tree: {path}")
            entries.append((relative, "symlink:" + os.readlink(path)))
        elif path.is_file():
            entries.append((relative, f"{path.stat().st_mode & 0o777:o}:" + sha256_file(path)))
    if not entries:
        raise ValueError(f"macOS build input is empty: {root}")
    return input_digest(tuple(sorted(entries)))


def source_provenance(repo_root: Path, produced_outputs: tuple[Path, ...] = ()) -> tuple[str, str, str]:
    produced = {path.resolve() for path in produced_outputs}
    manifest = input_digest(
        tuple(
            (name, sha256_file(repo_root / name))
            for name in repository_paths(repo_root)
            if (repo_root / name).is_file() and (repo_root / name).resolve() not in produced
        )
    )
    revision = (
        _tool_output("git", "-C", str(repo_root), "rev-parse", "HEAD") if (repo_root / ".git").exists() else "archive"
    )
    return revision + "+sha256:" + manifest, manifest, read_manifest_release_version(repo_root=repo_root).text


def freeze_macos_build_inputs(
    repo_root: Path,
    *,
    toolchain: MacOSToolchain,
    config: str,
    cef_root: Path | None = None,
    produced_outputs: tuple[Path, ...] = (),
) -> MacOSBuildInputs:
    compatibility = assert_macos_generated_sources_current(repo_root)
    source = freeze_runtime_inputs(
        repo_root, "macos", target="bridge" if config == "bridge" else "broker" if config == "broker" else "runtime"
    )
    produced = {path.resolve() for path in produced_outputs}
    package = tuple((name, digest) for name, digest in source.package if (repo_root / name).resolve() not in produced)
    provenance = source_provenance(repo_root, produced_outputs)
    roots = {
        "compiler": toolchain.cxx,
        "c-compiler": toolchain.cc,
        "compiler-resources": toolchain.cxx.parent.parent / "lib" / "clang",
        "compiler-includes": toolchain.cxx.parent.parent / "include",
        "link-time-library": toolchain.cxx.parent.parent / "lib" / "libLTO.dylib",
        "sdk": toolchain.sdk,
    }
    for name in ("ld", "ar", "ranlib"):
        roots[name] = Path(_tool_output("xcrun", "--sdk", "macosx", "--find", name)).resolve(strict=True)
    if cef_root is not None:
        modules = tuple((toolchain.cmake.parent.parent / "share").glob("cmake*/Modules"))
        if len(modules) != 1:
            raise ValueError("Cannot identify the selected CMake module directory.")
        roots.update({"cmake": toolchain.cmake, "cmake-modules": modules[0], "ninja": toolchain.ninja})
        expected = load_cef_build_config(
            MACOS_CEF_PLATFORM_KEY, config_path=repo_root / "nexus_web" / "cef" / "cef_version.toml"
        ).cef_version
        header = (cef_root / "include" / "cef_version.h").read_text(encoding="utf-8")
        if re.search(r'^#define CEF_VERSION "' + re.escape(expected) + '"$', header, re.MULTILINE) is None:
            raise ValueError("Selected macOS CEF SDK does not match the pinned version.")
        roots.update({"cef-" + name: cef_root / name for name in ("cmake", "include", "libcef_dll")})
        roots["cef-framework"] = cef_root / config / "Chromium Embedded Framework.framework"
    return MacOSBuildInputs(
        toolchain,
        input_digest(source.native),
        input_digest(package),
        input_digest(source.verification),
        tuple((name, _tree_digest(path)) for name, path in sorted(roots.items())),
        config,
        *provenance,
        compatibility,
        ()
        if cef_root is None
        else tuple((name, _tree_digest(cef_root / name)) for name in ("LICENSE.txt", "CREDITS.html")),
    )


def assert_macos_build_inputs_unchanged(
    repo_root: Path,
    expected: MacOSBuildInputs,
    *,
    cef_root: Path | None = None,
    produced_outputs: tuple[Path, ...] = (),
) -> None:
    current = freeze_macos_build_inputs(
        repo_root,
        toolchain=selected_macos_toolchain(),
        config=expected.config,
        cef_root=cef_root,
        produced_outputs=produced_outputs,
    )
    if current != expected:
        raise ValueError("macOS build inputs changed during the build; no candidate was sealed.")


def write_macos_build_record(path: Path, inputs: MacOSBuildInputs, outputs: tuple[Path, ...]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = inputs.payload()
    payload["outputs"] = {str(index): _tree_digest(output) for index, output in enumerate(outputs)}
    path.write_text(stable_json_file_text(payload), encoding="utf-8")


def cmake_build_paths_match(build_dir: Path, source_dir: Path, cef_root: Path) -> bool:
    expected = {"CMAKE_CACHEFILE_DIR": build_dir, "CMAKE_HOME_DIRECTORY": source_dir, "CEF_ROOT": cef_root}
    values: dict[str, Path] = {}
    for line in (build_dir / "CMakeCache.txt").read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        name = key.partition(":")[0]
        if separator and name in expected:
            values[name] = Path(value)
    return all(name in values and values[name].resolve() == path.resolve() for name, path in expected.items())


def native_build_is_current(path: Path, inputs: MacOSBuildInputs, outputs: tuple[Path, ...]) -> bool:
    if not path.is_file():
        return False
    payload: object = json.loads(path.read_text(encoding="utf-8"))
    return (
        is_object_mapping(payload)
        and payload.get("native_identity") == inputs.native_identity
        and all(output.exists() for output in outputs)
        and payload.get("outputs") == {str(index): _tree_digest(output) for index, output in enumerate(outputs)}
    )
