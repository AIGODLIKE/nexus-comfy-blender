"""Runtime identity, paths, import identity, and cross-copy guards for Nexus UI Web.

Kept import-light: importing this package must not pull runtime, CEF, or
native code. Consumers import the specific submodule they need
(``identity.runtime`` for naming constants, ``identity.resolution`` for
import identity and shared namespaces, ``identity.paths`` for user-level
runtime paths, ``identity.cross_copy`` for cross-copy class checks).
"""
