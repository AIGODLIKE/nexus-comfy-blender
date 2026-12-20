"""Key generation, HMAC signing, and per-surface key derivation for the local
Windows helper control and frame channels.

The threat model treats "same user, same integrity level" as not a security
boundary, so these keys are defense in depth: they raise the bar from passively
reading a plaintext token off another process's command line to actively
extracting key material. To keep that property the keys never travel on the
command line or in the environment. The host delivers them to the helper through
an inherited shared-memory handle (see ``windows_lifecycle``) and uses them
in-process to sign control commands and to derive each native slot's frame key.
"""

from __future__ import annotations

import hmac
import secrets
import threading
from dataclasses import dataclass
from typing import Final

KEY_SIZE: Final = 32
# Fixed blob layout shared byte-for-byte with the helper reader
# (``win/secret_channel.cc``): magic[4] + control_key[32] + frame_master_key[32].
SECRET_BLOB_MAGIC: Final = b"NXK1"
SECRET_BLOB_SIZE: Final = len(SECRET_BLOB_MAGIC) + KEY_SIZE + KEY_SIZE


@dataclass(frozen=True, slots=True)
class HelperSecretKeys:
    """Independent per-launch keys for one helper process."""

    control_key: bytes
    frame_master_key: bytes


def generate_helper_secret_keys() -> HelperSecretKeys:
    """Return fresh, independent CSPRNG keys.

    Each key is drawn directly from ``secrets.token_bytes`` rather than reusing
    ``process_token``: that identifier is a non-secret ``process_<pid>_<uuid4>``
    string that also travels in plaintext, so it must never key a MAC.
    """

    return HelperSecretKeys(
        control_key=secrets.token_bytes(KEY_SIZE),
        frame_master_key=secrets.token_bytes(KEY_SIZE),
    )


_host_frame_master_key_lock = threading.Lock()
_host_frame_master_key: bytes | None = None


def host_frame_master_key() -> bytes:
    """Return the host frame master key, generating it once per nexus_web copy.

    The master is a module-level secret (one per imported nexus_web copy), not a
    cross-copy shared slot, and deliberately so: keeping it module-private avoids
    exposing the key to other copies in the same process. It does not need to be
    cross-copy because its only two readers -- the native slot deriving its
    per-surface frame key, and the Windows helper launch that hands the master to
    the helper over the secret channel -- both run inside the process-shared
    WebRuntime / helper-pool singletons, which are created together by one owning
    copy. Both sides therefore read that single owning copy's master and derive
    an identical per-surface key; the key must stay stable because those two call
    paths run decoupled and in a fixed order (slot started before the helper is
    launched), while per-slot-session freshness comes from the epoch folded into
    each derived frame key. The control key is NOT reused like this: it is
    regenerated per helper launch (see ``generate_control_key``) so a control
    command signed for one helper process cannot be replayed against a later
    restart that reset its sequence counter.
    """

    global _host_frame_master_key
    with _host_frame_master_key_lock:
        if _host_frame_master_key is None:
            _host_frame_master_key = secrets.token_bytes(KEY_SIZE)
        return _host_frame_master_key


def generate_control_key() -> bytes:
    """Return a fresh control key for one helper launch.

    A new key per launch binds signed control commands to a single helper
    process: after a restart (which resets the helper's sequence counter to 0) an
    old captured command no longer verifies, closing the cross-restart replay
    window that a stable key would leave open.
    """

    return secrets.token_bytes(KEY_SIZE)


def new_slot_session_epoch() -> str:
    """Return a fresh per-slot-session nonce bound into each frame key.

    The epoch is not secret; it only needs to differ for every slot session
    (create/rebuild) so a frame authenticated for an earlier session cannot
    verify against the new session's derived key. It stays stable across a plain
    geometry resize, which re-keys neither the helper nor the native slot.
    """

    return secrets.token_hex(16)


def hmac_sha256_hex(key: bytes, message: str | bytes) -> str:
    """Return the lowercase hex HMAC-SHA256 of ``message`` under ``key``."""

    payload = message.encode("utf-8") if isinstance(message, str) else message
    return hmac.new(key, payload, "sha256").hexdigest()


def derive_surface_frame_key_hex(frame_master_key: bytes, surface_id: str, epoch: str) -> str:
    """Derive the per-surface, per-session frame key (hex).

    ``surface_key = HMAC(frame_master_key, "<surface_id>:<epoch>")``. The helper
    derives the same key from the master, its surface id, and the session epoch
    (delivered non-secretly in the frame channel id), so both sides authenticate
    that surface's frames with an identical key without the key ever being
    transmitted. A different ``epoch`` (new slot session) yields a different key,
    so frames from an earlier session no longer verify.
    """

    return hmac_sha256_hex(frame_master_key, f"{surface_id}:{epoch}")


def sign_control_line(control_key: bytes, base_line: str) -> str:
    """Append the control mac to a v2 command line (without trailing newline).

    The helper strips the trailing hex token, recomputes ``HMAC(control_key,
    base_line)`` over the remaining prefix, and rejects a mismatch, so a forged
    or edited command cannot be accepted.
    """

    return f"{base_line} {hmac_sha256_hex(control_key, base_line)}"


def helper_secret_blob(keys: HelperSecretKeys) -> bytes:
    """Serialize keys into the fixed blob the helper reads from shared memory."""

    if len(keys.control_key) != KEY_SIZE or len(keys.frame_master_key) != KEY_SIZE:
        raise ValueError("Nexus UI Web helper secret keys must each be 32 bytes.")
    return SECRET_BLOB_MAGIC + keys.control_key + keys.frame_master_key


__all__ = [
    "KEY_SIZE",
    "SECRET_BLOB_MAGIC",
    "SECRET_BLOB_SIZE",
    "HelperSecretKeys",
    "derive_surface_frame_key_hex",
    "generate_control_key",
    "generate_helper_secret_keys",
    "helper_secret_blob",
    "hmac_sha256_hex",
    "host_frame_master_key",
    "new_slot_session_epoch",
    "sign_control_line",
]
