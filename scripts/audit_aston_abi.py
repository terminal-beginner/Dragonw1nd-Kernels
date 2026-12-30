#!/usr/bin/env python3
"""Snapshot exported-symbol CRCs and selected kernel layouts; optional baseline diff.

A report is evidence, not a complete KMI or binary vendor module certification.
Missing inputs/tooling are reported explicitly rather than treated as success.
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess

TYPES = ("task_struct", "mm_struct", "page", "mem_cgroup", "list_lru",
         "list_lru_node", "inode", "request", "request_queue", "sock",
         "tcp_sock", "net_device", "cpufreq_policy", "device", "ufs_hba")


def symvers(path):
    result = {}
    if not path.is_file():
        return None
    for line in path.read_text(errors="replace").splitlines():
        fields = line.split()
        if len(fields) >= 3 and re.fullmatch(r"0x[0-9a-fA-F]{8}", fields[0]):
            crc, name, module = fields[:3]
            result.setdefault(name, set()).add((crc.lower(), module))
    return {name: [list(item) for item in sorted(entries)]
            for name, entries in sorted(result.items())}


def layouts(vmlinux, tool):
    if not vmlinux.is_file() or not tool:
        reason = "vmlinux missing" if not vmlinux.is_file() else "pahole unavailable"
        return {name: {"status": reason} for name in TYPES}
    result = {}
    for name in TYPES:
        try:
            run = subprocess.run([tool, "-C", name, str(vmlinux)], capture_output=True,
                                 text=True, timeout=60, check=False)
            output = run.stdout.strip()
            if run.returncode or not re.search(r"\bstruct\s+" + re.escape(name) + r"\s*\{", output):
                result[name] = {"status": "layout unavailable"}
            else:
                result[name] = {"status": "available", "layout": output}
        except (OSError, subprocess.TimeoutExpired):
            result[name] = {"status": "layout extraction failed"}
    return result


def snapshot(out):
    tool = shutil.which("pahole")
    return {"schema": 1,
            "symbol_tables": {name: symvers(out / name / "Module.symvers")
                              for name in ("gki-kernel", "msm-kernel")},
            "layouts": layouts(out / "gki-kernel/vmlinux", tool)}


def compare(old, new):
    result = {"symbol_tables": {}, "layouts": {}}
    for name, current in new["symbol_tables"].items():
        previous = old.get("symbol_tables", {}).get(name)
        if current is None or previous is None:
            result["symbol_tables"][name] = {"status": "input unavailable"}
            continue
        common = previous.keys() & current.keys()
        changed = []
        unverified = []
        for symbol in sorted(common):
            def crcs(entries):
                return {crc for crc, _ in entries if crc != "0x00000000"}
            before, after = crcs(previous[symbol]), crcs(current[symbol])
            if len(before) != 1 or len(after) != 1:
                unverified.append(symbol)
            elif before != after:
                changed.append(symbol)
        result["symbol_tables"][name] = {
            "status": "compared", "removed": sorted(previous.keys() - current.keys()),
            "added": sorted(current.keys() - previous.keys()),
            "changed_crc": changed, "unverified_crc": unverified}
    for name, current in new["layouts"].items():
        previous = old.get("layouts", {}).get(name, {})
        if previous.get("status") != "available" or current.get("status") != "available":
            status = "not comparable"
        elif current["layout"] == previous["layout"]:
            status = "same reported layout"
        else:
            status = "reported layout differs"
        result["layouts"][name] = status
    return result


def validate_baseline_config(path, kernel_version):
    if not path.is_file() or not re.fullmatch(r"\d+\.\d+\.\d+", kernel_version or ""):
        return False
    header = path.read_text(errors="replace").splitlines()[:8]
    return f"# Linux/arm64 {kernel_version} Kernel Configuration" in header


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out-dir", type=Path)
    p.add_argument("--report", type=Path)
    p.add_argument("--baseline", type=Path)
    p.add_argument("--validate-baseline-config", type=Path)
    p.add_argument("--kernel-version")
    args = p.parse_args()
    if args.validate_baseline_config:
        if not validate_baseline_config(args.validate_baseline_config, args.kernel_version):
            p.error("baseline configuration is not the requested ARM64 kernel version")
        print(f"Baseline configuration verified: ARM64 {args.kernel_version}")
        return
    if not args.out_dir or not args.report:
        p.error("--out-dir and --report are required for inventory")
    report = snapshot(args.out_dir)
    if args.baseline:
        old = json.loads(args.baseline.read_text())
        if old.get("schema") != report["schema"]:
            p.error("baseline schema mismatch")
        report["comparison"] = compare(old, report)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(f"ABI inventory: {args.report} (report only; not KMI certification)")
    for name, table in report["symbol_tables"].items():
        print(f"{name}: {len(table) if table is not None else 'unavailable'} exported symbols")
    print("Layouts:", sum(x["status"] == "available" for x in report["layouts"].values()),
          "/", len(TYPES), "available")
    if "comparison" in report:
        print("Baseline comparison:")
        for name, result in report["comparison"]["symbol_tables"].items():
            if result["status"] == "compared":
                print(f"  {name}: removed={len(result['removed'])}, added={len(result['added'])}, "
                      f"changed_crc={len(result['changed_crc'])}, unverified_crc={len(result['unverified_crc'])}")
            else:
                print(f"  {name}: {result['status']}")
        for name, status in report["comparison"]["layouts"].items():
            print(f"  {name}: {status}")


if __name__ == "__main__":
    main()
