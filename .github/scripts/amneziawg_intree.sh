#!/usr/bin/env bash
# Put the AmneziaWG module into a GKI kernel tree as a built-in driver.
#
# Usage: amneziawg_intree.sh <amneziawg-linux-kernel-module checkout> <kernel/common>
#
# AmneziaWG ships as an out-of-tree module; GKI kernels only ship the Image, so
# it has to be compiled in. Its own kernel-tree-scripts/jury-rig.sh is a stale
# copy of WireGuard's (it wires CONFIG_WIREGUARD into net/wireguard), so the
# tree is wired by hand here:
#
#   * src/ is copied (not symlinked - Kleaf's source glob does not follow it)
#     to net/amneziawg, and hooked into net/Kconfig and net/Makefile.
#   * Every wg_* identifier becomes awg_*. AmneziaWG is a WireGuard fork and keeps
#     ~100 non-static wg_* functions (wg_noise_init, wg_packet_send_*, ...). The
#     GKI defconfig already has CONFIG_WIREGUARD=y, so with both built in vmlinux
#     fails to link on duplicate symbols. The rename is internal only: the
#     netlink family and the rtnl link kind are both "amneziawg", so at runtime it
#     sits beside WireGuard and the awg/awg-quick tools find it as usual.
#   * kbuild-dir is made absolute. Upstream's Kbuild uses a bare $(src) on 6.1+,
#     which is relative before 6.10, and Kleaf builds with O=, so the
#     "-include $(kbuild-dir)/compat/compat.h" would not resolve.
#   * Kconfig selects the same crypto library code in-tree WireGuard selects; the
#     out-of-tree Kconfig relies on the distro kernel already having it.
#
# Idempotent: a tree that already has net/amneziawg is left alone.
set -euo pipefail

AWG="${1:?usage: $0 <amneziawg checkout> <kernel/common>}"
K="${2:?usage: $0 <amneziawg checkout> <kernel/common>}"
SRC="$AWG/src"
DST="$K/net/amneziawg"

[ -f "$SRC/Kbuild" ] && [ -f "$SRC/Kconfig" ] || { echo "ERROR: $SRC is not an AmneziaWG source dir" >&2; exit 1; }
[ -f "$K/net/Kconfig" ] && [ -f "$K/net/Makefile" ] || { echo "ERROR: $K is not a kernel tree" >&2; exit 1; }

if [ -e "$DST" ]; then
  echo "net/amneziawg already present - leaving the tree as it is"
  exit 0
fi

# Sources, minus the out-of-tree build files and the userspace test harness.
mkdir -p "$DST"
tar -C "$SRC" --exclude=./tests --exclude=./Makefile --exclude=./dkms.conf -cf - . | tar -C "$DST" -xf -

# wg_* -> awg_* (also __wg_*), in code and headers alike.
find "$DST" -type f \( -name '*.c' -o -name '*.h' -o -name '*.S' \) -print0 |
  xargs -0 sed -i -E 's/\b(_*)wg_/\1awg_/g'
if grep -rqE '\b_*wg_' "$DST" --include='*.[chS]'; then
  echo "ERROR: wg_ identifiers left after the rename:" >&2
  grep -rnE '\b_*wg_' "$DST" --include='*.[chS]' >&2
  exit 1
fi

# Absolute kbuild-dir on every kernel version.
python3 - "$DST/Kbuild" <<'PY'
import re, sys
path = sys.argv[1]
text = open(path).read()
block = re.compile(r"ifeq \(\$\(shell \[ \$\(VERSION\) -lt 6 .*?\nendif\n", re.S)
new, n = block.subn("kbuild-dir := $(if $(filter /%,$(src)),$(src),$(srctree)/$(src))\n", text, count=1)
if n != 1:
    sys.exit("ERROR: kbuild-dir block not found in Kbuild - upstream changed it")
open(path, "w").write(new)
PY

# Crypto library selects, as drivers/net/Kconfig does for WIREGUARD.
python3 - "$DST/Kconfig" <<'PY'
import sys
path = sys.argv[1]
text = open(path).read()
anchor = "\tselect CRYPTO_ALGAPI\n"
if anchor not in text:
    sys.exit("ERROR: 'select CRYPTO_ALGAPI' not found in Kconfig - upstream changed it")
extra = (
    "\tselect CRYPTO_LIB_CURVE25519\n"
    "\tselect CRYPTO_LIB_CHACHA20POLY1305\n"
    "\tselect CRYPTO_CHACHA20_NEON if ARM64 && KERNEL_MODE_NEON\n"
    "\tselect CRYPTO_POLY1305_NEON if ARM64 && KERNEL_MODE_NEON\n"
)
open(path, "w").write(text.replace(anchor, anchor + extra, 1))
PY

# timer_delete()/timer_delete_sync(). compat.h decides by version number that
# 6.1.91+ has them, but the Android 6.1 trees do not (6.1.138 still has only
# del_timer/del_timer_sync), so device.c and timers.c fail on an implicit
# declaration. Test the tree instead, and map them only where they are missing.
# Appended after compat.h's own shims: timer_delete_sync is a macro there
# (#ifndef skips it), timer_delete an inline (the macro then only shadows it).
if ! grep -qE '\btimer_delete_sync\(' "$K/include/linux/timer.h"; then
  cat >> "$DST/compat/compat.h" <<'EOF'

/* amneziawg_intree.sh: this tree has no timer_delete{,_sync}(). */
#include <linux/timer.h>
#ifndef timer_delete_sync
#define timer_delete_sync(timer) del_timer_sync(timer)
#endif
#ifndef timer_delete
#define timer_delete(timer) del_timer(timer)
#endif
EOF
  echo "tree has no timer_delete{,_sync}() - mapped onto del_timer{,_sync}()"
fi

# Hook into net/. Anchors are the same ones WireGuard's jury-rig used.
grep -q '^obj-\$(CONFIG_NETFILTER)' "$K/net/Makefile" || { echo "ERROR: no NETFILTER line in net/Makefile" >&2; exit 1; }
grep -q '^if INET$' "$K/net/Kconfig" || { echo "ERROR: no 'if INET' in net/Kconfig" >&2; exit 1; }
sed -i '/^obj-\$(CONFIG_NETFILTER)/a obj-$(CONFIG_AMNEZIAWG)\t\t+= amneziawg/' "$K/net/Makefile"
sed -i '/^if INET$/a source "net/amneziawg/Kconfig"' "$K/net/Kconfig"
grep -q 'amneziawg/' "$K/net/Makefile" && grep -q 'net/amneziawg/Kconfig' "$K/net/Kconfig" || {
  echo "ERROR: net/Makefile or net/Kconfig was not hooked" >&2; exit 1; }

VER=$(sed -n 's/^#define WIREGUARD_VERSION "\(.*\)"/\1/p' "$DST/version.h")
echo "AmneziaWG ${VER:-unknown} wired in at net/amneziawg"
