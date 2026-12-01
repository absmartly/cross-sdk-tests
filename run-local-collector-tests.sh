#!/bin/bash
# Blocking SDK event-emission gate: every selected wrapper runs its real SDK
# client and publisher against the local collector (no test-1 credentials).
# Usage: ./run-local-collector-tests.sh --sdk swift[,javascript,...] [--skip-build]
set -euo pipefail
cd "$(dirname "$0")"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-csdk}"
SDKS=""; SKIP_BUILD=false
while [[ $# -gt 0 ]]; do
  case $1 in
    --sdk) SDKS="$2"; shift 2 ;;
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
[ "$SKIP_BUILD" = true ] || "${COMPOSE[@]}" build local-collector $SERVICES orchestrator
# Keep the shared csdk images and unrelated services. Both Compose providers label containers
# this way; engine-level removal avoids version-specific scoped down / rm support.
cleanup() {
  local status=$? cleanup_status=0 service ids
  # Wrappers depend on the collector; Podman requires dependents to be removed first.
  for service in $SERVICES local-collector; do
    if ids=$(docker ps --all --quiet \
      --filter "label=com.docker.compose.project=$COMPOSE_PROJECT_NAME" \
      --filter "label=com.docker.compose.service=$service"); then
      if [ -n "$ids" ]; then
        docker rm --force --volumes $ids || cleanup_status=1
      fi
    else
      cleanup_status=1
    fi
  done
  if [ "$cleanup_status" -ne 0 ]; then
    echo "Local collector cleanup failed; selected run containers may remain" >&2
    [ "$status" -ne 0 ] || status=1
  fi
  exit "$status"
}
trap cleanup EXIT
"${COMPOSE[@]}" up -d --force-recreate local-collector $SERVICES
for service in $SERVICES; do
  ready=false
  for _ in {1..60}; do
    if "${COMPOSE[@]}" run --rm --no-deps --entrypoint python3 orchestrator -c \
      'import socket, sys; socket.create_connection((sys.argv[1], 3000), timeout=2).close()' "$service" \
      >/dev/null 2>&1; then
      ready=true
      break
    fi
    sleep 1
  done
  [ "$ready" = true ] || { echo "${service} did not become ready" >&2; exit 1; }
done
"${COMPOSE[@]}" run --rm --no-deps \
  -v "$PWD/local-collector:/local-collector:ro" -v "$PWD/test-results:/app/test-results" \
  -e LOCAL_COLLECTOR_URL=http://local-collector:8090 \
  orchestrator python3 local_collector_gate.py --sdk "$SDKS" --report test-results/local-collector.json
