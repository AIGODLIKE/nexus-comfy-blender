"""Cross-copy provider wire constants and internal field validation."""

from __future__ import annotations

PROVIDER_REGISTRY_KEY = "provider_registry_v2"
PROVIDER_REGISTRY_MARKER = "nexus_web.provider_registry"
PROVIDER_REGISTRY_SCHEMA = 2
PROVIDER_CAPABILITY_ABI = 5
PROVIDER_ENDPOINT_ABI = 2
WINDOW_SIDE_PANELS_CAPABILITY = "window_side_panels"
WINDOW_FILL_AREA_CAPABILITY = "window_fill_area"
WINDOW_LAYOUT_UPDATE_CAPABILITY = "window_layout_update"

PROVIDER_HAS_NATIVE_RESPONSIBILITIES_OPERATION = "host_has_native_responsibilities"
PROVIDER_TRANSITION_WAKE_NAMESPACE = "nexus_web.provider"
PROVIDER_TRANSITION_WAKE_NAME = "transition_wakeup"
PROVIDER_TRANSITION_WAKE_ABI = 1


def require_provider_int_field(data: dict[str, object], field: str) -> int:
    value = data.get(field)
    if not isinstance(value, int) or isinstance(value, bool):
        raise RuntimeError(f"Nexus Web provider field is invalid: {field}.")
    return value


__all__ = [
    "WINDOW_FILL_AREA_CAPABILITY",
    "WINDOW_LAYOUT_UPDATE_CAPABILITY",
    "WINDOW_SIDE_PANELS_CAPABILITY",
    "PROVIDER_CAPABILITY_ABI",
    "PROVIDER_ENDPOINT_ABI",
    "PROVIDER_HAS_NATIVE_RESPONSIBILITIES_OPERATION",
    "PROVIDER_REGISTRY_KEY",
    "PROVIDER_REGISTRY_MARKER",
    "PROVIDER_REGISTRY_SCHEMA",
    "PROVIDER_TRANSITION_WAKE_ABI",
    "PROVIDER_TRANSITION_WAKE_NAME",
    "PROVIDER_TRANSITION_WAKE_NAMESPACE",
]
