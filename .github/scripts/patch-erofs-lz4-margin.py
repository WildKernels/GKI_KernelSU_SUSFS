#!/usr/bin/env python3
"""Raise the EROFS LZ4 in-place decompression margin from 32 to 65.

LZ4's fast decode loop copies matches in 64-byte steps and can overwrite input
that has not been consumed yet.  Upstream LZ4 uses
(compressedSize >> 8) + 65 for LZ4_DECOMPRESS_INPLACE_MARGIN (PR #2104), and
the Xiaomi vendor kernel uses the same 65-byte margin (bootloader parameter
lz4asm.support=1).  With the old +32 margin some pclusters decode to shifted
data; on HyperOS 4 this corrupted a read-only library and made system_server
crash during boot.

Apply it unconditionally for all ABK kernel builds.  The macro lives in
fs/erofs/decompressor.c on older kernels and moved to include/linux/lz4.h on
newer ones; handle both layouts idempotently.
"""
from __future__ import annotations

import pathlib
import re
import sys


MARGIN_32_RE = re.compile(
    r"(?m)^(#define[ \t]+LZ4_DECOMPRESS_INPLACE_MARGIN\(([A-Za-z_][A-Za-z0-9_]*)\)[ \t]+"
    r"\(\(\(\2\)[ \t]*>>[ \t]*8\)[ \t]*\+[ \t]*)32(\)[ \t]*)$"
)
MARGIN_65_RE = re.compile(
    r"(?m)^#define[ \t]+LZ4_DECOMPRESS_INPLACE_MARGIN\([A-Za-z_][A-Za-z0-9_]*\)[ \t]+"
    r"\(\(\([A-Za-z_][A-Za-z0-9_]*\)[ \t]*>>[ \t]*8\)[ \t]*\+[ \t]*65\)[ \t]*$"
)
# Older kernels keep the macro in fs/erofs/decompressor.c; newer kernels moved
# it to include/linux/lz4.h.
TARGET_FILES = (
    pathlib.Path("fs/erofs/decompressor.c"),
    pathlib.Path("include/linux/lz4.h"),
)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: patch-erofs-lz4-margin.py <kernel-common-dir>", file=sys.stderr)
        return 2

    kernel_dir = pathlib.Path(sys.argv[1]).resolve()
    if not kernel_dir.is_dir():
        print(f"::error::kernel source directory not found: {kernel_dir}", file=sys.stderr)
        return 1

    found_macro = False
    for relative in TARGET_FILES:
        target = kernel_dir / relative
        if not target.is_file():
            continue

        text = target.read_text(encoding="utf-8")
        if MARGIN_65_RE.search(text):
            print(f"EROFS LZ4 in-place margin already 65: {target}")
            return 0

        if "LZ4_DECOMPRESS_INPLACE_MARGIN" in text:
            found_macro = True

        patched, count = MARGIN_32_RE.subn(r"\g<1>65\g<3>", text, count=1)
        if count == 0:
            continue

        target.write_text(patched, encoding="utf-8")
        print(f"raised EROFS LZ4 in-place decompression margin to 65: {target}")
        return 0

    if not (kernel_dir / "fs/erofs/decompressor.c").is_file() and not found_macro:
        print(
            f"::error::EROFS decompressor source not found under {kernel_dir} "
            "(expected fs/erofs/decompressor.c or include/linux/lz4.h)",
            file=sys.stderr,
        )
    else:
        print(
            "::error::expected LZ4_DECOMPRESS_INPLACE_MARGIN() definition with + 32 "
            f"not found under {kernel_dir}",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
