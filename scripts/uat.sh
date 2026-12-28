#!/usr/bin/env bash
# Build, test and (re)deploy the local Docker UAT instance.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

SHA="$(git rev-parse --short HEAD)"
IMAGE="${UAT_IMAGE:-spymazter/hmrs:uat-${SHA}}"
COMMAND="${1:-all}"

build_image() {
  echo "==> Building UAT image ${IMAGE} from commit ${SHA}"
  docker build \
    --build-arg "APP_COMMIT=${SHA}" \
    --build-arg "APP_VERSION=${APP_VERSION:-1.0.0}" \
    -t "${IMAGE}" .
}

run_tests() {
  echo "==> Running backend test suite in an ephemeral container from ${IMAGE}"
  docker run --rm --entrypoint sh "${IMAGE}" -c "cd /app && python -m pytest -q"
}

deploy_uat() {
  echo "==> Updating local UAT container on http://localhost:7090 (volume hrms_hrms-data preserved)"
  HRMS_IMAGE="${IMAGE}" docker compose up -d --no-build --force-recreate
  echo "==> Waiting for UAT health"
  for _ in $(seq 1 45); do
    if curl -fsS --max-time 2 http://localhost:7090/api/health >/dev/null 2>&1; then
      echo "==> UAT healthy at http://localhost:7090"
      echo "    image: ${IMAGE}"
      echo "    commit: ${SHA}"
      return 0
    fi
    sleep 1
  done
  echo "UAT failed to become healthy; recent logs:" >&2
  docker logs --tail 100 hrms >&2 || true
  return 1
}

case "${COMMAND}" in
  build)
    build_image
    ;;
  test)
    build_image
    run_tests
    ;;
  deploy)
    build_image
    run_tests
    deploy_uat
    ;;
  all)
    build_image
    run_tests
    deploy_uat
    ;;
  *)
    echo "Usage: $0 [build|test|deploy|all]" >&2
    exit 2
    ;;
esac
