import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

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


class LayoutBatchTest(unittest.TestCase):
    @staticmethod
    def block(name, offset=0):
        return (f"struct {name} {{\n"
                f"\tunion {{\n\t\tint x;\n\t\tint y;\n\t}} value; /* {offset} 4 */\n"
                "\n\t/* size: 4, cachelines: 1, members: 1 */\n};")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.elf = Path(self.tmp.name) / "vmlinux"
        self.elf.touch()
        self.expected = {name: {"status": "available", "layout": self.block(name)}
                         for name in abi.TYPES}

    def fake_run(self, args, **kwargs):
        return subprocess.CompletedProcess(args, 0,
            "\n\n".join(self.block(name) for name in args[2].split(",")) + "\n", "")

    def test_all_types_in_one_scan_exact_legacy_text(self):
        with patch.object(abi.subprocess, "run", side_effect=self.fake_run) as run:
            self.assertEqual(abi.layouts(self.elf, "pahole"), self.expected)
            run.assert_called_once_with(["pahole", "-C", ",".join(abi.TYPES), str(self.elf)],
                                        capture_output=True, text=True, timeout=90, check=False)
        with patch.object(abi.subprocess, "run", side_effect=self.fake_run) as run:
            self.assertEqual(abi.layouts(self.elf, "pahole", "individual"), self.expected)
            self.assertEqual(run.call_count, len(abi.TYPES))

    def test_missing_and_duplicate_types_fall_back_individually(self):
        missing, duplicate = abi.TYPES[:2]
        blocks = [self.block(name) for name in abi.TYPES if name != missing]
        blocks.append(self.block(duplicate, 8))

        def run(args, **kwargs):
            if "," in args[2]:
                return subprocess.CompletedProcess(args, 0, "\n\n".join(blocks), "")
            return self.fake_run(args, **kwargs)

        with patch.object(abi.subprocess, "run", side_effect=run) as mocked:
            self.assertEqual(abi.layouts(self.elf, "pahole"), self.expected)
            self.assertEqual([call.args[0][2] for call in mocked.call_args_list],
                             [",".join(abi.TYPES), missing, duplicate])

    def test_bad_batch_output_falls_back_all(self):
        for output in ("unexpected diagnostic\n" + self.block("page"),
                       self.block("page") + "\nstruct sock {\n",
                       "struct page {\nstruct sock {\n};",
                       self.block("not_requested")):
            with self.subTest(output=output):
                self.assertEqual(abi.split_layouts(output), {})

    def test_batch_failure_timeout_and_diagnostics_fall_back_all(self):
        for failure in ("exit", "timeout", "stderr", "oserror"):
            def run(args, **kwargs):
                if "," not in args[2]:
                    return self.fake_run(args, **kwargs)
                if failure == "timeout":
                    raise subprocess.TimeoutExpired(args, 90)
                if failure == "oserror":
                    raise OSError("tool failed")
                return subprocess.CompletedProcess(args, int(failure == "exit"),
                    "\n".join(self.block(name) for name in abi.TYPES),
                    "diagnostic" if failure == "stderr" else "")
            with self.subTest(failure=failure), patch.object(abi.subprocess, "run", side_effect=run) as mocked:
                self.assertEqual(abi.layouts(self.elf, "pahole"), self.expected)
                self.assertEqual(mocked.call_count, len(abi.TYPES) + 1)

    def test_fallback_preserves_unavailable_and_failed_statuses(self):
        def run(args, **kwargs):
            if "," in args[2]:
                return subprocess.CompletedProcess(args, 1, "", "")
            if args[2] == "page":
                return subprocess.CompletedProcess(args, 1, "", "")
            if args[2] == "sock":
                raise subprocess.TimeoutExpired(args, 60)
            return self.fake_run(args, **kwargs)
        with patch.object(abi.subprocess, "run", side_effect=run):
            result = abi.layouts(self.elf, "pahole")
            self.assertEqual(result["page"], {"status": "layout unavailable"})
            self.assertEqual(result["sock"], {"status": "layout extraction failed"})

    def test_verify_rejects_different_layout(self):
        def run(args, **kwargs):
            if "," in args[2]:
                return self.fake_run(args, **kwargs)
            block = self.block(args[2], 8 if args[2] == "page" else 0)
            return subprocess.CompletedProcess(args, 0, block, "")
        with patch.object(abi.subprocess, "run", side_effect=run):
            with self.assertRaisesRegex(RuntimeError, "mismatch: page"):
                abi.layouts(self.elf, "pahole", "verify")

    def test_verify_requires_tool_and_elf(self):
        with self.assertRaisesRegex(RuntimeError, "pahole unavailable"):
            abi.layouts(self.elf, None, "verify")
        with self.assertRaisesRegex(RuntimeError, "vmlinux missing"):
            abi.layouts(self.elf.with_suffix(".missing"), "pahole", "verify")

    def test_verify_passes_exact_parity(self):
        with patch.object(abi.subprocess, "run", side_effect=self.fake_run) as mocked:
            self.assertEqual(abi.layouts(self.elf, "pahole", "verify"), self.expected)
            self.assertEqual(mocked.call_count, 1 + len(abi.TYPES))

    @unittest.skipUnless(shutil.which("pahole") and shutil.which("cc"),
                         "real pahole and C compiler required")
    def test_real_pahole_batch_matches_individual(self):
        source = self.elf.with_suffix(".c")
        source.write_text("\n".join(
            f"struct {name} {{ int a; union {{ int b; long c; }} u; char d; }}; "
            f"struct {name} instance_{name};" for name in abi.TYPES
        ) + "\nint main(void) { return 0; }\n")
        subprocess.run(["cc", "-g", "-O0", str(source), "-o", str(self.elf)], check=True)
        tool = shutil.which("pahole")
        batch = subprocess.run([tool, "-C", ",".join(abi.TYPES), str(self.elf)],
                               capture_output=True, text=True, check=True)
        parsed = abi.split_layouts(batch.stdout)
        self.assertEqual(set(parsed), set(abi.TYPES))
        self.assertEqual(parsed, abi.layouts(self.elf, tool, "individual"))


if __name__ == "__main__":
    unittest.main()
