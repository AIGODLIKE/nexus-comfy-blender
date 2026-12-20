"""Pointer command builders for Web host pointer routing."""

from __future__ import annotations

from ....contracts.session import WebSessionInfo
from ....runtime.input.protocol import (
    WEB_POINTER_BUTTON_NONE,
    WebPointerInputCommand,
    WebPointerInputKind,
)
from ....runtime.input.router import web_pointer_buttons_value, web_window_local_to_pointer_coordinates
from .types import WebHostPointerEvent, WebHostPointerEventKind


def command_for_event(
    session: WebSessionInfo,
    event: WebHostPointerEvent,
    *,
    local_x: float,
    local_y: float,
    buttons: int,
    click_count: int | None = None,
) -> WebPointerInputCommand | None:
    if event.kind == WebHostPointerEventKind.MOVE:
        return button_command(
            session,
            kind=WebPointerInputKind.MOVE,
            local_x=local_x,
            local_y=local_y,
            button=WEB_POINTER_BUTTON_NONE,
            buttons=buttons,
            modifiers=event.modifiers,
            click_count=event.click_count if click_count is None else click_count,
            delivery_barrier=event.delivery_barrier,
        )
    if event.kind == WebHostPointerEventKind.DOWN:
        button = event_button(event)
        if button == WEB_POINTER_BUTTON_NONE:
            return None
        return button_command(
            session,
            kind=WebPointerInputKind.DOWN,
            local_x=local_x,
            local_y=local_y,
            button=button,
            buttons=buttons,
            modifiers=event.modifiers,
            click_count=event.click_count if click_count is None else click_count,
        )
    if event.kind == WebHostPointerEventKind.UP:
        button = event_button(event)
        if button == WEB_POINTER_BUTTON_NONE:
            return None
        return button_command(
            session,
            kind=WebPointerInputKind.UP,
            local_x=local_x,
            local_y=local_y,
            button=button,
            buttons=buttons,
            modifiers=event.modifiers,
            click_count=event.click_count if click_count is None else click_count,
        )
    if event.kind == WebHostPointerEventKind.WHEEL:
        coordinates = web_window_local_to_pointer_coordinates(session, local_x, local_y)
        return WebPointerInputCommand(
            kind=WebPointerInputKind.WHEEL,
            coordinates=coordinates,
            delta_x=int(event.delta_x),
            delta_y=int(event.delta_y),
            buttons=web_pointer_buttons_value(buttons),
            modifiers=event.modifiers,
        )
    return None


def button_command(
    session: WebSessionInfo,
    *,
    kind: WebPointerInputKind,
    local_x: float,
    local_y: float,
    button: int,
    buttons: int,
    modifiers: int,
    click_count: int,
    delivery_barrier: bool = False,
) -> WebPointerInputCommand:
    coordinates = web_window_local_to_pointer_coordinates(session, local_x, local_y)
    return WebPointerInputCommand(
        kind=kind,
        coordinates=coordinates,
        button=web_pointer_buttons_value(button),
        buttons=web_pointer_buttons_value(buttons),
        modifiers=int(modifiers),
        click_count=max(1, int(click_count)),
        delivery_barrier=delivery_barrier,
    )


def event_button(event: WebHostPointerEvent) -> int:
    return web_pointer_buttons_value(event.button)
