"""Forward public drag calls to the client's elected provider."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, cast

from ._public_conversion import raise_web_operation_error
from .contracts.drag import WebDragPreview, WebDragState, WebDragValidator

if TYPE_CHECKING:
    from .app import WebPlugin


def drag_call(plugin: WebPlugin, operation: str, payload: dict[str, object]) -> WebDragState | None:
    try:
        provider = plugin._provider_for_operation(operation="use image drag")
        validator = payload.get("validate_target")
        if validator is not None:
            from .provider.callbacks import create_callback_capability

            if not callable(validator):
                raise TypeError("Drag validator must be callable.")
            payload = payload | {
                "validate_target": create_callback_capability(
                    callback_kind="drag_validate",
                    client_context=plugin._client_context,
                    callback=validator,
                )
            }

        result = provider.call(
            operation,
            payload | {"client_instance_id": plugin._client_context.client_instance_id, "region_target": True},
        )
        if result is not None and not isinstance(result, WebDragState):
            raise RuntimeError("Nexus Web provider returned an invalid drag state.")
        if result is None and operation == "drag_begin":
            raise RuntimeError("Nexus Web provider did not start the drag.")
        return result
    except (RuntimeError, TypeError, ValueError, OSError, ArithmeticError, ReferenceError) as exc:
        raise_web_operation_error(exc)


def begin_drag(
    plugin: WebPlugin,
    window_key: str,
    preview: WebDragPreview,
    mode: Literal["release", "click"],
    hide_source: bool,
    validate_target: WebDragValidator | None,
) -> WebDragState:
    return cast(
        WebDragState,
        drag_call(
            plugin,
            "drag_begin",
            {
                "window_key": window_key,
                "preview": preview,
                "mode": mode,
                "hide_source": hide_source,
                "validate_target": validate_target,
            },
        ),
    )


def window_visibility(plugin: WebPlugin, window_key: str, *, restore: bool) -> bool:
    try:
        provider = plugin._provider_for_operation(operation="restore Web window")
        result = provider.call(
            "window_visibility",
            {
                "client_instance_id": plugin._client_context.client_instance_id,
                "window_key": window_key,
                "restore": restore,
            },
        )
        if not isinstance(result, bool):
            raise RuntimeError("Invalid Web window visibility result.")
        return result
    except (RuntimeError, ValueError, TypeError) as exc:
        raise_web_operation_error(exc)
