#!/usr/bin/env python3
"""Provenance for Aston mixed-tree compile-only builds (never a flash certificate)."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

SCHEMA = 2
GKI_FILES = ("vmlinux", "vmlinux.symvers", "Module.symvers", "System.map",
             "modules.builtin", "modules.builtin.modinfo",
             "arch/arm64/boot/Image", "arch/arm64/boot/Image.gz",
             "arch/arm64/boot/Image.lz4", ".config", "include/config/kernel.release")
MSM_FILES = ("Module.symvers", ".config", "include/config/kernel.release")


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(root, workspace=None):
    """Hash actual source bytes rather than mtimes or only Git HEAD.
    Follow source symlinks (including KernelSU), excluding Git metadata.
    """
    result = {}
    def visit(path, rel, ancestors):
        if path.is_symlink():
            result[rel + "@link"] = os.readlink(path)
            if not path.exists():
                return
            if workspace is not None and not path.resolve().is_relative_to(workspace):
                raise ValueError(f"Source symlink escapes workspace: {path}")
        if path.is_dir():
            resolved = path.resolve()
            if resolved in ancestors:
                return
            for child in sorted(path.iterdir(), key=lambda p: p.name):
                if child.name in (".git", ".repo"):
                    continue
                visit(child, f"{rel}/{child.name}" if rel else child.name,
                      ancestors | {resolved})
        elif path.is_file():
            result[rel] = sha(path)
        else:
            raise ValueError(f"Unexpected file type: {path}")
    if root.exists():
        visit(root, "", set())
    return result


def compact(mapping):
    return hashlib.sha256(json.dumps(mapping, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def required_hashes(out, tree, names):
    root = out / tree
    result = {}
    for name in names:
        p = root / name
        if not p.is_file() or not p.stat().st_size:
            # built-in metadata may be legitimately empty, but required ABI inputs may not.
            if name in ("modules.builtin", "modules.builtin.modinfo") and p.is_file():
                pass
            else:
                raise ValueError(f"Missing full-build input: {p}")
        result[name] = sha(p)
    for name in ("include/generated", "include/config", "arch/arm64/include/generated"):
        p = root / name
        if not p.is_dir():
            raise ValueError(f"Missing generated headers: {p}")
        result[name] = compact(inventory(p))
    return result


def external_symvers(out):
    result = {}
    for base in (out, out.parent / "vendor"):
        if not base.is_dir():
            continue
        if base == out.parent / "vendor" and not generated_dir_safe(base):
            raise ValueError("External output path contains a source checkout")
        for path in sorted(base.rglob("Module.symvers")):
            if (path.is_file() and path.parent not in (out / "gki-kernel", out / "msm-kernel")
                    and not path.is_relative_to(out / "aston-external-cache")):
                result[str(path.relative_to(out.parent))] = sha(path)
    return result


def canonical_symvers(path):
    return compact(sorted(line.split() for line in path.read_text().splitlines() if line.strip()))


def kernel_dependency_hashes(out, tree):
    root = out / tree
    result = {name: sha(root / name) for name in (".config", "include/config/kernel.release")}
    result["Module.symvers"] = canonical_symvers(root / "Module.symvers")
    for name in ("include/generated", "include/config", "arch/arm64/include/generated"):
        files = inventory(root / name)
        # compile.h is build identity metadata; Kbuild still checks its actual
        # mtime/dependencies if a module references it. Do not force a global
        # external rebuild just because the build timestamp changed.
        if name == "include/generated":
            files.pop("compile.h", None)
        result[name] = compact(files)
    return result


def external_exports(out):
    return {name: canonical_symvers(out.parent / name) for name in external_symvers(out)}


def generated_vendor_dir(out):
    return out.parent / "vendor"


def snapshot_dir(out):
    return out / "aston-external-cache/vendor"


def generated_dir_safe(path):
    return not path.is_symlink() and not any(path.rglob(".git"))


def restore_external(out):
    """External M=../../vendor objects land outside OUT_DIR on Aston."""
    src, dest = snapshot_dir(out), generated_vendor_dir(out)
    if not src.is_dir() or not generated_dir_safe(src):
        raise ValueError("No safe cached external objects; run Full Build")
    if dest.exists():
        if dest.is_symlink() or not dest.is_dir() or any(dest.iterdir()):
            raise ValueError("External output path is not empty; refusing to overwrite")
        dest.rmdir()
    subprocess.run(["cp", "-a", "--reflink=auto", str(src), str(dest)], check=True)


def save_external(out):
    src, dest = generated_vendor_dir(out), snapshot_dir(out)
    if not src.is_dir() or not generated_dir_safe(src):
        raise ValueError("Generated vendor outputs missing or appear to be source checkout")
    if dest.parent.exists():
        if dest.parent.is_symlink():
            raise ValueError("Unsafe external snapshot directory")
        shutil.rmtree(dest.parent)
    dest.parent.mkdir()
    subprocess.run(["cp", "-a", "--reflink=auto", str(src), str(dest)], check=True)


def implementation_only(files):
    """Preserve path set, symlinks, headers, build scripts and all other inputs."""
    return {name: ("implementation" if name.endswith((".c", ".S", ".dts", ".dtsi")) else value)
            for name, value in files.items()}


def source_state(root, tree):
    workspace = root.parent.parent.resolve()
    files = inventory(root / tree, workspace)
    result = {"tree": compact(files)}
    interface = {"tree": compact(implementation_only(files))}
    if tree == "common":
        for key in ("ksun_dir", "susfs_dir"):
            if os.environ.get(key):
                result[key] = compact(inventory(Path(os.environ[key]), workspace))
                interface[key] = result[key]
    return compact(result), compact(interface)


def source_digest(root, tree):
    return source_state(root, tree)[0]


def sources(root, include_vendor=True):
    workspace = root.parent.parent.resolve()
    common, common_interface = source_state(root, "common")
    msm, msm_interface = source_state(root, "msm-kernel") if include_vendor else ("", "")
    if not (root / "common/Makefile").is_file() or not (root / "msm-kernel/Makefile").is_file():
        raise ValueError("Mixed-tree common/MSM source unavailable")
    return {"gki": common, "gki_interface": common_interface,
            "msm": msm, "msm_interface": msm_interface,
            "oplus": compact(inventory(root / "oplus", workspace)) if include_vendor else "",
            "shared": compact({name: inventory(root / name, workspace)
                               for name in ("build", "qcom", "tools", "WORKSPACE")}) if include_vendor else "",
            "vendor": inventory(root.parent / "vendor", workspace) if include_vendor else {}}


def external_reuse_eligible(before, current):
    if before["schema"] != SCHEMA or current["schema"] != SCHEMA:
        raise ValueError("Old cache schema; refresh full build state")
    if before["settings"] != current["settings"]:
        raise ValueError("Build settings changed")
    old, new = before["sources"], current["sources"]
    for key in ("gki_interface", "msm_interface", "oplus", "shared"):
        if old[key] != new[key]:
            raise ValueError(f"Shared source/header/build input changed: {key}")
    if implementation_only(old["vendor"]) != implementation_only(new["vendor"]):
        raise ValueError("Vendor header, build file, source path set or symlink changed")
    return sorted(name for name, value in new["vendor"].items() if old["vendor"][name] != value)


def generated_objects(out):
    """Record object mtimes for observability only, not ABI certification."""
    result = {}
    for base in (generated_vendor_dir(out), out / "vendor", out / "oplus"):
        if not base.is_dir():
            continue
        if not generated_dir_safe(base):
            raise ValueError(f"Unsafe generated output: {base}")
        for path in base.rglob("*.o"):
            if path.is_file() and not path.is_symlink():
                stat = path.stat()
                result[str(path.relative_to(out.parent))] = [stat.st_mtime_ns, stat.st_size]
    return result


def external_output_hashes(out):
    """Attest generated module, object and Kbuild command bytes before reuse."""
    result = {}
    for base in (generated_vendor_dir(out), out / "vendor", out / "oplus"):
        if not base.is_dir():
            continue
        if not generated_dir_safe(base):
            raise ValueError(f"Unsafe generated output: {base}")
        for path in sorted(base.rglob("*")):
            if path.is_symlink():
                result[str(path.relative_to(out.parent)) + "@link"] = os.readlink(path)
            elif path.is_file() and (path.suffix in (".ko", ".o", ".cmd", ".dtb", ".dtbo")
                                    or path.name in ("Module.symvers", "modules.order")):
                result[str(path.relative_to(out.parent))] = sha(path)
    if not any(name.endswith(".ko") for name in result):
        raise ValueError("No generated external modules to cache")
    return result


def discard_external(out):
    """Only remove known generated paths; never touch the vendor source checkout."""
    roots = (generated_vendor_dir(out), out / "vendor", out / "oplus")
    for base in roots:
        if base.is_symlink() or (base.exists() and
                                 (not base.is_dir() or not generated_dir_safe(base))):
            raise ValueError(f"Unsafe external output cleanup: {base}")
    for base in roots:
        if base.exists():
            shutil.rmtree(base)
    # Other external symbol tables must be regenerated by the ordered build.
    for name in external_symvers(out):
        (out.parent / name).unlink()


def invalidate_dtbs(out):
    """Modules-only did not build DTBs; never advance their source baseline
    while retaining stale products when any source input has changed."""
    roots = (out / "msm-kernel", generated_vendor_dir(out), out / "vendor", out / "oplus")
    for base in roots:
        if base.is_symlink() or (base.exists() and not generated_dir_safe(base)):
            raise ValueError(f"Unsafe DTB output path: {base}")
    for base in roots:
        if base.is_dir():
            for path in base.rglob("*"):
                if path.suffix in (".dtb", ".dtbo") and (path.is_file() or path.is_symlink()):
                    path.unlink()
    staging = out / "msm-kernel/dtb_staging"
    if staging.is_symlink():
        raise ValueError("Unsafe DTB staging")
    if staging.is_dir():
        shutil.rmtree(staging)


def refresh_changed_vendor(root, out, changes):
    """Kbuild sees actual changed implementation bytes even if mtimes were flattened."""
    latest = max((value[0] for value in generated_objects(out).values()), default=0)
    now = time.time_ns()
    if latest >= now:
        raise ValueError("Cached object time is in the future; rebuild external outputs")
    vendor = (root.parent / "vendor").resolve()
    for name in changes:
        path = vendor / name
        if not path.is_file() or not path.resolve().is_relative_to(root.parent.parent.resolve()):
            raise ValueError(f"Unexpected changed source path: {name}")
        os.utime(path, ns=(now, now))


def outside_target(files, target):
    # target is canonical relative to vendor, not a shell pattern.
    return {name: value for name, value in files.items()
            if name != target and not name.startswith(target + "/")
            and name != target + "@link"}


def verify_sources(before, current, mode, target=""):
    if before["settings"] != current["settings"] or before["sources"]["gki"] != current["sources"]["gki"]:
        raise ValueError("GKI sources/settings differ; run Full Build first")
    if mode == "selected":
        old, new = before["sources"], current["sources"]
        if old["msm"] != new["msm"] or old["oplus"] != new["oplus"] or old.get("shared") != new.get("shared"):
            raise ValueError("MSM or Oplus shared sources changed; run Full Build first")
        if outside_target(old["vendor"], target) != outside_target(new["vendor"], target):
            raise ValueError("Vendor dependencies outside selected directory changed; run Modules Only or Full Build")


def verify_files(before, out, mode):
    if before["gki_files"] != required_hashes(out, "gki-kernel", GKI_FILES):
        raise ValueError("Cached GKI files/config/headers differ; run Full Build first")
    if mode == "selected":
        if before["msm_files"] != required_hashes(out, "msm-kernel", MSM_FILES):
            raise ValueError("Cached MSM files/config/headers differ; run Full Build first")
        if before["external_symvers"] != external_symvers(out):
            raise ValueError("Cached external symbol tables differ; run Full Build first")
        if before["external_outputs"] != external_output_hashes(out):
            raise ValueError("Cached external objects differ; run Full Build first")


def setting_digest(args):
    kit = os.environ.get("KERNEL_KIT")
    fields = {"variant": args.variant, "flags": args.flags,
              "kernel_kit_revision": subprocess.check_output(["git", "-C", kit, "rev-parse", "HEAD"], text=True).strip() if kit else None,
              "afdo_sha256": args.afdo_sha256,
              "kcflags": os.environ.get("KCFLAGS", ""),
              "build_config": sha(args.build_config) if args.build_config.is_file() else None,
              "compiler": sha(Path(subprocess.check_output(["which", "clang"], text=True).strip()).resolve()),
              "toolchain_version": subprocess.check_output(["clang", "--version"], text=True),
              "build_script": sha(Path(os.environ["GITHUB_WORKSPACE"]) / ".github/build/action.yml") if os.environ.get("GITHUB_WORKSPACE") else None,
              "build_shell": sha(Path(os.environ["GITHUB_WORKSPACE"]) / "scripts/build_kernel_scope.sh") if os.environ.get("GITHUB_WORKSPACE") else None,
              "state_tool": sha(Path(__file__).resolve())}
    return compact(fields)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("capture", "verify", "seal", "check-files", "check-msm-config", "check-exports", "clear-external-symvers", "record-gki-config", "record-msm-config", "check-selected-table", "restore-full-external", "check-full-external", "discard-external", "external-stats", "check-incremental-exports", "check-unchanged-external"))
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--state", type=Path, required=True)
    p.add_argument("--capture", type=Path, required=True)
    p.add_argument("--build-config", type=Path, required=True)
    p.add_argument("--variant", default="")
    p.add_argument("--flags", default="")
    p.add_argument("--afdo-sha256", default="")
    p.add_argument("--mode", choices=("full", "modules", "selected", "dtb"), default="full")
    p.add_argument("--target", default="")
    p.add_argument("--selected-table", type=Path)
    p.add_argument("--object-stats", type=Path)
    args = p.parse_args()
    try:
        if args.afdo_sha256 and not re.fullmatch(r"[0-9a-f]{64}", args.afdo_sha256):
            raise ValueError("Invalid AutoFDO profile SHA256")
        if args.command == "discard-external":
            discard_external(args.out)
        elif args.command == "external-stats":
            if args.object_stats is None:
                raise ValueError("Missing object stats path")
            new = generated_objects(args.out)
            old = json.loads(args.object_stats.read_text()) if args.object_stats.exists() else {}
            reused = sum(old.get(name) == val for name, val in new.items())
            print(f"External objects: unchanged={reused}, rebuilt/new={len(new)-reused}, removed={len(old.keys()-new.keys())}")
        elif args.command in ("capture", "verify"):
            current = {"schema": SCHEMA, "settings": setting_digest(args), "sources": sources(args.root, args.command == "capture" or args.mode == "selected")}
            if args.command == "capture":
                args.capture.write_text(json.dumps(current, sort_keys=True))
            else:
                before = json.loads(args.state.read_text())
                if before["schema"] != SCHEMA:
                    raise ValueError("Unknown build state schema")
                verify_sources(before, current, args.mode, args.target)
                if args.mode == "selected":
                    restore_external(args.out)
                verify_files(before, args.out, args.mode)
                print("Full-build provenance and cached GKI artifacts verified")
        elif args.command in ("record-gki-config", "record-msm-config"):
            state = json.loads(args.capture.read_text())
            tree = "common" if args.command == "record-gki-config" else "msm-kernel"
            state[tree + "_configured_source"], state[tree + "_configured_interface"] = source_state(args.root, tree)
            args.capture.write_text(json.dumps(state, sort_keys=True))
        elif args.command == "seal":
            state = json.loads(args.capture.read_text())
            if not state.get("common_configured_source") or not state.get("msm-kernel_configured_source"):
                raise ValueError("Configured source provenance is incomplete")
            if args.mode == "modules":
                # Prior state is still intact until this seal is atomically
                # replaced. Changed source timestamps have already advanced;
                # DTB products that were not rebuilt must not be reused.
                previous = json.loads(args.state.read_text())
                if previous["sources"] != state["sources"]:
                    invalidate_dtbs(args.out)
                    print("Invalidated unbuilt DTB products after source changes")
            state["gki_files"] = required_hashes(args.out, "gki-kernel", GKI_FILES)
            state["msm_files"] = required_hashes(args.out, "msm-kernel", MSM_FILES)
            state["external_symvers"] = external_symvers(args.out)
            state["external_exports"] = external_exports(args.out)
            state["kernel_dependencies"] = {tree: kernel_dependency_hashes(args.out, tree)
                                            for tree in ("gki-kernel", "msm-kernel")}
            state["external_outputs"] = external_output_hashes(args.out)
            save_external(args.out)
            state["scope"] = args.mode
            state["run_id"] = os.environ.get("GITHUB_RUN_ID", "")
            tmp = args.state.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, sort_keys=True))
            tmp.replace(args.state)
        else:
            before = json.loads(args.state.read_text())
            if before["schema"] != SCHEMA:
                raise ValueError("Unknown build state schema")
            if args.command == "check-files":
                # Config was regenerated; ensure it and all GKI inputs still match.
                if (before["gki_files"] != required_hashes(args.out, "gki-kernel", GKI_FILES)
                        or before["common_configured_source"] != source_digest(args.root, "common")):
                    raise ValueError("Regenerated GKI config, sources or build inputs differ; run Full Build")
            elif args.command == "check-msm-config":
                if (before["msm_files"] != required_hashes(args.out, "msm-kernel", MSM_FILES)
                        or before["msm-kernel_configured_source"] != source_digest(args.root, "msm-kernel")):
                    raise ValueError("Regenerated MSM sources, configuration or generated headers differ; run Full Build")
            elif args.command == "check-selected-table":
                if args.selected_table is None:
                    raise ValueError("Missing selected Module.symvers path")
                table = args.selected_table.resolve()
                name = str(table.relative_to(args.root.resolve()))
                if name not in before["external_symvers"] or before["external_symvers"][name] != sha(table):
                    raise ValueError("Selected module's cached export table missing/different; run Full Build")
                # Force selected objects to compile from current sources, even
                # if restored object timestamps would otherwise look current.
                directory = table.parent
                if not (directory.is_relative_to(generated_vendor_dir(args.out).resolve())
                        or directory.is_relative_to(args.out.resolve())):
                    raise ValueError("Selected generated output is outside permitted roots")
                for path in directory.rglob("*"):
                    if path.is_file() and not path.is_symlink() and path.suffix in (".o", ".ko"):
                        path.unlink()
            elif args.command == "check-exports":
                if before["external_symvers"] != external_symvers(args.out):
                    raise ValueError("Selected module export table changed; rebuild all dependent modules")
            elif args.command == "clear-external-symvers":
                # All external modules will be rebuilt in original dependency order.
                # Never accept stale export tables for modules that were not regenerated.
                for name in external_symvers(args.out):
                    (args.root / name).unlink()
            elif args.command == "restore-full-external":
                current = json.loads(args.capture.read_text())
                changes = external_reuse_eligible(before, current)
                if before["gki_files"] != required_hashes(args.out, "gki-kernel", GKI_FILES) or before["msm_files"] != required_hashes(args.out, "msm-kernel", MSM_FILES):
                    raise ValueError("Cached kernel state differs")
                restore_external(args.out)
                if before["external_symvers"] != external_symvers(args.out):
                    raise ValueError("Restored external symbol tables differ")
                if before["external_outputs"] != external_output_hashes(args.out):
                    raise ValueError("Restored external object bytes differ")
                refresh_changed_vendor(args.root, args.out, changes)
                if args.object_stats:
                    args.object_stats.write_text(json.dumps(generated_objects(args.out)))
                print(f"Incremental vendor reuse: {len(changes)} existing implementation files changed")
            elif args.command == "check-full-external":
                current = json.loads(args.capture.read_text())
                for tree in ("gki-kernel", "msm-kernel"):
                    source_tree = "common" if tree == "gki-kernel" else tree
                    key = source_tree + "_configured_interface"
                    if before[key] != current[key]:
                        raise ValueError(f"Configured shared source/header input changed: {tree}")
                    old = before["kernel_dependencies"][tree]
                    new = kernel_dependency_hashes(args.out, tree)
                    for name in old:
                        if old[name] != new[name]:
                            raise ValueError(f"Kernel dependency input changed: {tree}/{name}")
            elif args.command == "check-unchanged-external":
                current = json.loads(args.capture.read_text())
                if before["sources"] != current["sources"]:
                    return 1
                for tree, old, names in (("gki-kernel", before["gki_files"], GKI_FILES),
                                         ("msm-kernel", before["msm_files"], MSM_FILES)):
                    source_tree = "common" if tree == "gki-kernel" else tree
                    key = source_tree + "_configured_source"
                    if before[key] != current[key]:
                        return 1
                    new = required_hashes(args.out, tree, names)
                    for name in ("include/generated", "include/config", "arch/arm64/include/generated"):
                        if old[name] != new[name]:
                            return 1
            elif args.command == "check-incremental-exports":
                if before["external_exports"] != external_exports(args.out):
                    raise ValueError("External exports changed; ordered clean module rebuild required")
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        optional = {"capture", "seal", "record-gki-config", "record-msm-config",
                    "restore-full-external", "check-full-external", "check-incremental-exports", "check-unchanged-external"}
        level = "warning" if args.command in optional else "error"
        print(f"::{level}::Partial-build provenance: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
