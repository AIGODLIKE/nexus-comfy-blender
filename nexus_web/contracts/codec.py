"""Shared plain-text base64 wire encoding for the helper control protocol.

These cover UTF-8 *text* payloads exchanged on the helper control line, not the
WebUI JSON envelope. JSON payloads use ``runtime.webui.protocol_base`` instead,
which wraps json.dumps/loads around base64 -- mixing the two would silently
desync the host and helper, so the text and JSON codecs are kept separate.
"""

from __future__ import annotations

import base64


def encode_base64_text(value: str) -> str:
    """Encode a UTF-8 string as ascii base64 for a helper control line."""

    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def decode_base64_text(payload: str) -> str:
    """Decode an ascii base64 helper payload back to its UTF-8 string.

    Raises on malformed input (``binascii.Error``/``ValueError`` for bad base64,
    ``UnicodeDecodeError``/``UnicodeEncodeError`` for bad text); callers keep
    their own recovery policy around this call.
    """

    return base64.b64decode(payload.encode("ascii"), validate=True).decode("utf-8")


# Shared internal codec helpers imported directly by upper layers. Kept out of
# ``__all__`` so they never enter the locked public contract surface, but
# non-private so cross-module imports don't trip pyright's reportUnusedFunction.
__all__: list[str] = []
