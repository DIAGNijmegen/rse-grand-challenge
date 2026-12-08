# Running the tests in the Kiro Web sandbox

These instructions only apply to the Kiro Web cloud sandbox (the workspace is
under `/projects/sandbox`). Everywhere else, use `docker compose` and `make`
as described in `app/docs/development.rst`.

`docker compose` is not available in the Kiro sandbox, and the environment
has several restrictions that stop `dockerd` working out of the box. The
scripts in this directory work around these and replace the `docker compose`
and `make` targets used in CI.

## Commands

Run from the repository root. Each command starts `dockerd` and the
dependency containers itself, and stops them when it finishes.

```bash
# Build the image (only needed when the Dockerfile or dependencies change,
# compose-run.sh builds it automatically if it is missing). Takes ~3 minutes.
timeout 270 bash .kiro/sandbox/build-test-image.sh > /projects/sandbox/build.log 2>&1

# Run a subset of the tests
timeout 270 bash .kiro/sandbox/compose-run.sh pytest -n 4 tests/teams_tests > /projects/sandbox/test.log 2>&1
tail -5 /projects/sandbox/test.log

# Run the full test suite (equivalent to the CI django-tests job):
# do NOT run this as one command, see "Running the full test suite" below

# Check that migrations have been made (equivalent to make check_migrations)
bash .kiro/sandbox/compose-run.sh python manage.py makemigrations --dry-run --check

# Run pre-commit on the changed files
bash .kiro/sandbox/pre-commit.sh --files <files...>
```

`compose-run.sh <command...>` is the equivalent of
`make local_s3 && docker compose run --rm gc.localhost <command...>`.
`./app` is bind mounted, so code changes are picked up without a rebuild.

## Tool calls must finish in under 5 minutes

**Never run a command that can take 5 minutes or longer in a single tool
call.** The Kiro Web UI stops responding when a tool call runs for more than
5 minutes (see
[#5264](https://github.com/DIAGNijmegen/rse-grand-challenge/issues/5264)),
even if the command itself is still healthy. Because the sandbox kills every
process when a tool call ends (see below), the command cannot be moved to the
background and polled either. The only workaround is to split the work into
several tool calls that each finish in well under 5 minutes:

- Wrap every long-running command in `timeout 270`, so that the tool call
  always ends before the UI gives up.
- Redirect the output to a log file and only `tail` it. This keeps the
  output small and means it survives if the command is killed by `timeout`.
- Stay under the limit by running a few test directories at a time rather
  than the whole suite (see below). The 35 second startup overhead is paid on
  every call, so do not make the groups too small.
- The image build (`build-test-image.sh`) takes about 3 minutes, which is
  close to the limit. If it is cut off by `timeout`, run it again: the docker
  layer cache is kept in `$GC_SANDBOX_STATE`, so it resumes where it left off.

### Running the full test suite

The full suite takes about 11 minutes with `-n 4` (4412 tests), so run it as
the following groups, each in its own tool call. Together they cover every
test directory exactly once: the last group ignores the directories that are
run in the earlier groups, so new test directories are included automatically.

```bash
run_group() {
    timeout 270 bash .kiro/sandbox/compose-run.sh pytest -n 4 "$@" \
        > /projects/sandbox/test.log 2>&1
    echo "exit code: $?"
    tail -5 /projects/sandbox/test.log
}

# Group 1
run_group tests/evaluation_tests
# Group 2
run_group tests/components_tests
# Group 3
run_group tests/algorithms_tests
# Group 4
run_group tests/reader_studies_tests tests/workstations_tests
# Group 5
run_group tests/core_tests tests/challenges_tests tests/invoices_tests \
    tests/cases_tests tests/archives_tests
# Group 6: everything else
run_group tests \
    --ignore=tests/evaluation_tests --ignore=tests/components_tests \
    --ignore=tests/algorithms_tests --ignore=tests/reader_studies_tests \
    --ignore=tests/workstations_tests --ignore=tests/core_tests \
    --ignore=tests/challenges_tests --ignore=tests/invoices_tests \
    --ignore=tests/cases_tests --ignore=tests/archives_tests
```

Define `run_group` and run a single group in each tool call (shell functions
do not persist between calls). The groups are balanced by the number of test
functions, not by measured time, so if a group is killed by `timeout` (exit
code 124) split it further by test directory or file and run the parts
separately. Use `tail -1` on the log to get the pytest summary line, and
`grep -E '^(FAILED|ERROR)' /projects/sandbox/test.log` to list failures.
Only run groups that cover code you could have affected unless the user asks
for the full suite; CI runs the full suite on the pull request anyway.

## Things to know

- **Everything must happen in a single tool call.** The sandbox kills every
  process (including background processes) when a tool call ends, so `dockerd`
  cannot be left running. This is why every script starts and stops it.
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
   `timeout 270 bash .kiro/sandbox/pre-commit.sh --files <files...>` (or
   `--all-files`).
   This runs pre-commit inside the test image, because on the sandbox host
   the git config rewrites `https://github.com/` to a gateway that cannot
   serve the hook repositories, and the node used by the biome hook is
   missing `libatomic`. The first run takes a few minutes to install the
   hooks, after which they are cached in the `gc-pre-commit-cache` volume.
   If it is cut off by `timeout`, run it again, the cached hooks are reused.
   If a hook modifies files, re-run it and stage the changes.
2. Check migrations with `compose-run.sh python manage.py makemigrations --dry-run --check`.
3. Run the relevant tests with `compose-run.sh pytest -n 4 <paths>`, in
   groups that finish in under 5 minutes (see above).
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
