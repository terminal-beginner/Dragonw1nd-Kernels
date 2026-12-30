#!/usr/bin/env python3
"""Read-only audit of staged Android boot/system/vendor kernel modules.

This is a packaging and known-symbol CRC check, not a full Android KMI
comparison or proof that a device will boot. Run after all staging steps.
"""
import argparse
from collections import defaultdict
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import subprocess
import sys

MODULE_SUFFIX = re.compile(r"\.ko(?:\.(?:xz|gz|zst))?$")


def name(value):
    return MODULE_SUFFIX.sub("", Path(value.strip()).name).replace("-", "_")


def lines(path):
    return [part for raw in path.read_text(errors="replace").splitlines()
            if (part := raw.split("#", 1)[0].strip())]


def command(*args):
    proc = subprocess.run(args, capture_output=True, text=True, check=True)
    return proc.stdout


def parse_modinfo(output):
    """Parse kmod's NUL-delimited key=value records and legacy key: value.

    With -0, upstream kmod uses '=' instead of the normal ':' separator.
    Split only at the first separator after the field name; metadata values
    (aliases, descriptions and module parameters) can contain either one.
    Some implementations still return colon-delimited or newline records.
    """
    fields = {}
    records = output.split("\0") if "\0" in output else output.splitlines()
    for record in records:
        match = re.fullmatch(r"\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*[:=]\s*(.*)",
                             record, flags=re.DOTALL)
        if match:
            key, value = match.groups()
            fields[key] = value.strip()
    return fields


@dataclass
class Mod:
    path: Path
    part: str
    vermagic: str
    depends: tuple
    digest: str


class Audit:
    def __init__(self, out, dist):
        self.out, self.dist = out, dist
        self.parts = {
            "vendor_boot": out / "vendor_boot_staging/ramdisk/lib/modules",
            "system_dlkm": out / "system_dlkm_staging/lib/modules",
            "vendor_dlkm": out / "vendor_dlkm_staging/lib/modules",
        }
        # Keep a single canonical inventory for counts/CRCs. A separate
        # filename index resolves staged modules renamed after compilation.
        self.modules = defaultdict(lambda: defaultdict(list))
        self.module_filenames = defaultdict(lambda: defaultdict(list))
        self.builtins = set()
        self.symvers = defaultdict(set)
        self.symbol_providers = defaultdict(set)
        self.unknown_imports = defaultdict(set)
        self.issues = []
        self.notes = []
        self.crc_checked = 0
        self.crc_unknown = 0
        self.crc_mismatch = 0
        self.crc_conflict = 0
        self.metadata_parsed = 0
        self.metadata_unavailable = 0
        self.missing_vermagic = 0

    def warn(self, msg):
        if msg not in self.issues:
            self.issues.append(msg)

    def collect(self):
        for part, root in self.parts.items():
            if not root.is_dir():
                self.warn(f"Missing staging root: {part}: {root}")
                continue
            for p in sorted(root.rglob("*")):
                if not p.is_file() or not MODULE_SUFFIX.search(p.name):
                    continue
                try:
                    fields = parse_modinfo(command("modinfo", "-0", str(p)))
                    n = name(fields.get("name") or p.name)
                    if not fields.keys() & {"filename", "name", "license", "description",
                                            "depends", "vermagic", "srcversion"}:
                        self.metadata_unavailable += 1
                        self.warn(f"{part}/{p.name}: modinfo metadata unavailable or unrecognized")
                    else:
                        self.metadata_parsed += 1
                        if not fields.get("vermagic"):
                            self.missing_vermagic += 1
                            self.warn(f"{part}/{p.name}: missing vermagic")
                        if "depends" not in fields:
                            self.warn(f"{part}/{p.name}: dependency metadata unavailable")
                    deps = tuple(name(d) for d in fields.get("depends", "").split(",") if d.strip())
                    digest = hashlib.sha256(p.read_bytes()).hexdigest()
                    mod = Mod(p, part, fields.get("vermagic", ""), deps, digest)
                    self.modules[part][n].append(mod)
                    self.module_filenames[part][name(p.name)].append(mod)
                except (OSError, subprocess.CalledProcessError) as exc:
                    self.metadata_unavailable += 1
                    self.warn(f"Cannot inspect {part}/{p.name}: {exc}")

        builtin_paths = set()
        for root in [*self.parts.values(), self.out / "gki-kernel/modules_staging",
                     self.out / "msm-kernel/modules_staging"]:
            builtin_paths.update(root.rglob("modules.builtin"))
        for p in builtin_paths:
            self.builtins.update(name(l) for l in lines(p))

        # GKI and vendor symbol tables may legitimately list different
        # providers. Treat multiple CRCs as ambiguous, never silently pass.
        for p in [self.dist / "Module.symvers", self.out / "gki-kernel/Module.symvers",
                  self.out / "msm-kernel/Module.symvers"]:
            if p.is_file():
                for l in lines(p):
                    cols = l.split()
                    if len(cols) >= 2 and re.fullmatch(r"0x[0-9a-fA-F]+", cols[0]):
                        self.symvers[cols[1]].add(int(cols[0], 16))
                        if len(cols) >= 3:
                            # Module.symvers names a kernel image or the module
                            # exporting the symbol, usually without .ko.
                            self.symbol_providers[cols[1]].add(name(cols[2]))
        if not self.symvers:
            self.warn("No Module.symvers found; symbol CRC audit unavailable")

    def available(self, n, allowed, prefer_filename=False):
        # modules.load normally names the staged file; modinfo depends and
        # Module.symvers usually name the internal module. For example,
        # qcacld is compiled as kiwi_v2.ko and staged as qca_cld3_kiwi_v2.ko.
        matches = []
        seen = set()
        for part in allowed:
            internal = self.modules[part].get(n, [])
            filenames = self.module_filenames[part].get(n, [])
            candidates = filenames + internal if prefer_filename else internal + filenames
            for mod in candidates:
                if mod.path not in seen:
                    seen.add(mod.path)
                    matches.append(mod)
        return matches

    def inspect_load(self, p, part, allowed):
        seen = set()
        # Prefer the requesting partition, then the existing boot order.
        # Report differing copies separately; a duplicate is not a proof of ABI failure.
        priority = [part, *[x for x in allowed if x != part]]

        def visit(n, chain, active, prefer_filename=False):
            if n in self.builtins:
                return
            mods = self.available(n, priority, prefer_filename=prefer_filename)
            if not mods:
                self.warn(f"{p.name} ({part}): unavailable dependency {' -> '.join(chain + [n])}")
                return
            m = mods[0]
            # Count and detect cycles by file identity, not by alias spelling.
            if m.path in active:
                self.warn(f"{p.name} ({part}): dependency cycle {' -> '.join(chain + [n])}")
                return
            if m.path in seen:
                return
            seen.add(m.path)
            for dep in m.depends:
                visit(dep, chain + [n], active | {m.path})

        roots = [name(l) for l in lines(p)]
        for n in roots:
            visit(n, [], set(), prefer_filename=True)
        self.notes.append(f"{part}/{p.name}: {len(roots)} listed, {len(seen)} load/dependency modules")

    def audit_loads(self):
        # Early boot/recovery must be self-contained except for built-in
        # modules. System DLKM cannot depend on vendor DLKM; vendor DLKM can
        # depend on both. Warn rather than changing any load order automatically.
        allowed = {
            "vendor_boot": ["vendor_boot"],
            "system_dlkm": ["system_dlkm", "vendor_boot"],
            "vendor_dlkm": ["vendor_dlkm", "vendor_boot", "system_dlkm"],
        }
        for part, root in self.parts.items():
            loads = sorted(root.rglob("modules.load"))
            if part == "vendor_boot":
                loads += sorted(root.rglob("modules.load.recovery"))
            if not loads:
                self.warn(f"{part}: no modules.load found")
            for p in loads:
                self.inspect_load(p, part, allowed[part])

    def audit_versions(self):
        copies = defaultdict(list)
        for mods in self.modules.values():
            for n, entries in mods.items():
                copies[n].extend(entries)
        magic = defaultdict(int)
        import_cache = {}
        checked_digests = set()
        allowed = {
            "vendor_boot": ["vendor_boot"],
            "system_dlkm": ["system_dlkm", "vendor_boot"],
            "vendor_dlkm": ["vendor_dlkm", "vendor_boot", "system_dlkm"],
        }
        for n, mods in sorted(copies.items()):
            if len({m.digest for m in mods}) > 1:
                self.warn(f"Different copies of {n}: " +
                          ", ".join(f"{m.part} ({m.vermagic})" for m in mods))
            for m in mods:
                magic[m.vermagic or "<missing or unverified>"] += 1
                if m.digest not in import_cache:
                    try:
                        import_cache[m.digest] = command(
                            "modprobe", "--show-modversions", str(m.path))
                    except (OSError, subprocess.CalledProcessError) as exc:
                        self.warn(f"Cannot read version CRCs for {m.part}/{m.path.name}: {exc}")
                        import_cache[m.digest] = ""
                imports = import_cache[m.digest]
                first_copy = m.digest not in checked_digests
                checked_digests.add(m.digest)
                for row in imports.splitlines():
                    cols = row.split()
                    if len(cols) != 2 or not re.fullmatch(r"0x[0-9a-fA-F]+", cols[0]):
                        continue
                    crc, sym = int(cols[0], 16), cols[1]
                    expected = self.symvers.get(sym)
                    if not expected:
                        if first_copy:
                            self.crc_unknown += 1
                        self.unknown_imports[sym].add(f"{m.part}/{m.path.name}")
                        continue
                    if first_copy:
                        self.crc_checked += 1
                        if crc not in expected:
                            self.crc_mismatch += 1
                            self.warn(f"CRC mismatch {m.part}/{m.path.name}: {sym} "
                                      f"0x{crc:08x}, built {', '.join(f'0x{x:08x}' for x in sorted(expected))}")
                        elif len(expected) > 1:
                            self.crc_conflict += 1
                            self.warn(f"Ambiguous CRC providers for {sym}: " +
                                      ", ".join(f"0x{x:08x}" for x in sorted(expected)))
                    providers = self.symbol_providers.get(sym, set())
                    # A symbol exported by a built-in module belongs to
                    # vmlinux. Otherwise at least one known provider should
                    # be staged in a partition available to the importer.
                    if providers and not any(
                        provider == "vmlinux" or provider in self.builtins
                        or self.available(provider, allowed[m.part])
                        for provider in providers
                    ):
                        self.warn(f"Known symbol provider unavailable to {m.part}/{m.path.name}: "
                                  f"{sym} ({', '.join(sorted(providers))})")

        self.notes.append(f"Module metadata: parsed={self.metadata_parsed}, "
                          f"unavailable={self.metadata_unavailable}, "
                          f"missing vermagic in parsed metadata={self.missing_vermagic}")
        self.notes.append("Vermagic inventory (a release-string difference is not by itself an ABI error):")
        for key, count in sorted(magic.items()):
            self.notes.append(f"  {count}: {key}")
        self.notes.append(f"Known CRC comparisons={self.crc_checked}, mismatches={self.crc_mismatch}, "
                          f"ambiguous={self.crc_conflict}, imports absent from these symvers={self.crc_unknown}")
        if self.unknown_imports:
            self.notes.append("Imports missing from supplied Module.symvers (not proof of unresolved load):")
            for sym, importers in sorted(self.unknown_imports.items()):
                self.notes.append(f"  {sym}: {', '.join(sorted(importers))}")
        self.notes.append("No full ABI type-layout comparison or device boot/recovery test performed.")

    def run(self):
        self.collect()
        self.audit_loads()
        self.audit_versions()
        return "\n".join(["DLKM MODULE AUDIT", *self.notes, f"Findings: {len(self.issues)}",
                          *self.issues]) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--dist-dir", required=True, type=Path)
    parser.add_argument("--strict", action="store_true",
                        help="Fail on findings; default is report-only for existing device baselines")
    args = parser.parse_args()
    audit = Audit(args.out_dir, args.dist_dir)
    report = audit.run()
    args.dist_dir.mkdir(parents=True, exist_ok=True)
    (args.dist_dir / "dlkm-module-audit.txt").write_text(report)
    print(report, end="")
    if audit.issues:
        print(f"::warning::DLKM audit recorded {len(audit.issues)} findings; review dlkm-module-audit.txt")
    return int(args.strict and bool(audit.issues))


if __name__ == "__main__":
    sys.exit(main())
