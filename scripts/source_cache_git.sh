#!/usr/bin/env bash
# Restore a clean dependency checkout from cached Git metadata. Never cache
# the patched working tree, and never use a snapshot for a different ref.
set -euo pipefail
[[ $# == 6 ]] || { echo "usage: $0 name url ref dest depth submodules" >&2; exit 2; }
name=$1 url=$2 ref=$3 dest=$4 depth=$5 submodules=$6
[[ $name =~ ^[a-zA-Z0-9_-]+$ && $url == https://* && $dest == /* ]]
[[ $depth == shallow || $depth == full ]]
[[ $submodules == yes || $submodules == no ]]
[[ $ref == @default || $ref == @latest-tag || ( $ref != -* && $ref != *$'\n'* && $ref != *$'\r'* ) ]]
: "${DEPENDENCY_GIT_CACHE:?}"
mode=${SOURCE_SYNC_MODE:-resync}
start=$(date +%s)
cache="$DEPENDENCY_GIT_CACHE/$name"
mkdir -p "$DEPENDENCY_GIT_CACHE"
[[ ! -e "$dest/.git" ]] || { echo "checkout already exists: $dest" >&2; exit 1; }
mkdir -p "$dest"
old_ref= old_sha=
cached=false
if [[ -d "$cache/git" && -f "$cache/ref" && -f "$cache/sha" && "$mode" != fresh ]]; then
    if [[ "$(git --git-dir="$cache/git" config --get remote.origin.url || true)" == "$url" ]]; then
        cp -a "$cache/git" "$dest/.git"
        old_ref=$(cat "$cache/ref")
        old_sha=$(cat "$cache/sha")
        cached=true
    fi
fi
if ! $cached; then
    git -C "$dest" init -q
    git -C "$dest" remote add origin "$url"
fi
cd "$dest"
sha=
network=false
if [[ "$mode" == cached && "$old_ref" == "$ref" && "$old_sha" =~ ^[0-9a-f]{40}$ ]] && git cat-file -e "$old_sha^{commit}" 2>/dev/null; then
    sha=$old_sha
elif [[ "$ref" =~ ^[0-9a-fA-F]{40}$ ]] && git cat-file -e "$ref^{commit}" 2>/dev/null; then
    sha=$(git rev-parse "$ref^{commit}")
else
    network=true
    if [[ "$depth" == full ]]; then
        # Full history/tags are needed by KernelSU's version calculation.
        git fetch --force --tags origin '+refs/heads/*:refs/remotes/origin/*'
        if [[ "$ref" == @default || "$ref" == @latest-tag ]]; then
            git fetch origin HEAD
            sha=$(git rev-parse FETCH_HEAD)
            if [[ "$ref" == @latest-tag ]]; then
                sha=$(git rev-parse "$(git describe --abbrev=0 --tags "$sha")^{commit}")
            fi
        elif [[ "$ref" =~ ^[0-9a-fA-F]{40}$ ]]; then
            git cat-file -e "$ref^{commit}" 2>/dev/null || git fetch origin "$ref"
            sha=$(git rev-parse "$ref^{commit}")
        elif git show-ref --verify --quiet "refs/remotes/origin/$ref"; then
            sha=$(git rev-parse "refs/remotes/origin/$ref^{commit}")
        elif git show-ref --verify --quiet "refs/tags/$ref"; then
            sha=$(git rev-parse "refs/tags/$ref^{commit}")
        else
            git fetch origin "$ref"
            sha=$(git rev-parse 'FETCH_HEAD^{commit}')
        fi
    else
        [[ "$ref" != @latest-tag ]]
        request=$ref
        [[ "$request" != @default ]] || request=HEAD
        git fetch --depth=1 --no-tags origin "$request"
        sha=$(git rev-parse 'FETCH_HEAD^{commit}')
    fi
fi
[[ "$sha" =~ ^[0-9a-f]{40}$ ]]
if [[ "$ref" =~ ^[0-9a-fA-F]{40}$ ]]; then [[ "$sha" == "${ref,,}" ]]; fi
git checkout --detach --force "$sha"
if [[ "$submodules" == yes ]]; then
    if [[ "$mode" == cached && "$old_ref" == "$ref" && "$sha" == "$old_sha" ]]; then
        # A snapshot is self-contained; absent objects trigger an explicit error.
        git submodule update --init --recursive --no-fetch
    else
        git submodule update --init --recursive
    fi
fi
# Copy only Git metadata, while the checkout is still pristine. The original
# tree can now be patched freely without poisoning the next build.
if [[ "$old_ref" != "$ref" || "$old_sha" != "$sha" || "$cached" != true ]]; then
    tmp=$(mktemp -d "$DEPENDENCY_GIT_CACHE/.tmp-$name.XXXXXX")
    trap 'rm -rf -- "$tmp"' EXIT
    cp -a .git "$tmp/git"
    printf '%s\n' "$ref" > "$tmp/ref"
    printf '%s\n' "$sha" > "$tmp/sha"
    rm -rf -- "$cache"
    mv "$tmp" "$cache"
    trap - EXIT
fi
elapsed=$(( $(date +%s) - start ))
printf 'Dependency %s: %s (network fetch: %s; %s seconds)\n' "$name" "$sha" "$network" "$elapsed"
if [[ -n ${GITHUB_STEP_SUMMARY:-} ]]; then
    printf '%s\n' "- $name: $sha (network fetch: $network; ${elapsed}s)" >> "$GITHUB_STEP_SUMMARY"
fi
