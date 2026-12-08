# Running the tests in the Kiro Web sandbox

These instructions only apply to the Kiro Web cloud sandbox (the workspace is
under `/projects/sandbox`). Everywhere else, use `docker compose` and `make`
as described in `app/docs/development.rst`.

`docker compose` is not available in the Kiro sandbox, and the environment
has several restrictions that stop `dockerd` working out of the box. The
scripts in this directory work around these and replace the `docker compose`
and `make` targets used in CI.

## Rule: no long-running tool calls

A tool call that runs for many minutes (especially without output) may never
return to the agent, and the Kiro Web UI stops responding, even after the
command has finished (see
[#5264](https://github.com/DIAGNijmegen/rse-grand-challenge/issues/5264)).
A plain `sleep 900` is enough to lose the agent. This applies to every
command, not only the tests: builds, pre-commit, `uv`/`npm` installs, large
clones, `sleep` and polling loops. So:

- **Keep every tool call under about a minute.** Wrap anything that might
  take longer in `timeout 55`, redirect its output to a log file under
  `/projects/sandbox/` and only `tail` the log afterwards.
- **Run one such command at a time**, not several long tool calls in
  parallel.
- **Do not try to detach and poll.** Each tool call runs in its own PID
  namespace and every process it started, including ones started with
  `nohup`, `setsid` or `&`, is killed when the call ends. This includes
  `dockerd`, and with it every container, so `docker run -d` and
  `docker exec -d` do not survive either. Work that cannot be split into
  steps of under a minute cannot be done in the sandbox.
- **Split long work into steps that each finish in under a minute,** and
  make every step resumable (see below). If a step is killed by `timeout`
  (exit code 124), split it further rather than raising the timeout.
- **Leave the rest to CI.** If something cannot be split small enough (for
  example the full test suite), do not run it in the sandbox. Push the branch
  and let CI on the pull request run it, and tell the user what was not run
  locally.

## Commands

Run from the repository root. Each command starts `dockerd` and the
dependency containers itself, and stops them when it finishes. Startup takes
about 35 seconds of the one minute budget.

```bash
# Run a single test file or test (the full suite takes ~11 minutes, leave it
# to CI). Pick the tests for the code you changed, one file per tool call.
timeout 55 bash .kiro/sandbox/compose-run.sh pytest -n 4 tests/teams_tests/test_views.py \
    > /projects/sandbox/test.log 2>&1; echo "exit code: $?"
tail -5 /projects/sandbox/test.log
grep -E '^(FAILED|ERROR)' /projects/sandbox/test.log

# Check that migrations have been made (equivalent to make check_migrations)
timeout 55 bash .kiro/sandbox/compose-run.sh python manage.py makemigrations --dry-run --check \
    > /projects/sandbox/migrations.log 2>&1; echo "exit code: $?"
tail -5 /projects/sandbox/migrations.log

# Run pre-commit on the changed files
timeout 55 bash .kiro/sandbox/pre-commit.sh --files <files...> \
    > /projects/sandbox/pre-commit.log 2>&1; echo "exit code: $?"
tail -20 /projects/sandbox/pre-commit.log

# Build the image (only needed when the Dockerfile or dependencies change,
# compose-run.sh builds it automatically if it is missing)
timeout 55 bash .kiro/sandbox/build-test-image.sh > /projects/sandbox/build.log 2>&1; echo "exit code: $?"
tail -5 /projects/sandbox/build.log
```

`compose-run.sh <command...>` is the equivalent of
`make local_s3 && docker compose run --rm gc.localhost <command...>`.
`./app` is bind mounted, so code changes are picked up without a rebuild.

### Making long work resumable

Some steps take longer than a minute the first time but make progress that
is kept in `$GC_SANDBOX_STATE` (see below), so running them again with
`timeout 55` until they succeed gets there:

- **The image build** takes about 3 minutes from scratch. Each completed
  docker layer is cached, so re-running the build continues from the first
  unfinished layer. If a single layer takes longer than a minute it can never
  finish: stop and tell the user rather than raising the timeout.
- **The first pre-commit run** installs the hook environments into the
  `gc-pre-commit-cache` volume, which takes a few minutes. Re-run it until
  the hooks are installed.

Some steps cannot be resumed and do not fit in a minute, so do not run them
in the sandbox:

- **The full test suite** (about 11 minutes for 4412 tests). Run the test
  files for the code you changed, and leave the full suite to CI.
- **Creating the test databases** (`--create-db`, the first test run, or the
  first run after adding migrations) takes about 100 seconds of migrations
  on top of the startup. If a test run is killed while the databases are
  being created, leave the tests to CI and tell the user.

## Things to know

- **Everything must happen in a single tool call.** The sandbox kills every
  process (including background processes) when a tool call ends, so `dockerd`
  cannot be left running. This is why every script starts and stops it, and
  why each call must stay under a minute (see the rule above).
- **Do not use `--workers`/`-n` above 4.** The machine has 4 physical cores,
  so more workers do not help much.
- **Startup overhead is about 35 seconds** per command (dockerd, containers
  and the `local_s3` script).
- **The test databases are reused.** postgres stores its data in the
  `gc-postgres` docker volume and `app/pytest.ini` sets `--reuse-db`. The
  first run creates and migrates them (~100 seconds extra). After adding
  migrations, pass `--create-db` once to rebuild them.
- **Do not disable pytest-randomly** (`-p no:randomly`). The xdist workers
  then collect different parametrized tests and the run errors out.
- **Docker state lives outside the repository** in
  `/projects/sandbox/.docker-state` (override with `GC_SANDBOX_STATE`).
  Images and volumes persist between tool calls. It is ~8 GB, so never put
  it inside the repository (it would end up in the docker build context).
- **Use `/usr/bin/docker`, not `docker`**, if you call docker yourself:
  `/usr/local/bin/docker` is a broken podman shim. Wrap any docker command in
  `bash .kiro/sandbox/with-docker.sh <command...>`.
- **There is no bridge network.** All containers use `--network host`, with
  the compose service names (`postgres`, `redis`, `registry`, `s3.localhost`)
  mapped to `127.0.0.1` via `--add-host`.

## Sandbox workarounds applied by `with-docker.sh`

| Problem                                                           | Workaround                                                           |
| ----------------------------------------------------------------- | -------------------------------------------------------------------- |
| Root filesystem is read-only                                      | All dockerd paths point at `$GC_SANDBOX_STATE`                       |
| `/run` is read-only, but containerd and runc hardcode paths there | Mount a tmpfs over `/run` (mounts only last for the current command) |
| `/sys/fs/cgroup` is mounted read-only                             | Remount it read-write                                                |
| iptables is unavailable                                           | `--iptables=false --bridge=none`, containers use host networking     |
| The sandbox nameserver is on loopback, which docker filters out   | `--dns 169.254.169.253` (the AWS VPC resolver)                       |
| Stale pid files from killed runs prevent containerd starting      | Delete the exec root on every start                                  |

`build-test-image.sh` also passes the sandbox `http_proxy`/`https_proxy`
through as build args so that the build steps can reach the internet.

## Network allowlist

The sandbox only allows outbound traffic to approved domains. The build and
tests need the following, which had to be added on top of the defaults:

- `cdnjs.cloudflare.com` and `unpkg.com` (`amass install` of vendored assets)
- `cdn.playwright.dev` and `storage.googleapis.com` (`playwright install chromium`)
- `vega.github.io` (the vega-lite schema is fetched when validating charts)

If a build or test fails with a DNS, SSL EOF, `403` or connection error for
an external host, check whether that host is allowed with
`curl -s -o /dev/null -w "%{http_code}\n" https://<host>/` and ask the user to
add it to the allowlist rather than changing the code.

## Before opening a pull request

1. Run the formatters and linters on the changed files:
   `timeout 55 bash .kiro/sandbox/pre-commit.sh --files <files...>`.
   This runs pre-commit inside the test image, because on the sandbox host
   the git config rewrites `https://github.com/` to a gateway that cannot
   serve the hook repositories, and the node used by the biome hook is
   missing `libatomic`. The first run takes a few minutes to install the
   hooks, after which they are cached in the `gc-pre-commit-cache` volume.
   If it is cut off by `timeout`, run it again, the installed hooks are kept.
   If a hook modifies files, re-run it and stage the changes.
2. Check migrations with `compose-run.sh python manage.py makemigrations --dry-run --check`.
3. Run the test files for the code you changed with
   `compose-run.sh pytest -n 4 <file>`, one file per tool call (see above).
   The full suite runs in CI on the pull request.
4. Push a branch and open the pull request with `gh api` (see the
   `github-cli` power; `gh pr create` does not work in the sandbox).

## Working from the fork

Work in a clone of the fork of `DIAGNijmegen/rse-grand-challenge` that the
session is set up for (not in a direct clone of the upstream repository).
Push a new branch to the fork and open the pull request from the fork branch
against `main` in `DIAGNijmegen/rse-grand-challenge`, with
`head` set to `<fork owner>:<branch>`. Reference the issue in the pull request
description (`Closes #<number>`).

If git or `gh` fail with `No user principal found for this instance`, the
sandbox gateway is not available. If a `GH_TOKEN` environment variable is
set, it can be used directly instead, without changing any git config and
without printing the token:

```bash
# git: bypass the gateway rewrite in ~/.gitconfig for a single command
GIT_CONFIG_GLOBAL=/dev/null git \
    -c "http.extraheader=Authorization: Basic $(printf 'x-access-token:%s' "$GH_TOKEN" | base64 -w0)" \
    push origin <branch>

# REST API: curl works where `gh api` does not
curl -s -H "Authorization: Bearer $GH_TOKEN" -H "Accept: application/vnd.github+json" \
    https://api.github.com/repos/DIAGNijmegen/rse-grand-challenge/pulls \
    -d '{"title": "...", "body": "...", "head": "<fork owner>:<branch>", "base": "main"}'
```
