"""Helper control ACK log readers and incremental cursor state."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ...cef.protocol import HelperControlAck, parse_ack_line

MAX_HELPER_CONTROL_ACK_LINE_BYTES = 256 * 1024
MAX_HELPER_CONTROL_ACK_READ_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class HelperControlAckLogCursor:
    """Incremental read cursor for one helper control ACK log."""

    offset: int = 0
    inode: int | None = None


def read_helper_control_acks(
    path: Path,
    *,
    after_sequence: int = 0,
    target: str | None = None,
    kind: str | None = None,
) -> tuple[HelperControlAck, ...]:
    """Read helper control acknowledgements after one sequence number."""

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    acks: list[HelperControlAck] = []
    for line in lines:
        ack = parse_ack_line(line)
        if ack is None or ack.sequence <= after_sequence:
            continue
        if target is not None and ack.target != target:
            continue
        if kind is not None and ack.kind != kind:
            continue
        acks.append(ack)
    return tuple(sorted(acks, key=lambda item: item.sequence))


def read_helper_control_acks_incremental(
    path: Path,
    *,
    cursor: HelperControlAckLogCursor,
) -> tuple[tuple[HelperControlAck, ...], HelperControlAckLogCursor]:
    """Return newly appended helper ACKs and the next file cursor."""

    try:
        stat_result = path.stat()
    except OSError:
        return (), HelperControlAckLogCursor()
    file_size = stat_result.st_size
    inode = stat_result.st_ino
    offset = cursor.offset if cursor.inode == inode and cursor.offset <= file_size else 0
    skip_partial = False
    if file_size - offset > MAX_HELPER_CONTROL_ACK_READ_BYTES:
        offset = max(0, file_size - MAX_HELPER_CONTROL_ACK_READ_BYTES)
        skip_partial = offset > 0
    try:
        with path.open("rb") as handle:
            handle.seek(offset)
            data = handle.read(MAX_HELPER_CONTROL_ACK_READ_BYTES)
    except OSError:
        return (), HelperControlAckLogCursor(offset=offset, inode=inode)
    if not data:
        return (), HelperControlAckLogCursor(offset=file_size, inode=inode)
    complete_data = data
    next_offset = offset + len(data)
    if not data.endswith(b"\n"):
        last_newline = data.rfind(b"\n")
        if last_newline < 0:
            return (), HelperControlAckLogCursor(offset=offset, inode=inode)
        complete_data = data[: last_newline + 1]
        next_offset = offset + last_newline + 1
    if skip_partial:
        first_newline = complete_data.find(b"\n")
        if first_newline < 0:
            return (), HelperControlAckLogCursor(offset=next_offset, inode=inode)
        complete_data = complete_data[first_newline + 1 :]
    acks = _parse_ack_lines(complete_data.splitlines())
    return acks, HelperControlAckLogCursor(offset=next_offset, inode=inode)


def compact_helper_control_ack_log(
    path: Path,
    *,
    cursor: HelperControlAckLogCursor,
    min_size: int = MAX_HELPER_CONTROL_ACK_READ_BYTES,
) -> HelperControlAckLogCursor:
    """Clear consumed helper ACKs once the host has caught up with the log."""

    try:
        stat_result = path.stat()
    except OSError:
        return HelperControlAckLogCursor()
    if stat_result.st_size < min_size or cursor.inode != stat_result.st_ino or cursor.offset < stat_result.st_size:
        return cursor
    try:
        path.write_bytes(b"")
    except OSError:
        return cursor
    return HelperControlAckLogCursor()


def _parse_ack_lines(lines: list[bytes]) -> tuple[HelperControlAck, ...]:
    acks: list[HelperControlAck] = []
    for raw_line in lines:
        if len(raw_line) > MAX_HELPER_CONTROL_ACK_LINE_BYTES:
            continue
        ack = parse_ack_line(raw_line.decode("utf-8", errors="replace").strip())
        if ack is not None:
            acks.append(ack)
    return tuple(sorted(acks, key=lambda item: item.sequence))


__all__ = [
    "HelperControlAckLogCursor",
    "MAX_HELPER_CONTROL_ACK_LINE_BYTES",
    "MAX_HELPER_CONTROL_ACK_READ_BYTES",
    "compact_helper_control_ack_log",
    "read_helper_control_acks",
    "read_helper_control_acks_incremental",
]
