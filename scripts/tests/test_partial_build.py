import importlib.util
import copy
import json
import shutil
import subprocess
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).parents[1]
def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

state = load("partial_build_state")
audit = load("audit_partial_modules")


class AutoFDOTests(unittest.TestCase):
    def test_profile_bytes_are_part_of_provenance(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            clang = root / "clang"
            clang.write_bytes(b"compiler")
            args = SimpleNamespace(variant="same-profile-path", flags="", build_config=root / "missing",
                                   afdo_sha256="a" * 64)
            with patch.dict(os.environ, {"GITHUB_WORKSPACE": "", "KERNEL_KIT": ""}), patch.object(
                state.subprocess, "check_output", side_effect=[str(clang), "clang 23"] * 3
            ):
                first = state.setting_digest(args)
                self.assertEqual(first, state.setting_digest(args))
                args.afdo_sha256 = "b" * 64
                self.assertNotEqual(first, state.setting_digest(args))


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.out = self.root / "out"
        for tree, names in (("gki-kernel", state.GKI_FILES), ("msm-kernel", state.MSM_FILES)):
            for name in (*names, "include/generated/autoconf.h",
                         "include/config/auto.conf", "arch/arm64/include/generated/asm.h"):
                f = self.out / tree / name
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("fixture " + name)
        external = self.out / "vendor/driver/Module.symvers"
        external.parent.mkdir(parents=True)
        external.write_text("0x01234567 symbol driver EXPORT_SYMBOL\n")
        (external.parent / "driver.ko").write_bytes(b"fixture module")
        self.before = {"settings": "toolchain-a", "sources": {
            "gki": "gki-a", "msm": "msm-a", "oplus": "oplus-a",
            "vendor": {"driver/a.c": "a", "dependency/b.c": "b"}},
            "gki_files": state.required_hashes(self.out, "gki-kernel", state.GKI_FILES),
            "msm_files": state.required_hashes(self.out, "msm-kernel", state.MSM_FILES),
            "external_symvers": state.external_symvers(self.out),
            "external_outputs": state.external_output_hashes(self.out)}

    def test_unchanged_gki_allows_vendor_changes(self):
        current = {"settings": "toolchain-a", "sources": {
            "gki": "gki-a", "msm": "changed", "oplus": "changed", "vendor": {}}}
        state.verify_sources(self.before, current, "modules")
        state.verify_sources(self.before, current, "dtb")
        with self.assertRaisesRegex(ValueError, "GKI"):
            state.verify_sources(self.before, {**current, "settings": "different"}, "modules")
        with self.assertRaisesRegex(ValueError, "MSM"):
            state.verify_sources(self.before, current, "selected", "driver")

    def test_selected_rejects_dependency_source_change(self):
        current = {"settings": "toolchain-a", "sources": {
            "gki": "gki-a", "msm": "msm-a", "oplus": "oplus-a",
            "vendor": {"driver/a.c": "changed", "dependency/b.c": "b"}}}
        state.verify_sources(self.before, current, "selected", "driver")
        current["sources"]["vendor"]["dependency/b.c"] = "changed"
        with self.assertRaisesRegex(ValueError, "outside selected"):
            state.verify_sources(self.before, current, "selected", "driver")

    def test_selected_checks_external_symbol_tables(self):
        state.verify_files(self.before, self.out, "selected")
        (self.out / "vendor/driver/Module.symvers").write_text("changed")
        with self.assertRaisesRegex(ValueError, "external symbol"):
            state.verify_files(self.before, self.out, "selected")
        state.verify_files(self.before, self.out, "modules")

    def test_external_objects_outside_out_roundtrip(self):
        gen = state.generated_vendor_dir(self.out)
        table = gen / "qcom/driver/Module.symvers"
        table.parent.mkdir(parents=True)
        table.write_text("0x01234567 symbol driver EXPORT_SYMBOL\n")
        (table.parent / "driver.o").write_bytes(b"object")
        expected = state.external_symvers(self.out)
        self.assertIn("vendor/qcom/driver/Module.symvers", expected)
        state.save_external(self.out)
        self.assertTrue((state.snapshot_dir(self.out) / "qcom/driver/driver.o").is_file())
        self.assertEqual(state.external_symvers(self.out), expected)
        import shutil
        shutil.rmtree(gen)
        state.restore_external(self.out)
        self.assertEqual(state.external_symvers(self.out), expected)
        with self.assertRaisesRegex(ValueError, "not empty"):
            state.restore_external(self.out)

    def test_refuses_source_checkout_snapshot(self):
        gen = state.generated_vendor_dir(self.out)
        (gen / ".git").mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "source checkout"):
            state.save_external(self.out)

    def test_gki_config_header_and_binary_mismatch(self):
        for name in ("vmlinux", ".config", "include/generated/autoconf.h", "Module.symvers"):
            with self.subTest(name=name):
                f = self.out / "gki-kernel" / name
                old = f.read_bytes()
                f.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "Cached GKI"):
                    state.verify_files(self.before, self.out, "modules")
                f.write_bytes(old)

    def test_missing_required_file_fails(self):
        (self.out / "gki-kernel/Module.symvers").unlink()
        with self.assertRaisesRegex(ValueError, "Missing full-build input"):
            state.verify_files(self.before, self.out, "modules")

    def test_content_not_mtime_and_symlink(self):
        src = self.root / "source"
        src.mkdir()
        f = src / "file.c"
        f.write_text("one")
        stamp = f.stat()
        (src / "link.c").symlink_to(f)
        before = state.inventory(src, self.root)
        f.write_text("two")
        os.utime(f, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        after = state.inventory(src, self.root)
        self.assertNotEqual(before["file.c"], after["file.c"])
        self.assertNotEqual(before["link.c"], after["link.c"])
        (src / ".git").mkdir()
        (src / ".git/ignored").write_text("ignored")
        self.assertEqual(after, state.inventory(src, self.root))

    def test_target_boundary_and_symlink(self):
        inputs = {"driver/a": "a", "driver-other/a": "b", "driver@link": "link"}
        self.assertEqual(state.outside_target(inputs, "driver"), {"driver-other/a": "b"})


class IncrementalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.top = Path(self.temp.name) / "android"
        self.root = self.top / "kernel_platform"
        self.out = self.root / "out"
        self.out.mkdir(parents=True)
        self.src = self.top / "vendor/driver"
        self.src.mkdir(parents=True)
        (self.src / "one.c").write_text("old")
        (self.src / "shared.h").write_text("header")
        self.gen = state.generated_vendor_dir(self.out) / "driver"
        self.gen.mkdir(parents=True)
        (self.gen / "one.o").write_bytes(b"old object")
        (self.gen / "one.ko").write_bytes(b"old module")
        (self.gen / "Module.symvers").write_text("0x01234567 first driver EXPORT_SYMBOL\n0x12345678 second driver EXPORT_SYMBOL\n")
        self.before = {"schema": state.SCHEMA, "settings": "flags",
                       "sources": {"gki": "gki", "gki_interface": "gki-i",
                                   "msm": "msm", "msm_interface": "msm-i",
                                   "oplus": "oplus", "shared": "shared", "vendor": state.inventory(self.top / "vendor")}}

    def test_existing_implementation_changes_only(self):
        self.assertEqual(state.external_reuse_eligible(self.before, self.before), [])
        after = copy.deepcopy(self.before)
        after["sources"]["vendor"]["driver/one.c"] = "changed"
        after["sources"]["gki"] = "changed implementation"
        self.assertEqual(state.external_reuse_eligible(self.before, after), ["driver/one.c"])
        after["sources"]["vendor"]["driver/shared.h"] = "changed"
        with self.assertRaisesRegex(ValueError, "Vendor header"):
            state.external_reuse_eligible(self.before, after)

    def test_new_removed_symlink_and_shared_inputs_reject(self):
        for mutate in (
            lambda new: new["sources"]["vendor"].pop("driver/one.c"),
            lambda new: new["sources"]["vendor"].update({"driver/new.c": "new"}),
            lambda new: new["sources"]["vendor"].update({"driver/link.c@link": "target"}),
            lambda new: new["sources"].update({"gki_interface": "modified"}),
            lambda new: new["sources"].update({"msm_interface": "modified"}),
            lambda new: new["sources"].update({"shared": "modified"}),
            lambda new: new.update({"settings": "changed"}),
            lambda new: new.update({"schema": 1}),
        ):
            new = copy.deepcopy(self.before)
            mutate(new)
            with self.assertRaises(ValueError):
                state.external_reuse_eligible(self.before, new)

    def test_changed_source_mtime_and_object_preservation(self):
        p = self.src / "one.c"
        os.utime(p, ns=(1, 1))
        obj = self.gen / "one.o"
        before = obj.stat().st_mtime_ns
        state.refresh_changed_vendor(self.root, self.out, ["driver/one.c"])
        self.assertGreater(p.stat().st_mtime_ns, before)
        self.assertEqual(obj.stat().st_mtime_ns, before)

    def test_canonical_exports_ignore_row_order_but_detect_crc_change(self):
        table = self.gen / "Module.symvers"
        old = state.external_exports(self.out)
        rows = table.read_text().splitlines()
        table.write_text("\n".join(reversed(rows)) + "\n")
        self.assertEqual(old, state.external_exports(self.out))
        table.write_text(table.read_text().replace("0x01234567", "0x01234568"))
        self.assertNotEqual(old, state.external_exports(self.out))

    def test_snapshot_attestation_detects_objects_and_commands(self):
        cmd = self.gen / ".one.o.cmd"
        cmd.write_text("saved command")
        old = state.external_output_hashes(self.out)
        state.save_external(self.out)
        shutil.rmtree(state.generated_vendor_dir(self.out))
        state.restore_external(self.out)
        self.assertEqual(old, state.external_output_hashes(self.out))
        cmd.write_text("different command")
        self.assertNotEqual(old, state.external_output_hashes(self.out))

    def test_discard_keeps_source_and_kernel_outputs(self):
        gki = self.out / "gki-kernel"
        gki.mkdir(parents=True)
        (gki / "Module.symvers").write_text("keep")
        state.discard_external(self.out)
        self.assertFalse(self.gen.exists())
        self.assertTrue((self.src / "one.c").exists())
        self.assertEqual((gki / "Module.symvers").read_text(), "keep")

    def test_modules_cache_invalidates_unbuilt_dtbs_not_module_objects(self):
        dtb = self.gen / "old.dtbo"
        dtb.write_bytes(b"old dtbo")
        msm = self.out / "msm-kernel/arch/arm64/boot/dts"
        msm.mkdir(parents=True)
        (msm / "old.dtb").write_bytes(b"old dtb")
        state.invalidate_dtbs(self.out)
        self.assertFalse(dtb.exists())
        self.assertFalse((msm / "old.dtb").exists())
        self.assertTrue((self.gen / "one.ko").exists())
        self.assertTrue((self.gen / "one.o").exists())

    def test_refuse_discard_of_checkout(self):
        (self.gen / ".git").mkdir()
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            state.discard_external(self.out)
        self.assertTrue((self.gen / "one.ko").exists())

    def test_mock_kbuild_skip_only_when_attested_and_output_exists(self):
        script = (SCRIPTS / "build_kernel_scope.sh").read_text()
        function = script[script.index("build_external_group() {"):script.index("if [[ \"$BUILD_MODE\" != dtb ]]; then\n  incremental_ok", script.index("build_external_group() {"))]
        out = self.out / "msm-kernel"
        out.mkdir()
        (self.root / "msm-kernel").mkdir()
        # Use paths that match real M=../../vendor/driver output layout.
        script = """
set -euo pipefail
ROOT_DIR="$1"
OUT="$2"
KERNEL_DIR=msm-kernel
BUILD_MODE=full
SKIP_EXTERNAL_COMPILE="$3"
MAKE_FLAGS=()
OPLUS_FLAGS=()
EXT_OPLUS=()
EXT_MODULES=(../vendor/driver)
MODULES_STAGING_DIR="$OUT/staging"
_line() { :; }
make() { printf 'MOCK_MAKE %s\n' "$*"; }
cd "$ROOT_DIR"
""" + function + "\nbuild_external_ordered\n"
        def invoke(skip):
            result = subprocess.run(["bash", "-c", script, "fixture", str(self.root), str(out), skip],
                                    check=True, capture_output=True, text=True)
            return [line for line in result.stdout.splitlines() if line.startswith("MOCK_MAKE")]
        self.assertEqual(len(invoke("false")), 2)
        self.assertEqual(len(invoke("true")), 1)
        (self.gen / "one.ko").unlink()
        self.assertEqual(len(invoke("true")), 2)


class ModuleAuditTests(unittest.TestCase):
    @staticmethod
    def cmd(args, text):
        if args[0] == "modinfo":
            return "5.15.227-test SMP preempt mod_unload modversions aarch64\n"
        return "0x01234567 symbol\n"

    def test_crc_and_vermagic_pass(self):
        result = audit.audit([Path("driver.ko")], {"symbol": {0x01234567}}, {"5.15.227-test"}, self.cmd)
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["crc_checks"], 1)

    def test_mismatch_missing_ambiguous_and_empty_rejected(self):
        for symbols in ({}, {"symbol": {1}}, {"symbol": {0x01234567, 1}}):
            with self.subTest(symbols=symbols):
                self.assertTrue(audit.audit([Path("driver.ko")], symbols, {"5.15.227-test"}, self.cmd)["findings"])
        self.assertTrue(audit.audit([], {}, set(), self.cmd)["findings"])
        self.assertTrue(audit.audit([Path("driver.ko")], {"symbol": {0x01234567}}, {"other"}, self.cmd)["findings"])

    def test_read_symvers_does_not_hide_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "Module.symvers"
            p.write_text("0x01234567 x vmlinux EXPORT_SYMBOL\n0x00000002 x foo EXPORT_SYMBOL\n")
            self.assertEqual(audit.collect_symvers([p])["x"], {0x01234567, 2})


if __name__ == "__main__":
    unittest.main()
