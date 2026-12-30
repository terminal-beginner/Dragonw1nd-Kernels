#!/usr/bin/env python3
"""Adapt the pinned SUSFS 2.4.0 main patch to Fresh16 ACK 5.15 contexts.

Only context lines are changed, not the upstream additions or removals.
Preserve PGO and stable-kernel fixes; GNU patch must still apply at fuzz=0.
"""
import argparse
import hashlib
import re
from pathlib import Path

PATCH_SHA256 = "9064f384079044997d118fc35afd90209d75bd50aef3a865b1133bd5414bf15c"


def adapt_hunk(patch, path, header, old, new):
    """Change one exact hunk context and recalculate its line counts."""
    if any(not line.startswith(" ") for line in (old + new).splitlines()):
        raise ValueError("Only unified-diff context lines may be adapted")
    section = re.search(
        rf"(?ms)^diff --git a/{re.escape(path)} b/{re.escape(path)}\n.*?(?=^diff --git |\Z)",
        patch,
    )
    if not section:
        raise ValueError(f"Missing patch section: {path}")
    content = section.group()
    pattern = rf"(?m)^{re.escape(header)}[^\n]*\n"
    match = re.search(pattern, content)
    if not match:
        raise ValueError(f"Missing expected hunk: {path}: {header}")
    end = content.find("\n@@ ", match.end())
    end = len(content) if end == -1 else end + 1
    hunk = content[match.end():end]
    if hunk.count(old) != 1:
        raise ValueError(f"Unexpected hunk context: {path}: {header}")
    delta = len(new.splitlines()) - len(old.splitlines())
    hunk = hunk.replace(old, new, 1)
    updated_header = re.sub(
        r"^@@ -(\d+),(\d+) \+(\d+),(\d+) @@",
        lambda m: f"@@ -{m[1]},{int(m[2])+delta} +{m[3]},{int(m[4])+delta} @@",
        match.group(),
        count=1,
    )
    content = content[:match.start()] + updated_header + hunk + content[end:]
    print(f"Adapted {path}: {header}")
    return patch[:section.start()] + content + patch[section.end():]


def adapt(root, source, destination):
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != PATCH_SHA256:
        raise ValueError("Unexpected SUSFS 5.15 patch digest")
    patch = data.decode()
    if "PGO_PROFILE_xattr.o := n" in (root / "fs/Makefile").read_text().splitlines():
        patch = adapt_hunk(patch, "fs/Makefile", "@@ -18,6 +18,8 @@",
                           " ifeq ($(CONFIG_BLOCK),y)\n",
                           " PGO_PROFILE_xattr.o := n\n \n ifeq ($(CONFIG_BLOCK),y)\n")

    # ACK .227 retains the stable mount fix: cloned mounts must clear MNT_UMOUNT.
    if "\tmnt->mnt.mnt_flags &= ~(MNT_WRITE_HOLD|MNT_MARKED|MNT_INTERNAL|MNT_UMOUNT);" in (
        root / "fs/namespace.c"
    ).read_text().splitlines():
        patch = adapt_hunk(
            patch, "fs/namespace.c", "@@ -1082,6 +1289,11 @@",
            " \tmnt->mnt.mnt_flags &= ~(MNT_WRITE_HOLD|MNT_MARKED|MNT_INTERNAL);\n",
            " \tmnt->mnt.mnt_flags &= ~(MNT_WRITE_HOLD|MNT_MARKED|MNT_INTERNAL|MNT_UMOUNT);\n",
        )

    stat = (root / "fs/stat.c").read_text()
    # Keep the stable STATX_ATTR_VERITY reporting addition.
    if "\t\t\t\t  STATX_ATTR_DAX |\n\t\t\t\t  STATX_ATTR_VERITY);" in stat:
        patch = adapt_hunk(
            patch, "fs/stat.c", "@@ -119,9 +134,51 @@",
            " \t\t\t\t  STATX_ATTR_DAX);\n",
            " \t\t\t\t  STATX_ATTR_DAX |\n \t\t\t\t  STATX_ATTR_VERITY);\n",
        )
        # GNU patch at fuzz=0 needs balanced context; include the function's
        # closing brace rather than dropping any original context.
        patch = adapt_hunk(
            patch, "fs/stat.c", "@@ -119,10 +134,52 @@",
            " \tgeneric_fillattr(mnt_userns, inode, stat);\n \treturn 0;\n",
            " \tgeneric_fillattr(mnt_userns, inode, stat);\n \treturn 0;\n }\n",
        )

    # Keep the stable error exit *before* the SUSFS result-mask handling.
    if "\terror = vfs_getattr(&path, stat, request_mask, flags);\n\tif (error)\n\t\tgoto out_path;" in stat:
        patch = adapt_hunk(
            patch, "fs/stat.c", "@@ -218,12 +282,38 @@",
            " \terror = vfs_getattr(&path, stat, request_mask, flags);\n",
            " \terror = vfs_getattr(&path, stat, request_mask, flags);\n \tif (error)\n \t\tgoto out_path;\n",
        )

    destination.write_text(patch)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("source", type=Path)
    p.add_argument("destination", type=Path)
    args = p.parse_args()
    adapt(args.root, args.source, args.destination)
