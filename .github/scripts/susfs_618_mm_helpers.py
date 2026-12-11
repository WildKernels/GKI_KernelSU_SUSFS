#!/usr/bin/env python3
"""Stub the two Pixel-only page-size helpers the SUSFS 6.12 OPEN_REDIRECT hunk calls.

show_map_vma() gained a block that does:

    if (flags & __VM_NO_COMPAT) { ... }
    __fold_filemap_fixup_entry(&((struct proc_maps_private *)m->private)->iter, &end);

Both come from Google's page-size-compat work and are absent from GKI trees, so
6.18 fails to compile fs/proc/task_mmu.c:

    fs/proc/task_mmu.c:566:17: error: use of undeclared identifier '__VM_NO_COMPAT'
    fs/proc/task_mmu.c:570:5:  error: call to undeclared function '__fold_filemap_fixup_entry'

Define a no-op fallback where the tree has no real one. Idempotent, and inert on
trees that do ship them.
"""
import sys

STUBS = """#ifndef __VM_NO_COMPAT
#define __VM_NO_COMPAT 0
#endif
#ifndef __fold_filemap_fixup_entry
static inline void __fold_filemap_fixup_entry(struct vma_iterator *iter, unsigned long *end)
{
\t(void)iter;
\t(void)end;
}
#endif /* __fold_filemap_fixup_entry */
"""


def main(path):
    text = open(path).read()

    if '__VM_NO_COMPAT' not in text and '__fold_filemap_fixup_entry' not in text:
        print("task_mmu.c has no page-size-compat helpers to stub")
        return 0
    if '#define __VM_NO_COMPAT' in text:
        print("task_mmu.c already carries the fallbacks")
        return 0

    lines = text.splitlines(keepends=True)
    anchor = None
    for i, line in enumerate(lines):
        if line.startswith('#include <linux/susfs_def.h>'):
            anchor = i
            break
    if anchor is not None:
        # The include sits inside an #ifdef guard; put the stubs after its #endif
        # so they exist regardless of which SUSFS feature is on.
        for j in range(anchor + 1, min(anchor + 6, len(lines))):
            if lines[j].startswith('#endif'):
                anchor = j
                break
    if anchor is None:
        for i, line in enumerate(lines):
            if line.startswith('#include <linux/mm.h>'):
                anchor = i
                break
    if anchor is None:
        for i, line in enumerate(lines):
            if line.startswith('#include'):
                anchor = i
        if anchor is None:
            print("ERROR: no include anchor in %s" % path, file=sys.stderr)
            return 1

    lines.insert(anchor + 1, STUBS)
    open(path, 'w').write(''.join(lines))
    print("Added __VM_NO_COMPAT / __fold_filemap_fixup_entry fallbacks after line %d" % (anchor + 1))
    return 0


if __name__ == '__main__':
    if len(sys.argv) != 2:
        print("usage: susfs_618_mm_helpers.py fs/proc/task_mmu.c", file=sys.stderr)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
