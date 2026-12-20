"""Prepare and verify the Windows Helper CEF resource protocol smoke."""

from __future__ import annotations

import base64
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from nexus_web.runtime.helper.upstream import UPSTREAM_CHANNEL_WEBUI, HostUpstreamChannel, UpstreamRawEvent
from nexus_web.runtime.source.resource_resolver import WEB_LOCAL_PAGE_SCHEME, local_origin
from nexus_web.runtime.webui.resource.issue import publish_resource_data
from nexus_web.runtime.webui.resource.manifest import (
    data_filename,
    new_resource_token,
    resource_key,
    resource_token_digest,
    write_manifest_file,
    write_upload_manifest_file,
)
from nexus_web.runtime.webui.resource.protocol import WebUIResourceRef
from nexus_web.runtime.webui.resource.types import (
    WebResourceBinding,
    WebResourceRecord,
    WebResourceUploadRecord,
)

from .._shared.template_source import load_template, render_template

_TEMPLATE_ROOT = Path(__file__).with_name("templates")


@dataclass(frozen=True, slots=True)
class WindowsHelperResourceSmoke:
    root: Path
    page_root: Path
    page_url: str
    read_url: str
    read_manifest: Path
    read_record: WebResourceRecord
    missing_url: str
    first_upload_url: str
    first_upload_manifest: Path
    first_upload_data: Path
    first_upload_payload: bytes
    first_upload_record: WebResourceUploadRecord
    second_upload_url: str
    second_upload_manifest: Path
    second_upload_data: Path
    second_upload_payload: bytes
    second_upload_record: WebResourceUploadRecord
    completion_upload_url: str
    completion_upload_manifest: Path
    completion_upload_data: Path
    completion_upload_payload: bytes
    completion_upload_record: WebResourceUploadRecord
    tmp_dir: Path


def _write_smoke_page(run_root: Path) -> tuple[Path, str]:
    page_root = run_root / "web"
    page_root.mkdir()
    page_path = page_root / "resource_smoke.html"
    page_path.write_text(
        '<!doctype html><meta charset="utf-8">'
        "<title>Nexus resource smoke</title>"
        '<link rel="stylesheet" href="./resource_smoke.css">'
        '<script type="module" src="./resource_smoke_entry.mjs"></script>',
        encoding="utf-8",
    )
    (page_root / "resource_smoke.css").write_text(
        ":root { --nexus-local-page-smoke: module-chunk-ok; }\n",
        encoding="utf-8",
    )
    (page_root / "resource_smoke_chunk.mjs").write_text(
        "export const marker = 'module-chunk-ok';\n",
        encoding="utf-8",
    )
    (page_root / "resource_smoke_entry.mjs").write_text(
        "import { marker } from './resource_smoke_chunk.mjs';\n"
        "const cssMarker = getComputedStyle(document.documentElement)\n"
        "  .getPropertyValue('--nexus-local-page-smoke').trim();\n"
        "window.__nexusModuleSmoke = cssMarker === marker ? marker : 'css-failed';\n",
        encoding="utf-8",
    )
    origin = local_origin(
        plugin_id="plugin.resource_smoke",
        client_key="client.resource_smoke",
        root_id="resource-smoke-page",
    )
    return page_root, f"{WEB_LOCAL_PAGE_SCHEME}://{origin}/{page_path.name}"


def prepare_windows_helper_resource_smoke(resource_base: Path) -> WindowsHelperResourceSmoke:
    run_root = resource_base / f"run-{os.getpid()}-{time.time_ns()}"
    manifest_dir = run_root / "manifests"
    data_dir = run_root / "data"
    tmp_dir = run_root / "tmp"
    for directory in (manifest_dir, data_dir, tmp_dir):
        directory.mkdir(parents=True, exist_ok=False)

    page_root, page_url = _write_smoke_page(run_root)
    binding = WebResourceBinding(
        plugin_id="plugin.resource_smoke",
        client_key="client.resource_smoke",
        window_key=None,
        session_id="pending_context",
        document_id="pending_document",
        surface_id="surface.smoke",
        browser_state_key="runtime/default",
    )
    read_payload = b"NEXUS_RESOURCE_SMOKE\n" + (b"x" * (2 * 1024 * 1024))
    read_ref = WebUIResourceRef(
        resource_id="resource-smoke-read",
        kind="binary",
        mime="text/plain",
        byte_length=len(read_payload),
        revision=1,
    )
    read_record, read_issue = publish_resource_data(
        tmp_dir=tmp_dir,
        data_dir=data_dir,
        manifest_dir=manifest_dir,
        binding=binding,
        resource_key=resource_key(binding=binding, resource_id=read_ref.resource_id),
        ref=read_ref,
        data=read_payload,
        ttl_seconds=300.0,
        clock=time.time,
    )

    first_upload = b"NEXUS_UPLOAD_ONE"
    second_upload = b"NEXUS_UPLOAD_TWO"
    completion_upload = b"NEXUS_UPLOAD_COMPLETE"
    first_url, first_manifest, first_data, first_record = _publish_upload_issue(
        manifest_dir=manifest_dir,
        data_dir=data_dir,
        tmp_dir=tmp_dir,
        binding=binding,
        resource_id="resource-smoke-upload-one",
        payload=first_upload,
    )
    second_url, second_manifest, second_data, second_record = _publish_upload_issue(
        manifest_dir=manifest_dir,
        data_dir=data_dir,
        tmp_dir=tmp_dir,
        binding=binding,
        resource_id="resource-smoke-upload-two",
        payload=second_upload,
    )
    completion_url, completion_manifest, completion_data, completion_record = _publish_upload_issue(
        manifest_dir=manifest_dir,
        data_dir=data_dir,
        tmp_dir=tmp_dir,
        binding=binding,
        resource_id="resource-smoke-upload-completion",
        payload=completion_upload,
    )
    return WindowsHelperResourceSmoke(
        root=run_root,
        page_root=page_root,
        page_url=page_url,
        read_url=f"nexus-web://resource/{read_issue.token}",
        read_manifest=manifest_dir / read_record.manifest_filename,
        read_record=read_record,
        missing_url="nexus-web://resource/" + ("A" * 43),
        first_upload_url=first_url,
        first_upload_manifest=first_manifest,
        first_upload_data=first_data,
        first_upload_payload=first_upload,
        first_upload_record=first_record,
        second_upload_url=second_url,
        second_upload_manifest=second_manifest,
        second_upload_data=second_data,
        second_upload_payload=second_upload,
        second_upload_record=second_record,
        completion_upload_url=completion_url,
        completion_upload_manifest=completion_manifest,
        completion_upload_data=completion_data,
        completion_upload_payload=completion_upload,
        completion_upload_record=completion_record,
        tmp_dir=tmp_dir,
    )


def wait_windows_helper_trusted_context(
    upstream: HostUpstreamChannel,
    surface_id: str,
    *,
    timeout_ms: int,
    acknowledge: Callable[[tuple[UpstreamRawEvent, ...]], None] | None = None,
) -> tuple[str, str]:
    """Wait for the renderer-owned trusted identity used by resource smoke."""

    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        events = upstream.drain(max_events=3)
        if acknowledge is not None:
            acknowledge(events)
        for event in events:
            if (
                event.logical_channel != UPSTREAM_CHANNEL_WEBUI
                or event.surface_id != surface_id
                or event.kind != "context_created"
            ):
                continue
            try:
                payload = json.loads(base64.b64decode(event.payload, validate=True).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            payload_object = cast(dict[str, object], payload)
            session_id = payload_object.get("sessionId")
            document_id = payload_object.get("documentId")
            if (
                isinstance(session_id, str)
                and session_id == surface_id
                and isinstance(document_id, str)
                and document_id
                and payload_object.get("trusted") is True
            ):
                return session_id, document_id
        time.sleep(0.01)
    raise RuntimeError("trusted WebUI context was not observed")


def bind_windows_helper_resource_smoke(
    resources: WindowsHelperResourceSmoke,
    *,
    session_id: str,
    document_id: str,
) -> None:
    """Bind prepared smoke manifests to the renderer-created document."""

    if not session_id or not document_id:
        raise ValueError("Windows helper resource smoke identity is incomplete.")
    binding = replace(
        resources.read_record.binding,
        session_id=session_id,
        document_id=document_id,
    )
    read_record = replace(
        resources.read_record,
        binding=binding,
        resource_key=resource_key(
            binding=binding,
            resource_id=resources.read_record.ref.resource_id,
        ),
    )
    write_manifest_file(
        tmp_dir=resources.tmp_dir,
        destination=resources.read_manifest,
        record=read_record,
    )
    for record, destination in (
        (resources.first_upload_record, resources.first_upload_manifest),
        (resources.second_upload_record, resources.second_upload_manifest),
        (resources.completion_upload_record, resources.completion_upload_manifest),
    ):
        rebound_record = replace(
            record,
            binding=binding,
            resource_key=resource_key(binding=binding, resource_id=record.resource_id),
        )
        write_upload_manifest_file(
            tmp_dir=resources.tmp_dir,
            destination=destination,
            record=rebound_record,
        )


def windows_helper_resource_smoke_script(resources: WindowsHelperResourceSmoke) -> str:
    return render_template(
        load_template(_TEMPLATE_ROOT, "helper_resource_smoke.js"),
        {
            "__MISSING_URL__": json.dumps(resources.missing_url),
            "__READ_URL__": json.dumps(resources.read_url),
            "__FIRST_UPLOAD_URL__": json.dumps(resources.first_upload_url),
            "__SECOND_UPLOAD_URL__": json.dumps(resources.second_upload_url),
            "__COMPLETION_UPLOAD_URL__": json.dumps(resources.completion_upload_url),
        },
    )


def verify_windows_helper_resource_smoke(
    resources: WindowsHelperResourceSmoke,
    *,
    timeout_ms: int = 20_000,
) -> str | None:
    deadline = time.monotonic() + timeout_ms / 1000.0
    # The native upload publishes data before consuming its manifest. Observe
    # the completed transaction, not the intermediate data-file publication.
    while resources.completion_upload_manifest.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not _wait_bytes(
        resources.completion_upload_data,
        resources.completion_upload_payload,
        max(0, int((deadline - time.monotonic()) * 1000)),
    ):
        return "resource smoke completion marker not received"
    if not _wait_bytes(resources.first_upload_data, resources.first_upload_payload, 1_000):
        return "resource smoke first upload payload mismatch"
    if not _wait_bytes(resources.second_upload_data, resources.second_upload_payload, 1_000):
        return "resource smoke second upload payload mismatch"
    if (
        resources.first_upload_manifest.exists()
        or resources.second_upload_manifest.exists()
        or resources.completion_upload_manifest.exists()
    ):
        return "resource smoke upload manifest was not consumed"
    if not resources.read_manifest.exists():
        return "resource smoke read manifest was unexpectedly consumed"
    if any(resources.tmp_dir.iterdir()):
        return "resource smoke leaked a temporary file"
    return None


def _publish_upload_issue(
    *,
    manifest_dir: Path,
    data_dir: Path,
    tmp_dir: Path,
    binding: WebResourceBinding,
    resource_id: str,
    payload: bytes,
) -> tuple[str, Path, Path, WebResourceUploadRecord]:
    token = new_resource_token()
    digest = resource_token_digest(token)
    filename = data_filename()
    now = time.time()
    record = WebResourceUploadRecord(
        resource_key=resource_key(binding=binding, resource_id=resource_id),
        resource_id=resource_id,
        binding=binding,
        token=token,
        token_digest=digest,
        manifest_filename=f"{digest}.json",
        data_filename=filename,
        mime="application/octet-stream",
        byte_length=len(payload),
        expires_at_unix=now + 300.0,
        created_at_unix=now,
    )
    manifest_path = manifest_dir / record.manifest_filename
    write_upload_manifest_file(tmp_dir=tmp_dir, destination=manifest_path, record=record)
    return f"nexus-web://upload/{token}", manifest_path, data_dir / filename, record


def _wait_bytes(path: Path, expected: bytes, timeout_ms: int) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        if path.exists() and path.read_bytes() == expected:
            return True
        time.sleep(0.05)
    return path.exists() and path.read_bytes() == expected


__all__ = [
    "WindowsHelperResourceSmoke",
    "bind_windows_helper_resource_smoke",
    "prepare_windows_helper_resource_smoke",
    "verify_windows_helper_resource_smoke",
    "windows_helper_resource_smoke_script",
]
