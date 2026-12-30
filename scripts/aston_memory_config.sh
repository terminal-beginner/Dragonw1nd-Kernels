#!/usr/bin/env bash
# Configure/check matching Aston 5.15.227 GKI and MSM feature flags.
set -euo pipefail
[[ $# == 4 ]] || { echo "usage: $0 set|check scripts/config .config off|list_lru|tlb|both" >&2; exit 2; }
action=$1
config_tool=$2
config_file=$3
mode=$4
[[ -f "$config_file" ]] || { echo "Missing config: $config_file" >&2; exit 2; }
case "$mode" in
  off) list=n; tlb=n ;;
  list_lru) list=y; tlb=n ;;
  tlb) list=n; tlb=y ;;
  both) list=y; tlb=y ;;
  *) echo "Unknown profile: $mode" >&2; exit 2 ;;
esac
set_option() {
  local name=$1 value=$2
  if [[ "$value" == y ]]; then
    "$config_tool" --file "$config_file" -e "$name"
  else
    "$config_tool" --file "$config_file" -d "$name"
  fi
}
check_option() {
  local name=$1 value=$2 expected
  if [[ "$value" == y ]]; then
    expected="CONFIG_$name=y"
    grep -qxF "$expected" "$config_file" || {
      echo "Required config did not resolve: $expected" >&2; return 1;
    }
  else
    if grep -qE "^CONFIG_${name}=" "$config_file"; then
      echo "Expected disabled config: $name" >&2; return 1
    fi
  fi
}
case "$action" in
  set)
    # Unprivileged BPF starts at reversible value 2; privileged BPF is kept.
    set_option BPF_UNPRIV_DEFAULT_OFF y
    set_option LIST_LRU_DYNAMIC_MEMCG "$list"
    set_option ARM64_RECLAIM_TLB_BATCH "$tlb"
    ;;
  check)
    check_option BPF_SYSCALL y
    check_option BPF_UNPRIV_DEFAULT_OFF y
    check_option LIST_LRU_DYNAMIC_MEMCG "$list"
    check_option ARM64_RECLAIM_TLB_BATCH "$tlb"
    printf 'Aston profile %s: list_lru=%s tlb=%s BPF default-off=yes\n' "$mode" "$list" "$tlb"
    ;;
  *) echo "Unknown operation: $action" >&2; exit 2 ;;
esac
