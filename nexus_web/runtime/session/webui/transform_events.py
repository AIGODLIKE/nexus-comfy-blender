"""Prepare high-frequency transform update events for session pumping."""

from __future__ import annotations

from ....contracts.json import JSONValue
from ...webui.helper_event import WebUIHelperEvent
from ...webui.interaction.transform_payload import parse_interaction_transform_update_payload
from ...webui.interaction.transform_protocol import parse_interaction_transform_update
from ...webui.protocol_base import WebUIProtocolError, decode_base64_json


def prepare_webui_events_for_pump(
    *,
    events: tuple[WebUIHelperEvent, ...],
) -> tuple[WebUIHelperEvent, ...]:
    if not any(event.kind == "latest" for event in events):
        return events
    coalesced: list[WebUIHelperEvent] = []
    pending: dict[tuple[str | int | None, ...], tuple[int, WebUIHelperEvent]] = {}

    def flush_pending() -> None:
        coalesced.extend(event for _, event in pending.values())
        pending.clear()

    for event in events:
        if event.kind != "latest":
            flush_pending()
            coalesced.append(event)
            continue
        try:
            value = decode_base64_json(event.payload)
        except WebUIProtocolError:
            flush_pending()
            coalesced.append(event)
            continue
        candidate = _direct_transform_update_candidate(value, operation_key=event.coalesce_key)
        if candidate is None:
            flush_pending()
            coalesced.append(event)
            continue
        business_key, seq = candidate
        key = (*business_key, event.surface_id, event.helper_epoch, event.context_token, event.coalesce_key)
        current = pending.get(key)
        if current is None or seq > current[0]:
            pending[key] = (seq, event)
    flush_pending()
    return tuple(coalesced)


def _direct_transform_update_candidate(
    value: JSONValue,
    *,
    operation_key: str,
) -> tuple[tuple[str, str, str], int] | None:
    try:
        update = parse_interaction_transform_update(value, operation_key=operation_key)
        payload = parse_interaction_transform_update_payload(update.payload)
    except WebUIProtocolError:
        return None
    return (update.session_id, update.document_id, payload.interaction_id), payload.seq


__all__ = ["prepare_webui_events_for_pump"]
