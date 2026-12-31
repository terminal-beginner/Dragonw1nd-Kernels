#!/usr/bin/env python3
"""Strict known CRC/vermagic check for compile-only module artifacts."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess
import sys


def collect_symvers(paths):
    symbols = defaultdict(set)
    for p in paths:
        for line in p.read_text(errors="strict").splitlines():
            fields = line.split()
            if len(fields) >= 3 and re.fullmatch(r"0x[0-9a-fA-F]{8}", fields[0]):
                symbols[fields[1]].add(int(fields[0], 16))
    return symbols


def audit(modules, symbols, releases, command=subprocess.check_output):
    failures, count, checked = [], 0, 0
    for p in modules:
        count += 1
        try:
            magic = command(["modinfo", "-F", "vermagic", str(p)], text=True).split()
            imports = command(["modprobe", "--show-modversions", str(p)], text=True).splitlines()
        except (OSError, subprocess.CalledProcessError) as exc:
            failures.append(f"{p.name}: unable to inspect module: {exc}")
            continue
        if not magic or magic[0] not in releases or "modversions" not in magic:
            failures.append(f"{p.name}: unexpected vermagic: {' '.join(magic)}")
        if not imports:
            failures.append(f"{p.name}: no version CRCs")
        for line in imports:
            cols = line.split()
            if len(cols) != 2 or not re.fullmatch(r"0x[0-9a-fA-F]{8,16}", cols[0]):
                failures.append(f"{p.name}: malformed version row: {line}")
                continue
            checked += 1
            crc, name = int(cols[0], 16), cols[1]
            if not 0 < crc <= 0xFFFFFFFF or symbols.get(name) != {crc}:
                failures.append(f"{p.name}: missing, ambiguous or mismatched CRC: {name} {cols[0]}")
    if not count:
        failures.append("No modules built")
    return {"modules": count, "crc_checks": checked, "findings": failures,
            "scope": "compile-only; not partition dependency, full KMI or boot certification"}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--staging", type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    args = p.parse_args()
    try:
        releases = {(args.out / tree / "include/config/kernel.release").read_text().strip()
                    for tree in ("gki-kernel", "msm-kernel")}
        tables = [p for p in args.out.rglob("Module.symvers")
                  if not p.is_relative_to(args.out / "aston-external-cache")]
        tables += list((args.out.parent / "vendor").rglob("Module.symvers"))
        if not all(releases) or not tables:
            raise ValueError("Missing release or symbol tables")
        report = audit(sorted(args.staging.rglob("*.ko")), collect_symvers(tables), releases)
        args.report.write_text(json.dumps(report, indent=2) + "\n")
        print(f"Modules={report['modules']}; CRC checks={report['crc_checks']}; findings={len(report['findings'])}")
        for item in report["findings"]:
            print(f"::error::{item}")
        return int(bool(report["findings"]))
    except (OSError, ValueError) as exc:
        print(f"::error::Partial module audit: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
