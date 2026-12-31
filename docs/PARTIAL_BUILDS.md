# Build scopes and caching

The default `full` mode retains the existing build, ABI inventory, DLKM audit
(when partition compilation is enabled), release and Telegram distribution.

For Aston / OOS16_CUSTOM_227 only, use `release_type: none` for partial modes.
Partial artifacts are **compile-only**, never published to GitHub Releases or
Telegram as flashable packages. `compile_dlkm` is only used by full builds.
AFDO paths are accepted in every mode. Full/kernel builds retain the existing
GKI AutoFDO configuration; module/selected/DTB builds reuse a full GKI built
with the exact same AFDO profile bytes. MSM/vendor compilation retains the
existing full-build flags (no new profile applied to vendor modules).
The profile SHA256 participates in cache selection and provenance checks.

| Mode | Outputs / behavior |
| --- | --- |
| full | Existing GKI, MSM, Oplus/QCOM modules, DTBs and packaging |
| kernel | GKI Image/Image.gz/Image.lz4, vmlinux, config and layout-only report |
| modules | Reuse matching GKI; compile MSM and ordered Oplus/QCOM modules, strict CRC/vermagic audit, archives of new .ko files |
| selected | One exact existing external vendor build-list directory; reuse matching GKI/MSM state and cached dependency exports |
| dtb | Reuse matching GKI; compile MSM DTBs and vendor overlays, DTB archive |

Run one successful **full** build on the same branch and matching build
settings first to populate a new immutable full-build cache. The build log
must not warn that reusable provenance could not be captured or sealed.
A cache miss or mismatch fails closed for modules/selected/DTB modes. A
selected path must match an existing external build-list entry, for example
`vendor/qcom/opensource/bt-kernel` (not an arbitrary shell command). Shared
source changes or export changes require a wider modules/full build.

The state records actual source contents (not just mtimes), compiler and
build settings, generated headers, configuration, kernel binaries and symbol
tables. The selected mode checks nonselected vendor source and existing
external symbol tables; its exports must remain unchanged. Partial results
never overwrite a full-build cache. A full build writes a new cache key
only after its existing audits and artifact creation finish. GitHub manages
cache eviction; there is no preemptive deletion of the previous cache.

Aston's external objects generated at `kernel_platform/vendor` (outside
`out`) are snapshotted under the full cache. A subsequent full build only
restores those objects when actual source/settings and cached kernel inputs
match, and rechecks dependency inputs before ordered external compilation.
Selected builds restore the matching dependency state and force the selected
objects to compile. Modules-only always rebuilds the ordered external set.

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
