# Running the tests in the Kiro Web sandbox

These instructions only apply to the Kiro Web cloud sandbox (the workspace is
under `/projects/sandbox`). Everywhere else, use `docker compose` and `make`
as described in `app/docs/development.rst`.

`docker compose` is not available in the Kiro sandbox, and the environment
has several restrictions that stop `dockerd` working out of the box. The
scripts in this directory work around these and replace the `docker compose`
and `make` targets used in CI.

## Rule: no long-running tool calls

A tool call that runs for too long may never return to the agent, and the
Kiro Web UI stops responding, even after the command has finished (see
[#5264](https://github.com/DIAGNijmegen/rse-grand-challenge/issues/5264)).
This applies to every command, not only the tests: builds, pre-commit,
`uv`/`npm` installs, large clones, `sleep` and polling loops. No limit is
documented by Kiro. Silent `sleep` calls of 180, 300, 420 and 600 seconds
returned normally, while a `sleep 900` locked up the session. So:

- **Keep every tool call under 7 minutes.** Wrap anything that might take
  longer than a minute in `timeout 400`, and give the tool call itself a
  timeout of at least 420 seconds (420000 ms) so that it is not cut off
  earlier by the default. Redirect the output to a log file under
  `/projects/sandbox/` and only `tail` the log afterwards.
- **Run one such command at a time**, not several long tool calls in
  parallel.
- **Do not chain many long calls in one turn.** The `sleep 900` lock-up
  happened about 2 minutes into the call, after the same turn had already
  spent 25 minutes in long calls, so the total time of a turn may also
  matter. After a few long calls, report progress to the user and continue
  in the next turn.
- **Do not try to detach and poll.** Each tool call runs in its own PID
  namespace and every process it started, including ones started with
  `nohup`, `setsid` or `&`, is killed when the call ends. This includes
  `dockerd`, and with it every container, so `docker run -d` and
  `docker exec -d` do not survive either.
- **Split long work into steps that each finish within the limit.** If a
  step is killed by `timeout` (exit code 124), split it further rather than
  raising the timeout. If something cannot be split, leave it to CI on the
  pull request and tell the user what was not run locally.

## Commands

Run from the repository root, each command in its own tool call with a tool
timeout of 420000 ms. Each command starts `dockerd` and the dependency
containers itself, and stops them when it finishes.

```bash
# Run the tests for the code you changed, one or a few test directories per
# tool call. tests/evaluation_tests (499 tests, the largest directory) takes
# about 2 minutes including startup.
timeout 400 bash .kiro/sandbox/compose-run.sh pytest -n 4 tests/evaluation_tests \
    > /projects/sandbox/test.log 2>&1; echo "exit code: $?"
tail -1 /projects/sandbox/test.log
grep -E '^(FAILED|ERROR)' /projects/sandbox/test.log

# Check that migrations have been made (equivalent to make check_migrations)
timeout 400 bash .kiro/sandbox/compose-run.sh python manage.py makemigrations --dry-run --check \
    > /projects/sandbox/migrations.log 2>&1; echo "exit code: $?"
tail -5 /projects/sandbox/migrations.log

# Run pre-commit on the changed files
timeout 400 bash .kiro/sandbox/pre-commit.sh --files <files...> \
    > /projects/sandbox/pre-commit.log 2>&1; echo "exit code: $?"
tail -20 /projects/sandbox/pre-commit.log

# Build the image (only needed when the Dockerfile or dependencies change,
# compose-run.sh builds it automatically if it is missing). Takes ~3 minutes.
timeout 400 bash .kiro/sandbox/build-test-image.sh > /projects/sandbox/build.log 2>&1; echo "exit code: $?"
tail -5 /projects/sandbox/build.log
```

`compose-run.sh <command...>` is the equivalent of
`make local_s3 && docker compose run --rm gc.localhost <command...>`.
`./app` is bind mounted, so code changes are picked up without a rebuild.

The full test suite takes about 11 minutes (4412 tests), so it does not fit
in one tool call. Run the directories for the code you changed and leave the
full suite to CI, unless the user asks for it. In that case, run it as
groups of directories that each finish within the limit, using `--ignore`
in the last group so that no directory is missed, over more than one turn.

If a step is killed by `timeout`, re-running it continues where it stopped
for the image build (completed docker layers are cached), the first
pre-commit run (installed hooks are kept in the `gc-pre-commit-cache`
volume) and creating the test databases (applied migrations are kept).

## Things to know

- **Everything must happen in a single tool call.** The sandbox kills every
  process (including background processes) when a tool call ends, so `dockerd`
  cannot be left running. This is why every script starts and stops it, and
  why each call must stay within the limit (see the rule above).
- **Do not use `--workers`/`-n` above 4.** The machine has 4 physical cores,
  so more workers do not help much.
- **Startup overhead is about 25 seconds** per test run (dockerd, containers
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

## If a script fails

The scripts are expected to work. Do not conclude that the sandbox is
unsupported, and do not skip the tests or pre-commit, without diagnosing:

1. Re-run the script once, and read the end of its log and
   `$GC_SANDBOX_STATE/dockerd.log`.
2. If the log shows `mount: /run: permission denied` or
   `mount: /sys/fs/cgroup: permission denied`, check that the session has
   `CAP_SYS_ADMIN`: `grep CapEff /proc/self/status` must show bit 21 set
   (the value, read as hex, must satisfy `(0x<CapEff> >> 21) & 1 == 1`).
   Without it the sandbox cannot mount, so `dockerd` cannot work. Ask the
   user to start a new session rather than working around it.
3. If the failure is a DNS, SSL, `403` or connection error, see
   "Network allowlist" below.
4. If you still cannot run the checks, say exactly which command failed and
   with what error, in the pull request description and to the user, and
   leave the checks to CI. Never state that docker or the sandbox "does not
   work" in general.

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
   `timeout 400 bash .kiro/sandbox/pre-commit.sh --files <files...>`.
   This runs pre-commit inside the test image, because on the sandbox host
   the git config rewrites `https://github.com/` to a gateway that cannot
   serve the hook repositories, and the node used by the biome hook is
   missing `libatomic`. The first run takes a few minutes to install the
   hooks, after which they are cached in the `gc-pre-commit-cache` volume.
   If it is cut off by `timeout`, run it again, the installed hooks are kept.
   If a hook modifies files, re-run it and stage the changes.
2. Check migrations with `compose-run.sh python manage.py makemigrations --dry-run --check`.
3. Run the test directories for the code you changed with
   `compose-run.sh pytest -n 4 <directories>` (see above). The full suite
   runs in CI on the pull request.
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
