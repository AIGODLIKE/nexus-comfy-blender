"""Host-facing WebWindow source planning and resource registration."""

from __future__ import annotations

from pathlib import Path

from ...contracts.errors import WebSessionError, WebSessionErrorCode
from ...contracts.source import (
    WebDevServerApp,
    WebLocalApp,
    WebSourceInfo,
    WebSourceKind,
    WebWindowApp,
    WebWindowSourcePlan,
)
from ...contracts.window import WebWindowHTMLHints
from .html_meta import WebWindowHTMLMetaError, read_web_window_hints_strict
from .page_validation import is_web_window_app, validate_page_source
from .resource_resolver import clear_web_resource_roots, register_web_resource_root, resolve_web_local_file


def create_window_source(
    *,
    client_key: str,
    plugin_id: str,
    app: object,
    default_root: Path | str | None = None,
    root_id: str,
    plan: WebWindowSourcePlan | None = None,
) -> WebSourceInfo:
    """Create a ``WebSourceInfo`` for a window declaration."""

    if not is_web_window_app(app):
        raise WebSessionError(
            WebSessionErrorCode.UNSUPPORTED_APP_TYPE,
            f"Unsupported page source type: {type(app).__name__}.",
        )
    source_plan = plan
    if source_plan is None:
        source_plan = create_window_source_plan(
            client_key=client_key,
            plugin_id=plugin_id,
            app=app,
            default_root=default_root,
            root_id=root_id,
        )
    else:
        _validate_window_source_plan(
            source_plan,
            app=app,
            default_root=default_root,
            root_id=root_id,
        )
    if isinstance(app, WebLocalApp):
        _register_local_window_source(
            client_key=client_key,
            plugin_id=plugin_id,
            app=app,
            default_root=default_root,
            root_id=root_id,
        )
    return source_plan.source


def create_window_source_plan(
    *,
    client_key: str,
    plugin_id: str,
    app: object,
    default_root: Path | str | None = None,
    root_id: str,
) -> WebWindowSourcePlan:
    """Build source facts without registering any resource root."""

    _ = client_key, plugin_id
    if not is_web_window_app(app):
        raise WebSessionError(
            WebSessionErrorCode.UNSUPPORTED_APP_TYPE,
            f"Unsupported page source type: {type(app).__name__}.",
        )
    validate_page_source(app)
    if isinstance(app, WebLocalApp):
        root_path = _local_root_path(app=app, default_root=default_root)
        local_file = resolve_web_local_file(root_path=root_path, relative_path=app.path)
        try:
            html_hints = read_web_window_hints_strict(local_file)
        except OSError as exc:
            raise WebSessionError(
                WebSessionErrorCode.LOCAL_RESOURCE_MISSING,
                f"Web local resource is not readable: {local_file}.",
            ) from exc
        except WebWindowHTMLMetaError as exc:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_HTML_META,
                str(exc),
            ) from exc
        return WebWindowSourcePlan(
            source=WebSourceInfo(
                kind=WebSourceKind.LOCAL_PLUGIN,
                value=app.path,
                resource_root_id=root_id,
            ),
            html_hints=html_hints,
            local_root=root_path,
            local_entry=local_file,
            auto_reload=app.auto_reload,
        )
    if isinstance(app, WebDevServerApp):
        return WebWindowSourcePlan(
            source=WebSourceInfo(
                kind=WebSourceKind.REMOTE_URL,
                value=app.url,
                source_role="dev_server",
            ),
            html_hints=WebWindowHTMLHints(),
            auto_reload=False,
        )
    return WebWindowSourcePlan(
        source=WebSourceInfo(
            kind=WebSourceKind.REMOTE_URL,
            value=app.url,
            source_role="remote_page",
        ),
        html_hints=WebWindowHTMLHints(),
        auto_reload=False,
    )


def clear_window_source(*, plugin_id: str, client_key: str, root_id: str) -> None:
    """Clear one plugin-owned resource root."""

    clear_web_resource_roots(plugin_id=plugin_id, client_key=client_key, root_id=root_id)


def _register_local_window_source(
    *,
    client_key: str,
    plugin_id: str,
    app: WebLocalApp,
    default_root: Path | str | None,
    root_id: str,
) -> WebSourceInfo:
    root_path = _local_root_path(app=app, default_root=default_root)
    register_web_resource_root(
        client_key=client_key,
        plugin_id=plugin_id,
        root_id=root_id,
        root_path=root_path,
    )
    return WebSourceInfo(
        kind=WebSourceKind.LOCAL_PLUGIN,
        value=app.path,
        resource_root_id=root_id,
    )


def _validate_window_source_plan(
    plan: WebWindowSourcePlan,
    *,
    app: WebWindowApp,
    default_root: Path | str | None,
    root_id: str,
) -> None:
    if isinstance(app, WebLocalApp):
        if not _local_source_plan_matches(
            plan,
            app=app,
            default_root=default_root,
            root_id=root_id,
        ):
            raise WebSessionError(
                WebSessionErrorCode.SOURCE_PLAN_MISMATCH,
                "Web source plan does not match the local app being opened.",
            )
        return
    if isinstance(app, WebDevServerApp):
        if not _remote_source_plan_matches(plan, url=app.url, role="dev_server"):
            raise WebSessionError(
                WebSessionErrorCode.SOURCE_PLAN_MISMATCH,
                "Web source plan does not match the dev-server app being opened.",
            )
        return
    if not _remote_source_plan_matches(plan, url=app.url, role="remote_page"):
        raise WebSessionError(
            WebSessionErrorCode.SOURCE_PLAN_MISMATCH,
            "Web source plan does not match the remote page being opened.",
        )


def _local_source_plan_matches(
    plan: WebWindowSourcePlan,
    *,
    app: WebLocalApp,
    default_root: Path | str | None,
    root_id: str,
) -> bool:
    source = plan.source
    local_root = plan.local_root
    if local_root is None:
        return False
    return (
        source.kind == WebSourceKind.LOCAL_PLUGIN
        and source.value == app.path
        and source.resource_root_id == root_id
        and source.source_role is None
        and local_root == _local_root_path(app=app, default_root=default_root)
        and plan.local_entry == resolve_web_local_file(root_path=local_root, relative_path=app.path)
        and plan.auto_reload is app.auto_reload
    )


def _remote_source_plan_matches(
    plan: WebWindowSourcePlan,
    *,
    url: str,
    role: str,
) -> bool:
    source = plan.source
    return (
        source.kind == WebSourceKind.REMOTE_URL
        and source.value == url
        and source.resource_root_id is None
        and source.source_role == role
        and plan.local_entry is None
        and not plan.auto_reload
    )


def _local_root_path(*, app: WebLocalApp, default_root: Path | str | None) -> Path:
    raw_root = app.root if app.root is not None else default_root
    if raw_root is None:
        raise WebSessionError(
            WebSessionErrorCode.MISSING_LOCAL_ROOT,
            "Local Web apps require a plugin root or explicit web.local_app(root=...).",
        )
    path = Path(raw_root).expanduser()
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise WebSessionError(
            WebSessionErrorCode.RESOURCE_ROOT_MISSING,
            f"Web resource root is not readable: {path}.",
        ) from exc
    if not resolved.is_dir():
        raise WebSessionError(
            WebSessionErrorCode.RESOURCE_ROOT_NOT_DIRECTORY,
            f"Web resource root is not a directory: {resolved}.",
        )
    return resolved


__all__ = [
    "clear_window_source",
    "create_window_source",
    "create_window_source_plan",
]
