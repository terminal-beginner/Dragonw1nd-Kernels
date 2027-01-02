#!/usr/bin/env bash
# Package only the freshly built GKI Image for an opt-in kernel-only test.
set -euo pipefail
[[ "${BUILD_MODE:-}" == kernel && "${CODENAME:-}" == aston && "${TREE:-}" == mixed &&
   "${kernelversion:-}" == 5.15.227 ]] || {
  echo "::error::Kernel-only AK3 is restricted to Aston mixed 5.15.227"
  exit 1
}
: "${DIST_DIR:?}" "${GITHUB_WORKSPACE:?}" "${RUNNER_TEMP:?}"
dist="$(realpath "$DIST_DIR")"
image="$dist/partial/Image"
template="$GITHUB_WORKSPACE/AnyKernel3"
[[ -s "$image" && -f "$image" && ! -L "$image" ]] || {
  echo "::error::Current kernel-only Image missing"; exit 1;
}
# Do not consume a cached full-build Image or any modules/DTBOs.
stage="$(mktemp -d "$RUNNER_TEMP/aston-ak3.XXXXXX")"
trap 'rm -rf -- "$stage"' EXIT
mkdir -p "$stage/payload" "$dist/kernel-only-ak3"
payload="$stage/payload"
for name in META-INF tools anykernel.sh LICENSE banner; do
  [[ -e "$template/$name" ]] || { echo "::error::AK3 template missing $name"; exit 1; }
  cp -a -- "$template/$name" "$payload/"
done
[[ -f "$payload/META-INF/com/google/android/update-binary" &&
   -f "$payload/tools/ak3-core.sh" && -f "$payload/anykernel.sh" ]] || exit 1
# Reject installer templates that enable module/systemless modification.
grep -qx 'do.modules=0' "$payload/anykernel.sh"
grep -qx 'do.systemless=0' "$payload/anykernel.sh"
grep -qx 'block=boot' "$payload/anykernel.sh"
# Require the known boot-only installer entry point, and add an Aston guard
# after the AK3 core is loaded so abort/ui_print are available.
python3 - "$payload/anykernel.sh" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1])
s = p.read_text()
anchor = ". tools/ak3-core.sh\n"
if s.count(anchor) != 1:
    raise SystemExit("Unexpected AK3 template; refusing to package")
guard = r"""
# Experimental kernel-only artifact; keep existing matched modules/partitions.
if ! grep -Eq '(^|[[:space:]])oplusboot\.prjname=23861([[:space:]]|$)' /proc/cmdline 2>/dev/null &&
   ! grep -Eq '^androidboot\.prjname[[:space:]]*=[[:space:]]*"23861"[[:space:]]*$' /proc/bootconfig 2>/dev/null &&
   [ "$(getprop ro.product.device)" != aston ] &&
   [ "$(getprop ro.product.vendor.device)" != aston ]; then
    abort "Kernel-only test package: requires OnePlus 12R (aston)"
fi
ui_print "Kernel-only TEST: use only with verified matching kernel modules."
ui_print "No full ABI, module or recovery certification was performed."
"""
p.write_text(s.replace(anchor, anchor + guard, 1))
PY
cp -- "$image" "$payload/Image"
cmp -s "$image" "$payload/Image"
# No optional directories or cached images are included.
output="$dist/kernel-only-ak3/AK3-aston-kernel-only-TEST.zip"
( cd "$payload" && zip -q -r "$stage/AK3.zip" Image anykernel.sh META-INF tools LICENSE banner )
unzip -tq "$stage/AK3.zip"
mv -f -- "$stage/AK3.zip" "$output"
echo "Kernel-only experimental AK3 prepared: $output"
