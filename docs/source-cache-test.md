# Aston source cache experiment

Use the workflow branch Fresh16-5.15.227-power-backports-test with OP12R,
OOS16_CUSTOM_227, the identically named source profile and release_type=none.

- **resync** (default): restore previous Git metadata, fetch current manifest
  / moving refs, and build the selected commits. Immutable dependency SHAs
  already in the cache need no fetch.
- **cached**: replay the exact stored manifest project HEADs via local-only
  repo sync. Dependencies reuse their last snapshot for the selected ref.
  A missing cache or newly selected dependency ref needs a network fetch.
  A corrupt/incomplete source snapshot fails rather than silently resolving
  a different source. Use resync or fresh to recover.
- **fresh**: bypass both source/dependency caches, retain existing compiler
  and incremental build cache behavior.

Source cache holds .repo only, including Git objects and source lock; not the
checked-out tree, out, or dist. Dependencies store only their Git metadata
(including KernelSU submodule objects), not their patched working files.
Identical revision snapshot keys are not saved again. Changed snapshots may
coexist until GitHub cache eviction; default repository cache storage is shared
with compilation caches. Do not cache credentials or private toolchain data.
External compiler setup, manager APK downloads and legacy BBG setup are
unchanged; modern GKI BBG checkout is cached.

The build summary reports source restore/sync elapsed seconds, source Git
metadata size, dependency commits/fetch status and elapsed time, and
dependency cache size. Compare first cold resync, second cached, and third
resync without source changes using the same build scope and settings.
Compare source/setup timings separately from total runtime and ccache stats;
initial cache uploads cost time.

Offline tests: python3 -m unittest discover -s scripts/tests -p test_source_cache.py -v
A real GitHub-hosted repo-sync/build run is still required to validate runner
layout, actual archive size, toolchain and compilation compatibility.
