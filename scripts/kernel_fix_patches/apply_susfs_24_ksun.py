#!/usr/bin/env python3
"""Apply the SUSFS 2.4 enable patch and version-pinned KSUN compatibility fixes.

The upstream enable patch intentionally targets another KernelSU tree. Only
known WildKernels fix patches are used to resolve its rejects. A failed fix or
unmapped reject aborts rather than silently building a partial kernel.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys

def patch(root, path, *args, fuzz=0):
    with path.open("rb") as infile:
        return subprocess.run(
            ["patch", "--batch", f"--fuzz={fuzz}", "-p1", *args],
            cwd=root, stdin=infile, check=False
        ).returncode

def rejects(root):
    return sorted(p for p in root.rglob("*.rej") if p.is_file() and ".git" not in p.relative_to(root).parts)

def paths_in_patch(path):
    return set(re.findall(r"^\+\+\+ b/([^\t\r\n ]+)", path.read_text(), re.M))

def apply_fix(root, path):
    print(f"Applying version-matched fix: {path.name}", flush=True)
    # Dry-run first: never leave a partially applied fix.
    if patch(root, path, "--forward", "--dry-run") == 0:
        if patch(root, path, "--forward") != 0:
            raise RuntimeError(f"fix failed: {path}")
    elif patch(root, path, "--reverse", "--dry-run") == 0:
        print(f"Already fully applied: {path.name}")
    else:
        raise RuntimeError(f"fix does not apply cleanly: {path}")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ksun", type=Path, required=True)
    p.add_argument("--enable", type=Path, required=True)
    p.add_argument("--fixes", type=Path, required=True)
    args = p.parse_args()
    root, enable, fixes = (x.resolve() for x in (args.ksun, args.enable, args.fixes))
    mandatory = [fixes / "overwrite_hook_mode.patch", fixes / "ksu_toolkit.patch"]
    if not (root / "kernel").is_dir() or not enable.is_file() or not all(p.is_file() for p in mandatory):
        raise RuntimeError("SUSFS 2.4 source or WildKernels mandatory fix missing")
    if rejects(root):
        raise RuntimeError("Pre-existing KSUN rejects; start from a clean checkout")
    available = sorted(fixes.glob("fix_*.patch"))
    touched = {p: paths_in_patch(p) for p in available}
    # WildKernels uses GNU patch's default fuzz=2 for the upstream enable
    # patch. Its follow-up fixes assume that exact intermediate tree.
    # Only allow this for the tested combination, and verify the final bytes.
    tested_pair = (
        os.environ.get("KSUN_COMMIT_SHA_FULL") == "5fcb1bab1b4240f76cc6a76b7402d3bcce43f1f6"
        and os.environ.get("KERNEL_PATCHES_COMMIT") == "8a39172af1c1f96d93f41c865cd0ff1ab7e762f2"
        and hashlib.sha256(enable.read_bytes()).hexdigest()
        == "8367a4ed2f46c509c3c1cd421e747f6a815dd424338ce3ed226d2b647f9d89fc"
    )
    if tested_pair:
        print("Using tested upstream enable-patch context tolerance (fuzz=2); all fixes remain fuzz=0", flush=True)
    rc = patch(root, enable, "--forward", fuzz=2 if tested_pair else 0)
    outstanding = rejects(root)
    if rc > 1 or (rc and not outstanding):
        raise RuntimeError("SUSFS enable patch failed without recoverable rejects")
    while outstanding:
        reject = outstanding[0]
        rel = str(reject.relative_to(root))[:-4]
        preferred = fixes / f"fix_{reject.name[:-4]}.patch"
        if preferred in touched and rel in touched[preferred]:
            fix = preferred
        else:
            candidates = [p for p, paths in touched.items() if rel in paths]
            if len(candidates) != 1:
                raise RuntimeError(f"No unique known fix for {rel}: {candidates}")
            fix = candidates[0]
        # One known fix can intentionally cover several rejected files.
        covered = [p for p in outstanding if str(p.relative_to(root))[:-4] in touched[fix]]
        apply_fix(root, fix)
        for p in covered:
            p.unlink()
        outstanding = rejects(root)
    for fix in mandatory:
        apply_fix(root, fix)
    if rejects(root):
        raise RuntimeError("KSUN rejects remain after compatibility fixes")
    if tested_pair:
        files = paths_in_patch(enable)
        for fix in [*available, *mandatory]:
            if not fix.name.startswith("fix_50_"):
                files.update(paths_in_patch(fix))
        manifest = "".join(
            f"{rel} {hashlib.sha256((root / rel).read_bytes()).hexdigest()}\n"
            for rel in sorted(files)
        )
        digest = hashlib.sha256(manifest.encode()).hexdigest()
        if len(files) != 32 or digest != "cd99d5a4cba06af7b48756a8e39895faef0ad18b55170bd2717f41d6e74a9543":
            raise RuntimeError(f"Patched KSUN tree differs from verified upstream result: {digest}")
        print(f"Verified {len(files)} patched source files: {digest}", flush=True)
    print("SUSFS 2.4 KSUN patch stage complete (no unresolved rejects)")

if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError) as e:
        sys.exit(f"ERROR: {e}")
