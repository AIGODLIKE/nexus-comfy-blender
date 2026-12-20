"""Visible surface assembly phases."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ....contracts.availability import WebHelperStatus, WebRuntimePackageInfo, WebRuntimePackageStatus
from ....contracts.errors import WebSessionErrorCode
from ....contracts.native_surface import WebFrameChannelConfig, WebSlotStartResult
from ....contracts.session import WebSessionInfo, WebSessionStatus
from ....native.bridge_load_types import NativeBridgeLoadError
from ....native.platforms import NativeBridgePlatform
from ...helper.ports import HelperSessionRegistryPort
from ..error_codes import (
    helper_status_session_error_code,
    native_bridge_session_error_code,
    runtime_package_session_error_code,
)
from ..state.store import WebSessionStore
from ..surface.frame_channel import _frame_channel_config, _surface_launch
from ..surface.native_bridge import SurfaceBridgeCoordinator
from ..surface.timing import VisibleSurfaceTiming
from .startup import SessionStartupCoordinator
from .state import VisibleSessionState


class _SlotSessionEpoch(Protocol):
    def __call__(self, session_id: str, *, refresh: bool) -> str: ...


class MarkVisibleSessionError(Protocol):
    def __call__(
        self,
        session_id: str,
        *,
        code: WebSessionErrorCode,
        message: str,
    ) -> WebSessionInfo: ...


@dataclass(frozen=True, slots=True)
class VisibleSurfaceAssemblyContext:
    runtime_id: str
    process_token: str | None
    helper_registry: HelperSessionRegistryPort
    session_store: WebSessionStore
    surface_bridge: SurfaceBridgeCoordinator
    visible_state: VisibleSessionState
    timing: VisibleSurfaceTiming
    slot_session_epoch: _SlotSessionEpoch
    mark_visible_session_error: MarkVisibleSessionError


@dataclass(frozen=True, slots=True)
class VisibleSurfaceAssemblyRequest:
    session: WebSessionInfo
    slot_id: int
    web_root: Path
    layout: NativeBridgePlatform
    runtime_package: WebRuntimePackageInfo
    create_requested_message: str
    reset_diagnostics_on_success: bool = False


@dataclass(frozen=True, slots=True)
class SurfaceLaunchResolution:
    """Resolved prerequisites shared by every surface lifecycle action."""

    slot_id: int
    layout: NativeBridgePlatform
    runtime_package: WebRuntimePackageInfo


def sync_surface_creation_results(
    helper_registry: HelperSessionRegistryPort,
    session_store: WebSessionStore,
    mark_error: MarkVisibleSessionError,
) -> None:
    """Complete acknowledged surface assemblies after the shared helper poll."""

    for session in session_store.list_active_sessions():
        if session.status != WebSessionStatus.WAITING_CREATE_ACK:
            continue
        helper = helper_registry.helper_for_session(session.session_id)
        result = helper.surface_creation_result(session.surface_id) if helper is not None else None
        if result is None:
            continue
        if result.ok:
            session_store.mark_surface_created(session.session_id, result.message)
        else:
            mark_error(session.session_id, code=WebSessionErrorCode.HELPER_UNAVAILABLE, message=result.message)


def resolve_surface_launch_or_fail(
    *,
    startup: SessionStartupCoordinator,
    session: WebSessionInfo,
    web_root: Path,
    mark_error: MarkVisibleSessionError,
) -> SurfaceLaunchResolution | WebSessionInfo:
    """Resolve slot, platform and runtime package for one surface lifecycle action.

    On any missing prerequisite this runs the full failure compensation through
    mark_error before returning the error session; callers must not expect a
    side-effect-free probe.
    """
    slot_id = session.slot.slot_id
    if slot_id is None:
        return mark_error(
            session.session_id,
            code=WebSessionErrorCode.SLOT_STATE_ERROR,
            message="Nexus UI Web visible session has no native slot.",
        )
    layout = startup.current_platform()
    if layout is None:
        return mark_error(
            session.session_id,
            code=WebSessionErrorCode.PLATFORM_UNSUPPORTED,
            message="Nexus UI Web is not available on this platform.",
        )
    runtime_package = startup.check_runtime_package(web_root, layout)
    if runtime_package.info.status != WebRuntimePackageStatus.AVAILABLE:
        return mark_error(
            session.session_id,
            code=runtime_package_session_error_code(runtime_package.info.status),
            message=runtime_package.blocker_message,
        )
    return SurfaceLaunchResolution(
        slot_id=slot_id,
        layout=layout,
        runtime_package=runtime_package.info,
    )


def assemble_visible_surface(
    context: VisibleSurfaceAssemblyContext,
    request: VisibleSurfaceAssemblyRequest,
) -> WebSessionInfo:
    frame_channel = _assembly_frame_channel(context, request)
    slot_start = _start_native_slot(context, request, frame_channel)
    if isinstance(slot_start, WebSessionInfo):
        return slot_start
    if not slot_start.ok:
        return _mark_assembly_error(
            context,
            request,
            code=WebSessionErrorCode.ROUTE_A_SLOT_START_FAILED,
            message=slot_start.message,
        )

    context.timing.mark_native_slot_ready(request.session, slot_id=request.slot_id, message=slot_start.message)
    session = context.session_store.mark_surface_create_requested(
        request.session.session_id,
        request.create_requested_message,
    )
    helper = context.helper_registry.ensure_for_session(
        session,
        request.runtime_package,
        surface=_surface_launch(session, frame_channel=frame_channel),
    )
    if helper.status != WebHelperStatus.RUNNING:
        return _mark_assembly_error(
            context,
            request,
            code=helper_status_session_error_code(helper.status),
            message=helper.message,
        )

    context.visible_state.add(session.session_id)
    if request.reset_diagnostics_on_success:
        context.surface_bridge.reset_draw_diagnostics(session.session_id)
    return session


def _assembly_frame_channel(
    context: VisibleSurfaceAssemblyContext,
    request: VisibleSurfaceAssemblyRequest,
) -> WebFrameChannelConfig:
    return _frame_channel_config(
        runtime_id=context.runtime_id,
        process_token=context.process_token,
        helper_key=request.session.helper_key,
        session_id=request.session.session_id,
        slot_id=request.slot_id,
        surface_id=request.session.surface_id,
        epoch=context.slot_session_epoch(request.session.session_id, refresh=False),
    )


def _start_native_slot(
    context: VisibleSurfaceAssemblyContext,
    request: VisibleSurfaceAssemblyRequest,
    frame_channel: WebFrameChannelConfig,
) -> WebSlotStartResult | WebSessionInfo:
    try:
        return context.surface_bridge.start_slot(
            web_root=request.web_root,
            layout=request.layout,
            slot_id=request.slot_id,
            frame_channel=frame_channel,
        )
    except NativeBridgeLoadError as exc:
        return _mark_assembly_error(
            context,
            request,
            code=native_bridge_session_error_code(exc.code),
            message=exc.detail or str(exc),
        )


def _mark_assembly_error(
    context: VisibleSurfaceAssemblyContext,
    request: VisibleSurfaceAssemblyRequest,
    *,
    code: WebSessionErrorCode,
    message: str,
) -> WebSessionInfo:
    return context.mark_visible_session_error(
        request.session.session_id,
        code=code,
        message=message,
    )


__all__ = [
    "MarkVisibleSessionError",
    "SurfaceLaunchResolution",
    "VisibleSurfaceAssemblyContext",
    "VisibleSurfaceAssemblyRequest",
    "assemble_visible_surface",
    "resolve_surface_launch_or_fail",
    "sync_surface_creation_results",
]
