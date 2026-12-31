import importlib.util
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
            with patch.dict(os.environ, {"GITHUB_WORKSPACE": ""}), patch.object(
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
        self.before = {"settings": "toolchain-a", "sources": {
            "gki": "gki-a", "msm": "msm-a", "oplus": "oplus-a",
            "vendor": {"driver/a.c": "a", "dependency/b.c": "b"}},
            "gki_files": state.required_hashes(self.out, "gki-kernel", state.GKI_FILES),
            "msm_files": state.required_hashes(self.out, "msm-kernel", state.MSM_FILES),
            "external_symvers": state.external_symvers(self.out)}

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
