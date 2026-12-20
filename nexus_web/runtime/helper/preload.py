"""One bounded preload preparation handshake per helper process epoch."""

from __future__ import annotations

import base64

from ...cef.args import HelperLaunchConfig
from ...identity.preload import MAX_PRELOAD_MANIFEST_BYTES, MAX_PRELOAD_TOTAL_BYTES, PreloadResourceError
from ..preload import PreparedPreloadResources, prepare_preload_resources
from .control_dispatcher import HelperControlAckCompletion, HelperControlDispatcher

# Base64 bodies plus bounded metadata, token separators and the control MAC.
MAX_PRELOAD_CONTROL_BYTES = 768 * 1024
PRELOAD_TIMEOUT_SECONDS = 5.0


def encode_preload_resources(resources: PreparedPreloadResources, *, epoch: int) -> str:
    """Encode validated bytes, never a directory for the helper to reread."""
    identity = resources.identity
    fields = [
        str(epoch),
        str(resources.manifest.format_version),
        identity.release_version,
        str(identity.generation),
        identity.fingerprint,
        str(resources.manifest.total_bytes),
        str(len(resources.resources)),
    ]
    metadata_bytes = 256
    for resource in resources.resources:
        entry = resource.entry
        metadata = [
            str(entry.order),
            base64.b64encode(entry.path.encode("utf-8")).decode("ascii"),
            entry.format,
            str(entry.byte_length),
            entry.sha256,
        ]
        metadata_bytes += len(metadata[1]) + len(entry.format) + len(entry.sha256) + 32
        fields.extend((*metadata, base64.b64encode(resource.content).decode("ascii")))
    payload = " ".join(fields)
    if (
        epoch <= 0
        or metadata_bytes > MAX_PRELOAD_MANIFEST_BYTES
        or resources.manifest.total_bytes > MAX_PRELOAD_TOTAL_BYTES
        or len(payload) + 256 > MAX_PRELOAD_CONTROL_BYTES
    ):
        raise PreloadResourceError("Preload control request exceeds its supported bounds. Restart Blender.")
    return payload


class HelperPreloadPreparation:
    """Keep process preparation separate from the provider-owned resource cache."""

    def __init__(self, control: HelperControlDispatcher) -> None:
        self._control = control
        self._epoch: int | None = None
        self._fingerprint = ""
        self.result: HelperControlAckCompletion | None = None

    def begin(self, config: HelperLaunchConfig) -> str:
        resources = prepare_preload_resources()
        if self._epoch == config.upstream_epoch:
            if self._fingerprint != resources.identity.fingerprint:
                raise PreloadResourceError("Helper preload identity changed. Restart Blender.")
            return self._fingerprint
        payload = encode_preload_resources(resources, epoch=config.upstream_epoch)
        self._epoch = config.upstream_epoch
        self._fingerprint = resources.identity.fingerprint
        sent = self._control.prepare_preload(config=config, payload=payload, timeout_seconds=PRELOAD_TIMEOUT_SECONDS)
        self.result = None if sent.ok else HelperControlAckCompletion(False, sent.message)
        return self._fingerprint

    def advance(self) -> None:
        if self._epoch is not None and self.result is None:
            self.result = self._control.take_preload_completion()

    def clear(self) -> None:
        self._epoch = None
        self._fingerprint = ""
        self.result = None
