# Build scopes and caching

The default `full` mode retains the existing build, ABI inventory, DLKM audit
(when partition compilation is enabled), release and Telegram distribution.

For Aston / OOS16_CUSTOM_227 only, use `release_type: none` for partial modes.
Partial builds are never published to GitHub Releases or Telegram.
Kernel-only builds additionally upload a separate experimental boot-only AK3 ZIP
as a directly downloadable Actions artifact. Other partial modes are compile-only.
`compile_dlkm` is only used by full builds.
AFDO paths are accepted in every mode. Full/kernel builds retain the existing
GKI AutoFDO configuration; module/selected/DTB builds reuse a full GKI built
with the exact same AFDO profile bytes. MSM/vendor compilation retains the
existing full-build flags (no new profile applied to vendor modules).
The profile SHA256 participates in cache selection and provenance checks.

| Mode | Outputs / behavior |
| --- | --- |
| full | Existing GKI, MSM, Oplus/QCOM modules, DTBs and packaging |
| kernel | Separate `AK3-aston-kernel-only-TEST.zip` and compile-only artifact with GKI Image/Image.gz/Image.lz4, vmlinux, config and layout-only report |
| modules | Reuse matching GKI; compile MSM and ordered Oplus/QCOM modules, strict CRC/vermagic audit, archives of new .ko files |
| selected | One exact existing external vendor build-list directory; reuse matching GKI/MSM state and cached dependency exports |
| dtb | Reuse matching GKI; compile MSM DTBs and vendor overlays, DTB archive |

For kernel-only testing, download the AK3 ZIP directly from Actions; it contains
only the freshly built Image and the boot installer, not modules or DTBOs.
Keep a known-good boot backup and use only with verified matching installed
modules. A kernel-only build does not certify module CRCs, ABI or recovery.
The compile-only artifact remains separate for diagnostics.

Run one successful **full** build on the same branch and matching build
settings first to populate the new v3 incremental cache. The build log must
not warn that reusable provenance could not be captured or sealed.
A cache miss or mismatch fails closed for modules/selected/DTB modes. A
selected path must match an existing external build-list entry, for example
`vendor/qcom/opensource/bt-kernel` (not an arbitrary shell command).

Full and modules-only builds reuse matching generated external objects and
Kbuild command files from the latest successful compatible sealed state.
Existing C/assembly/DT source content edits retain eligible objects; Kbuild
uses file and command dependencies to compile changed and affected targets.
Unchanged source/config/generated inputs allow skipping external compile
targets with attested .ko output, while still running the normal install
targets. Full builds invoke normal in-tree Kbuild targets, as before.

A source path addition/removal, header/build-script/symlink change,
incompatible build settings, or changed kernel dependency inputs falls back
to an ordered clean external build. A changed external export signature or
failed incremental pass triggers one clean ordered external retry, with
fresh staging; real errors after that fail the build. No unsafe parallelism
or speculative dependency skipping is introduced. In-tree Kbuild may
rebuild dependent files or relink where required. Custom vendor Makefiles
can also invoke extra work, so exactly one compiler call is not promised.

The state records actual sources, settings, generated headers, config,
kernel binaries, external symbol tables, and generated object/module/command
hashes. The selected mode retains strict outside-target and export checks.
Aston external objects generated in `kernel_platform/vendor` (outside
`out`) are snapshotted under the cache. Logs report unchanged versus
rebuilt/new external object counts. Successful full builds and modules-only
builds that pass the strict CRC/vermagic audit can write a new immutable v3
cache; selected, kernel and DTB builds do not publish caches. A modules-only
cache is not a full release or partition certification. If source inputs changed
during modules-only compilation, unbuilt DTB products are invalidated before
sealing so a later full build cannot reuse stale overlays. Full packaging
and audits run anew on each full build. Legacy/v2 caches can seed full/kernel
builds during migration, never partial builds. GitHub manages eviction and
there is no preemptive deletion of older remote caches.

Ccache remains capped at 5 GB, with compression enabled and per-run
statistics printed to the log. Previous full caches remain intact; a
legacy cache can seed default full/kernel builds during migration.

The two optional distribution inputs preserve the original behavior by
default. Disable duplicate artifact upload to keep DIST_DIR and debug kit
without uploading separate copies. Disable the Telegram debug ZIP for
development runs if only the normal notification is needed. Telegram ZIP
compression is faster and remains lossless.

The strict partial module audit checks known imported CRCs and vermagic;
it is not a full type-layout comparison, partition dependency validation,
or proof that boot/recovery will work. Use a complete full build and device
tests before distributing any new kernel or modules.
