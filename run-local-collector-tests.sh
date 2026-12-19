#!/bin/bash
# Blocking SDK event-emission gate: every selected wrapper runs its real SDK
# client and publisher against the local collector (no test-1 credentials).
# Usage: ./run-local-collector-tests.sh --sdk swift[,javascript,...] [--skip-build]
set -euo pipefail
cd "$(dirname "$0")"
SDKS=""; SKIP_BUILD=false
while [[ $# -gt 0 ]]; do
  case $1 in
    --sdk)
      [[ $# -ge 2 && "$2" != -* ]] || { echo "--sdk requires a comma-separated SDK list" >&2; exit 1; }
      SDKS="$2"; shift 2 ;;
    --skip-build) SKIP_BUILD=true; shift ;;
    -h|--help) sed -n '2,4p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done
[ -n "$SDKS" ] || { echo "--sdk is required" >&2; exit 1; }
COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.local-collector.yml)
SERVICES=""; for s in ${SDKS//,/ }; do SERVICES="$SERVICES $s-sdk"; done
[ -n "$SERVICES" ] || { echo "--sdk selects no SDK: '$SDKS'" >&2; exit 1; }
# A report from an earlier run must never stand in for this one if a later step fails.
mkdir -p test-results
rm -f test-results/local-collector.json
# Compose project names allow only [a-z0-9_-] and must start with a letter or digit; Podman Compose
# strips the other characters (csdk.review -> csdkreview). Export the normalized name so both providers
# use it verbatim and the cleanup filters match.
COMPOSE_PROJECT_NAME=$(printf '%s' "${COMPOSE_PROJECT_NAME:-csdk}" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-' | sed 's/^[-_]*//')
[ -n "$COMPOSE_PROJECT_NAME" ] || { echo "COMPOSE_PROJECT_NAME has no valid characters" >&2; exit 1; }
export COMPOSE_PROJECT_NAME
if [ "$SKIP_BUILD" = true ]; then
  compose_version=$("${COMPOSE[@]}" version 2>&1)
  separator=-
  if [[ "$compose_version" == *podman-compose* ]]; then
    separator=_
    compatibility=${PODMAN_COMPOSE_NAME_SEPARATOR_COMPAT-${PODMAN_COMPOSE_DOCKER_COMPOSE_COMPAT:-}}
    case "${compatibility,,}" in true|1) separator=- ;; esac
  else
    compatibility=${COMPOSE_COMPATIBILITY:-}
    case "${compatibility,,}" in true|1|t) separator=_ ;; esac
  fi
  for service in local-collector $SERVICES orchestrator; do
    image="${COMPOSE_PROJECT_NAME}${separator}${service}"
    if ! docker image inspect "$image" >/dev/null 2>&1; then
      echo "Missing local image $image for --skip-build; run without --skip-build first" >&2
      exit 1
    fi
  done
else
  "${COMPOSE[@]}" build local-collector $SERVICES orchestrator
fi
# Keep the shared csdk images and unrelated services. Both Compose providers label containers
# this way; engine-level removal avoids version-specific scoped down / rm support.
run_ids() {
  docker ps --all --quiet \
    --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME" \
    --filter "label=com.docker.compose.service=$1"
}
# Until up succeeds, a container that predates it (e.g. left by verify_sdk.sh) is not this run's;
# up --force-recreate replaces it with a new ID. After up succeeds, every selected container is ours.
PREEXISTING=" "
for service in $SERVICES local-collector; do
  ids=$(run_ids "$service") || { echo "Cannot list existing $service containers" >&2; exit 1; }
  for id in $ids; do PREEXISTING="$PREEXISTING$id "; done
done
cleanup() {
  local status=$? cleanup_status=0 service ids id remove
  # Wrappers depend on the collector; Podman requires dependents to be removed first.
  for service in $SERVICES local-collector; do
    if ids=$(run_ids "$service"); then
      remove=""
      for id in $ids; do
        if [[ "$PREEXISTING" != *" $id "* ]]; then remove="$remove $id"; fi
      done
      if [ -n "$remove" ]; then
        docker rm --force --volumes $remove || cleanup_status=1
      fi
    else
      cleanup_status=1
    fi
  done
  if [ "$cleanup_status" -ne 0 ]; then
    echo "Local collector cleanup failed; selected run containers may remain (the run fails regardless of the event report)" >&2
    [ "$status" -ne 0 ] || status=1
  fi
  exit "$status"
}
trap cleanup EXIT
up_flags=()
if [ "$SKIP_BUILD" = true ]; then up_flags+=(--no-build); fi
if "${COMPOSE[@]}" up -d --force-recreate "${up_flags[@]}" local-collector $SERVICES; then
  :
else
  status=$?
  if [ "$SKIP_BUILD" = true ]; then
    echo "Cannot start existing images in --skip-build mode; check the images or run without --skip-build" >&2
  fi
  exit "$status"
fi
PREEXISTING=" "
for service in $SERVICES; do
  ready=false
  for _ in {1..60}; do
    if probe=$("${COMPOSE[@]}" run --rm --no-deps --entrypoint python3 orchestrator -c \
      'import socket, sys; socket.create_connection((sys.argv[1], 3000), timeout=2).close()' "$service" 2>&1); then
      ready=true
      break
    fi
    sleep 1
  done
  if [ "$ready" != true ]; then
    # The exit trap removes the containers, so show why before it does.
    echo "${service} did not become ready; last probe output:" >&2
    printf '%s\n' "$probe" | tail -n 20 >&2
    echo "${service} logs:" >&2
    "${COMPOSE[@]}" logs --tail 50 "$service" >&2 || echo "(logs unavailable)" >&2
    exit 1
  fi
done
"${COMPOSE[@]}" run --rm --no-deps \
  -v "$PWD/local-collector:/local-collector:ro" \
  -e LOCAL_COLLECTOR_URL=http://local-collector:8090 \
  orchestrator python3 local_collector_gate.py --sdk "$SDKS" --report /results/local-collector.json
