import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("abi", Path(__file__).parents[1] / "audit_aston_abi.py")
abi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(abi)


class AbiTest(unittest.TestCase):
    def test_symvers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Module.symvers"
            self.assertIsNone(abi.symvers(path))
            path.write_text("0x00000001\tfoo\tvmlinux\tEXPORT_SYMBOL\n"
                            "0x00000002\tbar\tvmlinux\tEXPORT_SYMBOL\n")
            self.assertEqual(abi.symvers(path)["foo"], [["0x00000001", "vmlinux"]])

    def test_comparison(self):
        old = {"symbol_tables": {"gki": {"foo": [["0x00000001", "vmlinux"]],
                                        "gone": [["0x00000002", "vmlinux"]],
                                        "ambiguous": [["0x00000000", "vmlinux"]]}},
               "layouts": {"page": {"status": "available", "layout": "old"}}}
        new = {"symbol_tables": {"gki": {"foo": [["0x00000002", "vmlinux"]],
                                        "added": [["0x00000003", "vmlinux"]],
                                        "ambiguous": [["0x00000003", "vmlinux"]]}},
               "layouts": {"page": {"status": "available", "layout": "new"},
                           "sock": {"status": "layout unavailable"}}}
        diff = abi.compare(old, new)
        self.assertEqual(diff["symbol_tables"]["gki"]["changed_crc"], ["foo"])
        self.assertEqual(diff["symbol_tables"]["gki"]["removed"], ["gone"])
        self.assertEqual(diff["symbol_tables"]["gki"]["added"], ["added"])
        self.assertEqual(diff["symbol_tables"]["gki"]["unverified_crc"], ["ambiguous"])
        self.assertEqual(diff["layouts"]["page"], "reported layout differs")
        self.assertEqual(diff["layouts"]["sock"], "not comparable")

    def test_baseline_version_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".config"
            path.write_text("# Linux/arm64 5.15.227 Kernel Configuration\nCONFIG_ARM64=y\n")
            self.assertTrue(abi.validate_baseline_config(path, "5.15.227"))
            self.assertFalse(abi.validate_baseline_config(path, "5.15.211"))
            self.assertFalse(abi.validate_baseline_config(path, None))
            self.assertFalse(abi.validate_baseline_config(Path(tmp) / "missing", "5.15.227"))

    def test_no_tool(self):
        self.assertTrue(all(x["status"] != "available"
                            for x in abi.layouts(Path("/not-a-vmlinux"), None).values()))


if __name__ == "__main__":
    unittest.main()
