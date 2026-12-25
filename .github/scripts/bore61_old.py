#!/usr/bin/env python3
"""Remove the legacy check_preempt_tick() wrapper for the 6.1 and 5.15 EEVDF+BORE ports.

The EEVDF backport replaces the legacy tick preemption path with EEVDF slices.
The 6.1.172+ tree already lacks check_preempt_tick() after the patch, but older
6.1 trees and android14-5.15 keep a slightly different body (some lack the sched_slice latency
clamp and/or the resched_curr_lazy hook), so the patch leaves the function in
place and this small compatibility step removes it uniformly.

Credits: EEVDF+BORE port for WildKernels/GKI_KernelSU_SUSFS, derived from
Masahito Suzuki (firelzrd) BORE and afarhandanu/ZephyrKernel-test SAGA
eevdf-bore addon. See the patch headers for full attribution.
"""

import sys
from pathlib import Path


def main(path: str) -> int:
    p = Path(path)
    s = p.read_text()
    marker = "check_preempt_tick(struct cfs_rq"
    idx = s.find(marker)
    if idx == -1:
        print("bore61_old: check_preempt_tick() already absent")
        return 0
    decl = s.rfind("static void", 0, idx)
    if decl == -1:
        print("ERROR: check_preempt_tick() declaration start not found", file=sys.stderr)
        return 1
    end = s.find("\n}\n", idx)
    if end == -1:
        print("ERROR: check_preempt_tick() closing brace not found", file=sys.stderr)
        return 1
    s2 = s[:decl] + s[end + 3:]
    if marker in s2:
        print("ERROR: multiple check_preempt_tick definitions remain", file=sys.stderr)
        return 1
    p.write_text(s2)
    print("bore61_old: removed legacy check_preempt_tick()")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: bore61_old.py kernel/sched/fair.c", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
