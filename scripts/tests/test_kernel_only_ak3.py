import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "package_kernel_only_ak3.sh"

class KernelOnlyAk3Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dist = self.root / "dist"
        self.template = self.root / "AnyKernel3"
        for d in ("dist/partial", "AnyKernel3/META-INF/com/google/android", "AnyKernel3/tools", "AnyKernel3/modules", "temp"):
            (self.root / d).mkdir(parents=True)
        (self.dist / "partial/Image").write_bytes(b"current image")
        (self.dist / "Image").write_bytes(b"stale image")
        (self.template / "Image").write_bytes(b"stale template image")
        (self.template / "modules/stale.ko").write_bytes(b"module")
        (self.template / "dtbo.img").write_bytes(b"dtbo")
        for f in ("META-INF/com/google/android/update-binary", "tools/ak3-core.sh", "LICENSE", "banner"):
            (self.template / f).write_text("fixture\n")
        (self.template / "anykernel.sh").write_text(
            "do.modules=0\ndo.systemless=0\nblock=boot\n. tools/ak3-core.sh\nsplit_boot\nwrite_boot\n")
        self.env = dict(os.environ, BUILD_MODE="kernel", CODENAME="aston", TREE="mixed",
                        kernelversion="5.15.227", DIST_DIR=str(self.dist),
                        GITHUB_WORKSPACE=str(self.root), RUNNER_TEMP=str(self.root / "temp"))
        self.output = self.dist / "kernel-only-ak3/AK3-aston-kernel-only-TEST.zip"

    def package(self, **changes):
        return subprocess.run(["bash", str(SCRIPT)], env=dict(self.env, **changes),
                              capture_output=True, text=True)

    def test_current_image_and_boot_only_payload(self):
        run = self.package()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        with zipfile.ZipFile(self.output) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.read("Image"), b"current image")
            self.assertFalse(any(n.endswith((".ko", ".img")) or n.startswith("modules/") for n in z.namelist()))
            installer = z.read("anykernel.sh").decode()
            self.assertIn("requires OnePlus 12R (aston)", installer)
            self.assertLess(installer.index("requires OnePlus"), installer.index("split_boot"))
            subprocess.run(["bash", "-n"], input=installer, text=True, check=True)
        self.assertFalse(list((self.dist / "partial").glob("*.zip")))

    def test_wrong_mode(self):
        self.assertNotEqual(self.package(BUILD_MODE="modules").returncode, 0)
        self.assertFalse(self.output.exists())

    def test_missing_current_image(self):
        (self.dist / "partial/Image").unlink()
        self.assertNotEqual(self.package().returncode, 0)
        self.assertFalse(self.output.exists())

    def test_module_enabled_template_rejected(self):
        p = self.template / "anykernel.sh"
        p.write_text(p.read_text().replace("do.modules=0", "do.modules=1"))
        self.assertNotEqual(self.package().returncode, 0)
        self.assertFalse(self.output.exists())

if __name__ == "__main__":
    unittest.main()
