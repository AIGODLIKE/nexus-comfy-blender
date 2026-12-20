"""Wire dispatch for trusted WebUI resource descriptor and URL requests."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from ....contracts.client_context import client_scope_key
from ....contracts.errors import WebSessionError
from ....contracts.session import WebSessionInfo
from ...source.resource_resolver import is_local_origin_host
from ..budget import release_request, reserve_request, webui_request_budget_store
from ..protocol import WebUIResourceIORequest, WebUIResourceRequest, WebUIResponse, error_response, success_response
from ..protocol_base import WebUIErrorCode
from ..session_identity import current_document_id_for_request
from .io_wire import ResourceIOWireHandler, WebUIResourceIOOutcome, get_resource_io_wire_handler
from .ledger import binding_from_session, get_web_resource_ledger
from .protocol import resource_ref_to_json
from .types import WebResourceBinding

_RESOURCE_URL_PREFIX = "nexus-web://resource/"
_UPLOAD_URL_PREFIX = "nexus-web://upload/"
_GENERIC_RESOURCE_MESSAGE = "Web resource is not available."


@dataclass(frozen=True, slots=True)
class WebUIResourceDispatchResult:
    response: WebUIResponse


def dispatch_webui_resource(
    *,
    session: WebSessionInfo,
    request: WebUIResourceRequest,
) -> WebUIResourceDispatchResult:
    """Dispatch one current-document resource request."""

    document_id = current_document_id_for_request(session=session, request=request)
    if document_id is None:
        return WebUIResourceDispatchResult(
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=request.document_id,
                channel="resource",
                method=request.method,
                code=WebUIErrorCode.SESSION_CLOSED,
                message="WebUI request target is no longer current.",
            )
        )
    scope_key = client_scope_key(session.plugin_id, session.client_key)
    budget_error = reserve_request(
        webui_request_budget_store(),
        scope_key=scope_key,
        session_id=session.session_id,
        document_id=document_id,
    )
    if budget_error is not None:
        return WebUIResourceDispatchResult(
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=request.document_id,
                channel="resource",
                method=request.method,
                code=budget_error,
                message="WebUI request budget exceeded.",
            )
        )
    try:
        return _dispatch_reserved_resource(session=session, request=request, document_id=document_id)
    finally:
        release_request(
            webui_request_budget_store(),
            scope_key=scope_key,
            session_id=session.session_id,
            document_id=document_id,
        )


def _dispatch_reserved_resource(
    *,
    session: WebSessionInfo,
    request: WebUIResourceRequest,
    document_id: str,
) -> WebUIResourceDispatchResult:
    binding = binding_from_session(session)
    ledger = get_web_resource_ledger()
    if request.method == "resource.upload":
        return _dispatch_upload_request(session=session, request=request, binding=binding, document_id=document_id)
    if request.method == "resource.info":
        resource_id = request.resource_id
        if resource_id is None:
            return _resource_not_available(session=session, request=request)
        ref = ledger.current_ref(binding=binding, resource_id=resource_id)
        if ref is None:
            return _resource_not_available(session=session, request=request)
        return WebUIResourceDispatchResult(
            success_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=document_id,
                channel="resource",
                method=request.method,
                result={"resourceRef": resource_ref_to_json(ref)},
            )
        )
    if request.method == "resource.url":
        ref = request.resource_ref
        if ref is None:
            return _resource_not_available(session=session, request=request)
        stored_ref = ledger.stored_ref(binding=binding, resource_id=ref.resource_id)
        if stored_ref is None:
            return _resource_not_available(session=session, request=request)
        if resource_ref_to_json(stored_ref) != resource_ref_to_json(ref):
            return WebUIResourceDispatchResult(
                error_response(
                    request_id=request.request_id,
                    session_id=session.session_id,
                    document_id=document_id,
                    channel="resource",
                    method=request.method,
                    code=WebUIErrorCode.RESYNC_REQUIRED,
                    message="Web resource revision is no longer current.",
                )
            )
        url_prefix = _resource_url_prefix(session=session, request=request)
        if url_prefix is None:
            return _resource_not_available(session=session, request=request)
        try:
            read_issue = ledger.signed_url_for_ref(binding=binding, ref=ref)
        except (OSError, TypeError, ValueError, WebSessionError):
            return _resource_not_available(session=session, request=request)
        if read_issue is None:
            return _resource_not_available(session=session, request=request)
        return WebUIResourceDispatchResult(
            success_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=document_id,
                channel="resource",
                method=request.method,
                result={
                    "resourceRef": resource_ref_to_json(read_issue.ref),
                    "url": url_prefix + read_issue.token,
                    "expiresAtUnix": read_issue.expires_at_unix,
                },
            )
        )
    return _resource_not_available(session=session, request=request)


def _resource_url_prefix(*, session: WebSessionInfo, request: WebUIResourceRequest) -> str | None:
    if request.mode == "default":
        return _RESOURCE_URL_PREFIX
    ref = request.resource_ref
    if ref is None or not ref.mime.startswith("video/"):
        return None
    try:
        document = urlsplit(session.current_url or "")
    except ValueError:
        return None
    if document.scheme != "http" or not is_local_origin_host(document.netloc):
        return None
    return f"http://{document.netloc}/.nexus-web/media/"


def _dispatch_upload_request(
    *,
    session: WebSessionInfo,
    request: WebUIResourceRequest,
    binding: WebResourceBinding,
    document_id: str,
) -> WebUIResourceDispatchResult:
    if request.byte_length is None or request.mime is None:
        return _resource_not_available(session=session, request=request)
    ledger = get_web_resource_ledger()
    try:
        upload_issue = ledger.issue_upload(binding=binding, byte_length=request.byte_length, mime=request.mime)
    except (OSError, TypeError, ValueError, WebSessionError):
        return _resource_not_available(session=session, request=request)
    return WebUIResourceDispatchResult(
        success_response(
            request_id=request.request_id,
            session_id=session.session_id,
            document_id=document_id,
            channel="resource",
            method=request.method,
            result={
                "uploadUrl": _UPLOAD_URL_PREFIX + upload_issue.token,
                "resourceId": upload_issue.resource_id,
                "expiresAtUnix": upload_issue.expires_at_unix,
                "byteLength": upload_issue.byte_length,
                "mime": upload_issue.mime,
            },
        )
    )


def _resource_not_available(
    *,
    session: WebSessionInfo,
    request: WebUIResourceRequest,
) -> WebUIResourceDispatchResult:
    return WebUIResourceDispatchResult(
        error_response(
            request_id=request.request_id,
            session_id=session.session_id,
            document_id=request.document_id,
            channel="resource",
            method=request.method,
            code=WebUIErrorCode.RESOURCE_NOT_AVAILABLE,
            message=_GENERIC_RESOURCE_MESSAGE,
        )
    )


def dispatch_webui_resource_io(
    *,
    session: WebSessionInfo,
    request: WebUIResourceIORequest,
) -> WebUIResourceDispatchResult:
    """Dispatch one Resource IO wire request to the host-injected handler."""

    document_id = current_document_id_for_request(session=session, request=request)
    if document_id is None:
        return WebUIResourceDispatchResult(
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=request.document_id,
                channel="resource",
                method=request.method,
                code=WebUIErrorCode.SESSION_CLOSED,
                message="WebUI request target is no longer current.",
            )
        )
    scope_key = client_scope_key(session.plugin_id, session.client_key)
    budget_error = reserve_request(
        webui_request_budget_store(),
        scope_key=scope_key,
        session_id=session.session_id,
        document_id=document_id,
    )
    if budget_error is not None:
        return WebUIResourceDispatchResult(
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=request.document_id,
                channel="resource",
                method=request.method,
                code=budget_error,
                message="WebUI request budget exceeded.",
            )
        )
    try:
        return _dispatch_reserved_resource_io(session=session, request=request, document_id=document_id)
    finally:
        release_request(
            webui_request_budget_store(),
            scope_key=scope_key,
            session_id=session.session_id,
            document_id=document_id,
        )


def _dispatch_reserved_resource_io(
    *,
    session: WebSessionInfo,
    request: WebUIResourceIORequest,
    document_id: str,
) -> WebUIResourceDispatchResult:
    handler = get_resource_io_wire_handler()
    if handler is None:
        return WebUIResourceDispatchResult(
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=document_id,
                channel="resource",
                method=request.method,
                code=WebUIErrorCode.UNSUPPORTED_FEATURE,
                message="Web Resource IO is not available.",
            )
        )
    outcome = _call_resource_io_handler(handler, session=session, request=request)
    if outcome.error_code is not None:
        return WebUIResourceDispatchResult(
            error_response(
                request_id=request.request_id,
                session_id=session.session_id,
                document_id=document_id,
                channel="resource",
                method=request.method,
                code=outcome.error_code,
                message=outcome.error_message or "Web Resource IO request failed.",
            )
        )
    return WebUIResourceDispatchResult(
        success_response(
            request_id=request.request_id,
            session_id=session.session_id,
            document_id=document_id,
            channel="resource",
            method=request.method,
            result=outcome.result,
        )
    )


def _call_resource_io_handler(
    handler: ResourceIOWireHandler,
    *,
    session: WebSessionInfo,
    request: WebUIResourceIORequest,
) -> WebUIResourceIOOutcome:
    method = request.method
    if method == "resource.pickFiles":
        return handler.pick_files(session=session, request=request)
    if method == "resource.importDirectory":
        return handler.import_directory(session=session, request=request)
    if method == "resource.pickSaveTarget":
        return handler.pick_save_target(session=session, request=request)
    if method == "resource.pickSaveDirectory":
        return handler.pick_save_directory(session=session, request=request)
    if method == "resource.commitSaveResource":
        return handler.commit_save_resource(session=session, request=request)
    if method == "resource.commitSaveResources":
        return handler.commit_save_resources(session=session, request=request)
    if method == "resource.cancelOperation":
        return handler.cancel_operation(session=session, request=request)
    return handler.report_import(session=session, request=request)


__all__ = ["WebUIResourceDispatchResult", "dispatch_webui_resource", "dispatch_webui_resource_io"]
