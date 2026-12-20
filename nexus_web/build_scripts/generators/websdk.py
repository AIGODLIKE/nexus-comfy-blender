"""Generate standalone Web SDK files from shared JavaScript sources."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Final, NamedTuple, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_ensure_repo_root_on_path = cast(Callable[[], Path], _repo_root_module.ensure_repo_root_on_path)
_WEB_ROOT = cast(Path, _repo_root_module.WEB_ROOT)
_ensure_repo_root_on_path()

from nexus_web.host.resource_io.export import _EXPORT_EXTENSIONS_BY_MIME  # noqa: E402
from nexus_web.host.resource_io.mime import (  # noqa: E402
    DEFAULT_BYTES_MIME,
    IMAGE_MIME_BY_SUFFIX,
    SVG_MIME,
    TEXT_MIME_BY_SUFFIX,
)
from nexus_web.runtime.web_limits import WEBUI_RESOURCE_COMMIT_MAX_ITEMS  # noqa: E402
from nexus_web.runtime.webui.protocol_base import (  # noqa: E402
    WEBUI_MAX_JSON_BYTES,
    WEBUI_MAX_JSON_DEPTH,
    WEBUI_MAX_JSON_ITEMS,
)
from nexus_web.runtime.webui.resource.image_file import _IMAGE_MIME_ALIASES  # noqa: E402
from nexus_web.runtime.webui.resource.io_protocol import (  # noqa: E402
    _MAX_IMPORT_RECORDS,
    _MAX_ITEM_IDS_PER_RECORD,
)

_WEBSDK_ROOT: Final = _WEB_ROOT / "websdk"
_SOURCE_ROOT: Final = _WEBSDK_ROOT / "_source"
_FRAGMENT_ROOT: Final = _SOURCE_ROOT / "fragments"

_TAKEOVER_BRIDGE_MARKER: Final = "  /* @include takeover-bridge-core */"
_TAKEOVER_DATA_MARKER: Final = "  /* @include takeover-data-core */"
_TAKEOVER_CLICK_MARKER: Final = "  /* @include takeover-click-core */"
_ADAPTER_UMD_MARKER: Final = "/* @include adapter-umd */"
_ADAPTER_BRIDGE_MARKER: Final = "    /* @include adapter-resolve-bridge */"
_FILE_FILTER_MARKER: Final = "  /* @include file-filter */"
_MIME_FILTER_GLOBS_TOKEN: Final = "__NEXUS_MIME_FILTER_GLOBS__"
_RESOURCE_IO_FILENAME: Final = "nexus-resource-io.js"
_RESOURCE_IO_LIMIT_TOKEN: Final = "__NEXUS_WEBUI_RESOURCE_COMMIT_MAX_ITEMS__"
_PRESERVED_FILTER_GLOBS: Final[dict[str, tuple[str, ...]]] = {
    "image/*": ("*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp"),
    "text/plain": ("*.txt", "*.text"),
}
_FULL_MATCH_ACCEPT_TOKENS: Final[tuple[str, ...]] = ("*", "*/*", "*.*", ".*", DEFAULT_BYTES_MIME)


class _TakeoverSpec(NamedTuple):
    filename: str
    direction: str
    required_operations: str
    diagnostic_comment: str


class _AdapterSpec(NamedTuple):
    filename: str
    global_name: str


_TAKEOVERS: Final[tuple[_TakeoverSpec, ...]] = (
    _TakeoverSpec(
        "nexus-download-takeover.js",
        "page_download_takeover",
        "typeof ops.pickSaveTarget !== 'function' || typeof ops.upload !== 'function'\n"
        "      || typeof ops.commitSaveResource !== 'function'",
        "",
    ),
    _TakeoverSpec(
        "nexus-file-input-takeover.js",
        "page_file_input_takeover",
        "typeof ops.pickFiles !== 'function' || typeof ops.arrayBuffer !== 'function'",
        "\n  // Mirror nexus-resource-io.js's diagnostics ring so takeover failures land in\n"
        "  // the same __nexusHostMessageDiagnostics store the rest of the SDK uses.",
    ),
)
_ADAPTERS: Final[tuple[_AdapterSpec, ...]] = (
    _AdapterSpec("nexus-webui-react.js", "NexusWebUIReact"),
    _AdapterSpec("nexus-webui-vue.js", "NexusWebUIVue"),
    _AdapterSpec("nexus-webui-svelte.js", "NexusWebUISvelte"),
)


def _read_source(path: Path) -> str:
    source = path.read_bytes().decode("utf-8")
    if "\r" in source:
        raise ValueError(f"Web SDK source must use LF newlines: {path}")
    if not source.endswith("\n") or source.endswith("\n\n"):
        raise ValueError(f"Web SDK source must end with exactly one newline: {path}")
    return source


def _replace_once(source: str, marker: str, replacement: str, *, path: Path) -> str:
    if source.count(marker) != 1:
        raise ValueError(f"Expected exactly one {marker!r} marker in {path}")
    return source.replace(marker, replacement.rstrip("\n"), 1)


def _require_fully_rendered(source: str, *, path: Path) -> str:
    unresolved = next((token for token in ("@include", "__NEXUS_") if token in source), None)
    if unresolved is not None:
        raise ValueError(f"Unresolved template token {unresolved!r} in {path}")
    return source


def _takeover_bridge_core(spec: _TakeoverSpec) -> str:
    path = _FRAGMENT_ROOT / "takeover-bridge-core.js"
    source = _read_source(path)
    source = source.replace("__NEXUS_TAKEOVER_DIRECTION__", spec.direction)
    source = source.replace("__NEXUS_REQUIRED_RESOURCE_OPERATIONS__", spec.required_operations)
    source = source.replace("__NEXUS_DIAGNOSTIC_COMMENT__", spec.diagnostic_comment)
    return _require_fully_rendered(source, path=path)


def _mime_filter_globs() -> dict[str, list[str] | str]:
    globs: dict[str, list[str] | str] = dict.fromkeys(_FULL_MATCH_ACCEPT_TOKENS, "*")
    for mime, patterns in _PRESERVED_FILTER_GLOBS.items():
        globs[mime] = list(patterns)

    def add(mime: str, suffix: str) -> None:
        if mime in _PRESERVED_FILTER_GLOBS or mime in _FULL_MATCH_ACCEPT_TOKENS:
            return
        pattern = f"*{suffix.lower()}"
        entries = globs.setdefault(mime, [])
        if isinstance(entries, list) and pattern not in entries:
            entries.append(pattern)

    for mime, suffixes in _EXPORT_EXTENSIONS_BY_MIME.items():
        for suffix in suffixes:
            add(mime, suffix)
    add(SVG_MIME, ".svg")
    add("text/css", ".css")
    for suffix, mime in IMAGE_MIME_BY_SUFFIX.items():
        add(mime, suffix)
    for suffix, mime in TEXT_MIME_BY_SUFFIX.items():
        add(mime, suffix)
    for alias, canonical in _IMAGE_MIME_ALIASES.items():
        target = globs.get(canonical)
        if isinstance(target, list):
            globs[alias] = list(target)
    return globs


def _file_filter_core() -> str:
    path = _FRAGMENT_ROOT / "file-filter.js"
    source = _read_source(path)
    source = _replace_once(
        source,
        _MIME_FILTER_GLOBS_TOKEN,
        json.dumps(_mime_filter_globs(), separators=(",", ":")),
        path=path,
    )
    return _require_fully_rendered(source, path=path)


def _generated_takeover_source(spec: _TakeoverSpec) -> str:
    path = _SOURCE_ROOT / "takeover" / spec.filename
    source = _read_source(path)
    source = _replace_once(source, _TAKEOVER_BRIDGE_MARKER, _takeover_bridge_core(spec), path=path)
    data_core = _read_source(_FRAGMENT_ROOT / "takeover-data-core.js")
    source = _replace_once(source, _TAKEOVER_DATA_MARKER, data_core, path=path)
    click_core = _read_source(_FRAGMENT_ROOT / "takeover-click-core.js")
    source = _replace_once(source, _TAKEOVER_CLICK_MARKER, click_core, path=path)
    if spec.filename == "nexus-file-input-takeover.js":
        source = _replace_once(source, _FILE_FILTER_MARKER, _file_filter_core(), path=path)
        source = _replace_once(source, "__NEXUS_RECEIPT_ITEM_LIMIT__", str(_MAX_ITEM_IDS_PER_RECORD), path=path)
    return _require_fully_rendered(source, path=path)


def _generated_adapter_source(spec: _AdapterSpec) -> str:
    path = _SOURCE_ROOT / "adapters" / spec.filename
    source = _read_source(path)
    umd_path = _FRAGMENT_ROOT / "adapter-umd.js"
    umd = _read_source(umd_path).replace("__NEXUS_ADAPTER_GLOBAL__", spec.global_name)
    umd = _require_fully_rendered(umd, path=umd_path)
    bridge = _read_source(_FRAGMENT_ROOT / "adapter-resolve-bridge.js")
    source = _replace_once(source, _ADAPTER_UMD_MARKER, umd, path=path)
    source = _replace_once(source, _ADAPTER_BRIDGE_MARKER, bridge, path=path)
    return _require_fully_rendered(source, path=path)


def _generated_resource_io_source() -> str:
    path = _SOURCE_ROOT / _RESOURCE_IO_FILENAME
    source = _read_source(path)
    if source.count(_RESOURCE_IO_LIMIT_TOKEN) != 1:
        raise ValueError(f"Expected exactly one {_RESOURCE_IO_LIMIT_TOKEN!r} token in {path}")
    source = source.replace(_RESOURCE_IO_LIMIT_TOKEN, str(WEBUI_RESOURCE_COMMIT_MAX_ITEMS), 1)
    source = _replace_once(
        source,
        "__NEXUS_RECEIPT_LIMITS__",
        json.dumps(
            {
                "records": _MAX_IMPORT_RECORDS,
                "itemIds": _MAX_ITEM_IDS_PER_RECORD,
                "bytes": WEBUI_MAX_JSON_BYTES,
                "depth": WEBUI_MAX_JSON_DEPTH,
                "values": WEBUI_MAX_JSON_ITEMS,
            },
            separators=(",", ":"),
        ),
        path=path,
    )
    source = _replace_once(source, _FILE_FILTER_MARKER, _file_filter_core(), path=path)
    return _require_fully_rendered(source, path=path)


def generated_websdk_sources() -> dict[str, str]:
    generated = {spec.filename: _generated_takeover_source(spec) for spec in _TAKEOVERS}
    generated.update({spec.filename: _generated_adapter_source(spec) for spec in _ADAPTERS})
    generated[_RESOURCE_IO_FILENAME] = _generated_resource_io_source()
    return generated


def websdk_outputs_are_current() -> bool:
    return all(
        (output := _WEBSDK_ROOT / filename).exists() and output.read_bytes() == source.encode("utf-8")
        for filename, source in generated_websdk_sources().items()
    )


def write_websdk_outputs() -> bool:
    changed = False
    for filename, source in generated_websdk_sources().items():
        output = _WEBSDK_ROOT / filename
        encoded = source.encode("utf-8")
        if output.exists() and output.read_bytes() == encoded:
            continue
        output.write_bytes(encoded)
        changed = True
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail if a generated Web SDK file is stale.")
    args = parser.parse_args(argv)
    try:
        if args.check:
            if websdk_outputs_are_current():
                return 0
            sys.stderr.write("Generated Web SDK files are stale.\n")
            return 1
        if write_websdk_outputs():
            sys.stdout.write("Generated standalone Web SDK files.\n")
    except (OSError, UnicodeError, ValueError) as exc:
        sys.stderr.write(f"Cannot generate Web SDK files: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "generated_websdk_sources",
    "main",
    "websdk_outputs_are_current",
    "write_websdk_outputs",
]
