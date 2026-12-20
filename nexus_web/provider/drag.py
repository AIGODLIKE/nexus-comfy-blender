"""Client-scoped provider operations for image drags."""

from __future__ import annotations

from dataclasses import replace
from sys import exception

from ..contracts.drag import WebDragFeedback, WebDragPreview, WebDragState, WebDragTarget, WebDragValidator
from ..contracts.errors import RECOVERABLE_EXCEPTIONS, report_recoverable_exception
from ..host.drag import session
from .local_clients import require_provider_client
from .payload_validation import payload_dict, required_text, required_type


def dispatch_drag(operation: str, payload: object) -> WebDragState | None:
    data = payload_dict(payload)
    region_target = data.get("region_target", False)
    if not isinstance(region_target, bool):
        raise TypeError("region_target must be boolean.")
    result = _dispatch_drag(operation, data)
    if result is not None and result.target is not None and not region_target:
        return replace(result, target=replace(result.target, region_pointer=None))
    return result


def _dispatch_drag(operation: str, data: dict[str, object]) -> WebDragState | None:
    instance_id = required_text(data, "client_instance_id")
    client = require_provider_client(instance_id)
    if operation == "drag_begin":
        validator = data.get("validate_target")

        hidden = data.get("hide_source", False)
        if not isinstance(hidden, bool):
            raise TypeError("hide_source must be boolean.")
        client.register_cleanup("image_drag", lambda: session.release_client(instance_id))
        return session.begin_drag(
            client_instance_id=instance_id,
            plugin_id=client.plugin_id,
            client_key=client.client_key,
            window_key=required_text(data, "window_key"),
            preview=required_type(data, "preview", WebDragPreview),
            mode=required_text(data, "mode"),
            hide_source=hidden,
            validate_target=_validator(validator, instance_id),
        )
    drag_id = required_text(data, "drag_id")
    if operation == "drag_state":
        return session.drag_state(instance_id, drag_id)
    if operation == "drag_cancel":
        return session.cancel_drag(instance_id, drag_id)
    raise RuntimeError("Unknown image drag operation.")


def dispatch_visibility(payload: object) -> bool:
    from ..host.window.visibility import owned_window, restore_window

    data = payload_dict(payload)
    client = require_provider_client(required_text(data, "client_instance_id"))
    record = owned_window(client.plugin_id, client.client_key, required_text(data, "window_key"))
    if record is None:
        return False
    if data.get("restore") is True:
        return restore_window(record)
    return record.hidden


def _validator(capability: object, instance_id: str) -> WebDragValidator | None:
    if capability is None:
        return None
    from .callbacks import invoke_callback_capability, require_callback_capability

    require_callback_capability(capability, client_instance_id=instance_id, callback_kind="drag_validate")

    def validate(target: WebDragTarget | None) -> WebDragFeedback:
        returned = False
        try:
            result = invoke_callback_capability(
                capability, target, client_instance_id=instance_id, callback_kind="drag_validate"
            )
            returned = True
        finally:
            if not returned:
                error = exception()
                # Plugin-defined failures cannot cross the provider boundary as
                # Blender modal errors. Keep their traceback in the framework diagnostics.
                if isinstance(error, Exception) and not isinstance(
                    error, (*RECOVERABLE_EXCEPTIONS, ArithmeticError, ReferenceError)
                ):
                    report_recoverable_exception("WebDrag", error, "plugin drag target validation failed")
                    raise RuntimeError("Plugin drag target validation failed.") from error
        if not isinstance(result, WebDragFeedback):
            raise TypeError("Drag validator returned invalid feedback.")
        return result

    return validate
