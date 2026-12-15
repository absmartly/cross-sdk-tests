#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR/.."

BRANCH_OVERRIDE="${BRANCH:-}"

usage() {
  cat <<EOF
Usage: ./cross-sdk-tests/setup-sdks.sh [OPTIONS]

Clone/update all SDK repositories needed for cross-SDK testing.

Options:
  -b, --branch NAME   Use this branch for ALL SDKs (overrides defaults)
  -h, --help          Show this help message

Environment:
  BRANCH=name          Same as --branch

Examples:
  ./cross-sdk-tests/setup-sdks.sh                          # Use default branches per SDK
  ./cross-sdk-tests/setup-sdks.sh -b main                  # Use 'main' for all SDKs
  ./cross-sdk-tests/setup-sdks.sh -b feat/my-feature       # Use a feature branch everywhere
  BRANCH=main ./cross-sdk-tests/setup-sdks.sh              # Same via env var

Branch configuration:
  Edit the SDK_BRANCHES map in sdk-branches.sh to change default per-SDK branches.
EOF
  exit 0
}

while [[ $# -gt 0 ]]; do
  case $1 in
    -b|--branch) BRANCH_OVERRIDE="$2"; shift 2 ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done

# shellcheck source=sdk-branches.sh
source "$SCRIPT_DIR/sdk-branches.sh"
# shellcheck source=sdk-checkout.sh
source "$SCRIPT_DIR/sdk-checkout.sh"

sdk_url() {
  echo "https://github.com/absmartly/${SDK_REPO_SOURCES[$1]:-$1}.git"
}

clone_or_update() {
  local repo="$1"
  local branch="$2"
  local url
  url=$(sdk_url "$repo")

  if [ -d "$repo" ]; then
    cd "$repo"
    git fetch origin "$branch" --depth 1 --update-shallow 2>/dev/null || git fetch origin "$branch" 2>/dev/null || { echo "  WARN $repo: ref '$branch' not found on remote"; cd ..; return 1; }
    git checkout "$branch" 2>/dev/null || git checkout FETCH_HEAD 2>/dev/null
    git reset --hard "origin/$branch" 2>/dev/null || git reset --hard FETCH_HEAD 2>/dev/null || true
    cd ..
    echo "  UPDATE $repo ($branch)"
  else
    if git clone -b "$branch" --depth 1 "$url" "$repo" 2>/dev/null; then
      echo "  CLONE $repo ($branch)"
    elif [[ "$branch" =~ ^[0-9a-f]{40}$ ]] && git init -q "$repo" && git -C "$repo" fetch -q --depth 1 "$url" "$branch" \
        && git -C "$repo" checkout -q --detach FETCH_HEAD; then
      echo "  CLONE $repo ($branch)"
    else
      echo "  FAIL $repo: could not clone branch '$branch'"
      return 1
    fi
  fi
}

if [ -n "$BRANCH_OVERRIDE" ]; then
  echo "Setting up SDK repositories (branch: $BRANCH_OVERRIDE)"
else
  echo "Setting up SDK repositories (per-SDK branches)"
fi
echo "Working directory: $(pwd)"
echo ""

FAILED=()
# A pinned revision is fetched by SHA, as CI does, so it works even once its branch is gone.
checkout_revision() {
  local repo="$1"
  local revision="$2"
  local url
  url=$(sdk_url "$repo")

  [ -d "$repo/.git" ] || git init -q "$repo"
  # origin as a clone would set it, so a later -b override can fetch a branch here.
  git -C "$repo" remote get-url origin >/dev/null 2>&1 || git -C "$repo" remote add origin "$url"
  if ! fetch_and_checkout_revision "$repo" origin "$revision"; then
    echo "  FAIL $repo: could not check out pinned revision $revision"
    return 1
  fi
  # A checkout keeps tracked edits that do not conflict; the wrapper builds the working tree, so a
  # pin only counts when the tracked files match the commit. Local edits are reported, not discarded.
  if ! git -C "$repo" diff --quiet HEAD --; then
    echo "  FAIL $repo: tracked files differ from pinned revision $revision (commit or stash local edits)"
    return 1
  fi
  echo "  PIN  $repo @ $revision"
}

for repo in $(echo "${!SDK_BRANCHES[@]}" | tr ' ' '\n' | sort); do
  branch="${BRANCH_OVERRIDE:-${SDK_BRANCHES[$repo]}}"
  revision="${SDK_REVISIONS[$repo]:-}"
  if [ -z "$BRANCH_OVERRIDE" ] && [ -n "$revision" ]; then
    checkout_revision "$repo" "$revision" || FAILED+=("$repo")
  elif ! clone_or_update "$repo" "$branch"; then
    FAILED+=("$repo")
  fi
done

if [ ! -e "dart-sdk" ]; then
  echo "  LINK dart-sdk -> flutter-sdk/packages/dart_sdk"
  ln -sf flutter-sdk/packages/dart_sdk dart-sdk
elif [ -L "dart-sdk" ]; then
  echo "  OK   dart-sdk (symlink)"
fi

echo ""
TOTAL=$(ls -d *-sdk 2>/dev/null | wc -l | tr -d ' ')
echo "Done. $TOTAL SDK directories ready."

if [ ${#FAILED[@]} -gt 0 ]; then
  echo "Failed: ${FAILED[*]}"
  exit 1
fi
