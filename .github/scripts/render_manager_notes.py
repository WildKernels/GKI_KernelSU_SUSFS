import json, os
def env(k, d=""):
    return os.environ.get(k, d).strip()
root = env("ROOT_FLAVOR", "All")
src = env("BUILD_FROM_SOURCE", "false") == "true"
commits = {
    "KernelSU-Next": env("NEXT_COMMIT") or "latest dev tip",
    "KernelSU": env("KSU_COMMIT") or "latest main tip",
    "BakaSU": env("BAKASU_COMMIT") or "latest tip",
    "SukiSU-Ultra": env("SUKISU_ULTRA_COMMIT") or "latest tip",
    "FinaSU": env("FINASU_COMMIT") or "latest tip",
    "KowSU": "latest tip",
    "KernelSU-Next-SUSFS": env("NEXT_SUSFS_COMMIT") or "latest dev-susfs tip",
}
# enrich from fetch path manager_list (pure commit info, same style as prebuilt)
raw = env("MANAGER_LIST_FETCH")
if raw:
    try:
        for m in json.loads(raw):
            label = {"next":"KernelSU-Next","kernelsu":"KernelSU","bakasu":"BakaSU","sukisu-ultra":"SukiSU-Ultra","finasu":"FinaSU","kowsu":"KowSU","next-susfs":"KernelSU-Next-SUSFS"}.get(m.get("flavor",""), "")
            if label and m.get("stock"):
                commits[label] = m["stock"]
    except: pass
lines = []
lines.append("# Managers — Release Notes Preview")
lines.append("")
lines.append("## Features")
lines.append("")
_MGR_URLS = {
    "KernelSU-Next": "https://github.com/KernelSU-Next/KernelSU-Next",
    "KernelSU": "https://github.com/tiann/KernelSU",
    "BakaSU": "https://github.com/Baka-SU/BakaSU",
    "SukiSU-Ultra": "https://github.com/SukiSU-Ultra/SukiSU-Ultra",
    "FinaSU": "https://github.com/LyraVoid/FinaSU",
    "KowSU": "https://github.com/KOWX712/KernelSU",
    "KernelSU-Next-SUSFS": "https://github.com/pershoot/KernelSU-Next",
}
def _mlink(name):
    return f"[{name}]({_MGR_URLS[name]})" if name in _MGR_URLS else name
if root == "All":
    lines.append("- All manager flavors (" + ", ".join(_mlink(n) for n in ("KernelSU-Next", "KernelSU", "BakaSU", "SukiSU-Ultra", "FinaSU", "KernelSU-Next-SUSFS")) + ")")
else:
    lines.append(f"- {_mlink(root)}")
lines.append(f"- {'Built from source' if src else 'Fetched prebuilt (upstream CI)'}")
lines.append("")
lines.append("## Commits")
lines.append("")
for k, v in commits.items():
    if len(v) == 40:
        lines.append(f"- **{_mlink(k)}:** `{v[:12]}` `{v}`")
    else:
        lines.append(f"- **{_mlink(k)}:** `{v}`")
output = "\n".join(lines) + "\n"
print(output, end="")
# Same as the kernel notes: the summary is the reviewer-facing copy.
s = os.environ.get("GITHUB_STEP_SUMMARY")
if s:
    open(s, "a").write(output)
