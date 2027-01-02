#!/usr/bin/env bash
set -euo pipefail

if [[ -f "${BUILD_CONFIG}" ]]; then
  echo "::debug:: Inheriting build config: ${BUILD_CONFIG}"
  set -a
    . ${BUILD_CONFIG}
  set +a
fi

function _line() {
  # printf '%*s\n' "$(tput cols)" '' | tr ' ' '='
  printf '%*s\n' "80" '' | tr ' ' '='
}

function _configs() {
  if [[ -v CONFIGS_GKI  && "${KERNEL_DIR}" == "common" ]]; then
    if [[ "${TREE}" == "monolithic" ]]; then
      echo "${CONFIGS_GKI[@]} kernel.config modules.config"
    else
      echo "${CONFIGS_GKI[@]} kernel.config"
    fi
  elif [[ -v CONFIGS_MSM  && "${KERNEL_DIR}" == "msm-kernel" ]]; then
    echo "${CONFIGS_MSM[@]} modules.config"
  else
    local -a CONFIGS

    if [[ -z "${BASE_DEFCONFIG:-}" ]]; then
      CONFIGS=("gki_defconfig")
    else
      CONFIGS=("${BASE_DEFCONFIG}")
    fi

    if [[ -f "${ROOT_DIR}/${KERNEL_DIR}/arch/arm64/configs/vendor/${CODENAME}_GKI.config" ]]; then
      CONFIGS+=("vendor/${CODENAME}_GKI.config")
    elif [[ -f "${ROOT_DIR}/${KERNEL_DIR}/arch/arm64/configs/vendor/${SOC}_GKI.config" ]]; then
      CONFIGS+=("vendor/${SOC}_GKI.config")
    fi

    if [[ -f "${ROOT_DIR}/${KERNEL_DIR}/arch/arm64/configs/vendor/oplus/${SOC}_GKI.config" ]]; then
      CONFIGS+=("vendor/oplus/${SOC}_GKI.config")
    fi

    if [[ -f "${ROOT_DIR}/${KERNEL_DIR}/arch/arm64/configs/vendor/${SOC}_perf.config" ]]; then
      CONFIGS+=("vendor/${SOC}_perf.config")
    fi

    if [[ -f "${ROOT_DIR}/${KERNEL_DIR}/arch/arm64/configs/vendor/${SOC}_oplus_common.config" ]]; then
      CONFIGS+=("vendor/${SOC}_oplus_common.config")
    fi

    if [[ -f "${ROOT_DIR}/${KERNEL_DIR}/arch/arm64/configs/vendor/debugfs.config" ]]; then
      CONFIGS+=("vendor/debugfs.config")
    fi

    if [[ "${TREE}" == "monolithic" ]]; then
      CONFIGS+=( "kernel.config" "modules.config" )
    else
      if [[ "${KERNEL_DIR}" == "common" ]]; then
        CONFIGS+=("kernel.config")
      else
        CONFIGS+=("modules.config")
      fi
    fi

    echo "${CONFIGS[@]}"

  fi
}

function set_localversion() {
  # LOCALVERSION branding
    if [[ -n "${CUSTOM_LOCALVERSION:-}" ]]; then
      : > "${KERNEL_DIR}/.scmversion"
      ${KERNEL_DIR}/scripts/config --file "${OUT}/.config" \
        --set-str LOCALVERSION "-${ANDROID_RELEASE}-${CUSTOM_LOCALVERSION}" \
        -d LOCALVERSION_AUTO
      sed -i 's/scm_version="$(scm_version --short)"/scm_version=""/' ${KERNEL_DIR}/scripts/setlocalversion
      echo "::note:: Custom branding applied to config"
    else
      ${KERNEL_DIR}/scripts/config --file "${OUT}/.config" \
        -e LOCALVERSION_AUTO
    fi
}

function set_lto() {
  echo "Modifying LTO mode to '${BUILD_INPUT_LTO}'"

  if [[ "${BUILD_INPUT_LTO}" == "none" ]]; then
    ${KERNEL_DIR}/scripts/config --file ${OUT}/.config \
      -d LTO_CLANG \
      -e LTO_NONE \
      -d LTO_CLANG_THIN \
      -d LTO_CLANG_FULL \
      -d THINLTO \
      --set-val FRAME_WARN 0
  elif [[ "${BUILD_INPUT_LTO}" == "thin" ]]; then
    ${KERNEL_DIR}/scripts/config --file ${OUT}/.config \
      -e LTO_CLANG \
      -d LTO_NONE \
      -e LTO_CLANG_THIN \
      -d LTO_CLANG_FULL \
      -e THINLTO
  else
    ${KERNEL_DIR}/scripts/config --file ${OUT}/.config \
      -e LTO_CLANG \
      -d LTO_NONE \
      -d LTO_CLANG_THIN \
      -e LTO_CLANG_FULL \
      -d THINLTO
  fi

  # Optimize level config and flags
  if [[ "${BUILD_INPUT_OPTIMIZE_LEVEL}" == "O3" ]]; then
    ${KERNEL_DIR}/scripts/config --file ${OUT}/.config \
      -d CC_OPTIMIZE_FOR_PERFORMANCE \
      -e CC_OPTIMIZE_FOR_PERFORMANCE_O3
  else
    ${KERNEL_DIR}/scripts/config --file ${OUT}/.config \
      -e CC_OPTIMIZE_FOR_PERFORMANCE \
      -d CC_OPTIMIZE_FOR_PERFORMANCE_O3
  fi

  ( cd ${OUT} && make "${MAKE_FLAGS[@]}" O="${OUT}" olddefconfig ) 
}

# Preserve the existing GKI-only AutoFDO configuration/flag behavior.
# Both the cache key and sealed state must describe this same profile content.
function use_afdo_profile() {
  echo "Using AutoFDO profile from ${AFDO_PROFILE}"
  ${KERNEL_DIR}/scripts/config --file "${OUT}/.config" --enable CONFIG_AUTOFDO_CLANG
  ( cd "${OUT}" && make "${MAKE_FLAGS[@]}" O="${OUT}" olddefconfig )
  AFDO_FLAG="CLANG_AUTOFDO_PROFILE=${AFDO_PROFILE}"
}

# mlgo support ; note: dont set mlgo if KCFLAGS is already set to honor
#                      build config flags since a lot of customization
#                      can be done here depending on the toolchain used
if [[ "${BUILD_INPUT_MLGO}" == "true"  && -z "${KCFLAGS:-}" ]]; then
  export KCFLAGS="-mllvm -regalloc-enable-advisor=release"
fi

# cpu tuning support ; define in build_config or device json
if [[ -n "${CPU_TUNE:-}" ]]; then
  export KCFLAGS="${KCFLAGS:-} -mtune=${CPU_TUNE}"
fi

# debug
if [[ -n "${KCFLAGS:-}" ]]; then
  echo "KCFLAGS: ${KCFLAGS}"
fi

function configure_aston_options() {
  local mode="${ASTON_MEMORY_EXPERIMENTS:-off}"
  if [[ "${CODENAME}" != "aston" || "${kernelversion:-}" != "5.15.227" ]]; then
    [[ "$mode" == "off" ]] || { echo "::error::Aston memory profile requires 5.15.227"; return 1; }
    return 0
  fi

  bash "${GITHUB_WORKSPACE}/scripts/aston_memory_config.sh" set "${KERNEL_DIR}/scripts/config" "${OUT}/.config" "$mode"
  ( cd "${OUT}" && make "${MAKE_FLAGS[@]}" O="${OUT}" olddefconfig )
  bash "${GITHUB_WORKSPACE}/scripts/aston_memory_config.sh" check "${KERNEL_DIR}/scripts/config" "${OUT}/.config" "$mode"
}

# end of utility functions

cd "${ROOT_DIR}"
export KERNEL_DIR="common"

# Allow build.config to override MAKE_FLAGS
if [[ ! -v MAKE_FLAGS ]]; then
  MAKE_FLAGS+=(
    -j$(nproc --all)
    LLVM=1
    ARCH=arm64
    DTC=$(which dtc)
    DEPMOD=depmod
    HOSTCC="ccache clang"
    HOSTCXX="ccache clang++"
    CC="ccache clang"
  )
fi

BUILD_MODE="${BUILD_MODE:-full}"
PARTIAL_DIR="${DIST_DIR}/partial"
STATE_FILE="${OUT_DIR}/aston-full-build-state.json"
STATE_CAPTURE="${RUNNER_TEMP}/aston-build-source-${GITHUB_RUN_ID}.json"
STATE_TOOL="${GITHUB_WORKSPACE}/scripts/partial_build_state.py"
SELECTED_PATH=""
if [[ "$BUILD_MODE" != full ]]; then
  [[ "${CODENAME}" == aston && "${TREE}" == mixed && "${kernelversion:-}" == 5.15.227 ]] || {
    echo "::error::Partial build requires Aston mixed 5.15.227"
    exit 1
  }
  mkdir -p "$PARTIAL_DIR"
  printf 'mode=%s\nCompile-only output: not a flashable release, full KMI or boot/recovery certification.\n' "$BUILD_MODE" > "$PARTIAL_DIR/BUILD_SCOPE.txt"
fi
if [[ "$BUILD_MODE" == selected ]]; then
  SELECTED_PATH="${SELECTED_MODULE#../}"
  SELECTED_PATH="${SELECTED_PATH#vendor/}"
  [[ -n "$SELECTED_PATH" && "$SELECTED_PATH" != /* &&
     "$(realpath -e "${ROOT_DIR}/../vendor/$SELECTED_PATH")" == "$(realpath -e "${ROOT_DIR}/../vendor")/"* ]] || {
    echo "::error::Selected module is not an existing vendor directory"; exit 1;
  }
fi
AFDO_PROFILE=""
AFDO_PROFILE_SHA=""
if [[ -n "${BUILD_INPUT_AFDO}" ]]; then
  AFDO_PROFILE="$(realpath -e "${KERNEL_KIT}/device/${CODENAME}-${OS_SHORT}/${BUILD_INPUT_AFDO}")"
  [[ -s "$AFDO_PROFILE" && -f "$AFDO_PROFILE" ]] || { echo "::error::AutoFDO profile missing or empty"; exit 1; }
  AFDO_PROFILE_SHA=$(sha256sum < "$AFDO_PROFILE" | cut -d' ' -f1)
fi
[[ "$AFDO_PROFILE_SHA" == "${BUILD_AFDO_SHA256:-}" ]] || {
  echo "::error::AutoFDO profile differs from cache lookup; restart the build"; exit 1;
}
STATE_FLAGS=()
for flag in "${MAKE_FLAGS[@]}"; do
  [[ "$flag" =~ ^-j[0-9]+$ ]] || STATE_FLAGS+=("$flag")
done
STATE_ARGS=(--root "$ROOT_DIR" --out "$OUT_DIR" --state "$STATE_FILE" --capture "$STATE_CAPTURE"
            --build-config "$BUILD_CONFIG" --variant "$BUILD_CACHE_VARIANT"
            --flags "$(printf '%q ' "${STATE_FLAGS[@]}")" --afdo-sha256 "$AFDO_PROFILE_SHA")
RESTORED_EXTERNAL=false
SKIP_EXTERNAL_COMPILE=false
OBJECT_STATS="${RUNNER_TEMP}/aston-external-objects-${GITHUB_RUN_ID}.json"
rm -f "$OBJECT_STATS"
if [[ "$BUILD_MODE" =~ ^(full|modules)$ && "${CODENAME}" == aston && "${TREE}" == mixed && "${kernelversion:-}" == 5.15.227 ]]; then
  # The external cache destination must be generated output, not an existing
  # source tree. A nonempty destination at entry is not ours to clean.
  if [[ -L "${ROOT_DIR}/vendor" || ( -e "${ROOT_DIR}/vendor" && ! -d "${ROOT_DIR}/vendor" ) ]]; then
    echo "::error::Unsafe external output destination"; exit 1
  fi
  if [[ -d "${ROOT_DIR}/vendor" && -n "$(find "${ROOT_DIR}/vendor" -mindepth 1 -print -quit)" ]]; then
    echo "::error::External output destination already contains files; refusing to overwrite"; exit 1
  fi
  rm -f "$STATE_CAPTURE"
  OLD_STATE="${RUNNER_TEMP}/aston-old-state-${GITHUB_RUN_ID}.json"
  rm -f "$OLD_STATE"
  if [[ -s "$STATE_FILE" ]]; then cp "$STATE_FILE" "$OLD_STATE"; fi
  if [[ "$BUILD_MODE" == modules ]]; then
    python3 "$STATE_TOOL" verify "${STATE_ARGS[@]}" --mode modules
    echo "Reusing full-compatible run $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_id"])' "$STATE_FILE")" | tee -a "$PARTIAL_DIR/BUILD_SCOPE.txt"
  else
    # Never retain an older seal when a new full build is in progress.
    rm -f "$STATE_FILE"
  fi
  if ! python3 "$STATE_TOOL" capture "${STATE_ARGS[@]}"; then
    rm -f "$STATE_CAPTURE"
    echo "::warning::Could not capture incremental provenance; external build will run clean"
  fi
  if [[ -s "$STATE_CAPTURE" && -s "$OLD_STATE" ]]; then
    if python3 "$STATE_TOOL" restore-full-external "${STATE_ARGS[@]}" --state "$OLD_STATE" --object-stats "$OBJECT_STATS"; then
      RESTORED_EXTERNAL=true
      echo "Matching external object cache restored; Kbuild will process changed dependencies"
    else
      python3 "$STATE_TOOL" discard-external "${STATE_ARGS[@]}"
      echo "External modules will be compiled clean in existing dependency order"
    fi
  else
    python3 "$STATE_TOOL" discard-external "${STATE_ARGS[@]}"
  fi
  # Avoid a duplicate local snapshot during compilation. A new seal is
  # published only after the current build/audit has succeeded.
  rm -rf -- "${OUT_DIR}/aston-external-cache"
elif [[ "$BUILD_MODE" =~ ^(selected|dtb)$ ]]; then
  python3 "$STATE_TOOL" verify "${STATE_ARGS[@]}" --mode "$BUILD_MODE" --target "$SELECTED_PATH"
  echo "Reusing full-compatible run $(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_id"])' "$STATE_FILE")" | tee -a "$PARTIAL_DIR/BUILD_SCOPE.txt"
fi

MAKE_GOALS="Image Image.gz Image.lz4 modules"
[[ "$BUILD_MODE" != kernel ]] || MAKE_GOALS="Image Image.gz Image.lz4"
if [[ "${TREE}" == "monolithic" ]]; then
  MAKE_GOALS+=" dtbs"
fi
# Force /__symbols__ generation for all DTB[O]s
export DTC_FLAGS="-@ -q"
export MSM_ARCH="${SOC}"

dtb_types="${MSM_ARCH}-"
if [[ "${DT_OVERLAY_SUPPORT:-1}" == "1" ]]; then
  dtb_types="${dtb_types}overlays-"
fi
export DTB_TYPES="${dtb_types}"

OUT="${OUT_DIR}/gki-kernel"
MODULES_ARCHIVE=gki-modules.tar.gz

_line

if [[ -n "${PRE_DEFCONFIG_CMDS:-}" ]]; then
    echo -e "::debug:: Evaluating PRE_DEFCONFIG_CMDS inside $(pwd)"
    set -x
    eval "${PRE_DEFCONFIG_CMDS}"
    set +x
fi

SECONDS=0
echo " Setting up for build"
set -x
( cd "${KERNEL_DIR}" && make "${MAKE_FLAGS[@]}" O="${OUT}" $(_configs) )
set +x
_line

set_localversion

( cd "${OUT}" && echo "gki_kernel_release=$(make "${MAKE_FLAGS[@]}" O="${OUT}" -s kernelrelease)" >> "${GITHUB_ENV}" )

set -x
set_lto
set +x
_line

if [[ -n "${BUILD_INPUT_AFDO}" ]]; then
  use_afdo_profile
  _line
else
  AFDO_FLAG=""
fi

if [[ -n "${POST_DEFCONFIG_CMDS:-}" ]]; then
    echo -e "::debug:: Evaluating POST_DEFCONFIG_CMDS inside $(pwd)"
    set -x
    eval "${POST_DEFCONFIG_CMDS}"
    set +x
fi

# The same feature flags are applied to GKI and mixed MSM configs.
configure_aston_options

if [[ "$BUILD_MODE" =~ ^(full|modules)$ && -s "$STATE_CAPTURE" ]]; then
  if ! python3 "$STATE_TOOL" record-gki-config "${STATE_ARGS[@]}"; then
    rm -f "$STATE_CAPTURE"
    echo "::warning::Could not record configured GKI source; no reusable partial state"
  fi
fi
if [[ "$BUILD_MODE" =~ ^(modules|selected|dtb)$ ]]; then
  python3 "$STATE_TOOL" check-files "${STATE_ARGS[@]}"
  echo "Reusing verified GKI vmlinux; skipping GKI image and in-tree module compilation"
else
  echo " Building Kernel"
  set -x
  ( cd "${OUT}" && make "${MAKE_FLAGS[@]}" ${AFDO_FLAG:+"${AFDO_FLAG}"} O="${OUT}" ${MAKE_GOALS} )
  set +x
fi
_line
if [[ "$BUILD_MODE" == kernel ]]; then
  # Only newly requested Image targets, never stale cached module tables.
  for file in Image Image.gz Image.lz4; do
    test -s "${OUT}/arch/arm64/boot/$file"
    cp -p "${OUT}/arch/arm64/boot/$file" "$PARTIAL_DIR/"
  done
  cp -p "${OUT}/vmlinux" "${OUT}/.config" "$PARTIAL_DIR/"
  layout_out=$(mktemp -d "${RUNNER_TEMP}/aston-kernel-inventory.XXXXXX")
  mkdir -p "$layout_out/gki-kernel"
  ln -s "${OUT}/vmlinux" "$layout_out/gki-kernel/vmlinux"
  python3 "${GITHUB_WORKSPACE}/scripts/audit_aston_abi.py" --out-dir "$layout_out" --report "$PARTIAL_DIR/aston-abi-report.json"
  rm -rf "$layout_out"
  echo "Only current GKI Image/layouts; module CRC comparison requires Full Build" >> "$PARTIAL_DIR/BUILD_SCOPE.txt"
  echo "A separate experimental boot-only AK3 may be uploaded; use only with verified matching modules." >> "$PARTIAL_DIR/BUILD_SCOPE.txt"
  echo "duration=${SECONDS}" >> "$GITHUB_OUTPUT"
  exit 0
fi

# The validated both profile is compiled into the shipped kernel.
# For internally selected partial/off profiles, check both in a separate output tree.
if [[ "$BUILD_MODE" == full && "${CODENAME}" == "aston" && "${kernelversion:-}" == "5.15.227" ]]; then
  mkdir -p "${DIST_DIR}/debug"
  printf '%s\n' "${ASTON_MEMORY_EXPERIMENTS:-off}" > "${DIST_DIR}/debug/aston-memory-profile.txt"
  if [[ "${ASTON_MEMORY_EXPERIMENTS:-off}" == "both" ]]; then
    echo "ARM64 experimental full kernel compile: PASS (both enabled)" | tee "${DIST_DIR}/debug/aston-arm64-experimental.status"
  else
  test_out=$(mktemp -d "${OUT_DIR}/aston-arm64-check.XXXXXX")
  if (
    cp "${OUT}/.config" "$test_out/.config" &&
    "${KERNEL_DIR}/scripts/config" --file "$test_out/.config" \
      -e LIST_LRU_DYNAMIC_MEMCG -e ARM64_RECLAIM_TLB_BATCH &&
    make -C "${KERNEL_DIR}" "${MAKE_FLAGS[@]}" O="$test_out" olddefconfig &&
    grep -qx 'CONFIG_LIST_LRU_DYNAMIC_MEMCG=y' "$test_out/.config" &&
    grep -qx 'CONFIG_ARM64_RECLAIM_TLB_BATCH=y' "$test_out/.config" &&
    make -C "${KERNEL_DIR}" "${MAKE_FLAGS[@]}" ${AFDO_FLAG:+"${AFDO_FLAG}"} \
      O="$test_out" mm/list_lru.o mm/memcontrol.o mm/rmap.o
  ) > "${DIST_DIR}/debug/aston-arm64-experimental.log" 2>&1; then
    echo "ARM64 experimental object compile: PASS" | tee "${DIST_DIR}/debug/aston-arm64-experimental.status"
  else
    echo "ARM64 experimental object compile: FAIL (production config unchanged)" | tee "${DIST_DIR}/debug/aston-arm64-experimental.status"
    echo "::warning::ARM64 experimental compile failed; inspect aston-arm64-experimental.log"
  fi
  rm -rf -- "$test_out"
  fi
fi

MAKE_GOALS="modules_install"
MODULES_STAGING_DIR="${OUT_DIR}/gki-kernel/modules_staging"

if [[ "$BUILD_MODE" == full ]]; then
  rm -rf -- "$MODULES_STAGING_DIR"
  echo " Installing kernel modules to staging directory"
  set -x
  ( cd "${OUT}" && make "${MAKE_FLAGS[@]}" O="${OUT}" INSTALL_MOD_STRIP=1 INSTALL_MOD_PATH="${MODULES_STAGING_DIR}" ${MAKE_GOALS} )
  set +x
  _line
fi

FILES=(
  arch/arm64/boot/Image
  arch/arm64/boot/Image.gz
  arch/arm64/boot/Image.lz4
  vmlinux
  vmlinux.symvers
  System.map
  modules.builtin
  modules.builtin.modinfo
)

echo " Copying kernel artifacts to ${DIST_DIR}"
for FILE in "${FILES[@]}"; do
  set -x
  if [[ -f "${OUT}/${FILE}" ]]; then
    cp -p "${OUT}/${FILE}" "${DIST_DIR}"
  else
    echo "WARNING: ${FILE} not found in ${OUT}" >&2
  fi
  set +x
done

_line

# debug kit common defs start
FILES_DEBUG_KIT=(
  .config
  System.map
  Module.symvers
  modules.order
  vmlinux.symvers
  modules.builtin
  modules.builtin.modinfo
  arch/arm64/kernel/vmlinux.lds
  .vmlinux.cmd
  .vmlinux.o.cmd
)
# debug kit common defs end

# debug kit start

DEBUG_KIT="${DIST_DIR}/debug/gki-kernel"
if [[ "$BUILD_MODE" == full && "${TREE}" == "mixed" ]]; then
  mkdir -p "${DEBUG_KIT}"
  echo " Copying debug kit artifacts to ${DEBUG_KIT}"
  for FILE in "${FILES_DEBUG_KIT[@]}"; do
    set -x
    if [[ -f "${OUT}/${FILE}" ]]; then
      cp -p "${OUT}/${FILE}" "${DEBUG_KIT}"
    elif [[ "${FILE}" == ".vmlinux.o.cmd" ]]; then
      echo "Optional link-command record not generated: ${FILE}"
    else
      echo "WARNING: ${FILE} not found in ${OUT}" >&2
    fi
    set +x
  done

  python3 "${ROOT_DIR}/${KERNEL_DIR}/scripts/clang-tools/gen_compile_commands.py" \
  -d "${OUT}" -o "${DEBUG_KIT}/compile_commands.json" || true

  _line
fi
# debug kit end

if [[ "${TREE}" == "monolithic" ]]; then
  INSTALL_DTBS_PATH="${OUT_DIR}/gki-kernel/dtb_staging"
  MAKE_GOALS="dtbs_install"

  echo " Installing dtbs to staging directory (serial to avoid install -D race)"
  set -x
  ( cd "${OUT}" && make "${MAKE_FLAGS[@]}" -j1 O="${OUT}" INSTALL_DTBS_PATH="${INSTALL_DTBS_PATH}" DTB_TYPES="${DTB_TYPES}" ${MAKE_GOALS} )
  set +x
  _line
else

  # GKI archive is only part of a full build.
  if [[ "$BUILD_MODE" == full ]]; then
    (
      MODULES=$(find ${MODULES_STAGING_DIR} -type f -name "*.ko")
      echo " Archiving GKI modules to ${MODULES_ARCHIVE}"
      tar --transform="s,.*/,," -czf ${DIST_DIR}/${MODULES_ARCHIVE} ${MODULES[@]}
    )
  fi

  export KERNEL_DIR="msm-kernel"
  OUT="${OUT_DIR}/msm-kernel"
  MAKE_GOALS="modules dtbs"
  [[ "$BUILD_MODE" != modules ]] || MAKE_GOALS=modules
  [[ "$BUILD_MODE" != dtb ]] || MAKE_GOALS=dtbs
  MAKE_FLAGS+=( KBUILD_MIXED_TREE="${DIST_DIR}" )
  DEBUG_KIT="${DIST_DIR}/debug/msm-kernel"

  if [[ -n "${PRE_DEFCONFIG_CMDS:-}" ]]; then
    echo -e "::debug:: Evaluating PRE_DEFCONFIG_CMDS inside $(pwd)"
    set -x
    eval "${PRE_DEFCONFIG_CMDS}"
    set +x
  fi

  echo " Setting up for build"
  set -x
  ( cd "${KERNEL_DIR}" && make "${MAKE_FLAGS[@]}" O="${OUT}" $(_configs) )
  set +x
  _line

  ( cd "${OUT}" && echo "msm_kernel_release=$(make "${MAKE_FLAGS[@]}" O="${OUT}" -s kernelrelease)" >> "${GITHUB_ENV}" )

  set_lto
  _line

  if [[ -n "${POST_DEFCONFIG_CMDS:-}" ]]; then
    echo -e "::debug:: Evaluating POST_DEFCONFIG_CMDS inside $(pwd)"
    set -x
    eval "${POST_DEFCONFIG_CMDS}"
    set +x
  fi

  configure_aston_options

  if [[ "$BUILD_MODE" =~ ^(full|modules)$ && -s "$STATE_CAPTURE" ]]; then
    if ! python3 "$STATE_TOOL" record-msm-config "${STATE_ARGS[@]}"; then
      rm -f "$STATE_CAPTURE"
      echo "::warning::Could not record configured MSM source; no reusable partial state"
    fi
  fi
  if [[ "$BUILD_MODE" == selected ]]; then
    python3 "$STATE_TOOL" check-msm-config "${STATE_ARGS[@]}"
    echo "Reusing verified MSM module state; building only selected external directory"
  else
    echo " Building Kernel"
    set -x
    ( cd "${OUT}" && make "${MAKE_FLAGS[@]}" O="${OUT}" ${MAKE_GOALS} )
    set +x
    _line
  fi

  MAKE_GOALS="modules_install"
  MODULES_STAGING_DIR="${OUT_DIR}/msm-kernel/modules_staging"
  if [[ "$BUILD_MODE" =~ ^(modules|selected)$ ]]; then
    MODULES_STAGING_DIR=$(mktemp -d "${RUNNER_TEMP}/aston-modules.XXXXXX")
  fi
  if [[ "$BUILD_MODE" =~ ^(full|modules)$ ]]; then
    if [[ "$BUILD_MODE" == full ]]; then rm -rf -- "$MODULES_STAGING_DIR"; fi
    echo " Installing kernel modules to staging directory"
    set -x
    ( cd "${OUT}" && make "${MAKE_FLAGS[@]}" O="${OUT}" INSTALL_MOD_STRIP=1 INSTALL_MOD_PATH="${MODULES_STAGING_DIR}" ${MAKE_GOALS} )
    set +x
    _line
  fi

  MAKE_GOALS="dtbs_install"
  INSTALL_DTBS_PATH="${OUT_DIR}/msm-kernel/dtb_staging"
  if [[ "$BUILD_MODE" == dtb ]]; then
    INSTALL_DTBS_PATH=$(mktemp -d "${RUNNER_TEMP}/aston-dtbs.XXXXXX")
  fi
  if [[ "$BUILD_MODE" =~ ^(full|dtb)$ ]]; then
    if [[ "$BUILD_MODE" == full ]]; then rm -rf -- "$INSTALL_DTBS_PATH"; fi
    echo " Installing dtbs to staging directory (serial to avoid install -D race)"
    set -x
    ( cd "${OUT}" && make "${MAKE_FLAGS[@]}" -j1 O="${OUT}" INSTALL_DTBS_PATH="${INSTALL_DTBS_PATH}" DTB_TYPES="${DTB_TYPES}" ${MAKE_GOALS} )
    set +x
    _line
  fi
fi

# Rename file name since modules to be archived from now on are either full set of modules (monolithic tress) or devive-kernel modules
MODULES_ARCHIVE=modules.tar.gz


# Exports for external kernel modules
export BOARD_PLATFORM="${SOC}"
export TARGET_BOARD_PLATFORM="${SOC}"

MSM_INSTALL_FLAGS=("${MAKE_FLAGS[@]}")
MAKE_FLAGS+=(
  KERNEL_SRC="${ROOT_DIR}/${KERNEL_DIR}"
)

SELECTED_BUILT=0
if [[ "$BUILD_MODE" =~ ^(full|modules)$ && "$RESTORED_EXTERNAL" == true ]]; then
  if [[ ! -s "$STATE_CAPTURE" ]] || ! python3 "$STATE_TOOL" check-full-external "${STATE_ARGS[@]}" --state "$OLD_STATE"; then
    python3 "$STATE_TOOL" discard-external "${STATE_ARGS[@]}"
    RESTORED_EXTERNAL=false
    echo "Rebuilding external modules: kernel/interface dependency inputs changed"
  elif python3 "$STATE_TOOL" check-unchanged-external "${STATE_ARGS[@]}" --state "$OLD_STATE"; then
    SKIP_EXTERNAL_COMPILE=true
    echo "All source/config/generated inputs unchanged: reuse attested external modules without compile targets"
  fi
fi
EXT_OPLUS=()
if [[ "$BUILD_MODE" != dtb && -f "${ROOT_DIR}/oplus/config/modules.ext.${KERNEL_VERSION}.oplus" ]]; then
  export OPLUS_ARCH_EXTENDS=y
  EXT_OPLUS=($(cat "${ROOT_DIR}/oplus/config/modules.ext.${KERNEL_VERSION}.oplus"))
  if [[ "${SOC_VENDOR:-qcom}" == "qcom" ]]; then
    OPLUS_FLAGS+=(
      CHIPSET_COMPANY=QCOM
      OPLUS_VND_BUILD_PLATFORM="${SOC}"
    )
  fi
fi

if [[ ! -v EXT_MODULES && "${SOC_VENDOR:-qcom}" == "qcom" ]]; then
  EXT_MODULES+=(
    ../vendor/qcom/opensource/mmrm-driver
    ../vendor/qcom/opensource/mm-drivers/hw_fence
    ../vendor/qcom/opensource/mm-drivers/sync_fence
    ../vendor/qcom/opensource/mm-drivers/msm_ext_display
    ../vendor/qcom/opensource/securemsm-kernel
    ../vendor/qcom/opensource/display-drivers
    ../vendor/qcom/opensource/audio-kernel
    ../vendor/qcom/opensource/camera-kernel
    ../vendor/oplus/kernel/explorer
    ../vendor/qcom/opensource/video-driver
    ../vendor/qcom/opensource/graphics-kernel
    ../vendor/qcom/opensource/touch-drivers
    ../vendor/qcom/opensource/dataipa/drivers/platform/msm
    ../vendor/qcom/opensource/datarmnet/core
    ../vendor/qcom/opensource/datarmnet-ext/aps
    ../vendor/qcom/opensource/datarmnet-ext/offload
    ../vendor/qcom/opensource/datarmnet-ext/shs
    ../vendor/qcom/opensource/datarmnet-ext/sch
    ../vendor/qcom/opensource/datarmnet-ext/perf
    ../vendor/qcom/opensource/datarmnet-ext/perf_tether
    ../vendor/qcom/opensource/datarmnet-ext/wlan
    ../vendor/qcom/opensource/eva-kernel
    ../vendor/qcom/opensource/wlan/platform
    ../vendor/qcom/opensource/bt-kernel
    ../vendor/nxp/opensource/driver
    ../vendor/st/opensource/driver
    ../vendor/st/opensource/eSE-driver
    ../vendor/qcom/opensource/wlan/qcacld-3.0/.${QCACLD_DEV_NAME}
  )
fi

echo "EXT_MODULES=${EXT_OPLUS[*]} ${EXT_MODULES[*]}" >> "${GITHUB_ENV}"

# Keep the original Oplus -> QCOM ordering and make/install flags.
# Explicit error returns are required because the first pass can be retried.
build_external_group() {
  local group="$1" EXT_MOD EXT_MOD_REL
  shift
  local -a extra_flags=()
  if [[ "$group" == oplus ]]; then extra_flags=("${OPLUS_FLAGS[@]}"); fi
  echo "Compiling vendor modules ($group, Kbuild incremental)"
  for EXT_MOD in "$@"; do
    [[ "$BUILD_MODE" != dtb ]] || break
    if [[ "$BUILD_MODE" == selected && "${EXT_MOD#../vendor/}" != "$SELECTED_PATH" ]]; then
      continue
    fi
    if [[ ! -d "${ROOT_DIR}/${EXT_MOD}" ]]; then
      echo "WARNING: The following module path does not exist : ${EXT_MOD}" >&2
      continue
    fi
    EXT_MOD_REL=$(realpath -s --relative-to="${KERNEL_DIR}" "${ROOT_DIR}/${EXT_MOD}") || return 1
    mkdir -p "${OUT}/${EXT_MOD_REL}" || return 1
    if [[ "$BUILD_MODE" == selected ]]; then
      python3 "$STATE_TOOL" check-selected-table "${STATE_ARGS[@]}" --selected-table "${OUT}/${EXT_MOD_REL}/Module.symvers" || return 1
    fi
    set -x
    if [[ "$SKIP_EXTERNAL_COMPILE" == true && -n "$(find "${OUT}/${EXT_MOD_REL}" -type f -name '*.ko' -print -quit)" ]]; then
      echo "Reusing unchanged external modules: $EXT_MOD"
    else
      make -C "${EXT_MOD}" M="${EXT_MOD_REL}" "${MAKE_FLAGS[@]}" O="${OUT}" "${extra_flags[@]}" || { set +x; return 1; }
    fi
    local -a install_flags=()
    if [[ "$group" == oplus ]]; then install_flags+=(INSTALL_MOD_DIR="extra/${EXT_MOD}"); fi
    make -C "${EXT_MOD}" M="${EXT_MOD_REL}" "${MAKE_FLAGS[@]}" O="${OUT}" "${extra_flags[@]}" INSTALL_MOD_STRIP=1 INSTALL_MOD_PATH="${MODULES_STAGING_DIR}" "${install_flags[@]}" modules_install || { set +x; return 1; }
    set +x
    if [[ "$BUILD_MODE" == selected ]]; then SELECTED_BUILT=$((SELECTED_BUILT + 1)); fi
  done
  _line
}

build_external_ordered() {
  build_external_group oplus "${EXT_OPLUS[@]}" || return 1
  build_external_group qcom "${EXT_MODULES[@]}" || return 1
}

if [[ "$BUILD_MODE" != dtb ]]; then
  incremental_ok=true
  if ! build_external_ordered; then
    incremental_ok=false
  elif [[ "$RESTORED_EXTERNAL" == true ]] && ! python3 "$STATE_TOOL" check-incremental-exports "${STATE_ARGS[@]}" --state "$OLD_STATE"; then
    incremental_ok=false
  fi
  if [[ "$incremental_ok" == false ]]; then
    if [[ "$RESTORED_EXTERNAL" != true ]]; then
      echo "::error::Ordered external module build failed"
      exit 1
    fi
    echo "::warning::Incremental external pass could not be accepted; retrying once clean in original dependency order"
    python3 "$STATE_TOOL" discard-external "${STATE_ARGS[@]}"
    RESTORED_EXTERNAL=false
    SKIP_EXTERNAL_COMPILE=false
    # Remove any first-pass external staging output, then recreate only the
    # current MSM module staging before running the clean ordered pass.
    rm -rf -- "$MODULES_STAGING_DIR"
    mkdir -p "$MODULES_STAGING_DIR"
    ( cd "$OUT" && make "${MSM_INSTALL_FLAGS[@]}" O="$OUT" INSTALL_MOD_STRIP=1 INSTALL_MOD_PATH="$MODULES_STAGING_DIR" modules_install )
    build_external_ordered
  fi
fi
if [[ "$BUILD_MODE" =~ ^(full|modules)$ && "${CODENAME}" == aston && "${TREE}" == mixed ]]; then
  python3 "$STATE_TOOL" external-stats "${STATE_ARGS[@]}" --object-stats "$OBJECT_STATS"
fi

if [[ "$BUILD_MODE" == selected ]]; then
  [[ "$SELECTED_BUILT" == 1 ]] || { echo "::error::Selected path not uniquely present in existing external module build list"; exit 1; }
  python3 "$STATE_TOOL" check-exports "${STATE_ARGS[@]}"
fi
if [[ "$BUILD_MODE" =~ ^(full|modules|selected)$ ]]; then
  find "${MODULES_STAGING_DIR}" -name "${QCACLD_DEV_NAME}.ko" -execdir mv -f -- "{}" "qca_cld3_${QCACLD_DEV_NAME}.ko" \;
fi
if [[ "$BUILD_MODE" =~ ^(modules|selected)$ ]]; then
  python3 "${GITHUB_WORKSPACE}/scripts/audit_partial_modules.py" --out "$OUT_DIR" --staging "$MODULES_STAGING_DIR" --report "$PARTIAL_DIR/module-abi-report.json"
  # Preserve relative paths and duplicate filenames; no partition or release packaging.
  ( cd "$MODULES_STAGING_DIR" && find . -type f -name '*.ko' -print0 | tar --null -czf "$PARTIAL_DIR/modules.tar.gz" -T - )
  cp "${OUT}/.config" "$PARTIAL_DIR/msm.config"
  if [[ "$BUILD_MODE" == modules && -s "$STATE_CAPTURE" ]]; then
    if python3 "$STATE_TOOL" seal "${STATE_ARGS[@]}" --mode modules; then
      echo "BUILD_INCREMENTAL_CACHE_READY=true" >> "$GITHUB_ENV"
      echo "Sealed audited modules-only incremental state"
    else
      rm -f "$STATE_FILE"
      echo "::warning::Modules build succeeded without reusable incremental state"
    fi
  fi
  echo "duration=${SECONDS}" >> "$GITHUB_OUTPUT"
  exit 0
fi
if [[ "$BUILD_MODE" == full ]]; then
  (
    MODULES=$(find ${MODULES_STAGING_DIR} -type f -name "*.ko")
    echo " Archiving GKI modules to ${MODULES_ARCHIVE}"
    tar --transform="s,.*/,," -czf ${DIST_DIR}/${MODULES_ARCHIVE} ${MODULES[@]}
  )
fi


if [[ "${SOC_VENDOR:-qcom}" == "qcom" ]]; then
  echo "Compiling vendor devicetree overlays"

  for PROJECT in $(cd "${ROOT_DIR}" && find -L ../vendor/ -maxdepth 4 -type d -name "*-devicetree"); do
    if [[ ! -e "${PROJECT}/Makefile" ]]; then
      echo "${PROJECT} does not have expected build configuration files, skipping..."
      continue
    fi
    set -x

    #  The path that we pass in via the variable M needs to be a relative path relative to the kernel source directory
    PROJECT_REL=$(realpath -s --relative-to="${KERNEL_DIR}" "${ROOT_DIR}/${PROJECT}")
    mkdir -p "${OUT}/${PROJECT_REL}"

    make -C "${PROJECT}" M="${PROJECT_REL}" "${MAKE_FLAGS[@]}" O=${OUT}
    set +x
  done
  _line

  echo " Copying dtbs and dtbos to INSTALL_DTBS_PATH"
  set -x
  # Copy .dtb and .dtbo files into INSTALL_DTBS_PATH
  # dtbs are installed in : ${OUT}/${PROJECT_REL}
  # which is nothing but the ROOT_DIR
  (
    mkdir -p "${INSTALL_DTBS_PATH}"
    cd "${ROOT_DIR}" && \
    find vendor/ -type f \( -name "*.dtb" -o -name "*.dtbo" \) -exec cp --parents -fv {} "${INSTALL_DTBS_PATH}/" \;
  )
  set +x
  _line
fi

if [[ "$BUILD_MODE" == dtb ]]; then
  find "$INSTALL_DTBS_PATH" -type f \( -name '*.dtb' -o -name '*.dtbo' \) -print -quit | grep -q . || {
    echo "::error::No DTBs/DTBOs produced"; exit 1;
  }
  tar -czf "$PARTIAL_DIR/dtbs.tar.gz" -C "$INSTALL_DTBS_PATH" .
  echo "duration=${SECONDS}" >> "$GITHUB_OUTPUT"
  exit 0
fi
set -x
echo " Copying dtbs and dtbos to DIST_DIR"
cp $(find ${INSTALL_DTBS_PATH} -type f \( -name "*.dtb" -o -name "*.dtbo" \)) ${DIST_DIR} || true
set +x
_line

DTBS_STAGING_DIR="${INSTALL_DTBS_PATH}"
DTBS_ARCHIVE="dtbs_staging.tar.gz"
# Create dtb staging archive
(
  echo " Archiving dtbs to ${DTBS_ARCHIVE}"
  tar -czf "${DIST_DIR}/${DTBS_ARCHIVE}" -C "${DTBS_STAGING_DIR}" .
)
# debug kit start
mkdir -p "${DEBUG_KIT}"
echo " Copying debug kit artifacts to ${DEBUG_KIT}"
if [[ "${TREE}" == mixed ]]; then
  printf '%s\n' "MSM is modules/DTBs only; boot-kernel metadata is in ../gki-kernel." \
    > "${DEBUG_KIT}/metadata-provenance.txt"
fi
for FILE in "${FILES_DEBUG_KIT[@]}"; do
  if [[ "${TREE}" == mixed ]]; then
    case "${FILE}" in
      System.map|vmlinux.symvers|modules.builtin|modules.builtin.modinfo|.vmlinux.cmd|.vmlinux.o.cmd)
        echo "Not generated by mixed MSM module build: ${FILE} (see GKI debug kit)"
        continue ;;
    esac
  fi
  set -x
  if [[ -f "${OUT}/${FILE}" ]]; then
    cp -p "${OUT}/${FILE}" "${DEBUG_KIT}"
  elif [[ "${FILE}" == ".vmlinux.o.cmd" ]]; then
    echo "Optional link-command record not generated: ${FILE}"
  else
    echo "WARNING: ${FILE} not found in ${OUT}" >&2
  fi
  set +x
done

EXT_MOD_DIRS=("${OUT}")
  [[ -d "${OUT_DIR}/vendor" ]] && EXT_MOD_DIRS+=("${OUT_DIR}/vendor")
  [[ -d "${OUT_DIR}/oplus" ]] && EXT_MOD_DIRS+=("${OUT_DIR}/oplus")

python3 "${ROOT_DIR}/${KERNEL_DIR}/scripts/clang-tools/gen_compile_commands.py" \
    -d "${OUT}" -o "${DEBUG_KIT}/compile_commands.json" "${EXT_MOD_DIRS[@]}" || true

_line
# debug kit end

if [[ -s "$STATE_CAPTURE" && "$BUILD_MODE" == full ]]; then
  if python3 "$STATE_TOOL" seal "${STATE_ARGS[@]}"; then
    echo "BUILD_INCREMENTAL_CACHE_READY=true" >> "$GITHUB_ENV"
    echo "Sealed full incremental build state"
  else
    rm -f "$STATE_FILE"
    echo "::warning::Full build succeeded without reusable partial-build state"
  fi
fi
if [[ "$BUILD_MODE" == full && "${CODENAME}" == aston && ! -s "$STATE_FILE" ]]; then
  rm -rf -- "${OUT_DIR}/aston-external-cache"
fi
echo "duration=${SECONDS}" >> "${GITHUB_OUTPUT}"
