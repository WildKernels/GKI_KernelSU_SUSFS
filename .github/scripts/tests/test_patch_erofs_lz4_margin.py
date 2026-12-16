"""Regression tests for kernels with a backported LZ4 margin definition."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "patch-erofs-lz4-margin.py"
HEADER = "#define LZ4_DECOMPRESS_INPLACE_MARGIN(n) (((n) >> 8) + {})\n"
FALLBACK = (
    "#include <linux/lz4.h>\n"
    "#ifndef LZ4_DECOMPRESS_INPLACE_MARGIN\n"
    + HEADER
    + "#endif\n"
)


class MarginTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "fs/erofs/decompressor.c"
        self.header = self.root / "include/linux/lz4.h"
        for path in (self.source, self.header):
            path.parent.mkdir(parents=True)

    def run_patch(self):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(self.root)], capture_output=True, text=True
        )

    def test_header_and_fallback_are_both_patched(self):
        for fallback in (32, 65):
            for header in (32, 65):
                with self.subTest(fallback=fallback, header=header):
                    self.source.write_text(FALLBACK.format(fallback), encoding="utf-8")
                    self.header.write_text(HEADER.format(header), encoding="utf-8")
                    for _ in range(2):
                        result = self.run_patch()
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(self.source.read_text(encoding="utf-8"), FALLBACK.format(65))
                        self.assertEqual(self.header.read_text(encoding="utf-8"), HEADER.format(65))

    def test_unknown_header_does_not_leave_a_partial_patch(self):
        self.source.write_text(FALLBACK.format(32), encoding="utf-8")
        self.header.write_text(HEADER.format(48), encoding="utf-8")
        result = self.run_patch()
        self.assertEqual(result.returncode, 1)
        self.assertIn("lz4.h", result.stderr)
        self.assertEqual(self.source.read_text(encoding="utf-8"), FALLBACK.format(32))
        self.assertEqual(self.header.read_text(encoding="utf-8"), HEADER.format(48))


if __name__ == "__main__":
    unittest.main()
