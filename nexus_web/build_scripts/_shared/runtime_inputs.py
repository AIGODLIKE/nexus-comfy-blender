"""Content inputs for native builds, package assembly and verification.

This is a build contract, independent of QA's conservative change routing.
Source revisions and framework releases describe provenance, not reuse.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

RuntimePlatform = Literal["windows", "macos"]
InputRole = Literal["native", "package", "verification"]
NativeTarget = Literal["runtime", "bridge", "broker"]
TARGET_RULE_VERSION = 2
INPUT_SCHEMA_VERSION = 1
_WEB = "nexus_web/"
_BUILD = _WEB + "build_scripts/"
_HELPER = _WEB + "cef/helper_src/"
_LICENSES = _WEB + "cef/packaging/licenses/"
_GODWINMIX = _LICENSES + "godwinmix/"
_WINDOWS_NOTICE_NAMES = (
    "WINDOWS_PROJECT_NOTICE.txt",
    "WINDOWS_THIRD_PARTY_NOTICES.txt",
    "DIRECTX_SHADER_COMPILER_LICENSE.txt",
    "DIRECTX_SHADER_COMPILER_THIRD_PARTY_NOTICES.txt",
)
_WINDOWS_PACKAGE_NOTICES = frozenset(
    _GODWINMIX + name for name in (*_WINDOWS_NOTICE_NAMES, "WINDOWS_RUNTIME_COMPONENTS.json")
)
_WINDOWS_LEGACY_NOTICES = frozenset(
    {_WEB + "cef/packaging/windows/runtime_components.json", *(_LICENSES + name for name in _WINDOWS_NOTICE_NAMES)}
)
_NATIVE = _WEB + "native/"
_RESOLVER = _NATIVE + "symbols/blender_pdb_resolver/zig/"
_RESOLVER_FILES = frozenset(
    {
        _BUILD + "windows/zig_resolver_build.py",
        _RESOLVER + "app.rc",
        _RESOLVER + "build.zig",
        _RESOLVER + "toolchain.json",
        _RESOLVER + "tools/generate_targets.py",
        _NATIVE + "symbols/contract.py",
        "assets/brand/nexus-web-icon.ico",
    }
)

_WINDOWS_RUNTIME_INPUTS = frozenset(
    {
        _BUILD + "windows/Build-NexusWebUIRuntime.ps1",
        _BUILD + "windows/zig_resolver_build.py",
        _RESOLVER + "app.rc",
        _RESOLVER + "build.zig",
        _RESOLVER + "toolchain.json",
        _RESOLVER + "tools/generate_targets.py",
        _NATIVE + "include/nexus_web_windows_frame_shared.h",
        "assets/brand/nexus-web-icon.ico",
    }
)
_RESOLVER_LICENSES = frozenset({_RESOLVER + "vendor/zydis/LICENSE.zydis", _RESOLVER + "vendor/zydis/LICENSE.zycore"})
_MACOS_MATERIALS = frozenset(
    {
        "assets/brand/nexus-web-macos-icon.icns",
        _HELPER + "macos/mac/Info.plist.in",
        _HELPER + "macos/mac/helper-Info.plist.in",
    }
)
_NON_NATIVE_FILES = frozenset(
    {
        _HELPER + "common/README.md",
        _HELPER + "macos/README.md",
        _HELPER + "windows/runtime/README.md",
        _NATIVE + "src/common/README.md",
        _NATIVE + "src/windows/README.md",
        _RESOLVER + "src/tests.zig",
        *_RESOLVER_LICENSES,
    }
)
_PACKAGE_FILES = frozenset(
    {
        "COPYING",
        _WEB + "LICENSE",
        _WEB + "identity/runtime.py",
        _GODWINMIX + "GODWINMIX_CEF_NOTICE_zh.md",
        _GODWINMIX + "GODWINMIX_CEF_NOTICE_en.md",
        _BUILD + "_shared/runtime_licenses.py",
    }
)
_PACKAGE_DRIVERS = ("package_runtime.py", "runtime_zip.py", "runtime_components.py")
_PRIVATE_CHECKS = tuple(
    "发布维护/" + name
    for name in (
        "artifact_records.py",
        "local_release.py",
        "package_privacy.py",
        "publication.py",
        "public_release.py",
        "windows_handoff.py",
        "release.py",
        "service.py",
    )
)
_VERIFICATION_FILES = frozenset(
    {
        *_PRIVATE_CHECKS,
        _LICENSES + "NEXUS_UI_WEB_NOTICE.txt",
        _BUILD + "generators/embedded_sources.py",
        _BUILD + "generators/native_contracts.py",
        _BUILD + "generators/helper_protocols.py",
        _BUILD + "macos/bridge_delivery.py",
        _BUILD + "windows/bridge_build_proof.py",
        _BUILD + "generators/release_version.py",
        _WEB + "runtime/local_page_mime.py",
        _BUILD + "_shared/runtime_inputs.py",
        _BUILD + "_shared/native_compile.py",
        _BUILD + "windows/build_identity.py",
        _BUILD + "windows/build_proof.py",
        _BUILD + "macos/build_proof.py",
        _BUILD + "windows/pe_imports.py",
        _BUILD + "windows/zig_resolver_artifact.py",
        _BUILD + "windows/zig_resolver_checks.py",
        _BUILD + "windows/zig_resolver_errors.py",
        _BUILD + "windows/zig_tree_identity.py",
        _WEB + "contracts/json.py",
        _WEB + "native/platforms.py",
        _WEB + "runtime/availability/package/file_operations.py",
        _WEB + "runtime/availability/package/fsprobe.py",
        _WEB + "runtime/availability/package/install.py",
        _WEB + "runtime/availability/package/metadata.py",
        _WEB + "runtime/availability/package/public_runtime.py",
        _WEB + "runtime/availability/package/windows.py",
        _WEB + "runtime/availability/package/windows_build_proof.py",
        _WEB + "runtime/availability/package/macos.py",
        _WEB + "runtime/availability/package/macos_identity.py",
        _WEB + "runtime/availability/package/macos_build_proof.py",
        _WEB + "runtime_downloader/model.py",
        _WEB + "runtime_downloader/package.py",
        _WEB + "runtime_downloader/platform_identity.py",
        _WEB + "runtime_downloader/prepared_package.py",
        _WEB + "runtime_downloader/transfer.py",
        _WEB + "runtime_downloader/update_model.py",
    }
)
_NATIVE_VALUES = {
    _WEB + "runtime/availability/package/metadata.py": ("CURRENT_WEB_PROTOCOL",),
    _WEB + "runtime/web_limits.py": (
        "WEBUI_MIME_MAX_LENGTH",
        "WEBUI_MESSAGE_KEY_BYTES",
        "WEBUI_NATIVE_SELECT_MAX_OPTIONS",
    ),
}
_PACKAGE_VALUES = {
    "windows": {_WEB + "runtime/availability/package/metadata.py": ("RUNTIME_RELEASE_VERSION",)},
    "macos": {_WEB + "runtime/availability/package/metadata.py": ("MACOS_RUNTIME_RELEASE_VERSION",)},
}
_WINDOWS_GENERATED_CHECK = """
import sys
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from nexus_web.build_scripts.generators import helper_protocols, native_contracts

outputs = helper_protocols.generated_helper_protocol_outputs()
for relative in (
    "nexus_web/cef/helper_src/common/contract/protocol_versions.h",
    "nexus_web/cef/helper_src/common/contract/webui_limits.h",
):
    path = root / relative
    if not path.is_file() or path.read_bytes() != outputs[path].encode("utf-8"):
        raise SystemExit(2)
raise SystemExit(0 if native_contracts.native_contract_headers_are_current() else 2)
"""


@dataclass(frozen=True, slots=True)
class RuntimeInputs:
    native: tuple[tuple[str, str], ...]
    package: tuple[tuple[str, str], ...]
    verification: tuple[tuple[str, str], ...]

    def digests(self) -> dict[str, str | int]:
        return {
            "schema_version": INPUT_SCHEMA_VERSION,
            "native": input_digest(self.native),
            "package": input_digest(self.package),
            "verification": input_digest(self.verification),
        }


_BRIDGE_PRIVATE_SOURCES = frozenset(
    {
        "nexus_web/native/src/common/nexus_web_page_fault.c",
        "nexus_web/native/src/common/nexus_web_present_rect.h",
        "nexus_web/native/src/macos/nexus_web_bridge_macos.mm",
        "nexus_web/native/src/macos/nexus_web_bridge_macos_gpu.h",
        "nexus_web/native/src/macos/nexus_web_bridge_macos_gpu.mm",
        "nexus_web/native/src/macos/nexus_web_frame_broker_runtime.h",
        "nexus_web/native/src/macos/nexus_web_frame_broker_runtime.mm",
        "nexus_web/native/src/macos/nexus_web_latest_mach_frame.cc",
        "nexus_web/native/src/macos/nexus_web_latest_mach_frame.h",
        "nexus_web/native/src/windows/nexus_web_bridge_windows.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_cpp_shim.cpp",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_cursor.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_gl.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_gl_geometry.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_gl_internal.h",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_gl_quarantine.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_gl_resource.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_internal.h",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_raii.h",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_resource.cpp",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_slot.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_symbols.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_teardown.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_token.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_upstream.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_util.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_vk.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_vk_context.cpp",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_vk_context.h",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_vk_external.cpp",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_vk_external.h",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_vk_internal.h",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_vk_owner.h",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_vk_resource.cpp",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_vk_state.h",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_vk_sync.c",
        "nexus_web/native/src/windows/nexus_web_bridge_windows_vk_transaction.cpp",
    }
)

# CEF and the bridge share these transport files, not the bridge reader.
_MACOS_RUNTIME_NATIVE = frozenset(
    _NATIVE + "src/macos/" + name
    for name in (
        "nexus_web_frame_broker.mm",
        "nexus_web_frame_broker_authorization.mm",
        "nexus_web_frame_broker_authorization.h",
        "nexus_web_frame_broker_client.mm",
        "nexus_web_macos_resource.h",
    )
)
_BROKER_NATIVE = _MACOS_RUNTIME_NATIVE - {_NATIVE + "src/macos/nexus_web_frame_broker_client.mm"}
_SHARED_HEADERS = frozenset(
    {
        _NATIVE + "include/nexus_web_page_fault.h",
        _NATIVE + "include/nexus_web_bridge_contract.h",
    }
)


def is_native_input(platform: RuntimePlatform, path: str, target: NativeTarget = "runtime") -> bool:
    if path in _NON_NATIVE_FILES or path in _MACOS_MATERIALS or path.startswith(_HELPER + "common/tests/"):
        return False
    if target == "broker":
        return platform == "macos" and path in {
            *_BROKER_NATIVE,
            _BUILD + "macos/build_frame_broker.py",
            _BUILD + "macos/build_inputs.py",
            _BUILD + "_shared/repo.py",
        }
    return _is_bridge_input(platform, path) if target == "bridge" else _is_runtime_input(platform, path)


def _is_bridge_input(platform: RuntimePlatform, path: str) -> bool:
    if platform == "macos" and path in _BROKER_NATIVE - {_NATIVE + "src/macos/nexus_web_macos_resource.h"}:
        return False
    return (
        path.startswith((_NATIVE + "src/common/", _NATIVE + "src/" + platform + "/"))
        or path in _SHARED_HEADERS
        or path
        in {
            _NATIVE + "include/nexus_web_bridge.h",
            _NATIVE + "abi.py",
            _BUILD + "_shared/repo.py",
        }
        or platform == "macos"
        and path in {_BUILD + "macos/build_inputs.py", _BUILD + "macos/build_native.py"}
        or platform == "windows"
        and path == _BUILD + "windows/Build-WindowsBridgeMinimal.ps1"
        or path == _NATIVE + "include/nexus_web_frame_broker_client.h"
        and platform == "macos"
        or path == _NATIVE + "include/nexus_web_windows_frame_shared.h"
        and platform == "windows"
    )


def _is_runtime_input(platform: RuntimePlatform, path: str) -> bool:
    if path.startswith((_NATIVE + "src/common/", _NATIVE + "src/" + platform + "/")):
        # New dependencies remain conservative until their ownership is classified.
        return path not in _BRIDGE_PRIVATE_SOURCES
    if path.startswith(_NATIVE + "include/") and path not in {
        _NATIVE + "include/nexus_web_bridge.h",
        _NATIVE + "include/nexus_web_windows_frame_shared.h"
        if platform == "macos"
        else _NATIVE + "include/nexus_web_frame_broker_client.h",
    }:
        return True
    # Track consumed generated headers; generators still run their strict freshness
    # checks before reuse, but changes to bridge-only exports do not rebuild CEF.
    return (
        path.startswith((_HELPER + "common/", _HELPER + ("macos/" if platform == "macos" else "windows/runtime/")))
        or path in _SHARED_HEADERS
        or path in _NATIVE_VALUES
        or path
        in {
            _BUILD + "_shared/repo.py",
            _HELPER + "cursor_event_protocol.h",
            _WEB + "cef/cef_version.toml",
            _WEB + "cef/version_config.py",
        }
        or _runtime_platform_input(platform, path)
    )


def _runtime_platform_input(platform: RuntimePlatform, path: str) -> bool:
    return (
        platform == "macos"
        and path
        in {
            *_MACOS_RUNTIME_NATIVE,
            _BUILD + "macos/build_helper.py",
            _BUILD + "macos/build_inputs.py",
            _BUILD + "macos/build_frame_broker.py",
            _NATIVE + "include/nexus_web_frame_broker_client.h",
        }
        or platform == "windows"
        and (
            path in _WINDOWS_RUNTIME_INPUTS
            or path == _NATIVE + "symbols/contract.py"
            or path.startswith((_RESOLVER + "src/", _RESOLVER + "vendor/"))
        )
    )


def _is_package_input(platform: RuntimePlatform, path: str) -> bool:
    platform_build = _BUILD + platform + "/"
    if path == _GODWINMIX + "NEXUS_UI_WEB_NOTICE.txt":
        return platform == "macos"
    if platform == "macos" and path in {platform_build + "signing.py", platform_build + "runtime_candidate.py"}:
        return True
    if platform == "macos" and path in _MACOS_MATERIALS:
        return True
    if path in _PACKAGE_FILES or path in _PACKAGE_VALUES[platform]:
        return True
    if path in {platform_build + name for name in _PACKAGE_DRIVERS}:
        return True
    return platform == "windows" and (path in _RESOLVER_LICENSES or path in _WINDOWS_PACKAGE_NOTICES)


def _is_verification_input(platform: RuntimePlatform, path: str) -> bool:
    if platform == "macos" and ("/windows/" in path or path.endswith(("/windows_build_proof.py", "/windows.py"))):
        return False
    if platform == "windows" and path.endswith(("/macos.py", "/macos_identity.py", "/macos_build_proof.py")):
        return False
    if platform == "windows" and path == _BUILD + "macos/build_proof.py":
        return False
    return (
        path in _VERIFICATION_FILES
        or path in {f"发布维护/public-files-{platform}.txt", _BUILD + platform + "/templates/helper_resource_smoke.js"}
        or platform == "windows"
        and path
        in {
            *_WINDOWS_LEGACY_NOTICES,
            _BUILD + "_shared/template_source.py",
            "qa/fixtures/windows_frame_token_claim_race.cpp",
            "qa/fixtures/windows_vk_state.cpp",
            "qa/fixtures/windows_cursor_lease.cpp",
        }
        or path == _BUILD + platform + "/verify_native_compile.py"
        or path == _RESOLVER + "src/tests.zig"
        and platform == "windows"
        or path.startswith(
            (
                _HELPER + "common/tests/",
                _BUILD + platform + "/helper_smoke",
                _BUILD + platform + "/helper_resource_smoke",
            )
        )
    )


_ARCHIVE_TOOL_DIRS = frozenset(
    {
        ".cache",
        ".git",
        ".grimp_cache",
        ".hypothesis",
        ".import_linter_cache",
        ".mypy_cache",
        ".nexus_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        ".zig-cache",
        "__pycache__",
        "env",
        "node_modules",
        "venv",
    }
)


def _archive_paths(repo_root: Path) -> tuple[str, ...]:
    # External SDKs live at the archive root. A nested cef directory is project source.
    paths: list[str] = []
    pending = [repo_root]
    while pending:
        directory = pending.pop()
        excluded = _ARCHIVE_TOOL_DIRS | {"CEF", "Zig"} if directory == repo_root else _ARCHIVE_TOOL_DIRS
        for path in directory.iterdir():
            if path.is_dir():
                if not path.is_symlink() and path.name not in excluded and not path.name.endswith(".egg-info"):
                    pending.append(path)
            elif path.name != ".DS_Store" and path.suffix not in {".pyc", ".pyo"} and path.is_file():
                paths.append(path.relative_to(repo_root).as_posix())
    return tuple(sorted(paths))


def repository_paths(repo_root: Path) -> tuple[str, ...]:
    if not os.path.lexists(repo_root / ".git"):
        return _archive_paths(repo_root)
    result = subprocess.run(
        ("git", "-C", str(repo_root), "--git-dir=.git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"),
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ValueError("Cannot inspect runtime inputs outside a readable source repository.")
    return tuple(sorted(set(result.stdout.decode("utf-8").split("\0")) - {""}))


def _constant_values(content: bytes, names: tuple[str, ...]) -> bytes:
    values: dict[str, int | str] = {}
    for statement in ast.parse(content).body:
        targets = statement.targets if isinstance(statement, ast.Assign) else []
        if isinstance(statement, ast.AnnAssign):
            targets = [statement.target]
        for target in targets:
            if isinstance(target, ast.Name) and target.id in names:
                if (
                    target.id in values
                    or not isinstance(statement, (ast.Assign, ast.AnnAssign))
                    or statement.value is None
                ):
                    raise ValueError("Ambiguous native input constant: " + target.id)
                # The compiled projections use literal constants. Refuse a new
                # dependency expression instead of hashing only its spelling.
                value = ast.literal_eval(statement.value)
                if type(value) not in (int, str):
                    raise ValueError("Unsupported runtime input constant: " + target.id)
                values[target.id] = cast(int | str, value)
    if set(values) != set(names):
        raise ValueError("Missing runtime input constants: " + ", ".join(sorted(set(names) - set(values))))
    return json.dumps(values, sort_keys=True).encode("utf-8")


def _input_content(repo_root: Path, platform: RuntimePlatform, path: str, role: InputRole) -> bytes:
    content = (repo_root / path).read_bytes()
    projections = _NATIVE_VALUES if role == "native" else _PACKAGE_VALUES[platform] if role == "package" else {}
    if path in projections:
        return _constant_values(content, projections[path])
    if path == _WEB + "cef/cef_version.toml":
        config = tomllib.loads(content.decode("utf-8"))
        arch = "x64" if platform == "windows" else "arm64"
        return json.dumps(config[platform][arch], sort_keys=True).encode("utf-8")
    return content


def input_files(
    repo_root: Path,
    platform: RuntimePlatform,
    role: InputRole,
    paths: Iterable[str],
    *,
    target: NativeTarget = "runtime",
) -> tuple[tuple[str, str], ...]:
    select = {"native": is_native_input, "package": _is_package_input, "verification": _is_verification_input}[role]
    scope = json.dumps((TARGET_RULE_VERSION, platform, target, role)).encode("utf-8")
    return (("@target", hashlib.sha256(scope).hexdigest()),) + tuple(
        (path, hashlib.sha256(_input_content(repo_root, platform, path, role)).hexdigest())
        for path in sorted(set(paths))
        if (is_native_input(platform, path, target) if role == "native" else select(platform, path))
        and (repo_root / path).is_file()
    )


# The issued macOS 0.2.17 / Windows 0.2.15 proofs include the complete packager
# sources (only type annotations and historical notice verification changed),
# and macOS 0.2.20 / Windows 0.2.18 predate removing offline standalone
# installer templates and text helpers from online runtime ZIP package inputs.
# Actual fingerprints remain part of each proof.
def package_inputs_match(recorded: str, current: str) -> bool:
    return recorded == current or (recorded, current) in {
        (
            "a5cd9d73bc6e7960b56be0d3864024dc32229fc95f8ba551692aa337be0e9d56",
            "563fdf2487efb29a2aad392dd6b7f3e01dc652c2a09c154739cbd38293491aa7",
        ),
        (
            "5fffe7b39c1babf1077067c1123aadec97f9d908bc34b58398954fe61a390678",
            "7ab61f86d79cf6f811540b335ce483f8852f232c57ff1adfc8807d6b07f21860",
        ),
        (
            "e93713764ecc9f2f081061c71b2538ddef84f5e8aa57a06c48378912186cd92b",
            "0380cbc5b97e433b8ce714b98a0f545abbc647132ad1fc09e87bc298bcf06419",
        ),
        (
            "7eda21788b65ed8526a2101b7f55f7a1b98dfeecb4e2640bf626403e79183964",
            "0f2e230d10436fe06dc16b8f49942e4c2f8b97cc9ce12e72ec3e1d0e91d418fa",
        ),
        # The first CEF 154 receipts predate tracking the GodwinMix text files.
        # These verified originals match the current SDK materials and exclude legacy inputs.
        (
            "684d38f0618970ef879f6644d0c9753ec6aa63be222d6af2e614e74ff774537a",
            "9d83dd76cca80e227212d7f738a3e3c198282876268f2f4c7ff98963b3da1713",
        ),
        (
            "b5487787d0182fa949d58246294a5b039d8c011e48c34e234898befaf89d4f95",
            "7847f46aa393474170da00eb761ccf56b7886d03d10a0dd5fdeef2c290c2396c",
        ),
    }


def input_digest(files: tuple[tuple[str, str], ...]) -> str:
    return hashlib.sha256(
        json.dumps({"schema_version": INPUT_SCHEMA_VERSION, "files": files}, sort_keys=True).encode("utf-8")
    ).hexdigest()


def assert_windows_native_generated_sources_current(repo_root: Path) -> None:
    """Check the target source's projections without parent imports or cached bytecode."""
    try:
        with tempfile.TemporaryDirectory(prefix="nexus-native-generated-") as pycache_root:
            result = subprocess.run(
                (
                    sys.executable,
                    "-I",
                    "-B",
                    "-X",
                    f"pycache_prefix={pycache_root}",
                    "-c",
                    _WINDOWS_GENERATED_CHECK,
                    str(repo_root.resolve()),
                ),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=30,
            )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Cannot verify Windows native generated outputs from target source.") from exc
    if result.returncode == 2:
        raise ValueError("Windows native generated outputs are stale; regenerate them before reuse.")
    if result.returncode:
        raise ValueError("Cannot verify Windows native generated outputs from target source.")


def freeze_runtime_inputs(
    repo_root: Path, platform: RuntimePlatform, *, target: NativeTarget = "runtime"
) -> RuntimeInputs:
    paths = (*repository_paths(repo_root), *_PRIVATE_CHECKS, f"发布维护/public-files-{platform}.txt")
    roles: tuple[InputRole, ...] = ("native", "package", "verification")
    return RuntimeInputs(*(input_files(repo_root, platform, role, paths, target=target) for role in roles))


def resolver_input_files(repo_root: Path) -> tuple[tuple[str, str], ...]:
    # The standalone pinned resolver also builds from source archives without Git.
    paths = set(_RESOLVER_FILES)
    for directory in (_RESOLVER + "src", _RESOLVER + "vendor"):
        paths.update(
            path.relative_to(repo_root).as_posix() for path in (repo_root / directory).rglob("*") if path.is_file()
        )
    return tuple(item for item in input_files(repo_root, "windows", "native", paths) if item[0] != "@target")
