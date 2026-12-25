#!/usr/bin/env python3
"""Repair the FUSE-BPF 5.10 backport hunks that reject on older GKI 5.10 trees.

The 5.10.276 patch applies almost everywhere; older sublevels reject a few
context-shifted hunks in fs/fuse/{dir,file,inode}.c.  This script applies the
same semantic edits with anchors that are stable across 5.10.43..5.10.257.
Run from the kernel/common root (or pass it as argv[1]); idempotent.
"""
import pathlib
import re
import sys

root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
dir_p = root / "fs/fuse/dir.c"
file_p = root / "fs/fuse/file.c"
inode_p = root / "fs/fuse/inode.c"


def fail(msg):
    sys.stderr.write(f"fuse-bpf-fixup: ERROR: {msg}\n")
    sys.exit(1)


def func_span(text, sig):
    i = text.find(sig)
    if i < 0:
        fail(f"function not found: {sig}")
    j = text.find("\n}\n", i)
    if j < 0:
        fail(f"function end not found: {sig}")
    return i, j + 3


def edit_func(text, sig, fn):
    i, j = func_span(text, sig)
    return text[:i] + fn(text[i:j]) + text[j:]


BPF_REVALIDATE = """#ifdef CONFIG_FUSE_BPF
\t/* TODO: Do we need bpf support for revalidate?
\t * If the lower filesystem says the entry is invalid, FUSE probably shouldn't
\t * try to fix that without going through the normal lookup path...
\t */
\tif (get_fuse_dentry(entry)->backing_path.dentry) {
\t\tret = fuse_revalidate_backing(entry, flags);
\t\tif (ret <= 0) {
\t\t\tgoto out;
\t\t}
\t}
#endif
"""

BPF_LOOKUP = """#ifdef CONFIG_FUSE_BPF
\tif (fuse_bpf_backing_allowed(fm->fc) && err == sizeof(bpf_arg.out)) {
\t\t/* TODO Make sure this handles invalid handles */
\t\tstruct file *backing_file;
\t\tstruct inode *backing_inode;

\t\terr = -ENOENT;
\t\tif (!entry)
\t\t\tgoto out_put_forget;

\t\terr = -EINVAL;
\t\tbacking_file = bpf_arg.backing_file;
\t\tif (!backing_file)
\t\t\tgoto out_put_forget;

\t\tif (IS_ERR(backing_file)) {
\t\t\terr = PTR_ERR(backing_file);
\t\t\tgoto out_put_forget;
\t\t}

\t\tbacking_inode = backing_file->f_inode;
\t\t*inode = fuse_iget_backing(sb, outarg->nodeid, backing_inode);
\t\tif (!*inode)
\t\t\tgoto out_put_forget;

\t\terr = fuse_handle_backing(&bpf_arg,
\t\t\t\t&get_fuse_inode(*inode)->backing_inode,
\t\t\t\t&get_fuse_dentry(entry)->backing_path);
\t\tif (!err)
\t\t\terr = fuse_handle_bpf_prog(&bpf_arg, NULL,
\t\t\t\t\t   &get_fuse_inode(*inode)->bpf);
\t\tif (err) {
\t\t\tiput(*inode);
\t\t\t*inode = NULL;
\t\t\tgoto out_put_forget;
\t\t}
\t} else
#endif
\t{
\t\t/* Zero nodeid is same as -ENOENT, but with valid timeout */
\t\tif (err || !outarg->nodeid)
\t\t\tgoto out_put_forget;

\t\terr = -EIO;
\t\tif (!outarg->nodeid)
\t\t\tgoto out_put_forget;
\t\tif (fuse_invalid_attr(&outarg->attr))
\t\t\tgoto out_put_forget;
\t\tif (outarg->nodeid == FUSE_ROOT_ID && outarg->generation != 0) {
\t\t\tpr_warn_once("root generation should be zero\\n");
\t\t\toutarg->generation = 0;
\t\t}

\t\t*inode = fuse_iget(sb, outarg->nodeid, outarg->generation,
\t\t\t\t   &outarg->attr, entry_attr_timeout(outarg),
\t\t\t\t   attr_version);
\t}
"""

BPF_OPEN = """#ifdef CONFIG_FUSE_BPF
\t{
\t\tstruct fuse_err_ret fer;

\t\tfer = fuse_bpf_backing(inode, struct fuse_open_io,
\t\t\t\t       fuse_open_initialize,
\t\t\t\t       fuse_open_backing,
\t\t\t\t       fuse_open_finalize,
\t\t\t\t       inode, file, isdir);
\t\tif (fer.ret)
\t\t\treturn PTR_ERR(fer.result);
\t}
#endif
"""


BPF_WRITE_INODE_GUARD = """	/**
	 * TODO - fully understand why this is necessary
	 *
	 * With fuse-bpf, fsstress fails if rename is enabled without this
	 *
	 * We are getting writes here on directory inodes, which do not have an
	 * initialized file list so crash.
	 *
	 * The question is why we are getting those writes
	 */
	if (!S_ISREG(inode->i_mode))
		return 0;
"""

BPF_DESTROY = """#ifdef CONFIG_FUSE_BPF
static void fuse_destroy_inode(struct inode *inode)
{
\tstruct fuse_inode *fi = get_fuse_inode(inode);

\tiput(fi->backing_inode);
}
#endif

"""


def fix_dir():
    def revalidate(body):
        if "fuse_revalidate_backing(entry, flags)" in body:
            return body
        if "\tstruct fuse_entry_bpf bpf_arg = {0};\n" not in body:
            old = "\tstruct fuse_inode *fi;\n"
            if old not in body:
                fail("revalidate: struct fuse_inode *fi anchor missing")
            body = body.replace(old, old + "\tstruct fuse_entry_bpf bpf_arg = {0};\n", 1)
        anchor = "\tif (inode && fuse_is_bad(inode))\n\t\tgoto invalid;\n"
        if anchor not in body:
            fail("revalidate: fuse_is_bad anchor missing")
        if anchor + "\telse if (time_before64(fuse_dentry_time(entry), get_jiffies_64()) ||" in body:
            body = body.replace(
                anchor + "\telse if (time_before64(fuse_dentry_time(entry), get_jiffies_64()) ||",
                anchor + BPF_REVALIDATE + "\tif (time_before64(fuse_dentry_time(entry), get_jiffies_64()) ||",
                1,
            )
        elif anchor + "\tif (time_before64(fuse_dentry_time(entry), get_jiffies_64()) ||" in body:
            body = body.replace(
                anchor + "\tif (time_before64(fuse_dentry_time(entry), get_jiffies_64()) ||",
                anchor + BPF_REVALIDATE + "\tif (time_before64(fuse_dentry_time(entry), get_jiffies_64()) ||",
                1,
            )
        else:
            fail("revalidate: time_before64 anchor missing")
        if "struct fuse_entry_bpf bpf_arg = {0};" not in body:
            fail("revalidate: bpf_arg declaration missing after repair")
        return body

    def lookup(body):
        if "fuse_bpf_backing_allowed(fm->fc)" in body:
            return body
        if "struct fuse_entry_bpf bpf_arg" not in body:
            old = "\tFUSE_ARGS(args);\n"
            if old not in body:
                fail("lookup_name: FUSE_ARGS anchor missing")
            body = body.replace(old, old + "\tstruct fuse_entry_bpf bpf_arg = {0};\n", 1)
        if "\tfuse_lookup_init(fm->fc, &args, nodeid, name, outarg);" in body:
            body = body.replace(
                "\tfuse_lookup_init(fm->fc, &args, nodeid, name, outarg);",
                "\tfuse_lookup_init(fm->fc, &args, nodeid, name, outarg, &bpf_arg.out);",
                1,
            )
        if "fuse_lookup_init(fm->fc, &args, nodeid, name, outarg, &bpf_arg.out);" not in body:
            fail("lookup_name: fuse_lookup_init call missing")
        start = body.find("\terr = fuse_simple_request(fm, &args);")
        end = body.find("\terr = -ENOMEM;", start)
        if start < 0 or end < 0 or end <= start:
            fail("lookup_name: simple_request/err anchors missing")
        body = (
            body[:start]
            + "\terr = fuse_simple_request(fm, &args);\n\n"
            + BPF_LOOKUP
            + "\n"
            + body[end:]
        )
        if "\tif (!*inode) {" in body:
            body = body.replace("\tif (!*inode) {", "\tif (!*inode && outarg->nodeid) {", 1)
        if "fuse_entry_bpf_put(&bpf_arg)" not in body:
            old = "out:\n"
            if old not in body:
                fail("lookup_name: out label missing")
            body = body.replace(old, old + "\tfuse_entry_bpf_put(&bpf_arg);\n", 1)
        return body

    def update_get_attr(body):
        if "path->dentry" not in body or "const struct path *path" in body:
            return body
        new, n = re.subn(
            r"(static int fuse_update_get_attr\(struct inode \*inode, struct file \*file,\n)(\s*)(struct kstat \*stat)",
            r"\1\2const struct path *path,\n\2\3",
            body,
            count=1,
        )
        if n != 1:
            fail("fuse_update_get_attr: signature anchor missing")
        return new

    text = dir_p.read_text()
    text = edit_func(text, "static int fuse_dentry_revalidate(", revalidate)
    text = edit_func(text, "int fuse_lookup_name(", lookup)
    text = edit_func(text, "static int fuse_update_get_attr(", update_get_attr)
    dir_p.write_text(text)


def fix_file():
    def open_common(body):
        if "fuse_open_initialize" in body:
            return body
        anchor = "\terr = generic_file_open(inode, file);\n\tif (err)\n\t\treturn err;\n"
        if anchor not in body:
            fail("fuse_open_common: generic_file_open anchor missing")
        return body.replace(anchor, anchor + "\n" + BPF_OPEN + "\n", 1)

    def release_common(body):
        if "fuse_file_put(ra->inode, ff," in body:
            return body
        m = re.search(r"\tfuse_file_put\(ff,\s*", body)
        if not m:
            fail("fuse_release_common: fuse_file_put(ff, ...) call missing")
        return body[: m.start()] + "\tfuse_file_put(ra->inode, ff, " + body[m.end():]

    def need_send(body):
        if "We are getting writes here on directory inodes" not in body:
            return body
        pat = re.compile(
            r"\n\t/\*\*\n\t \* TODO - fully understand why this is necessary.*?\n\tif \(!S_ISREG\(inode->i_mode\)\)\n\t\treturn 0;\n",
            re.S,
        )
        new, n = pat.subn("\n", body, count=1)
        if n != 1:
            fail("fuse_writepage_need_send: misplaced TODO block anchor missing")
        return new

    def write_inode(body):
        if "\t\tfuse_file_put(ff, false, false);" in body:
            body = body.replace(
                "\t\tfuse_file_put(ff, false, false);",
                "\t\tfuse_file_put(inode, ff, false, false);",
                1,
            )
        if "if (!S_ISREG(inode->i_mode))" not in body:
            anchor = "\tint err;\n"
            if anchor not in body:
                fail("fuse_write_inode: int err anchor missing")
            body = body.replace(anchor, anchor + "\n" + BPF_WRITE_INODE_GUARD, 1)
        return body

    text = file_p.read_text()
    text = edit_func(text, "int fuse_open_common(", open_common)
    text = edit_func(text, "void fuse_release_common(", release_common)
    text = edit_func(text, "int fuse_write_inode(", write_inode)
    text = edit_func(text, "static bool fuse_writepage_need_send(", need_send)
    for bad in ("fuse_file_put(ff,", "fuse_file_put(ia->ff,", "fuse_file_put(wpa->ia.ff,"):
        if bad in text:
            fail(f"file.c: leftover 3-arg call {bad}")
    file_p.write_text(text)


def fix_inode():
    text = inode_p.read_text()

    def parse_param(body):
        # Older trees name the fs_context argument fc; the backport snippets use fsc.
        if "struct fs_context *fc" in body and "fsc" in body:
            body = re.sub(r"\bfsc\b", "fc", body)
        return body

    text = edit_func(text, "static int fuse_parse_param(", parse_param)
    if "static void fuse_destroy_inode(struct inode *inode)" not in text:
        anchor = "static int fuse_reconfigure(struct fs_context *"
        i = text.find(anchor)
        if i < 0:
            fail("inode.c: fuse_reconfigure anchor missing")
        text = text[:i] + BPF_DESTROY + text[i:]
    if ".destroy_inode  = fuse_destroy_inode," not in text:
        anchor = "\t.alloc_inode    = fuse_alloc_inode,\n"
        if anchor not in text:
            fail("inode.c: super_operations alloc_inode anchor missing")
        text = text.replace(
            anchor,
            anchor + "#ifdef CONFIG_FUSE_BPF\n\t.destroy_inode  = fuse_destroy_inode,\n#endif\n",
            1,
        )
    inode_p.write_text(text)


fix_dir()
fix_file()
fix_inode()
print("fuse-bpf-fixup: dir/file/inode repairs applied")
