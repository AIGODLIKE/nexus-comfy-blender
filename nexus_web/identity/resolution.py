"""Import identity rules for Nexus UI Web."""

from __future__ import annotations

from dataclasses import dataclass

from .runtime import PYTHON_PACKAGE

WEB_PACKAGE_LEAF = PYTHON_PACKAGE
WEB_DEFAULT_OWNER_ID = PYTHON_PACKAGE
WEB_SHARED_NAMESPACE_PREFIX = PYTHON_PACKAGE


@dataclass(frozen=True, slots=True)
class WebImportIdentity:
    """Resolved identity for one imported Nexus Web package copy."""

    package_root: str
    owner_id: str
    host_package: str | None
    embedded: bool


def _parts(value: str) -> tuple[str, ...]:
    return tuple(part for part in value.split(".") if part)


def _source_name(*, package_name: str | None, module_name: str | None) -> str:
    if package_name:
        return package_name
    if module_name:
        return module_name
    return __package__ or __name__


def web_package_index(parts: tuple[str, ...]) -> int:
    """Find the innermost Nexus Web package segment, or raise ValueError."""

    return len(parts) - 1 - parts[::-1].index(WEB_PACKAGE_LEAF)


def resolve_import_identity(
    *,
    package_name: str | None = None,
    module_name: str | None = None,
) -> WebImportIdentity:
    """Resolve top-level or embedded ``nexus_web`` identity without Core aliases."""

    source_parts = _parts(_source_name(package_name=package_name, module_name=module_name))
    try:
        package_index = web_package_index(source_parts)
    except ValueError as exc:
        raise RuntimeError(f"Nexus Web package identity requires {WEB_PACKAGE_LEAF!r} in the module path.") from exc
    root_parts = source_parts[: package_index + 1]
    host_parts = source_parts[:package_index]
    host_package = ".".join(host_parts) if host_parts else None
    return WebImportIdentity(
        package_root=".".join(root_parts),
        owner_id=host_package if host_package is not None else WEB_DEFAULT_OWNER_ID,
        host_package=host_package,
        embedded=host_package is not None,
    )


def current_package_root(
    *,
    package_name: str | None = None,
    module_name: str | None = None,
) -> str:
    """Return the import root, e.g. ``nexus_web`` or ``<addon>.nexus_web``."""

    return resolve_import_identity(package_name=package_name, module_name=module_name).package_root


def current_owner_id(
    *,
    package_name: str | None = None,
    module_name: str | None = None,
) -> str:
    """Return the owner id for this package copy without consulting Core."""

    return resolve_import_identity(package_name=package_name, module_name=module_name).owner_id


def shared_namespace(*parts: str) -> str:
    """Build a process-wide Nexus Web shared namespace."""

    normalized = [WEB_SHARED_NAMESPACE_PREFIX]
    normalized.extend(part.strip(".") for part in parts if part.strip("."))
    return ".".join(normalized)


__all__ = [
    "WEB_DEFAULT_OWNER_ID",
    "WEB_PACKAGE_LEAF",
    "WEB_SHARED_NAMESPACE_PREFIX",
    "WebImportIdentity",
    "current_owner_id",
    "current_package_root",
    "resolve_import_identity",
    "shared_namespace",
    "web_package_index",
]
