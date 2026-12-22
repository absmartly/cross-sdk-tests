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
podman_compose=false
if [[ "$("${COMPOSE[@]}" version 2>&1)" == *podman-compose* ]]; then
  podman_compose=true
fi
if [ "$SKIP_BUILD" = true ]; then
  # Reuse never pulls or builds. The active Compose provider names each image (its naming mode
  # decides the separator); every one must exist locally before anything is created or removed.
  required="local-collector $SERVICES orchestrator"
  if [ "$podman_compose" = true ]; then
    # Podman Compose 1.5 has no `config --images`; a dry-run pull only logs the names it would use.
    resolve=("${COMPOSE[@]}" --verbose --dry-run pull --force-local)
    pick='s/^INFO:podman_compose:podman pull \([^ ]*\)$/\1/p'
  else
    resolve=("${COMPOSE[@]}" config --images)
    pick='/^[^ ]\{1,\}$/p'
  fi
  if ! resolved=$("${resolve[@]}" $required 2>&1); then
    printf '%s\n' "$resolved" >&2
    echo "Cannot resolve the images for --skip-build" >&2
    exit 1
  fi
  # Docker Compose also lists the images of dependencies; take exactly one name per required service.
  resolved=$(printf '%s\n' "$resolved" | sed -n "$pick")
  images=""
  for service in $required; do
    image=$(grep -x -e "${COMPOSE_PROJECT_NAME}-${service}" -e "${COMPOSE_PROJECT_NAME}_${service}" <<<"$resolved" || true)
    if [ "$(wc -w <<<"$image")" -ne 1 ]; then
      printf '%s\n' "$resolved" >&2
      echo "Cannot resolve the image for $service for --skip-build" >&2
      exit 1
    fi
    images="$images $image"
    if [ "$service" = orchestrator ]; then runner_image=$image; fi
  done
  missing=false
  for image in $images; do
    if ! diagnosis=$(docker image inspect "$image" 2>&1 >/dev/null); then
      echo "Cannot verify local image $image for --skip-build" >&2
      printf '%s\n' "$diagnosis" >&2
      missing=true
    fi
  done
  [ "$missing" = false ] || exit 1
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
# up --force-recreate replaces it with a new ID. After up succeeds, every selected container is ours
# under Docker Compose. Podman Compose replaces only its active naming mode's containers, so there a
# container that predates the run always belongs to the other mode and is neither started nor removed.
managed_services="$SERVICES local-collector"
reuse_config=
PREEXISTING=" "
for service in $managed_services; do
  ids=$(run_ids "$service") || { echo "Cannot list existing $service containers" >&2; exit 1; }
  for id in $ids; do PREEXISTING="$PREEXISTING$id "; done
done
cleanup() {
  local status=$? cleanup_status=0 service ids id remove
  # Wrappers depend on the collector; Podman requires dependents to be removed first.
  for service in $managed_services; do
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
  if [ -n "$reuse_config" ]; then rm -f "$reuse_config"; fi
  exit "$status"
}
trap cleanup EXIT
up_flags=()
runner=orchestrator
if [ "$SKIP_BUILD" = true ]; then
  reuse_config=$(mktemp --suffix=.yml)
  {
    echo 'services:'
    for service in $managed_services; do
      printf '  %s:\n    pull_policy: never\n' "$service"
    done
    # Compose run builds a missing image of any service with a build section, so the one-off runs
    # use the checked image through a service without one.
    printf '  gate-runner:\n    image: %s\n    pull_policy: never\n' "$runner_image"
    printf '    volumes:\n      - ./test-results:/results\n'
  } > "$reuse_config"
  COMPOSE+=(-f "$reuse_config")
  up_flags+=(--no-build)
  runner=gate-runner
fi
if [ "$podman_compose" = true ]; then
  # Detached up waits for dependencies even when their creation failed.
  "${COMPOSE[@]}" up --no-start --force-recreate "${up_flags[@]}" local-collector $SERVICES
  for service in local-collector $SERVICES; do
    ids=$(run_ids "$service")
    created=""
    for id in $ids; do
      if [[ "$PREEXISTING" != *" $id "* ]]; then created="$created $id"; fi
    done
    [ -n "$created" ] || { echo "No container created for $service" >&2; exit 1; }
    docker start $created >/dev/null
  done
else
  "${COMPOSE[@]}" up -d --force-recreate "${up_flags[@]}" local-collector $SERVICES
  PREEXISTING=" "
fi
for service in $SERVICES; do
  ready=false
  for _ in {1..60}; do
    if probe=$("${COMPOSE[@]}" run --rm --no-deps --entrypoint python3 "$runner" -c \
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
  "$runner" python3 local_collector_gate.py --sdk "$SDKS" --report /results/local-collector.json
