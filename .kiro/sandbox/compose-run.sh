#!/usr/bin/env bash
# Usage: compose-run.sh <command...>
#
# Sandbox equivalent of
#   make local_s3 && docker compose run --rm gc.localhost <command...>
# Starts postgres, redis, registry and s3, then runs the command in the
# grand-challenge-web image with ./app bind mounted (no rebuild needed for
# code changes). Builds the image first if it does not exist.
#
# Every tool call must finish in under 7 minutes (see the "no long-running
# tool calls" rule in README.md), so wrap this in `timeout 400`, run one or a
# few test directories at a time and leave the full suite to CI.
#
# Examples:
#   timeout 400 compose-run.sh pytest -n 4 tests/evaluation_tests
#   timeout 400 compose-run.sh python manage.py makemigrations --dry-run --check
set -u

SANDBOX_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SANDBOX_DIR/../.." && pwd)"

if [ -z "${DOCKER_HOST:-}" ]; then
    exec bash "$SANDBOX_DIR/with-docker.sh" bash "${BASH_SOURCE[0]}" "$@"
fi

if [ $# -eq 0 ]; then
    echo "Usage: compose-run.sh <command...>"
    exit 2
fi

if ! docker image inspect grand-challenge-web > /dev/null 2>&1; then
    bash "$SANDBOX_DIR/build-test-image.sh" || exit 1
fi

docker rm -f postgres redis registry s3 > /dev/null 2>&1

# There is no bridge network, so everything uses host networking with the
# docker compose service names mapped to localhost
HOSTS=(
    --add-host postgres:127.0.0.1
    --add-host redis:127.0.0.1
    --add-host registry:127.0.0.1
    --add-host s3.localhost:127.0.0.1
)

# postgres data is kept in a named volume so that --reuse-db (set in
# app/pytest.ini) can skip creating and migrating the test databases
docker run --detach --rm --name postgres --network host \
    --volume gc-postgres:/var/lib/postgresql/data \
    --env POSTGRES_PASSWORD=secretpassword \
    --env POSTGRES_USER=grandchallenge \
    --env POSTGRES_DB=grandchallenge \
    postgres:16 > /dev/null
docker run --detach --rm --name redis --network host \
    redis:7 redis-server --appendonly yes > /dev/null
docker run --detach --rm --name registry --network host \
    --env REGISTRY_STORAGE_DELETE_ENABLED=true \
    registry:3 > /dev/null
docker run --detach --rm --name s3 --network host \
    --env AWS_ACCESS_KEY_ID=s3admin \
    --env AWS_SECRET_ACCESS_KEY=s3admin \
    chrislusf/seaweedfs mini > /dev/null

for _ in $(seq 1 60); do
    docker exec postgres pg_isready -U grandchallenge -q && break
    sleep 1
done
for _ in $(seq 1 60); do
    curl --silent --output /dev/null --noproxy '*' http://127.0.0.1:8333/ && break
    sleep 1
done

# From the x-postgres-env, x-s3-env and x-django-env anchors in docker-compose.yml
ENVIRONMENT=(
    --env POSTGRES_PASSWORD=secretpassword
    --env POSTGRES_USER=grandchallenge
    --env POSTGRES_DB=grandchallenge
    --env AWS_ACCESS_KEY_ID=s3admin
    --env AWS_SECRET_ACCESS_KEY=s3admin
    --env AWS_S3_ENDPOINT_URL=http://s3.localhost:8333
    --env DEBUG=true
    --env COMPRESS_OFFLINE=false
    --env PYTHONDONTWRITEBYTECODE=1
    --env SITE_SERVER_PORT=8000
    --env DEFAULT_SCHEME=http
    --env SECURE_SSL_REDIRECT=false
    --env CSRF_COOKIE_SECURE=false
    --env SESSION_COOKIE_SECURE=false
    --env REMAP_SIGTERM=SIGQUIT
    --env AWS_S3_URL_PROTOCOL=http:
    --env PROTECTED_S3_CUSTOM_DOMAIN=gc.localhost:8000/media
    --env COMPONENTS_REGISTRY_INSECURE=true
    --env COMPONENTS_DEFAULT_BACKEND=tests.components_tests.resources.backends.IOCopyExecutor
    --env CSP_REPORT_ONLY=true
    --env LAMBDA_TASKS_LOCAL_WORKERS=2
)
RUN=(
    docker run --rm --network host
    "${HOSTS[@]}"
    "${ENVIRONMENT[@]}"
    --volume "$REPO/app:/app"
    --volume "$REPO/scripts:/app/scripts:ro"
    grand-challenge-web
)

"${RUN[@]}" python manage.py runscript local_s3 || exit 1
"${RUN[@]}" "$@"
