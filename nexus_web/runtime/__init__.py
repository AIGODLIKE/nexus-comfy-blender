"""WebRuntime orchestration internals.

The runtime package stays import-light so declaration helpers can import
submodules such as ``html_meta`` and ``page_validation`` without creating the
shared Web runtime or resolving Blender host integration modules.
"""

from __future__ import annotations

from importlib import import_module

_MANAGER_EXPORTS = frozenset(
    {
        "WebRuntime",
        "WebRuntimeLike",
    }
)
# The gateway package owns the runtime operation names; reuse its ``__all__``
# so this list is not duplicated here. Importing the gateway package only runs
# its lightweight lazy facade and does not pull in the operation backends.
_GATEWAY_EXPORTS = frozenset(import_module(f"{__name__}.gateway").__all__)
_POLICY_EXPORTS = frozenset(
    {
        "WebRuntimePolicyOptionsLike",
        "WebRuntimePolicy",
        "clear_host_web_runtime_policy",
        "effective_web_runtime_policy",
        "set_host_web_runtime_policy",
    }
)
_RESOURCE_RESOLVER_EXPORTS = frozenset(
    {
        "WebResourceRoot",
        "clear_web_resource_roots",
        "list_web_resource_roots",
        "register_web_resource_root",
        "resolve_web_source",
    }
)

# Derived from the lazy export groups so the public surface has a single
# source of truth and cannot drift from what ``__getattr__`` can resolve.
__all__ = tuple(sorted(_MANAGER_EXPORTS | _GATEWAY_EXPORTS | _POLICY_EXPORTS | _RESOURCE_RESOLVER_EXPORTS))


def __getattr__(name: str) -> object:
    if name in _MANAGER_EXPORTS:
        module = import_module(f"{__name__}.manager")
    elif name in _GATEWAY_EXPORTS:
        module = import_module(f"{__name__}.gateway")
    elif name in _POLICY_EXPORTS:
        module = import_module(f"{__name__}.helper.host_policy")
    elif name in _RESOURCE_RESOLVER_EXPORTS:
        module = import_module(f"{__name__}.source.resource_resolver")
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(module, name)
    globals()[name] = value
    return value
