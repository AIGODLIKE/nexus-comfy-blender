"""WebUI helper event pump for visible Web sessions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ....cef.page_data import PageDataMessage, PageDataTarget, PageDataWrite, page_data_batches
from ....contracts.errors import WebSessionErrorCode
from ....contracts.session import _TERMINAL_SESSION_STATUSES, WebSessionInfo, WebSessionStatus
from ...helper.ports import HelperWebUIPort
from ...webui.action.builtins import discard_pending_builtin_actions
from ...webui.action.registry import discard_webui_request_budgets
from ...webui.event_dispatch import (
    WEBUI_RESOURCE_COMPLETED_EVENT,
    clear_session_events,
    flush_event_messages,
    framework_event_message_for_session,
)
from ...webui.helper_event import WebUIHelperEvent
from ...webui.host_message import HostMessage, encode_host_message
from ...webui.protocol import (
    WebUIResponse,
    parse_webui_request,
)
from ...webui.protocol_base import (
    JSONValue,
    WebUIProtocolError,
    decode_base64_json,
)
from ...webui.resource.ledger import discard_web_resources_for_session
from ...webui.state.scheduler import StateCleanupReason, WebUIStateScheduler
from ..host_port import (
    WebSessionCompletionGatewayStatus,
    WebSessionHostPort,
    WebSessionResourceOperationBinding,
)
from ..state.store import WebSessionStore
from . import interaction as _interaction
from . import support as _support
from .message import handle_webui_interaction_message
from .page_translation import PageTranslations
from .popup import handle_popup_rect_event
from .request_dispatch import dispatch_webui_parsed_request
from .text_focus import handle_text_focus_event
from .transform_events import prepare_webui_events_for_pump
from .window import (
    CloseCurrentWindowCommand,
    PendingWindowClose,
    execute_close_current_window,
)

_SessionFailureHandler = Callable[[str, str], None]


@dataclass(slots=True)
class WebUIEventPump:
    """Process WebUI page-to-host events for visible sessions.

    INTENTIONAL_COORDINATOR: this class is a dispatch hub with many thin
    methods by design; each method routes one event kind or flush step to a
    delegated module (``WebUIInteractionTransformPump`` for interaction,
    ``WebUIStateScheduler`` for state push, ``dispatch_webui_parsed_request``
    for page requests, ``execute_close_current_window`` for window ops, and
    ``host_port`` for resource-IO completions).
    The method count reflects the number of distinct event kinds, not
    accumulated behavior. Keep new handlers as thin routers here and put the
    actual work in the delegated modules.
    """

    session_store: WebSessionStore
    host_port: WebSessionHostPort
    state_scheduler: WebUIStateScheduler = field(default_factory=WebUIStateScheduler)
    interaction_transform: _interaction.WebUIInteractionTransformPump = field(
        default_factory=_interaction.WebUIInteractionTransformPump
    )
    translations: PageTranslations = field(default_factory=PageTranslations)
    deferred_window_operations: list[PendingWindowClose] = field(default_factory=list[PendingWindowClose])
    session_failure_handler: _SessionFailureHandler | None = None
    before_page_events: Callable[[str], None] | None = None

    def __post_init__(self) -> None:
        self.state_scheduler.set_active_transform_owner_predicate(self.interaction_transform.owns_active_transform)

    def next_state_flush_delay(self) -> float | None:
        """Return seconds until a rate-limited state push becomes due, if any."""

        return self.state_scheduler.next_state_flush_delay()

    def set_session_failure_handler(self, handler: _SessionFailureHandler) -> None:
        self.session_failure_handler = handler

    def pump_session(self, session: WebSessionInfo, helper_lifecycle: HelperWebUIPort) -> int:
        count = self._flush_deferred_window_operations()
        latest_session = self.session_store.get_session(session.session_id)
        if latest_session is None:
            return count
        if latest_session.status in _TERMINAL_SESSION_STATUSES:
            return count
        if latest_session.status == WebSessionStatus.WAITING_CREATE_ACK:
            return count
        session = latest_session
        target = self._page_target(session)
        if target is not None and helper_lifecycle.page_data_status(session.surface_id, target) == "failed":
            self._fail_session(session, "Web page delivery expired or failed.")
            return count
        count += self._flush_interaction_responses(session, helper_lifecycle)
        if self._session_has_ended(session.session_id):
            return count
        count += self._flush_host_messages(session, helper_lifecycle)
        if self._session_has_ended(session.session_id):
            return count
        self.interaction_transform.begin_pump()
        latest_updates = 0
        events = self._read_page_events(session, helper_lifecycle)
        if self._session_has_ended(session.session_id):
            return count
        for event in events:
            event_count, direct_count = self._handle_pump_event(session, helper_lifecycle, event)
            count += event_count
            latest_updates += direct_count
            if self._session_has_ended(session.session_id):
                return count
        count += self.interaction_transform.flush_deferred_updates(session=session)
        self._flush_preview_values_if_needed(latest_updates)
        latest_session = self._latest_session_for_flush(session)
        if latest_session.status in _TERMINAL_SESSION_STATUSES:
            return count
        count += self._flush_interaction_responses(latest_session, helper_lifecycle)
        if self._session_has_ended(session.session_id):
            return count
        count += self._flush_host_messages(latest_session, helper_lifecycle)
        if self._session_has_ended(session.session_id):
            return count
        count += self._drain_resource_io_completions(latest_session, helper_lifecycle)
        return count

    def _read_page_events(
        self, session: WebSessionInfo, helper_lifecycle: HelperWebUIPort
    ) -> tuple[WebUIHelperEvent, ...]:
        raw_events = helper_lifecycle.read_webui_events(session.surface_id)
        if raw_events and self.before_page_events is not None:
            # The helper writes the resize ACK before page IPC for the new
            # viewport. Commit it before matching snapshots against the size.
            self.before_page_events(session.session_id)
        return prepare_webui_events_for_pump(events=raw_events)

    def _session_has_ended(self, session_id: str) -> bool:
        current = self.session_store.get_session(session_id)
        return current is None or current.status in _TERMINAL_SESSION_STATUSES

    def _flush_preview_values_if_needed(self, latest_updates: int) -> None:
        if latest_updates > 0:
            self.interaction_transform.flush_preview_values()

    def _handle_pump_event(
        self,
        session: WebSessionInfo,
        helper_lifecycle: HelperWebUIPort,
        event: WebUIHelperEvent,
    ) -> tuple[int, int]:
        lifecycle_result = self._handle_lifecycle_event(session, event)
        if lifecycle_result is not None:
            return lifecycle_result
        if event.kind == "ordered" and event.coalesce_key == "@nexus.native_select":
            if not self._event_matches_current_context(session.session_id, event):
                return 0, 0
            accepted = self._send_page_data(session, helper_lifecycle, (PageDataMessage("host", event.payload),))
            return (1, 0) if accepted else (0, 0)
        if event.kind in {"ordered", "latest"}:
            handled = self._handle_webui_message(session.session_id, helper_lifecycle, event)
            return (1, int(event.kind == "latest")) if handled else (0, 0)
        if event.kind == "popup_rect":
            return self._handle_popup_rect_event(session.session_id, event)
        return 0, 0

    def _handle_lifecycle_event(
        self,
        session: WebSessionInfo,
        event: WebUIHelperEvent,
    ) -> tuple[int, int] | None:
        if event.kind == "page_translation":
            self.translations.receive(session, event)
            return 1, 0
        if event.kind == "browser_state":
            return (1, 0) if self._handle_browser_state_event(session.session_id, event.payload) else (0, 0)
        if event.kind == "context_created":
            return (1, 0) if self._handle_context_created(session.session_id, event) else (0, 0)
        if event.kind == "context_released":
            return (1, 0) if self._handle_context_released(session.session_id, event) else (0, 0)
        if event.kind == "text_focus":
            if not self._event_matches_current_context(session.session_id, event):
                return 0, 0
            handled = handle_text_focus_event(
                session_store=self.session_store,
                session_id=session.session_id,
                sequence=event.sequence,
                payload=event.payload,
            )
            return (1, 0) if handled else (0, 0)
        return None

    def _handle_popup_rect_event(
        self,
        session_id: str,
        event: WebUIHelperEvent,
    ) -> tuple[int, int]:
        handled = handle_popup_rect_event(
            session_store=self.session_store,
            session_id=session_id,
            payload=event.payload,
        )
        return (1, 0) if handled else (0, 0)

    def _latest_session_for_flush(self, session: WebSessionInfo) -> WebSessionInfo:
        if session.hidden:
            return session
        return self.session_store.get_session(session.session_id) or session

    def clear_session(
        self,
        session: WebSessionInfo,
        helper_lifecycle: HelperWebUIPort | None = None,
        *,
        reason: StateCleanupReason = "session_closed",
        emit_lifecycle: bool = True,
    ) -> None:
        if reason == "disconnected":
            session = self.session_store.bump_connection_epoch(session.session_id)
        messages = self.state_scheduler.clear_session(
            session=session,
            reason=reason,
            queue_messages=helper_lifecycle is None,
            emit_lifecycle=emit_lifecycle,
        )
        discard_pending_builtin_actions(session.session_id)
        self.translations.discard(session.session_id)
        self._discard_deferred_window_operations(session.session_id)
        clear_session_events(session=session)
        discard_web_resources_for_session(session)
        self.host_port.discard_resource_io_session_state(session=session)
        self.host_port.clear_animation_redraw_lease(session_id=session.session_id)
        self.interaction_transform.clear_session(session=session)
        discard_webui_request_budgets(
            plugin_id=session.plugin_id,
            client_key=session.client_key,
            session_id=session.session_id,
        )
        if helper_lifecycle is not None and messages:
            self._send_host_messages(session, helper_lifecycle, messages)

    def _handle_browser_state_event(self, session_id: str, payload: str) -> bool:
        try:
            value = decode_base64_json(payload)
        except WebUIProtocolError:
            return False
        if not isinstance(value, dict):
            return False
        self.session_store.update_browser_state(
            session_id,
            current_url=_support.json_string(value.get("url")),
            title=_support.json_string(value.get("title")),
            can_go_back=_support.json_bool(value.get("canGoBack")),
            can_go_forward=_support.json_bool(value.get("canGoForward")),
            loading=_support.json_bool(value.get("loading")),
        )
        return True

    def _handle_context_created(self, session_id: str, event: WebUIHelperEvent) -> bool:
        identity = self._parse_context_lifecycle_event(session_id, event)
        if identity is None:
            return False
        document_id, context_token, url, trusted, helper_epoch, page_generation = identity
        previous_page = self.session_store.current_page_generation(session_id)
        if previous_page is not None and previous_page[0] == helper_epoch and page_generation < previous_page[1]:
            return False
        old_identity = self.session_store.current_context_identity(session_id)
        new_identity = (document_id, context_token, helper_epoch)
        if old_identity is not None and old_identity != new_identity:
            old_session = self.session_store.get_session(session_id)
            if old_session is not None:
                self.clear_session(old_session, reason="stale", emit_lifecycle=False)
        self.session_store.remember_page_generation(
            session_id, helper_epoch=helper_epoch, page_generation=page_generation
        )
        self.session_store.activate_context(
            session_id,
            document_id=document_id,
            context_token=context_token,
            url=url,
            trusted=trusted,
            helper_epoch=helper_epoch,
        )
        return True

    def _handle_context_released(self, session_id: str, event: WebUIHelperEvent) -> bool:
        identity = self._parse_context_lifecycle_event(session_id, event)
        if identity is None:
            return False
        document_id, context_token, _url, _trusted, helper_epoch, _page_generation = identity
        current_identity = self.session_store.current_context_identity(session_id)
        if current_identity != (document_id, context_token, helper_epoch):
            return False
        old_session = self.session_store.get_session(session_id)
        if old_session is not None:
            self.clear_session(old_session, reason="stale", emit_lifecycle=False)
        return self.session_store.release_context(
            session_id,
            document_id=document_id,
            context_token=context_token,
            helper_epoch=helper_epoch,
        )

    def _parse_context_lifecycle_event(
        self,
        session_id: str,
        event: WebUIHelperEvent,
    ) -> _support.ContextLifecycleIdentity | None:
        helper_epoch = event.helper_epoch
        if helper_epoch is None:
            return None
        try:
            value = decode_base64_json(event.payload)
        except WebUIProtocolError:
            return None
        if not isinstance(value, dict):
            return None
        identity = _support.context_identity_from_payload(
            value,
            session_id=session_id,
            helper_epoch=helper_epoch,
        )
        if identity is None:
            return None
        _, _, url, trusted, _, _ = identity
        session = self.session_store.get_session(session_id)
        if session is None:
            return None
        source_key = _support.local_file_document_key(session.source.value)
        context_key = _support.local_file_document_key(url)
        expected_trusted = (
            session.source.kind.value == "local_plugin" and source_key is not None and source_key == context_key
        )
        if trusted != expected_trusted:
            return None
        return identity

    def _event_matches_current_context(self, session_id: str, event: WebUIHelperEvent) -> bool:
        return self.session_store.context_matches(
            session_id,
            context_token=event.context_token,
            helper_epoch=event.helper_epoch,
        )

    def _handle_webui_message(
        self,
        session_id: str,
        helper_lifecycle: HelperWebUIPort,
        event: WebUIHelperEvent,
    ) -> bool:
        if not self._event_matches_current_context(session_id, event):
            return False
        session = self.session_store.get_session(session_id)
        if session is None or session.document_id is None or session.status in _TERMINAL_SESSION_STATUSES:
            return False
        try:
            value = decode_base64_json(event.payload)
        except WebUIProtocolError:
            return False
        trusted_document = _support.webui_document_is_trusted(session)
        interaction_handled = handle_webui_interaction_message(
            session_store=self.session_store,
            interaction_transform=self.interaction_transform,
            session=session,
            value=value,
            trusted_document=trusted_document,
            operation_key=event.coalesce_key,
        )
        if interaction_handled is not None:
            return interaction_handled
        try:
            request = parse_webui_request(value)
        except WebUIProtocolError as exc:
            response = _support.error_response_from_payload(value, session=session, error=exc)
            if response is None:
                return False
            self._send_webui_response(session, helper_lifecycle, response=response)
            return True

        dispatch_result = dispatch_webui_parsed_request(
            session=session,
            request=request,
            value=value,
            state_scheduler=self.state_scheduler,
            interaction_transform=self.interaction_transform,
            host_port=self.host_port,
            source_is_current=lambda: _support.action_source_is_current(
                session, self.session_store.get_session(session_id)
            ),
            send_deferred_response=lambda response: self._send_webui_response(
                session, helper_lifecycle, response=response
            ),
            operation_key=event.coalesce_key,
        )
        host_messages = dispatch_result.host_messages
        if host_messages and not self._send_host_messages(session, helper_lifecycle, host_messages):
            return True
        flush_event_messages(
            session=session,
            accept=lambda message: self._admit_host_message(session, helper_lifecycle, message, required=True),
        )
        if self._session_has_ended(session.session_id):
            return True
        response = dispatch_result.response
        if response is not None:
            if not self._send_webui_response(
                session,
                helper_lifecycle,
                response=response,
                flush_buffered_imports=dispatch_result.flush_buffered_imports,
            ):
                return True
        if dispatch_result.deferred_window_operations:
            self._defer_window_close(session, helper_lifecycle, dispatch_result.deferred_window_operations)
        return True

    def _flush_host_messages(self, session: WebSessionInfo, helper_lifecycle: HelperWebUIPort) -> int:
        for reconcile in self.interaction_transform.pop_pending_state_reconciles():
            self.state_scheduler.queue_forced_reconcile(reconcile)

        def accept(message: HostMessage) -> PageDataWrite:
            return self._admit_host_message(session, helper_lifecycle, message)

        def request_layout(generation: int) -> bool:
            if session.document_id is None:
                return False
            request = HostMessage("lifecycle", "measure_layout", session.session_id, session.document_id, generation)
            return accept(request) == "accepted"

        self.session_store.send_pending_layout_request(session.session_id, request_layout)
        states = self.state_scheduler.flush_session(session=session, accept=accept)
        events = flush_event_messages(session=session, accept=accept)
        return len(states) + len(events)

    def _admit_host_message(
        self, session: WebSessionInfo, helper: HelperWebUIPort, message: HostMessage, *, required: bool = False
    ) -> PageDataWrite:
        try:
            result = self._write_page_data(
                session, helper, (PageDataMessage("host", encode_host_message(message), message.coalesce_key),)
            )
        except (WebUIProtocolError, ValueError) as exc:
            self._fail_session(session, str(exc))
            return "write_failed"
        if result == "write_failed" or (required and result == "would_block"):
            self._fail_session(session, "Web page data could not be submitted.")
        return result

    def _send_host_messages(
        self,
        session: WebSessionInfo,
        helper_lifecycle: HelperWebUIPort,
        messages: tuple[HostMessage, ...],
    ) -> bool:
        try:
            batches = page_data_batches(
                PageDataMessage("host", encode_host_message(message), message.coalesce_key) for message in messages
            )
            return all(self._send_page_data(session, helper_lifecycle, batch) for batch in batches)
        except (WebUIProtocolError, ValueError) as exc:
            self._fail_session(session, str(exc))
            return False

    def _write_page_data(
        self, session: WebSessionInfo, helper: HelperWebUIPort, messages: tuple[PageDataMessage, ...]
    ) -> PageDataWrite:
        target = self._page_target(session)
        if target is None:
            return "stale"
        return helper.send_page_data(session.surface_id, target=target, messages=messages)

    def _page_target(self, session: WebSessionInfo) -> PageDataTarget | None:
        current = self.session_store.current_context_identity(session.session_id)
        generation = self.session_store.current_page_generation(session.session_id)
        if current is None or generation is None or current[0] != session.document_id or current[2] != generation[0]:
            return None
        return PageDataTarget(current[0], current[1], current[2], generation[1])

    def _send_page_data(
        self, session: WebSessionInfo, helper_lifecycle: HelperWebUIPort, messages: tuple[PageDataMessage, ...]
    ) -> bool:
        result = self._write_page_data(session, helper_lifecycle, messages)
        if result == "stale":
            return False
        if result != "accepted":
            self._fail_session(session, "Web page data could not be submitted: " + result)
            return False
        return True

    def _flush_interaction_responses(self, session: WebSessionInfo, helper_lifecycle: HelperWebUIPort) -> int:
        responses = self.interaction_transform.pop_pending_responses(session=session)
        for response in responses:
            if not self._send_webui_response(session, helper_lifecycle, response=response):
                return 0
        return len(responses)

    def _flush_deferred_window_operations(self) -> int:
        if not self.deferred_window_operations:
            return 0
        operations = tuple(self.deferred_window_operations)
        self.deferred_window_operations.clear()
        count = 0
        for pending in operations:
            operation = pending.command
            status = pending.helper.page_data_status(operation.surface_id, pending.target, pending.delivery_end)
            if status == "pending":
                self.deferred_window_operations.append(pending)
                continue
            if status == "failed":
                session = self.session_store.get_session(operation.session_id)
                if session is not None:
                    self._fail_session(session, "Window close response was not dispatched.")
            if status != "dispatched":
                continue
            if execute_close_current_window(
                operation,
                session_store=self.session_store,
                host_port=self.host_port,
            ):
                count += 1
        return count

    def _defer_window_close(
        self, session: WebSessionInfo, helper: HelperWebUIPort, operations: tuple[CloseCurrentWindowCommand, ...]
    ) -> None:
        target = self._page_target(session)
        if target is None:
            return
        marker = helper.page_data_checkpoint(session.surface_id, target)
        if marker > 0:
            self.deferred_window_operations.extend(
                PendingWindowClose(operation, helper, target, marker) for operation in operations
            )

    def _discard_deferred_window_operations(self, session_id: str) -> None:
        if not self.deferred_window_operations:
            return
        self.deferred_window_operations = [
            operation for operation in self.deferred_window_operations if operation.command.session_id != session_id
        ]

    def _send_webui_response(
        self,
        session: WebSessionInfo,
        helper_lifecycle: HelperWebUIPort,
        *,
        response: WebUIResponse,
        flush_buffered_imports: bool = False,
    ) -> bool:
        response64 = _support.encode_response_for_delivery(response)
        if not self._send_page_data(session, helper_lifecycle, (PageDataMessage("response", response64),)):
            return False
        if flush_buffered_imports:
            # Admit the subscription response before imports that require its ID.
            self.host_port.flush_buffered_external_files(session=session)
        return True

    def _drain_resource_io_completions(
        self,
        session: WebSessionInfo,
        helper_lifecycle: HelperWebUIPort,
    ) -> int:
        def write_completion(
            *,
            binding: WebSessionResourceOperationBinding,
            operation_id: str,
            result: JSONValue,
        ) -> WebSessionCompletionGatewayStatus:
            return self._write_resource_completion(
                session=session,
                helper_lifecycle=helper_lifecycle,
                binding=binding,
                operation_id=operation_id,
                result=result,
            )

        result = self.host_port.drain_resource_io_completions(
            session=session,
            gateway=write_completion,
        )
        if not result.failures:
            return result.delivered
        failure = result.failures[0]
        if failure.helper_unhealthy:
            helper_lifecycle.mark_control_channel_failed(failure.message)
        self._fail_session(session, failure.message)
        return result.delivered

    def _write_resource_completion(
        self,
        *,
        session: WebSessionInfo,
        helper_lifecycle: HelperWebUIPort,
        binding: WebSessionResourceOperationBinding,
        operation_id: str,
        result: JSONValue,
    ) -> WebSessionCompletionGatewayStatus:
        current = self.session_store.get_session(session.session_id)
        if current is None or current.status in _TERMINAL_SESSION_STATUSES or current.document_id is None:
            return "stale"
        if WebSessionResourceOperationBinding.from_session(current) != binding:
            return "stale"
        message = framework_event_message_for_session(
            session=current,
            name=WEBUI_RESOURCE_COMPLETED_EVENT,
            payload={"operationId": operation_id, "result": result},
        )
        if message is None:
            return "subscription_missing"
        return self._write_page_data(
            current, helper_lifecycle, (PageDataMessage("host", encode_host_message(message)),)
        )

    def _fail_session(
        self,
        session: WebSessionInfo,
        message: str,
    ) -> None:
        handler = self.session_failure_handler
        if handler is not None:
            handler(session.session_id, message)
            return
        self.clear_session(session, reason="disconnected", emit_lifecycle=False)
        self.session_store.mark_session_error(
            session.session_id,
            code=WebSessionErrorCode.HELPER_UNAVAILABLE,
            message=message,
        )


__all__ = ["WebUIEventPump"]
