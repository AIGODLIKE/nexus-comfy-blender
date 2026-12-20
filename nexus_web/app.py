"""Plugin-bound public facade for independent Nexus Web windows."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from . import _app_inputs
from ._app_client_lifecycle import FailedBindCleanup as _FailedBindCleanup
from ._app_client_lifecycle import converge_after_dispose as _converge_after_dispose
from ._app_client_lifecycle import finish_failed_bind_rollback as _finish_failed_bind_rollback
from ._app_client_lifecycle import finish_reclaimed_lease_dispose as _finish_reclaimed_lease_dispose
from ._app_client_lifecycle import retry_failed_bind_cleanup as _retry_failed_bind_cleanup
from ._bridge_resource_facade import WebBridgeResourceFacade as _WebBridgeResourceFacade
from ._browser_facade import browser_state as _browser_state
from ._drag_facade import begin_drag as _begin_drag
from ._drag_facade import drag_call as _drag_call
from ._drag_facade import window_visibility as _window_visibility
from ._public_conversion import (
    raise_web_operation_error,
    web_window_close_failure,
    web_window_close_result,
    web_window_open_failure,
    web_window_open_result,
)
from ._window_layout_facade import set_window_layout as _set_window_layout
from ._window_target_conversion import (
    web_window_target_close_failure,
    web_window_target_close_result,
    web_window_target_open_failure,
    web_window_target_open_result,
)
from .client_context import WebClientContext, create_client_context, normalize_token
from .contracts.browser import WebBrowserOperationKind
from .contracts.drag import WebDragPreview, WebDragState, WebDragValidator
from .contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from .contracts.window import WebAreaTarget, WebWindowPlacement, WebWindowSize, WebWindowSpec
from .public import (
    WebBridge,
    WebBridgeActionHandler,
    WebEventPayload,
    WebStateFieldSchema,
    WebStateHandler,
    WebStateSensitivity,
    WebStateShape,
    WebWindowCloseResult,
    WebWindowOpenResult,
    WebWindowState,
)

if TYPE_CHECKING:
    from .host import WebHostLifecycleResult
    from .host import WebWindowOpenResult as WebHostWindowOpenResult
    from .provider.bridge import ProviderWebUIBridge
    from .provider.hooks import WebProviderHook
    from .windowing import WebWindowTargetCloseResult, WebWindowTargetOpenResult


_AppKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class WebBrowser:
    """Browser controls scoped to one plugin-owned Web window."""

    _plugin: WebPlugin
    _window_key: str

    def state(self) -> WebWindowState:
        """Return the current browser state for this Web window."""
        return self._state_from(WebBrowserOperationKind.STATE)

    def navigate(self, url: str) -> WebWindowState:
        """Navigate the Web window browser to ``url``."""
        return self._state_from(WebBrowserOperationKind.NAVIGATE, url=str(url))

    def back(self) -> WebWindowState:
        """Move the Web window browser backward in history."""
        return self._state_from(WebBrowserOperationKind.BACK)

    def forward(self) -> WebWindowState:
        """Move the Web window browser forward in history."""
        return self._state_from(WebBrowserOperationKind.FORWARD)

    def reload(self) -> WebWindowState:
        """Reload the current Web window browser page."""
        return self._state_from(WebBrowserOperationKind.RELOAD)

    def stop(self) -> WebWindowState:
        """Stop the current Web window browser load."""
        return self._state_from(WebBrowserOperationKind.STOP)

    def page_translation(
        self,
        action: str,
        *,
        task: str = "",
        rows: list[dict[str, object]] | None = None,
    ) -> dict[str, object]:
        """Drive a user-requested translation on this window's active remote document."""
        from ._browser_facade import page_translation

        return page_translation(self._plugin, self._window_key, {"op": action, "task": task, "rows": rows})

    def _state_from(self, kind: WebBrowserOperationKind, *, url: str | None = None) -> WebWindowState:
        return _browser_state(self._plugin, self._window_key, kind, url)


@dataclass(frozen=True, slots=True)
class _WebBridgeStateFacade:
    _get_bridge: Callable[[], ProviderWebUIBridge]

    def __call__(
        self,
        key: str,
        handler: WebStateHandler | None = None,
        *,
        shape: WebStateShape = "item",
        fields: Mapping[str, WebStateFieldSchema] | None = None,
        default_fields: tuple[str, ...] = (),
        filterable: tuple[str, ...] = (),
        sortable: tuple[str, ...] = (),
        default_limit: int | None = None,
        max_limit: int | None = None,
        permissions: tuple[str, ...] = ("nexus_web.state.plugin.read",),
        sensitivity: WebStateSensitivity = "safe_metadata",
    ) -> WebStateHandler | Callable[[WebStateHandler], WebStateHandler]:
        def _register(candidate: WebStateHandler) -> WebStateHandler:
            from .runtime.webui.state.registry import StateProviderSchema

            try:
                self._get_bridge().state(
                    key,
                    candidate,
                    schema=StateProviderSchema(
                        shape=shape,
                        fields=fields,
                        default_fields=default_fields,
                        filterable=filterable,
                        sortable=sortable,
                        default_limit=default_limit,
                        max_limit=max_limit,
                        permissions=permissions,
                        sensitivity=sensitivity,
                    ),
                )
            except RuntimeError as exc:
                raise_web_operation_error(exc)
            return candidate

        if handler is None:
            return _register
        return _register(handler)

    def invalidate(self, key: str) -> None:
        try:
            self._get_bridge().state.invalidate(key)
        except RuntimeError as exc:
            raise_web_operation_error(exc)


@dataclass(frozen=True, slots=True)
class _WebBridgeEventFacade:
    _get_bridge: Callable[[], ProviderWebUIBridge]

    def emit(self, name: str, payload: WebEventPayload = None) -> None:
        try:
            self._get_bridge().event.emit(name, payload)
        except RuntimeError as exc:
            raise_web_operation_error(exc)


@dataclass(frozen=True, slots=True)
class _WebBridgeFacade:
    _plugin: WebPlugin
    _provider_bridge: ProviderWebUIBridge

    def _require_bridge(self) -> ProviderWebUIBridge:
        self._plugin._require_active(operation="use WebUI bridge")
        if self._plugin._bridge is not self:
            raise RuntimeError("Nexus Web bridge is disposed.")
        return self._provider_bridge

    @property
    def event(self) -> _WebBridgeEventFacade:
        return _WebBridgeEventFacade(self._require_bridge)

    @property
    def resource(self) -> _WebBridgeResourceFacade:
        return _WebBridgeResourceFacade(self._require_bridge)

    @property
    def state(self) -> _WebBridgeStateFacade:
        return _WebBridgeStateFacade(self._require_bridge)

    def action(
        self,
        name: str,
        handler: WebBridgeActionHandler | None = None,
        *,
        invalidates: tuple[str, ...] = (),
        permissions: tuple[str, ...] = ("nexus_web.action.plugin.call",),
        state_guard_keys: tuple[str, ...] = (),
    ) -> WebBridgeActionHandler | Callable[[WebBridgeActionHandler], WebBridgeActionHandler]:
        def _register(candidate: WebBridgeActionHandler) -> WebBridgeActionHandler:
            try:
                self._require_bridge().action(
                    name,
                    candidate,
                    invalidates=invalidates,
                    permissions=permissions,
                    state_guard_keys=state_guard_keys,
                )
            except RuntimeError as exc:
                raise_web_operation_error(exc)
            return candidate

        if handler is None:
            return _register
        return _register(handler)

    def remove_action(self, name: str) -> None:
        try:
            self._require_bridge().remove_action(name)
        except RuntimeError as exc:
            raise_web_operation_error(exc)

    def dispose(self) -> None:
        if self._plugin._bridge is self:
            self._provider_bridge.dispose()
            self._plugin._bridge = None


class WebPlugin:
    """Plugin-scoped Nexus Web application facade."""

    def __init__(
        self,
        *,
        plugin_id: str,
        client_key: str,
        root: Path | None,
        client_context: WebClientContext,
    ) -> None:
        self._plugin_id = plugin_id
        self._client_key = client_key
        self._root = root
        self._client_context = client_context
        self._bridge: _WebBridgeFacade | None = None
        self._disposed = False
        self._disposing = False
        self._dispose_failed = False

    @property
    def plugin_id(self) -> str:
        return self._plugin_id

    @property
    def client_key(self) -> str:
        return self._client_key

    @property
    def root(self) -> Path | None:
        return self._root

    @property
    def disposed(self) -> bool:
        return self._disposed

    def open_window(
        self,
        window_key: str,
        spec: WebWindowSpec,
        *,
        target: WebAreaTarget | None = None,
        replace_existing: bool = False,
    ) -> WebWindowOpenResult:
        """Open one independent Web window owned by this plugin client."""

        normalized_window_key = _app_inputs.failure_window_key(window_key)
        try:
            normalized_window_key = _app_inputs.normalize_window_key(window_key)
            self._require_active(operation=f"open Web window '{normalized_window_key}'")
            if target is None:
                return self._open_single_window(normalized_window_key, spec, replace_existing=replace_existing)
            return self._open_target_windows(
                normalized_window_key, spec, target=target, replace_existing=replace_existing
            )
        except RuntimeError as exc:
            if target is not None:
                return web_window_target_open_failure(normalized_window_key, exc)
            return web_window_open_failure(normalized_window_key, exc)

    def _open_single_window(
        self, window_key: str, spec: WebWindowSpec, *, replace_existing: bool
    ) -> WebWindowOpenResult:
        from .windowing import call_window_provider

        provider = self._provider_for_operation(operation=f"open Web window '{window_key}'")
        result = call_window_provider(
            provider,
            "window_open",
            spec,
            plugin_id=self._plugin_id,
            client_key=self._client_key,
            window_key=window_key,
            default_root=self._root,
            area_key=None,
            container_rect=None,
            replace_existing=replace_existing,
        )
        return web_window_open_result(cast("WebHostWindowOpenResult", result))

    def _open_target_windows(
        self, window_key: str, spec: WebWindowSpec, *, target: object, replace_existing: bool
    ) -> WebWindowOpenResult:
        from .windowing import call_window_provider

        area_target = _app_inputs.require_area_target(target)
        provider = self._provider_for_operation(operation=f"open Web window group '{window_key}'")
        target_result = call_window_provider(
            provider,
            "window_open_targets",
            spec,
            plugin_id=self._plugin_id,
            client_key=self._client_key,
            window_key=window_key,
            target=area_target,
            default_root=self._root,
            replace_existing=replace_existing,
        )
        return web_window_target_open_result(cast("WebWindowTargetOpenResult", target_result))

    def close_window(self, window_key: str, *, reason: str = "window_close") -> WebWindowCloseResult:
        """Close one Web window owned by this plugin client."""
        normalized_window_key = _app_inputs.failure_window_key(window_key)
        try:
            normalized_window_key = _app_inputs.normalize_window_key(window_key)
            provider = self._provider_for_operation(operation=f"close Web window '{normalized_window_key}'")
            result = provider.call(
                "window_close",
                {
                    "plugin_id": self._plugin_id,
                    "client_key": self._client_key,
                    "window_key": normalized_window_key,
                    "reason": reason,
                },
            )
        except RuntimeError as exc:
            return web_window_close_failure(normalized_window_key, exc)
        return web_window_close_result(result=cast("WebHostLifecycleResult", result), window_key=normalized_window_key)

    def close_windows(self, logical_window_key: str, *, reason: str = "window_close") -> WebWindowCloseResult:
        """Close every Web window instance in one logical-window group."""
        normalized_logical_key = _app_inputs.failure_window_key(logical_window_key)
        try:
            normalized_logical_key = _app_inputs.normalize_window_key(logical_window_key)
            provider = self._provider_for_operation(operation=f"close Web window group '{normalized_logical_key}'")
            result = provider.call(
                "window_close_group",
                {
                    "plugin_id": self._plugin_id,
                    "client_key": self._client_key,
                    "logical_window_key": normalized_logical_key,
                    "reason": reason,
                },
            )
        except RuntimeError as exc:
            return web_window_target_close_failure(normalized_logical_key, exc)
        return web_window_target_close_result(cast("WebWindowTargetCloseResult", result))

    def set_window_layout(
        self,
        window_key: str,
        *,
        size: WebWindowSize | tuple[int, int] | None = None,
        placement: WebWindowPlacement | None = None,
    ) -> WebWindowState:
        """Update an open Web window's size, fill mode, or placement in place."""
        return _set_window_layout(self, window_key, size=size, placement=placement)

    def browser(self, window_key: str) -> WebBrowser:
        """Return browser controls for one plugin-owned Web window."""

        try:
            normalized_window_key = _app_inputs.normalize_window_key(window_key)
            self._require_active(operation=f"control Web window '{normalized_window_key}'")
        except RuntimeError as exc:
            raise_web_operation_error(exc)
        return WebBrowser(self, normalized_window_key)

    def begin_drag(
        self,
        window_key: str,
        *,
        preview: WebDragPreview,
        mode: Literal["release", "click"] = "release",
        hide_source: bool = False,
        validate_target: WebDragValidator | None = None,
    ) -> WebDragState:
        """Start an image drag tied to an owned window and the current cursor."""
        return _begin_drag(self, window_key, preview, mode, hide_source, validate_target)

    def drag_state(self, drag_id: str) -> WebDragState | None:
        """Read this client's active or most recent completed drag."""
        return _drag_call(self, "drag_state", {"drag_id": drag_id})

    def cancel_drag(self, drag_id: str) -> WebDragState | None:
        """Cancel an owned drag, releasing its preview and pointer capture."""
        return _drag_call(self, "drag_cancel", {"drag_id": drag_id})

    def is_window_hidden(self, window_key: str) -> bool:
        """Return whether an owned live page is temporarily hidden."""
        return _window_visibility(self, window_key, restore=False)

    def show_window(self, window_key: str) -> bool:
        """Restore the same page, cancelling its drag without taking text focus."""
        return _window_visibility(self, window_key, restore=True)

    def bridge(self) -> WebBridge:
        """Return this plugin client's WebUI bridge."""

        try:
            self._require_active(operation="create WebUI bridge")
            if self._bridge is None:
                from .provider.bridge import ProviderWebUIBridge

                self._bridge = _WebBridgeFacade(self, ProviderWebUIBridge(self._client_context))
            return self._bridge
        except RuntimeError as exc:
            raise_web_operation_error(exc)

    def dispose(self) -> None:
        """Close owned windows and release this plugin client."""

        if self._disposed:
            return
        from .sharing import begin_client_dispose, mark_client_dispose_failed, release_client_lease

        try:
            lease = begin_client_dispose(
                scope_key=self._client_context.scope_key,
                client_instance_id=self._client_context.client_instance_id,
            )
        except RuntimeError as exc:
            try:
                reclaimed = _finish_reclaimed_lease_dispose(self)
            except RuntimeError as reclaim_error:
                raise_web_operation_error(reclaim_error)
            if reclaimed:
                return
            raise_web_operation_error(exc)
        self._disposing = True
        self._dispose_failed = False
        cleanup_complete = False
        try:
            from .provider import require_current_provider

            provider = require_current_provider()
            if provider.owner_id != lease.provider_owner_id or provider.service_epoch != lease.service_epoch:
                raise RuntimeError("Nexus Web client provider generation changed before dispose.")
            provider.call(
                "client_dispose",
                {"client_instance_id": self._client_context.client_instance_id},
            )
            self._client_context.unregister()
            cleanup_complete = True
            release_client_lease(
                scope_key=self._client_context.scope_key,
                client_instance_id=self._client_context.client_instance_id,
            )
        except RuntimeError as exc:
            try:
                mark_client_dispose_failed(
                    scope_key=self._client_context.scope_key,
                    client_instance_id=self._client_context.client_instance_id,
                )
            except RuntimeError as recovery_error:
                exc.add_note(f"Nexus Web dispose failure recovery also failed: {recovery_error}")
                if cleanup_complete:
                    self._finalize_dispose()
                else:
                    self._dispose_failed = True
            else:
                self._dispose_failed = True
            raise_web_operation_error(exc)
        finally:
            self._disposing = False
        self._finalize_dispose()
        _converge_after_dispose()

    def _finalize_dispose(self) -> None:
        self._disposed = True
        self._disposing = False
        self._dispose_failed = False
        self._bridge = None
        key = _app_inputs.active_key(self._plugin_id, self._client_key)
        if _ACTIVE_APPS.get(key) is self:
            _ACTIVE_APPS.pop(key, None)

    def _require_active(self, *, operation: str) -> None:
        if self._disposed:
            raise RuntimeError(f"Cannot {operation}; Nexus Web plugin is disposed.")
        if self._disposing:
            raise RuntimeError(f"Cannot {operation}; Nexus Web plugin is disposing.")
        if self._dispose_failed:
            raise RuntimeError(f"Cannot {operation}; Nexus Web plugin cleanup must be retried.")
        self._client_context.require_active(operation=operation)

    def _provider_for_operation(self, *, operation: str) -> WebProviderHook:
        self._require_active(operation=operation)
        from .provider import require_current_provider

        provider = require_current_provider()
        if (
            provider.owner_id != self._client_context_provider_owner_id()
            or provider.service_epoch != self._client_context.service_epoch
        ):
            raise RuntimeError("Nexus Web client is bound to a stale provider generation.")
        return provider

    def _client_context_provider_owner_id(self) -> str:
        from .sharing import get_client_lease

        lease = get_client_lease(self._client_context.scope_key)
        if lease is None or lease.client_instance_id != self._client_context.client_instance_id:
            raise RuntimeError("Nexus Web client lease is missing or belongs to another generation.")
        if lease.state != "active":
            raise RuntimeError(f"Nexus Web client lease is {lease.state}.")
        return lease.provider_owner_id


def bind(plugin_id: str, *, root: Path | str | None = None, client_key: str | None = None) -> WebPlugin:
    """Bind a Blender add-on identity to the public Nexus Web facade."""

    try:
        normalized_plugin_id = normalize_token(plugin_id, label="plugin_id")
        normalized_client_key = (
            normalized_plugin_id if client_key is None else normalize_token(client_key, label="client_key")
        )
        normalized_root = _app_inputs.normalize_root(root)
        key = _app_inputs.active_key(normalized_plugin_id, normalized_client_key)
        existing = _ACTIVE_APPS.get(key)
        if existing is not None and not existing.disposed:
            if existing.root == normalized_root:
                return existing
            raise RuntimeError("Nexus Web client already exists with a different root.")
        from .provider import require_bind_provider
        from .sharing import (
            activate_client_lease,
            claim_client_lease,
        )

        provider = require_bind_provider()
        lease = claim_client_lease(
            plugin_id=normalized_plugin_id,
            client_key=normalized_client_key,
            normalized_root=None if normalized_root is None else str(normalized_root),
            provider_owner_id=provider.owner_id,
            service_epoch=provider.service_epoch,
        )
        context: WebClientContext | None = None
        try:
            context = create_client_context(
                plugin_id=normalized_plugin_id,
                client_key=normalized_client_key,
                service_epoch=provider.service_epoch,
                client_instance_id=lease.client_instance_id,
            )
            provider.call(
                "client_initialize",
                {
                    "plugin_id": normalized_plugin_id,
                    "client_key": normalized_client_key,
                    "client_instance_id": lease.client_instance_id,
                    "service_epoch": provider.service_epoch,
                },
            )
            plugin = WebPlugin(
                plugin_id=normalized_plugin_id,
                client_key=normalized_client_key,
                root=normalized_root,
                client_context=context,
            )
            activate_client_lease(scope_key=lease.scope_key, client_instance_id=lease.client_instance_id)
            _ACTIVE_APPS[key] = plugin
            try:
                provider.call("client_runtime_required", {"client_instance_id": lease.client_instance_id})
            except RECOVERABLE_EXCEPTIONS as notify_error:
                ignore_exception(
                    "WebPluginBind",
                    notify_error,
                    "failed to notify the runtime downloader after binding",
                    throttle_key="WebPluginBind:runtime_downloader_notify",
                )
            return plugin
        except (RuntimeError, ValueError, TypeError) as bind_error:
            cleanup_errors: list[RuntimeError] = []
            try:
                provider.call("client_dispose", {"client_instance_id": lease.client_instance_id})
            except RuntimeError as cleanup_error:
                cleanup_errors.append(cleanup_error)
            if context is not None:
                try:
                    context.unregister()
                except RuntimeError as cleanup_error:
                    cleanup_errors.append(cleanup_error)
            cleanup = _FailedBindCleanup(provider=provider, lease=lease, context=context)
            if _finish_failed_bind_rollback(
                cleanup=cleanup,
                cleanup_errors=tuple(cleanup_errors),
                bind_error=bind_error,
            ):
                _FAILED_BIND_CLEANUPS[lease.client_instance_id] = cleanup
            raise
    except (RuntimeError, ValueError, TypeError) as exc:
        raise_web_operation_error(exc)


_ACTIVE_APPS: dict[_AppKey, WebPlugin] = {}
_FAILED_BIND_CLEANUPS: dict[str, _FailedBindCleanup] = {}


def has_local_provider_clients() -> bool:
    return bool(_FAILED_BIND_CLEANUPS) or any(not plugin.disposed for plugin in _ACTIVE_APPS.values())


def dispose_local_clients_for_provider(*, client_instance_id: str | None) -> None:
    for instance_id, cleanup in tuple(_FAILED_BIND_CLEANUPS.items()):
        if client_instance_id is not None and instance_id != client_instance_id:
            continue
        completion_error = _retry_failed_bind_cleanup(cleanup)
        _FAILED_BIND_CLEANUPS.pop(instance_id, None)
        if completion_error is not None:
            raise completion_error
    for plugin in tuple(_ACTIVE_APPS.values()):
        if client_instance_id is not None and plugin._client_context.client_instance_id != client_instance_id:
            continue
        plugin.dispose()


__all__ = [
    "WebBrowser",
    "WebPlugin",
    "bind",
]
