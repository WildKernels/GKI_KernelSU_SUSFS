#!/usr/bin/env python3
"""Relax GKI KMI enforcement for a build: the plain-make behaviour, in kleaf.

Why. Vendor modules on a shipping device are built for the sublevel it shipped
with, and the KMI unprotected list is regenerated every kernel release. A kleaf
build populates that list (CONFIG_UNUSED_KSYMS_WHITELIST) and trims exports down
to it (trim_nonlisted_kmi), so a vendor module that imports a symbol the newer
list no longer carries is refused - or, with trimming, finds the symbol gone.

Either way the module never loads. For Bluetooth or sound that is a dead feature;
for a storage, clock, regulator or pinctrl module it is first-stage init failing
to mount super, which produces no logcat, no adb, and nothing in pstore.

A plain `make` build (arch/arm64/configs/gki_defconfig, no whitelist) leaves the
KMI symbol file empty, and kernel/module/gki_module.c short-circuits on exactly
that: exports may not be protected and any symbol may be imported. That is why
device trees built that way load every unsigned vendor module regardless of
sublevel.

This script reproduces that inside kleaf, without disabling anything that could
change behaviour for a kernel that already works:

  BUILD.bazel    trim_nonlisted_kmi False - stops trimming exports down to the
                 KMI list and stops populating CONFIG_UNUSED_KSYMS_WHITELIST,
                 which by itself short-circuits both KMI gates
  BUILD.bazel    drop protected_modules_list / protected_module_names_list
                 references, so no protected-module set is generated
  modules.bzl    protected_modules = [] in get_gki_protected_modules_list()
  gki_module.c   CONFIG_APEX_RELAX_GKI_MODULE_KMI, belt and braces for the case
                 where something repopulates the whitelist (6.1 and 6.6 only -
                 the file does not exist in 5.10/5.15, where this code lives in
                 kernel/module.c)
  main.c         the same switch at the 6.12/6.18 site: those trees dropped
                 gki_module.c and moved the decision into the module loader,
                 where it reads a per-symbol flag baked into the exporting .ko
                 by modpost - so no build config can empty it

Not touched: MODVERSIONS CRC verification. A module built against genuinely
incompatible types still fails with "disagrees about version of symbol". This
never loads a layout-mismatched module - that is the other bypass, bad_version,
which is a different gate and is not part of this.

Usage: apex_relax_kmi.py <kernel/common>
Idempotent.
"""
import re
import subprocess
import sys
from pathlib import Path

_PATCHES = Path(__file__).resolve().parent.parent / "patches/apex-relax"
# 6.1/6.6: the gate is gki_module.c. 6.12/6.18: that file is gone and the same
# decision moved into kernel/module/main.c, so it needs its own hunk.
PATCH_LEGACY = _PATCHES / "0001-relax-gki-module-kmi.patch"
PATCH_IMPORT_GATE = _PATCHES / "0002-relax-import-gate-6.12plus.patch"


def die(msg: str):
    sys.stderr.write(f"error: {msg}\n")
    sys.exit(1)


def read(p: Path) -> str:
    if not p.is_file():
        die(f"{p}: not found")
    return p.read_text()


def relax_build_bazel(root: Path) -> list:
    notes = []
    p = root / "BUILD.bazel"
    t = read(p)
    orig = t

    # Two spellings across the families: a dict entry on 5.10-6.6
    # ("trim_nonlisted_kmi": True) and a named argument on 6.12/6.18
    # (trim_nonlisted_kmi = True). Match the value, not the spelling, so a tree
    # that already says False is not counted twice.
    trim_re = re.compile(r'("trim_nonlisted_kmi"\s*:\s*|\btrim_nonlisted_kmi\s*=\s*)True\b')
    strict_re = re.compile(r'("kmi_symbol_list_strict_mode"\s*:\s*|\bkmi_symbol_list_strict_mode\s*=\s*)True\b')

    n = len(trim_re.findall(t))
    if n:
        t = trim_re.sub(lambda m: m.group(1) + "False", t)
        notes.append(f"BUILD.bazel: trim_nonlisted_kmi True -> False ({n} target(s))")

    # 5.10/5.15/6.1 never set trim_nonlisted_kmi at all: kleaf's default is True,
    # so turning trimming off means stating it. Inject next to the strict-mode
    # knob in whichever spelling the tree uses - before that knob is flipped, so
    # the anchor is still readable.
    if n == 0 and "trim_nonlisted_kmi" not in t:
        injected = 0
        for anchor, line in (
                ('"kmi_symbol_list_strict_mode": True,', '"trim_nonlisted_kmi": False,'),
                ('"kmi_symbol_list_strict_mode": False,', '"trim_nonlisted_kmi": False,'),
                ("kmi_symbol_list_strict_mode = True,", "trim_nonlisted_kmi = False,"),
                ("kmi_symbol_list_strict_mode = False,", "trim_nonlisted_kmi = False,")):
            if anchor in t:
                k = t.count(anchor)
                indent = re.search(r"^([ \t]*)" + re.escape(anchor), t, re.MULTILINE)
                pad = indent.group(1) if indent else "        "
                t = t.replace(anchor, anchor + "\n" + pad + line)
                injected += k
                notes.append(f"BUILD.bazel: injected trim_nonlisted_kmi False ({k} target(s), tree never set it)")
                break
        if injected == 0:
            # 5.10 (and any build.sh tree) carries the same knobs as build-config
            # variables instead of Bazel attributes.
            cfg = root / "build.config.gki.aarch64"
            if cfg.is_file():
                c = cfg.read_text()
                c2 = re.sub(r"^TRIM_NONLISTED_KMI=.*$", "TRIM_NONLISTED_KMI=0", c, flags=re.MULTILINE)
                c2 = re.sub(r"^KMI_SYMBOL_LIST_STRICT_MODE=.*$", "KMI_SYMBOL_LIST_STRICT_MODE=0", c2,
                            flags=re.MULTILINE)
                if c2 != c:
                    cfg.write_text(c2)
                    notes.append("build.config.gki.aarch64: TRIM_NONLISTED_KMI=0, "
                                 "KMI_SYMBOL_LIST_STRICT_MODE=0 (build.sh tree)")
                    return notes
            notes.append("BUILD.bazel: no KMI knobs at all - cannot relax this tree")
            if t != orig:
                p.write_text(t)
            return notes

    s = len(strict_re.findall(t))
    if s:
        t = strict_re.sub(lambda m: m.group(1) + "False", t)
        notes.append(f"BUILD.bazel: kmi_symbol_list_strict_mode True -> False ({s} target(s))")

    # no protected-module set at all
    for key in ("protected_modules_list", "protected_module_names_list"):
        pattern = re.compile(r'^\s*"' + key + r'":\s*"[^"]*",\s*$\n?', re.MULTILINE)
        removed = len(pattern.findall(t))
        if removed:
            t = pattern.sub("", t)
            notes.append(f"BUILD.bazel: removed {key} ({removed} occurrence(s))")

    if t != orig:
        p.write_text(t)
    return notes


def relax_modules_bzl(root: Path) -> list:
    notes = []
    p = root / "modules.bzl"
    if not p.is_file():
        return ["modules.bzl: not present - skipped"]
    try:
        t = p.read_text()
    except (UnicodeDecodeError, OSError):
        return ["modules.bzl: unreadable - skipped"]
    orig = t

    # top-level assignment form
    if re.search(r"^protected_modules = \[", t, re.MULTILINE):
        t = re.sub(r"^protected_modules = \[.*\]", "protected_modules = []",
                   t, flags=re.MULTILINE)

    # computed form inside get_gki_protected_modules_list()
    t = re.sub(r"^\s*protected_modules = \[mod for mod in all_gki_modules[^\]]*\]",
               "    protected_modules = []", t, flags=re.MULTILINE)

    if t != orig:
        p.write_text(t)
        notes.append("modules.bzl: protected_modules = []")
    else:
        notes.append("modules.bzl: no protected_modules computation found - left alone")
    return notes


def _apply(root: Path, patch: Path, probe: Path, needle: str) -> str:
    """Apply one relax patch and prove it landed. Idempotent, loud on drift."""
    if not patch.is_file():
        die(f"{patch}: not found")
    if needle in probe.read_text():
        return f"{patch.name}: already applied"

    check = subprocess.run(["patch", "-p1", "--dry-run", "--forward", "-f", "-i", str(patch)],
                           cwd=root, capture_output=True, text=True)
    if check.returncode != 0:
        out = check.stdout + check.stderr
        if "Reversed (or previously applied)" in out or "Skipping patch" in out:
            die(f"{patch.name}: patch says already applied, but {probe.name} "
                f"does not contain {needle!r}")
        die(f"{patch.name} does not apply - the tree drifted from its context:\n" + out)

    run = subprocess.run(["patch", "-p1", "--forward", "-f", "-i", str(patch)],
                         cwd=root, capture_output=True, text=True)
    if run.returncode != 0:
        die(f"{patch.name} failed to apply:\n" + run.stdout + run.stderr)
    if needle not in probe.read_text():
        die(f"{patch.name} applied but {probe} has no {needle!r}")
    return f"{patch.name}: applied"


def apply_relax_patch(root: Path) -> list:
    gki = root / "kernel/module/gki_module.c"
    if gki.is_file():
        note = _apply(root, PATCH_LEGACY, gki, "CONFIG_APEX_RELAX_GKI_MODULE_KMI")
        conf = root / "arch/arm64/configs/gki_defconfig"
        if conf.is_file() and "CONFIG_APEX_RELAX_GKI_MODULE_KMI=y" not in conf.read_text():
            die("relax patch applied but gki_defconfig has no CONFIG_APEX_RELAX_GKI_MODULE_KMI")
        return [f"gki_module.c: {note}"]

    main = root / "kernel/module/main.c"
    if main.is_file() and "Cannot use protected symbol" in main.read_text():
        note = _apply(root, PATCH_IMPORT_GATE, main,
                      "defined(CONFIG_APEX_RELAX_GKI_MODULE_KMI)")
        return [f"main.c: {note} - import gate relaxed"]

    return ["no import-gate site in this tree - import-gate patch skipped "
            "(the trimmed/whitelist change above is what matters)"]


def main() -> None:
    if len(sys.argv) != 2:
        die("usage: apex_relax_kmi.py <kernel/common>")
    root = Path(sys.argv[1])
    if not (root / "BUILD.bazel").is_file():
        # 5.10/5.15 build through build/build.sh, which never populates the KMI
        # whitelist - the gates are already short-circuited there.
        if (root.parent / "build/build.sh").is_file() or (root / "build/build.sh").is_file():
            print("apex relax: legacy build.sh tree, KMI lists are already empty - nothing to do")
            return
        die(f"{root}/BUILD.bazel not found - is this kernel/common?")

    notes = relax_build_bazel(root) + relax_modules_bzl(root) + apply_relax_patch(root)
    for n in notes:
        print(f"apex relax: {n}")

    if any("no KMI knobs at all" in n for n in notes):
        print("apex relax: skipped - this tree has no KMI knobs to relax")
        return

    # Only now ask the fragment check to assert trim-off: it is a claim about the
    # tree, and a tree that still trims fails kleaf with
    # "CONFIG_TRIM_UNUSED_KSYMS: actual 'y', expected ''".
    gh = _PATCHES.parents[1]       # .github
    frag = gh / "actions/apex-relax-kmi/kmi.fragment"
    if frag.is_file():
        subprocess.run([sys.executable,
                        str(gh / "scripts/append_fragment.py"),
                        str(frag), "--dest", "wild_defconfig.fragment",
                        "--label", "apex-relax-kmi"], cwd=root, check=True)

    print("apex relax: KMI enforcement relaxed for this build")


if __name__ == "__main__":
    main()
