"""Backend port registry for WebUI transform interaction preview writes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, cast, runtime_checkable

from ....identity.resolution import shared_namespace
from ....sharing import get_or_create_owned_state

TransformTimerCallback = Callable[[], float | None]


@dataclass(frozen=True, slots=True)
class InteractionTransformTargetSpec:
    target_id: str
    property_path: str


@dataclass(frozen=True, slots=True)
class InteractionTransformRotationBaseline:
    """Original rotation mode and raw RNA components captured at transaction begin."""

    rotation_mode: str
    raw_value: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class InteractionTransformBaseline:
    target_id: str
    property_path: str
    value: tuple[float, float, float]
    rotation_baseline: InteractionTransformRotationBaseline | None = None


@dataclass(frozen=True, slots=True)
class InteractionTransformPreviewValue:
    target_id: str
    property_path: str
    value: tuple[float, float, float]
    rotation_baseline: InteractionTransformRotationBaseline | None = None


@dataclass(frozen=True, slots=True)
class InteractionTransformPreviewError:
    target_id: str
    property_path: str
    code: str


@dataclass(frozen=True, slots=True)
class InteractionTransformCommitResult:
    errors: tuple[InteractionTransformPreviewError, ...]
    undo_pushed: bool
    undo_error_code: str | None = None


def errors_for_values(
    values: tuple[InteractionTransformPreviewValue, ...],
    *,
    code: str,
) -> tuple[InteractionTransformPreviewError, ...]:
    """Create one ordered error entry for every attempted transform value."""

    return tuple(
        InteractionTransformPreviewError(
            target_id=value.target_id,
            property_path=value.property_path,
            code=code,
        )
        for value in values
    )


@runtime_checkable
class InteractionTransformBackendPort(Protocol):
    """Backend operations required by the runtime interaction ledger."""

    def read_baselines(
        self,
        targets: tuple[InteractionTransformTargetSpec, ...],
    ) -> tuple[InteractionTransformBaseline, ...]: ...

    def apply_preview_values(
        self,
        values: tuple[InteractionTransformPreviewValue, ...],
    ) -> tuple[InteractionTransformPreviewError, ...]: ...

    def commit_transform_values(
        self,
        values: tuple[InteractionTransformPreviewValue, ...],
        *,
        undo_label: str,
    ) -> InteractionTransformCommitResult: ...

    def restore_transform_values(
        self,
        values: tuple[InteractionTransformPreviewValue, ...],
    ) -> tuple[InteractionTransformPreviewError, ...]: ...

    def stale_rotation_targets(
        self,
        baselines: tuple[InteractionTransformBaseline, ...],
    ) -> tuple[tuple[str, str], ...]: ...

    def ensure_preview_timer(self, callback: TransformTimerCallback, *, first_interval: float) -> None: ...

    def is_preview_timer_registered(self, callback: TransformTimerCallback) -> bool: ...

    def preview_interval_seconds(self) -> float: ...

    def preview_smoothing_tau_seconds(self) -> float: ...


_NAMESPACE = shared_namespace("webui")
_BACKEND_NAME = "interaction_transform_backend"


def _new_backend_store() -> object:
    return {}


def register_interaction_transform_backend(backend: InteractionTransformBackendPort) -> None:
    """Install the active Blender interaction backend port."""

    _store()["backend"] = backend


def discard_interaction_transform_backend() -> None:
    """Remove the active Blender interaction backend port."""

    _store().pop("backend", None)


def current_interaction_transform_backend() -> InteractionTransformBackendPort | None:
    """Return the current Blender interaction backend port, if installed."""

    backend = _store().get("backend")
    if isinstance(backend, InteractionTransformBackendPort):
        return backend
    return None


def _store() -> dict[str, object]:
    raw = get_or_create_owned_state(
        namespace=_NAMESPACE,
        name=_BACKEND_NAME,
        state_kind="runtime.webui.interaction_transform_backend",
        state_abi=1,
        factory=_new_backend_store,
    )
    if isinstance(raw, dict):
        return cast(dict[str, object], raw)
    raise RuntimeError("WebUI interaction backend shared slot is not a dictionary.")


__all__ = [
    "InteractionTransformBackendPort",
    "InteractionTransformBaseline",
    "InteractionTransformCommitResult",
    "InteractionTransformPreviewError",
    "InteractionTransformPreviewValue",
    "InteractionTransformRotationBaseline",
    "InteractionTransformTargetSpec",
    "TransformTimerCallback",
    "current_interaction_transform_backend",
    "discard_interaction_transform_backend",
    "errors_for_values",
    "register_interaction_transform_backend",
]
