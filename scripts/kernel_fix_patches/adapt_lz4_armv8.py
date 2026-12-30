#!/usr/bin/env python3
"""Rebase only the known kernel_kit LZ4 patch on the cached F2FS layout API."""
import argparse
import hashlib
from pathlib import Path

PATCH_SHA256 = "598b063b8efd9e0ed4574052ae30e5e469ad938f5ec12cc431317a9e2cbc6962"


def adapt(root, source, destination):
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != PATCH_SHA256:
        # Other revisions must pass the normal strict patch dry-run as-is.
        destination.write_bytes(data)
        print("Unrecognized LZ4 acceleration patch; using unmodified patch")
        return
    patch = data.decode()
    old = " \tif (f2fs_compress_layout(dic->inode) == COMPRESS_FIXED_INPUT) {\n"
    new = " \tif (dic->compress_layout == COMPRESS_FIXED_INPUT) {\n"
    fallback = (
        "+#else\n"
        " \t\tret = LZ4_decompress_safe(dic->cbuf->cdata, dic->rbuf,\n"
        "-\t\t\t\t\t\tdic->clen, dic->rlen);\n"
        "+\t\t\t\t\t\tdic->clen, dic->rlen, false);\n"
        "+#endif\n"
    )
    if patch.count(old) != 1 or patch.count(fallback) != 1:
        raise ValueError("Unexpected known patch layout")
    if new[1:] in (root / "fs/f2fs/compress.c").read_text():
        patch = patch.replace(old, new, 1)
        print("Retained cached F2FS compress_layout in ARMv8 LZ4 patch")
    # The generic LZ4 API takes four arguments, including on non-NEON builds.
    patch = patch.replace(fallback, fallback.replace(
        "+\t\t\t\t\t\tdic->clen, dic->rlen, false);",
        "+\t\t\t\t\t\tdic->clen, dic->rlen);"), 1)
    destination.write_text(patch)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("source", type=Path)
    p.add_argument("destination", type=Path)
    args = p.parse_args()
    adapt(args.root, args.source, args.destination)
