#!/usr/bin/env python3
"""Stage real Kbuild metadata for depmod without changing Android modules.load."""
import argparse
from pathlib import Path
import shutil


def stage(root, builtins, order_files):
    root = Path(root)
    builtins = Path(builtins)
    for name in ("modules.builtin", "modules.builtin.modinfo"):
        src = builtins / name
        if not src.is_file():
            raise FileNotFoundError(f"Missing boot kernel metadata: {src}")
        shutil.copyfile(src, root / name)

    paths = sorted(p.relative_to(root).as_posix() for p in root.rglob("*.ko")
                   if p.is_file())
    available = set(paths)
    by_name = {}
    for p in paths:
        by_name.setdefault(Path(p).name, []).append(p)

    seen = set()
    ordered = []
    for order in order_files:
        order = Path(order)
        if not order.is_file():
            raise FileNotFoundError(f"Missing Kbuild module order: {order}")
        for line in order.read_text().splitlines():
            name = line.strip()
            if not name:
                continue
            if name in available:
                candidates = [name]
            else:
                candidates = by_name.get(Path(name).name, [])
                if len(candidates) > 1:
                    # Never guess which of two same-name modules to prioritize.
                    raise ValueError(f"Ambiguous staged module: {name}: {candidates}")
            for p in candidates:
                if p not in seen:
                    ordered.append(p)
                    seen.add(p)
    # Prebuilt modules may have no Kbuild order. Include actual staged paths,
    # after known build order, deterministically; this is not modules.load.
    remaining = [p for p in paths if p not in seen]
    ordered.extend(remaining)
    (root / "modules.order").write_text("".join(p + "\n" for p in ordered))
    print(f"depmod metadata: {len(ordered)} staged modules, "
          f"{len(remaining)} not listed in supplied build order")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--builtins", required=True, type=Path)
    parser.add_argument("--order", required=True, action="append", type=Path)
    args = parser.parse_args()
    stage(args.root, args.builtins, args.order)


if __name__ == "__main__":
    main()
