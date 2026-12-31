#!/usr/bin/env bash
# Independent Android STG ELF/DWARF comparison of exported GKI interfaces.
# The binary and libraries are pinned to an official AOSP build-tools commit.
set -euo pipefail
[[ $# == 3 ]] || { echo "usage: $0 old-vmlinux new-vmlinux report-dir" >&2; exit 2; }
old=$1
new=$2
dir=$3
mkdir -p "$dir"
status="$dir/aston-full-abi-stg.status"
report="$dir/aston-full-abi-stg.txt"
rm -f -- "$report"
echo 'ERROR: STG setup or comparison did not finish' > "$status"
for elf in "$old" "$new"; do
    if [[ ! -s "$elf" ]] ||
       ! readelf -h "$elf" | grep 'Machine:.*AArch64' >/dev/null ||
       ! readelf -SW "$elf" | grep -E ' \.(z?debug_info) ' >/dev/null ||
       ! readelf -SW "$elf" | grep -E ' __ksymtab_strings ' >/dev/null; then
        echo 'ERROR: missing AArch64 ELF, DWARF or kernel export table' > "$status"
        exit 2
    fi
done

tools=$(mktemp -d)
trap 'rm -rf -- "$tools"' EXIT
mkdir -p "$tools/bin" "$tools/lib64"
base='https://android.googlesource.com/kernel/prebuilts/build-tools/+/4602768d71ad9e87cd50c087694c4248b8789c8d/linux-x86'

fetch() {
    local path=$1 expected=$2
    curl --fail --silent --show-error --location --retry 3 --retry-all-errors \
        --max-time 120 "$base/$path?format=TEXT" | base64 --decode > "$tools/$path"
    [[ "$(git hash-object "$tools/$path")" == "$expected" ]] || {
        echo "AOSP blob hash mismatch: $path" >&2
        return 1
    }
}

fetch bin/stgdiff b45275ba1ad17af6928bd530ca4fe6624aac6734
fetch lib64/libc%2B%2B.so ff78ec59f6e86314a4760a38af8d7901ca7f1ed3
mv "$tools/lib64/libc%2B%2B.so" "$tools/lib64/libc++.so"
fetch lib64/libdw.so 54555353be57fea0ef787d785ab7122c61cc54f6
fetch lib64/libelf.so 2404753cdf64c05bdd8a8592b8fccf661b431f78
fetch lib64/libz-host.so 6a5ef2b806f741adf9a0637cac954ab890a8b92a
chmod 0755 "$tools/bin/stgdiff"
printf '%s\n' 'AOSP build-tools commit: 4602768d71ad9e87cd50c087694c4248b8789c8d' > "$dir/stg-tool-source.txt"

rc=0
LD_LIBRARY_PATH="$tools/lib64${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    timeout 900 "$tools/bin/stgdiff" --elf "$old" --elf "$new" \
    --format short --output - > "$report" 2>&1 || rc=$?

case "$rc" in
    0) echo 'PASS: no exported GKI ELF/DWARF ABI differences reported by STG' > "$status";;
    4) echo 'DIFFERENCES: exported GKI ELF/DWARF ABI changes reported by STG' > "$status";;
    *) echo "ERROR: STG ELF/DWARF comparison did not complete (exit $rc)" > "$status";;
esac
cat "$status"
exit "$rc"
