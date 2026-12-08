#!/usr/bin/env bash
# Usage: pre-commit.sh [pre-commit run args...]   (e.g. --files a.py b.py)
#
# Runs `pre-commit run` inside the grand-challenge-web image.
#
# Every tool call must finish in under about a minute (see the "no
# long-running tool calls" rule in README.md), so wrap this in `timeout 55`
# and re-run it if the first install of the hooks is cut off.
#
# pre-commit cannot run on the sandbox host because:
# - the sandbox git config rewrites https://github.com/ to a gateway that only
#   serves the session's repositories, so hook repositories cannot be cloned
# - the node downloaded for the biome hook needs libatomic, which is missing
# The hook environments are cached in the gc-pre-commit-cache docker volume.
set -u

SANDBOX_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SANDBOX_DIR/../.." && pwd)"

if [ -z "${DOCKER_HOST:-}" ]; then
    exec bash "$SANDBOX_DIR/with-docker.sh" bash "${BASH_SOURCE[0]}" "$@"
fi

if ! docker image inspect grand-challenge-web > /dev/null 2>&1; then
    bash "$SANDBOX_DIR/build-test-image.sh" || exit 1
fi

# Run as root so that git accepts the root-owned repository and so that the
# files pre-commit fixes keep their ownership
docker run --rm --network host --user root \
    --volume "$REPO:$REPO" \
    --workdir "$REPO" \
    --volume gc-pre-commit-cache:/root/.cache \
    --env HOME=/root \
    grand-challenge-web \
    uvx pre-commit run "$@"
