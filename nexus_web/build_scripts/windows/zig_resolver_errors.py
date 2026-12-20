"""Shared errors for the pinned Windows Zig resolver build."""


class ResolverBuildError(RuntimeError):
    """Raised when a resolver build input, build, proof, or artifact is invalid."""


__all__ = ["ResolverBuildError"]
