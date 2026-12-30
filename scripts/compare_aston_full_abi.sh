#!/usr/bin/env bash
# Report full vmlinux-to-vmlinux DWARF ABI comparison, not device/recovery certification.
set -euo pipefail
[[ $# == 3 ]] || { echo "usage: $0 old-vmlinux new-vmlinux report-dir" >&2; exit 2; }
old=$1
new=$2
dir=$3
mkdir -p "$dir"
report="$dir/aston-full-abi.txt"
status="$dir/aston-full-abi.status"
if ! command -v abidiff >/dev/null 2>&1 || ! command -v readelf >/dev/null 2>&1; then
  echo 'UNAVAILABLE: abidiff or readelf missing' > "$status"
  exit 0
fi
for elf in "$old" "$new"; do
  if [[ ! -s "$elf" ]] ||
     ! readelf -h "$elf" 2>/dev/null | grep -q 'Machine:.*AArch64' ||
     ! readelf -SW "$elf" 2>/dev/null | grep -E ' \.(z?debug_info) ' >/dev/null; then
    echo 'UNAVAILABLE: AArch64 ELF or DWARF data missing' > "$status"
    exit 0
  fi
done
rc=0
timeout 600 abidiff "$old" "$new" > "$report" 2>&1 || rc=$?
# libabigail exit status is a bit mask: 1/2 errors, 4 changes, 8 incompatible.
if ((rc > 15 || (rc & 3) != 0)); then
  echo "ERROR: abidiff did not complete (exit $rc)" > "$status"
elif ((rc & 8)); then
  echo "DIFFERENCES: incompatible ABI changes reported (exit $rc)" > "$status"
elif ((rc & 4)); then
  echo "DIFFERENCES: ABI changes reported (exit $rc)" > "$status"
elif ((rc == 0)); then
  echo 'PASS: no ABI differences reported by abidiff' > "$status"
else
  echo "ERROR: unexpected abidiff exit $rc" > "$status"
fi
