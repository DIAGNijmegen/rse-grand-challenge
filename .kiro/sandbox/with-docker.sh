#!/usr/bin/env bash
# Usage: with-docker.sh <command...>
#
# Starts dockerd, runs the command with DOCKER_HOST set, then stops dockerd.
#
# The Kiro sandbox kills every process when a tool call ends, so dockerd
# (and any containers) only live for the duration of a single command.
# Images and volumes persist in $GC_SANDBOX_STATE between commands.
set -u

# dockerd needs CAP_SYS_ADMIN (bit 21 of CapEff) for the mounts below and for
# runc to create the container namespaces. Without it dockerd starts, but no
# image can be built and no container can run, so fail early and clearly.
CAP_EFF="$(awk '/^CapEff:/ {print $2}' /proc/self/status)"
if ((((0x$CAP_EFF >> 21) & 1) == 0)); then
    echo "with-docker.sh: this sandbox does not grant CAP_SYS_ADMIN" \
        "(CapEff=$CAP_EFF), so docker cannot run here." \
        "See 'Check that docker can run' in .kiro/sandbox/README.md." >&2
    exit 3
fi

STATE="${GC_SANDBOX_STATE:-/projects/sandbox/.docker-state}"
export DOCKER_HOST="unix://$STATE/docker.sock"
# /usr/local/bin/docker is a broken podman shim, use the real docker CLI
export PATH="/usr/bin:$PATH"

mkdir -p "$STATE/data"
# Runtime state is always stale as no process survives between commands
rm -rf "$STATE/exec" "$STATE/docker.pid" "$STATE/docker.sock"
mkdir -p "$STATE/exec"

# /run is read-only, but the containerd shim (/run/containerd/s) and runc
# (/run/runc) hardcode paths there. Mounts only last for the current command.
mountpoint -q /run || mount -t tmpfs tmpfs /run
# runc needs to create cgroups, but cgroup2 is mounted read-only
mount -o remount,rw /sys/fs/cgroup

# - The root filesystem is read-only, so all paths are under $STATE
# - iptables is unavailable, so there is no bridge network (use --network host)
# - The sandbox nameserver is on loopback, which docker filters out of
#   containers, so use the AWS VPC resolver instead
dockerd \
    -H "$DOCKER_HOST" \
    --pidfile "$STATE/docker.pid" \
    --data-root "$STATE/data" \
    --exec-root "$STATE/exec" \
    --iptables=false \
    --bridge=none \
    --dns 169.254.169.253 \
    > "$STATE/dockerd.log" 2>&1 &
DOCKERD_PID=$!

for _ in $(seq 1 30); do
    docker info > /dev/null 2>&1 && break
    sleep 1
done
if ! docker info > /dev/null 2>&1; then
    echo "dockerd failed to start, see $STATE/dockerd.log"
    tail -20 "$STATE/dockerd.log"
    exit 1
fi

"$@"
STATUS=$?

# Stop cleanly so that postgres shuts down properly
docker ps -q | xargs -r docker stop -t 30 > /dev/null
kill "$DOCKERD_PID"
wait "$DOCKERD_PID" 2> /dev/null
exit $STATUS
