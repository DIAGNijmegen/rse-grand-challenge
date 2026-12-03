#!/usr/bin/env bash
# Usage: build-test-image.sh
#
# Builds the `test` target of the Dockerfile as grand-challenge-web, which is
# what `docker compose build gc.localhost` would produce.
set -eu

SANDBOX_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SANDBOX_DIR/../.." && pwd)"

if [ -z "${DOCKER_HOST:-}" ]; then
    exec bash "$SANDBOX_DIR/with-docker.sh" bash "${BASH_SOURCE[0]}" "$@"
fi

# Pass the sandbox egress proxy through to the build steps
cd "$REPO"
docker build \
    --network host \
    --progress plain \
    --target test \
    --tag grand-challenge-web \
    --build-arg http_proxy="$http_proxy" \
    --build-arg https_proxy="$https_proxy" \
    --build-arg HTTP_PROXY="$http_proxy" \
    --build-arg HTTPS_PROXY="$https_proxy" \
    --build-arg no_proxy="$NO_PROXY" \
    --build-arg NO_PROXY="$NO_PROXY" \
    .
