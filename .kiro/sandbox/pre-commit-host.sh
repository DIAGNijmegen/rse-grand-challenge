#!/usr/bin/env bash
# Usage: pre-commit-host.sh [pre-commit run args...]   (e.g. --files a.py b.py)
#
# Runs `pre-commit run` directly on the sandbox host, without docker. Use this
# when docker cannot run in the sandbox (see "Check that docker can run" in
# README.md). Otherwise prefer pre-commit.sh, which also runs the biome hook.
#
# Wrap this in `timeout 400` and re-run it if the first install of the hooks
# is cut off (see the "no long-running tool calls" rule in README.md).
#
# Workarounds:
# - /root/.gitconfig rewrites https://github.com/ to a gateway that only
#   serves the session's repositories, so the hook repositories cannot be
#   cloned. pre-commit strips GIT_* variables from the environment of the git
#   commands it runs, so GIT_CONFIG_GLOBAL=/dev/null has no effect. Instead,
#   point HOME at a directory without a .gitconfig.
# - /root/.local is read-only, so the uv and pre-commit caches are moved to
#   the workspace.
# - The node downloaded for the biome hook needs libatomic, which is missing,
#   so the biome hook is skipped. It only checks JavaScript and CSS, which CI
#   will still check.
set -u

STATE="${GC_SANDBOX_STATE:-/projects/sandbox/.docker-state}/host"
mkdir -p "$STATE/home"

export PRE_COMMIT_HOME="$STATE/pre-commit"
export UV_TOOL_DIR="$STATE/uv-tools"
export UV_CACHE_DIR="$STATE/uv-cache"
export XDG_CACHE_HOME="$STATE/cache"
export PYENV_ROOT="${PYENV_ROOT:-$HOME/.pyenv}"
export SKIP="${SKIP:+$SKIP,}biome-check"

UVX="$(command -v uvx)"

HOME="$STATE/home" exec "$UVX" pre-commit run "$@"
