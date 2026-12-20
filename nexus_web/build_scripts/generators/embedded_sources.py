"""Generate deterministic runtime carriers from language-native sources."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Sequence
from importlib import import_module
from pathlib import Path
from typing import Final, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_ensure_repo_root_on_path = cast(Callable[[], Path], _repo_root_module.ensure_repo_root_on_path)
_WEB_ROOT = cast(Path, _repo_root_module.WEB_ROOT)
_ensure_repo_root_on_path()

from nexus_web.identity.preload import (  # noqa: E402
    LOCAL_PAGE_MIME_PATH,
    PRELOAD_FORMAT_VERSION,
    PRELOAD_MANIFEST_PATH,
    parse_preload_manifest,
)
from nexus_web.runtime.local_page_mime import validate_local_page_mime  # noqa: E402
from nexus_web.runtime.web_limits import (  # noqa: E402
    WEBUI_DRAG_RECT_MAX_COUNT,
    WEBUI_HIT_SHAPE_MAX_COUNT,
    WEBUI_MIME_MAX_LENGTH,
    WEBUI_NATIVE_SELECT_MAX_OPTIONS,
    WEBUI_PATH_POINT_MAX_COUNT,
)
from nexus_web.runtime.webui.budget import DEFAULT_PENDING_LIMIT  # noqa: E402
from nexus_web.runtime.webui.interaction.transform_payload import MAX_INTERACTION_TRANSFORM_TARGETS  # noqa: E402
from nexus_web.runtime.webui.protocol_base import WEBUI_MAX_JSON_BYTES, WEBUI_PROTOCOL_VERSION  # noqa: E402
from nexus_web.runtime.webui.resource.types import RESOURCE_UPLOAD_MAX_BYTES  # noqa: E402

_LOCAL_APP_SOURCE: Final = _WEB_ROOT / "runtime" / "preload_resources" / "local_app_interaction_defaults.js"
_RECEIVER_SOURCE: Final = _WEB_ROOT / "runtime" / "preload_resources" / "webui_receiver.js"
GENERATED_PRELOAD_RESOURCES: Final[tuple[str, ...]] = (
    "runtime/preload_resources/webui_bridge.generated.js",
    "runtime/preload_resources/webui_interaction.generated.js",
)
_BRIDGE_SOURCE_ROOT: Final = _WEB_ROOT / "runtime" / "preload_resources" / "bridge"
_BRIDGE_OUTPUT: Final = _WEB_ROOT / GENERATED_PRELOAD_RESOURCES[0]
_INTERACTION_SOURCE_ROOT: Final = _WEB_ROOT / "runtime" / "preload_resources" / "interaction"
_INTERACTION_OUTPUT: Final = _WEB_ROOT / GENERATED_PRELOAD_RESOURCES[1]
_PRELOAD_OUTPUT: Final = _WEB_ROOT / PRELOAD_MANIFEST_PATH
_IME_SOURCE: Final = _WEB_ROOT / "runtime" / "input" / "ime" / "probe.js"
_IME_OUTPUT: Final = _WEB_ROOT / "runtime" / "input" / "ime" / "probe.py"

_WEBUI_TEMPLATE_VALUES: Final[dict[str, dict[str, int]]] = {
    "webui_bridge_state.js.in": {
        "__NEXUS_WEBUI_MIME_MAX_LENGTH__": WEBUI_MIME_MAX_LENGTH,
        "__NEXUS_TRANSFORM_MAX_TARGETS__": MAX_INTERACTION_TRANSFORM_TARGETS,
        "__NEXUS_TRANSFORM_MAX_JSON_BYTES__": WEBUI_MAX_JSON_BYTES,
        "__NEXUS_WEBUI_PENDING_LIMIT__": DEFAULT_PENDING_LIMIT,
        "__NEXUS_RESOURCE_UPLOAD_MAX_BYTES__": RESOURCE_UPLOAD_MAX_BYTES,
    },
    "webui_interaction_geometry.js.in": {
        "__NEXUS_WEBUI_PATH_COORDINATE_MAX_TOKENS__": WEBUI_PATH_POINT_MAX_COUNT * 2,
    },
    "webui_interaction_preamble.js.in": {
        "__NEXUS_WEBUI_HIT_SHAPE_MAX_COUNT__": WEBUI_HIT_SHAPE_MAX_COUNT,
        "__NEXUS_WEBUI_DRAG_RECT_MAX_COUNT__": WEBUI_DRAG_RECT_MAX_COUNT,
    },
    "native_select.js.in": {
        "__NEXUS_WEBUI_NATIVE_SELECT_MAX_OPTIONS__": WEBUI_NATIVE_SELECT_MAX_OPTIONS,
    },
}

_BRIDGE_PARTS: Final[tuple[str, ...]] = (
    "webui_bridge_core.js.in",
    "webui_bridge_transport.js.in",
    "webui_bridge_state.js.in",
    "webui_bridge_transform.js.in",
    "webui_bridge_subscriptions.js.in",
    "webui_bridge_lifecycle.js.in",
)
_INTERACTION_PARTS: Final[tuple[str, ...]] = (
    "webui_interaction_preamble.js.in",
    "native_select.js.in",
    "webui_interaction_geometry.js.in",
    "webui_interaction_snapshot.js.in",
)


def _read_utf8_lf(path: Path) -> str:
    source = path.read_bytes().decode("utf-8")
    if "\r" in source:
        raise ValueError(f"Embedded source must use LF newlines: {path}")
    if not source.endswith("\n") or source.endswith("\n\n"):
        raise ValueError(f"Embedded source must end with exactly one newline: {path}")
    return source


def _render_webui_source(name: str) -> str:
    path = (_BRIDGE_SOURCE_ROOT if name in _BRIDGE_PARTS else _INTERACTION_SOURCE_ROOT) / name
    source = _read_utf8_lf(path)
    if "\x00" in source:
        raise ValueError(f"Preload JavaScript must not contain NUL bytes: {path}")
    for token, value in _WEBUI_TEMPLATE_VALUES.get(name, {}).items():
        if source.count(token) != 1:
            raise ValueError(f"Expected exactly one {token!r} token in {path}")
        source = source.replace(token, str(value), 1)
    if "__NEXUS_" in source:
        raise ValueError(f"Embedded source contains an unresolved template token: {path}")
    return source


def _joined_webui_source(names: Sequence[str]) -> str:
    return "".join(_render_webui_source(name) for name in names)


def webui_receiver_source() -> str:
    return _preload_source(_RECEIVER_SOURCE)


def webui_bridge_source() -> str:
    return (
        "// Generated by nexus_web/build_scripts/generators/embedded_sources.py.\n"
        "(function(parameters){\n"
        "  'use strict';\n"
        f"  var config = {{ protocolVersion: {WEBUI_PROTOCOL_VERSION}, sessionId: parameters.sessionId,\n"
        "    documentId: parameters.documentId, connectionEpoch: null };\n"
        + _joined_webui_source(_BRIDGE_PARTS)
        + "});\n"
    )


def webui_interaction_source() -> str:
    return (
        "// Generated by nexus_web/build_scripts/generators/embedded_sources.py.\n"
        "(function(parameters){\n"
        "  'use strict';\n"
        f"  var config = {{ protocolVersion: {WEBUI_PROTOCOL_VERSION}, sessionId: parameters.sessionId,\n"
        "    documentId: parameters.documentId };\n" + _joined_webui_source(_INTERACTION_PARTS) + "});\n"
    )


def local_app_ui_source() -> str:
    return _preload_source(_LOCAL_APP_SOURCE)


def _preload_source(path: Path) -> str:
    source = _read_utf8_lf(path)
    if "\x00" in source:
        raise ValueError(f"Preload JavaScript must not contain NUL bytes: {path}")
    if "__NEXUS_" in source:
        raise ValueError(f"Embedded source contains an unresolved template token: {path}")
    return source


def generated_preload_manifest_text() -> str:
    resources: list[dict[str, str | int]] = []
    total_bytes = 0
    sources = (
        (_LOCAL_APP_SOURCE, local_app_ui_source(), "javascript"),
        (_RECEIVER_SOURCE, webui_receiver_source(), "javascript"),
        (_WEB_ROOT / GENERATED_PRELOAD_RESOURCES[0], webui_bridge_source(), "javascript"),
        (_WEB_ROOT / GENERATED_PRELOAD_RESOURCES[1], webui_interaction_source(), "javascript"),
        (_WEB_ROOT / LOCAL_PAGE_MIME_PATH, _read_utf8_lf(_WEB_ROOT / LOCAL_PAGE_MIME_PATH), "local-page-mime"),
    )
    for order, (path, source, resource_format) in enumerate(sources):
        content = source.encode("utf-8")
        if resource_format == "local-page-mime":
            validate_local_page_mime(content)
        total_bytes += len(content)
        resources.append(
            {
                "order": order,
                "path": path.relative_to(_WEB_ROOT).as_posix(),
                "format": resource_format,
                "byte_length": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        )
    manifest = {
        "format_version": PRELOAD_FORMAT_VERSION,
        "resources": resources,
        "total_bytes": total_bytes,
    }
    text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    parse_preload_manifest(text.encode("utf-8"))
    return text


def generated_ime_probe_module_text() -> str:
    """Return the generated Python in-memory carrier for the IME probe."""

    source = _read_utf8_lf(_IME_SOURCE)
    if '"""' in source:
        raise ValueError("IME JavaScript cannot contain a Python triple-quote delimiter")
    return "".join(
        (
            '"""Generated in-memory carrier for the Web IME JavaScript probe."""\n\n',
            "from __future__ import annotations\n\n",
            "from typing import Final\n\n",
            "# Generated by nexus_web/build_scripts/generators/embedded_sources.py.\n",
            "# Source of truth: nexus_web/runtime/input/ime/probe.js.\n",
            'WEB_IME_CARET_PROBE_SCRIPT: Final[str] = r"""\n',
            source,
            '"""\n\n\n',
            '__all__ = ["WEB_IME_CARET_PROBE_SCRIPT"]\n',
        )
    )


def _write_if_changed(path: Path, content: str) -> bool:
    encoded = content.encode("utf-8")
    if path.exists() and path.read_bytes() == encoded:
        return False
    path.write_bytes(encoded)
    return True


def _generated_source_is_current(path: Path, content: str) -> bool:
    return path.exists() and path.read_bytes() == content.encode("utf-8")


def generated_sources_are_current() -> bool:
    return (
        _generated_source_is_current(_INTERACTION_OUTPUT, webui_interaction_source())
        and _generated_source_is_current(_BRIDGE_OUTPUT, webui_bridge_source())
        and _generated_source_is_current(_IME_OUTPUT, generated_ime_probe_module_text())
        and _generated_source_is_current(_PRELOAD_OUTPUT, generated_preload_manifest_text())
    )


def write_generated_sources() -> bool:
    bridge_changed = _write_if_changed(_BRIDGE_OUTPUT, webui_bridge_source())
    interaction_changed = _write_if_changed(_INTERACTION_OUTPUT, webui_interaction_source())
    ime_changed = _write_if_changed(_IME_OUTPUT, generated_ime_probe_module_text())
    preload_changed = _write_if_changed(_PRELOAD_OUTPUT, generated_preload_manifest_text())
    return bridge_changed or interaction_changed or ime_changed or preload_changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail if a generated carrier is stale.")
    args = parser.parse_args(argv)
    if args.check:
        if generated_sources_are_current():
            return 0
        sys.stderr.write("Embedded source carriers are stale.\n")
        return 1
    if write_generated_sources():
        sys.stdout.write("Generated embedded source carriers.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "GENERATED_PRELOAD_RESOURCES",
    "generated_ime_probe_module_text",
    "generated_preload_manifest_text",
    "generated_sources_are_current",
    "main",
    "local_app_ui_source",
    "webui_bridge_source",
    "webui_interaction_source",
    "webui_receiver_source",
    "write_generated_sources",
]
