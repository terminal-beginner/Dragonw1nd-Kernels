#!/usr/bin/env bash
# Compare compiled GKI vmlinux ELF type information; never certify device/recovery.
set -euo pipefail
[[ $# == 3 ]] || { echo "usage: $0 old-vmlinux new-vmlinux report-dir" >&2; exit 2; }
old=$1
new=$2
dir=$3
mkdir -p "$dir"
report="$dir/aston-full-abi.txt"
status="$dir/aston-full-abi.status"
btf_report="$dir/aston-full-abi-btf.txt"
btf_status="$dir/aston-full-abi-btf.status"
rm -f -- "$report" "$btf_report" "$btf_status"
if ! command -v abidiff >/dev/null 2>&1 || ! command -v readelf >/dev/null 2>&1; then
  echo 'UNAVAILABLE: abidiff or readelf missing' > "$status"
  exit 0
fi
for elf in "$old" "$new"; do
  if [[ ! -s "$elf" ]] ||
     ! readelf -h "$elf" 2>/dev/null | grep 'Machine:.*AArch64' >/dev/null; then
    echo 'UNAVAILABLE: AArch64 ELF missing' > "$status"
    exit 0
  fi
done

# libabigail exit status is a bit mask: 1/2 errors, 4 changes, 8 incompatible.
record_result() {
  local mode=$1 rc=$2 output=$3
  if ((rc > 15 || (rc & 3) != 0)); then
    echo "ERROR: $mode abidiff did not complete (exit $rc)" > "$output"
  elif ((rc & 8)); then
    echo "DIFFERENCES: incompatible $mode ABI changes reported (exit $rc)" > "$output"
  elif ((rc & 4)); then
    echo "DIFFERENCES: $mode ABI changes reported (exit $rc)" > "$output"
  elif ((rc == 0)); then
    echo "PASS: no $mode ABI differences reported by abidiff" > "$output"
  else
    echo "ERROR: unexpected $mode abidiff exit $rc" > "$output"
  fi
}

dwarf_ok=true
for elf in "$old" "$new"; do
  if ! readelf -SW "$elf" 2>/dev/null | grep -E ' \.(z?debug_info) ' >/dev/null; then
    dwarf_ok=false
  fi
done
if [[ "$dwarf_ok" == true ]]; then
  rc=0
  timeout 600 abidiff "$old" "$new" > "$report" 2>&1 || rc=$?
  record_result DWARF "$rc" "$status"
else
  echo 'UNAVAILABLE: DWARF data missing' > "$status"
fi

# Do not suppress a real DWARF difference, or call BTF a full DWARF pass.
if ! grep -Eq '^(ERROR|UNAVAILABLE):' "$status"; then
  exit 0
fi
help=$(abidiff --help 2>&1 || true)
if ! grep -Eq -- '(^|[[:space:]])--btf([[:space:]=,]|$)' <<< "$help"; then
  echo 'UNAVAILABLE: installed abidiff has no BTF reader option' > "$btf_status"
  exit 0
fi
for elf in "$old" "$new"; do
  if ! readelf -SW "$elf" 2>/dev/null | grep -E ' \.BTF ' >/dev/null; then
    echo 'UNAVAILABLE: BTF section missing' > "$btf_status"
    exit 0
  fi
done
rc=0
timeout 600 abidiff --btf "$old" "$new" > "$btf_report" 2>&1 || rc=$?
record_result BTF "$rc" "$btf_status"
# Keep the DWARF result independently visible; BTF coverage is not identical.
cat "$btf_status"
