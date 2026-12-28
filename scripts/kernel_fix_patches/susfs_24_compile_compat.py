#!/usr/bin/env python3
"""Source-signature compatibility fixes identified in WildKernels SUSFS action.

No-op on already-compatible source; only run for SUSFS v2.4.0.
"""
import argparse
from pathlib import Path
import re

def pre(root):
    path = root / "fs/susfs.c"
    source = path.read_text()
    original = source
    # Preserve helpers for callers regardless of the priority-filter config.
    source = re.sub(
        r"(?m)^(static struct cred\s*\*)\s*(susfs_switch_to_ksu_domain\s*\()",
        r"\1 __maybe_unused \2", source)
    source = re.sub(
        r"(?m)^(static void)\s+(susfs_restore_creds\s*\()",
        r"\1 __maybe_unused \2", source)
    # Fresh16 already has i_user_ns in fs.h; its native idmap path is untouched.
    fs_h = (root / "include/linux/fs.h").read_text()
    if not re.search(r"\bi_user_ns\s*\(", fs_h) and "i_user_ns(" in source:
        source, count = re.subn(r"i_uid_into_mnt\(i_user_ns\(([^()]*)\),",
                                r"i_uid_into_mnt(&init_user_ns,", source)
        if not count or re.search(r"\bi_user_ns\s*\(", source):
            raise SystemExit("Unsupported i_user_ns call shape in SUSFS source")
        print(f"Adapted {count} old-kernel mount idmap call(s)")
    if source != original:
        path.write_text(source)
        print("SUSFS credential/idmap source compatibility applied")

def post(root):
    path = root / "fs/notify/fdinfo.c"
    if not path.is_file():
        return
    source = path.read_text()
    wide = re.search(
        r"static void show_fdinfo\(struct seq_file \*m,\s*struct file \*f,\s*"
        r"void\s*\(\*show\)\(struct seq_file \*m,\s*"
        r"struct fsnotify_mark \*mark,\s*struct file \*file\)", source)
    if not wide:
        return
    old = r"static void fanotify_fdinfo\(struct seq_file \*m,\s*struct fsnotify_mark \*mark\)"
    if not re.search(old, source):
        return
    # If both versions of show_fdinfo are in the file, retain the matching
    # conditional signature so configurations without SUS_MOUNT/KSTAT work.
    narrow = re.search(
        r"static void show_fdinfo\(struct seq_file \*m,\s*struct file \*f,\s*"
        r"void\s*\(\*show\)\(struct seq_file \*m,\s*struct fsnotify_mark \*mark\)", source)
    sig = "static void fanotify_fdinfo(struct seq_file *m, struct fsnotify_mark *mark,\n\t\t\t     struct file *file)"
    if narrow:
        sig = ("#if defined(CONFIG_KSU_SUSFS_SUS_MOUNT) || defined(CONFIG_KSU_SUSFS_SUS_KSTAT)\n"
               + sig + "\n#else\nstatic void fanotify_fdinfo(struct seq_file *m, struct fsnotify_mark *mark)\n#endif")
    if sig in source:
        return
    source, n = re.subn(old, lambda m: sig, source, count=1)
    if n != 1:
        raise SystemExit("Unexpected fanotify_fdinfo signature")
    path.write_text(source)
    print("SUSFS fanotify callback signature matched to show_fdinfo")

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=["pre", "post"])
    p.add_argument("root", type=Path)
    args = p.parse_args()
    (pre if args.stage == "pre" else post)(args.root)
