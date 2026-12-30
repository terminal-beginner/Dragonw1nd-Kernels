import importlib.util
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

path = pathlib.Path(__file__).resolve().parents[1] / "audit_dlkm_modules.py"
spec = importlib.util.spec_from_file_location("audit_dlkm_modules", path)
audit_module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = audit_module
spec.loader.exec_module(audit_module)


class TestAudit(unittest.TestCase):
    def test_dependency_crc_and_recovery_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out"
            dist = pathlib.Path(tmp) / "dist"
            dist.mkdir()
            audit = audit_module.Audit(out, dist)
            for root in audit.parts.values():
                root.mkdir(parents=True)
                (root / "modules.load").write_text("")
            boot = audit.parts["vendor_boot"]
            vendor = audit.parts["vendor_dlkm"]
            system = audit.parts["system_dlkm"]
            (boot / "driver.ko").write_bytes(b"boot")
            (vendor / "qts.ko").write_bytes(b"qts")
            (vendor / "goodix_ts.ko").write_bytes(b"goodix")
            (system / "system.ko").write_bytes(b"system")
            (boot / "modules.load.recovery").write_text("driver.ko\n")
            (vendor / "modules.load").write_text("goodix_ts.ko\n")
            (system / "modules.load").write_text("system.ko\n")
            (dist / "Module.symvers").write_text("0x00000001\tknown_sym\tvmlinux\tEXPORT_SYMBOL\n")

            def kmod(*args):
                n = pathlib.Path(args[-1]).stem
                if args[0] == "modinfo":
                    deps = {"driver": "qts", "goodix_ts": "qts,nonexistent", "qts": "system"}.get(n, "")
                    return f"name={n}\0depends={deps}\0vermagic=5.15 SMP modversions aarch64\0"
                return "0x00000002\tknown_sym\n" if n == "goodix_ts" else "0x00000001\tknown_sym\n"

            with patch.object(audit_module, "command", kmod):
                report = audit.run()
            self.assertIn("modules.load.recovery (vendor_boot): unavailable dependency driver -> qts", report)
            self.assertIn("modules.load (vendor_dlkm): unavailable dependency goodix_ts -> nonexistent", report)
            self.assertIn("CRC mismatch vendor_dlkm/goodix_ts.ko: known_sym", report)
            self.assertNotIn("unavailable dependency goodix_ts -> qts", report)
            self.assertNotIn("missing vermagic", "\n".join(audit.issues))
            self.assertIn("Module metadata: parsed=4, unavailable=0, missing vermagic in parsed metadata=0", report)
            self.assertIn("4: 5.15 SMP modversions aarch64", report)
            self.assertEqual(audit.crc_checked, 4)
            self.assertEqual(audit.crc_mismatch, 1)

    def test_symbol_provider_phase_and_unknown_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out"
            dist = pathlib.Path(tmp) / "dist"
            dist.mkdir()
            audit = audit_module.Audit(out, dist)
            for root in audit.parts.values():
                root.mkdir(parents=True)
                (root / "modules.load").write_text("")
            boot = audit.parts["vendor_boot"]
            vendor = audit.parts["vendor_dlkm"]
            (boot / "driver.ko").write_bytes(b"same-driver")
            (vendor / "driver.ko").write_bytes(b"same-driver")
            (vendor / "provider.ko").write_bytes(b"provider")
            (dist / "Module.symvers").write_text(
                "0x00000001\tprovided\tdrivers/input/provider\tEXPORT_SYMBOL\n"
            )

            def kmod(*args):
                n = pathlib.Path(args[-1]).stem
                if args[0] == "modinfo":
                    return f"name: {n}\0depends: \0vermagic: 5.15 SMP modversions aarch64\0"
                if n == "driver":
                    return "0x00000001\tprovided\n0x00000002\tqts_client_register\n"
                return ""

            with patch.object(audit_module, "command", kmod):
                report = audit.run()
            self.assertIn("Known symbol provider unavailable to vendor_boot/driver.ko: provided (provider)", report)
            self.assertNotIn("Known symbol provider unavailable to vendor_dlkm/driver.ko", report)
            self.assertIn("qts_client_register: vendor_boot/driver.ko, vendor_dlkm/driver.ko", report)
            self.assertEqual(audit.crc_checked, 1)
            self.assertEqual(audit.crc_unknown, 1)

    def test_modinfo_formats(self):
        magic = "5.15.227-android13 SMP preempt mod_unload modversions aarch64"
        for output in (
            f"filename=/tmp/driver.ko\0name=driver\0depends=foo,bar\0vermagic={magic}\0alias=of:N*T*Cvendor:device=a\0",
            f"filename: /tmp/driver.ko\0name: driver\0depends: foo,bar\0vermagic: {magic}\0alias: of:N*T*Cvendor:device=a\0",
            f"filename: /tmp/driver.ko\nname: driver\ndepends: foo,bar\nvermagic: {magic}\nalias: of:N*T*Cvendor:device=a\n",
        ):
            with self.subTest(output=output):
                fields = audit_module.parse_modinfo(output)
                self.assertEqual(fields["vermagic"], magic)
                self.assertEqual(fields["depends"], "foo,bar")
                self.assertEqual(fields["alias"], "of:N*T*Cvendor:device=a")
        self.assertEqual(audit_module.parse_modinfo("depends=\0"), {"depends": ""})
        self.assertEqual(audit_module.parse_modinfo("unexpected format"), {})

    def test_missing_vs_unrecognized_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out"
            dist = pathlib.Path(tmp) / "dist"
            dist.mkdir()
            audit = audit_module.Audit(out, dist)
            for root in audit.parts.values():
                root.mkdir(parents=True)
                (root / "modules.load").write_text("")
            boot = audit.parts["vendor_boot"]
            for module in ("missing", "unknown", "valid"):
                (boot / f"{module}.ko").write_bytes(module.encode())

            def kmod(*args):
                if args[0] != "modinfo":
                    return ""
                n = pathlib.Path(args[-1]).stem
                return {
                    "missing": "name=missing\0depends=\0license=GPL\0",
                    "unknown": "unrecognized output",
                    "valid": "name=valid\0depends=\0vermagic=5.15 SMP modversions aarch64\0",
                }[n]

            with patch.object(audit_module, "command", kmod):
                report = audit.run()
            self.assertIn("vendor_boot/missing.ko: missing vermagic", report)
            self.assertIn("vendor_boot/unknown.ko: modinfo metadata unavailable or unrecognized", report)
            self.assertNotIn("vendor_boot/unknown.ko: missing vermagic", report)
            self.assertNotIn("vendor_boot/valid.ko: missing vermagic", report)
            self.assertEqual(audit.metadata_parsed, 2)
            self.assertEqual(audit.metadata_unavailable, 1)
            self.assertEqual(audit.missing_vermagic, 1)

    def test_renamed_wifi_module_resolves_by_file_and_internal_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out"
            dist = pathlib.Path(tmp) / "dist"
            dist.mkdir()
            audit = audit_module.Audit(out, dist)
            for root in audit.parts.values():
                root.mkdir(parents=True)
                (root / "modules.load").write_text("")
            vendor = audit.parts["vendor_dlkm"]
            (vendor / "qca_cld3_kiwi_v2.ko").write_bytes(b"renamed-wifi")
            (vendor / "wifi_helper.ko").write_bytes(b"helper")
            (vendor / "modules.load").write_text(
                "qca_cld3_kiwi_v2.ko\nwifi_helper.ko\nmissing.ko\n")
            (dist / "Module.symvers").write_text(
                "0x00000001\twifi_symbol\tdrivers/wlan/kiwi_v2\tEXPORT_SYMBOL\n")

            def kmod(*args):
                n = pathlib.Path(args[-1]).stem
                if args[0] == "modinfo":
                    internal = "kiwi_v2" if n == "qca_cld3_kiwi_v2" else n
                    deps = "kiwi_v2" if n == "wifi_helper" else ""
                    return f"name={internal}\0depends={deps}\0vermagic=5.15 SMP modversions aarch64\0"
                return "0x00000001\twifi_symbol\n" if n == "wifi_helper" else ""

            with patch.object(audit_module, "command", kmod):
                report = audit.run()
            self.assertNotIn("unavailable dependency qca_cld3_kiwi_v2", report)
            self.assertNotIn("unavailable dependency wifi_helper -> kiwi_v2", report)
            self.assertNotIn("Known symbol provider unavailable", report)
            self.assertIn("unavailable dependency missing", report)
            self.assertIn("vendor_dlkm/modules.load: 3 listed, 2 load/dependency modules", report)
            self.assertIn("2: 5.15 SMP modversions aarch64", report)
            self.assertEqual(audit.crc_checked, 1)

    def test_normalize_module_names(self):
        self.assertEqual(audit_module.name("/vendor/lib/modules/nt36xxx-i2c.ko.xz"), "nt36xxx_i2c")


if __name__ == "__main__":
    unittest.main()
