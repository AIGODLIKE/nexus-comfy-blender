"""Generate the Zig public target module from the Python contract.

The Python contract (`nexus_web/native/symbols/contract.py`) is the single
source of truth for the public 20+8+9 target IDs, names, and order. This
generator produces the only Zig copy of that data. The gate reruns this
script with `--check` and fails if the checked-in generated file drifts.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[6]
sys.path.insert(0, str(REPO_ROOT))

from nexus_web.build_scripts._shared.repo import write_line as _write  # noqa: E402
from nexus_web.native.symbols import contract  # noqa: E402

GENERATED_PATH = Path(__file__).resolve().parents[1] / "src" / "targets_public.zig"

HEADER = """// GENERATED FILE. DO NOT EDIT.
// Source of truth: nexus_web/native/symbols/contract.py
// Regenerate: python tools/generate_targets.py --write
// Gate check:  python tools/generate_targets.py --check
"""


def render() -> str:
    lines: list[str] = [HEADER]
    lines.append("pub const PublicSymbol = struct { id: u16, name: []const u8 };")
    lines.append("pub const PublicOffset = struct { id: u16, name: []const u8 };")
    lines.append("pub const PublicConstant = struct { id: u16, name: []const u8 };")
    lines.append("")
    lines.append("pub const schema_version: u32 = %d;" % contract.SCHEMA_VERSION)
    lines.append('pub const target_set: []const u8 = "%s";' % contract.TARGET_SET)
    lines.append("pub const target_set_id: u32 = 0x%08X;" % contract.TARGET_SET_ID)
    lines.append('pub const extractor_build: []const u8 = "%s";' % contract.EXTRACTOR_BUILD_VERSION)
    lines.append("pub const required_set_hash: u64 = %d;" % contract.REQUIRED_SET_HASH)
    lines.append("")
    lines.append("pub const symbols = [_]PublicSymbol{")
    lines.extend('    .{ .id = %d, .name = "%s" },' % (symbol.id, symbol.name) for symbol in contract.REQUIRED_SYMBOLS)
    lines.append("};")
    lines.append("")
    lines.append("pub const offsets = [_]PublicOffset{")
    lines.extend('    .{ .id = %d, .name = "%s" },' % (offset.id, offset.name) for offset in contract.REQUIRED_OFFSETS)
    lines.append("};")
    lines.append("")
    lines.append("pub const constants = [_]PublicConstant{")
    lines.extend(
        '    .{ .id = %d, .name = "%s" },' % (constant.id, constant.name) for constant in contract.REQUIRED_CONSTANTS
    )
    lines.append("};")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="rewrite the checked-in generated file")
    group.add_argument("--check", action="store_true", help="fail if the checked-in file differs")
    args = parser.parse_args()

    expected = render()
    if args.write:
        GENERATED_PATH.write_text(expected, encoding="utf-8", newline="\n")
        _write(f"wrote {GENERATED_PATH}")
        return 0
    actual = GENERATED_PATH.read_text(encoding="utf-8")
    if actual != expected:
        _write(f"generated file is stale: {GENERATED_PATH}")
        _write("run: python tools/generate_targets.py --write")
        return 1
    _write(f"generated file up to date: {GENERATED_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
