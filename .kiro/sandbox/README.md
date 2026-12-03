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
bash .kiro/sandbox/build-test-image.sh > /projects/sandbox/build.log 2>&1

# Run the full test suite (equivalent to the CI django-tests job)
timeout 1500 bash .kiro/sandbox/compose-run.sh pytest -n 4 > /projects/sandbox/test.log 2>&1
tail -1 /projects/sandbox/test.log

# Run a subset of the tests
bash .kiro/sandbox/compose-run.sh pytest -n 4 tests/teams_tests

# Check that migrations have been made (equivalent to make check_migrations)
bash .kiro/sandbox/compose-run.sh python manage.py makemigrations --dry-run --check

# Run pre-commit on the changed files
bash .kiro/sandbox/pre-commit.sh --files <files...>
```

`compose-run.sh <command...>` is the equivalent of
`make local_s3 && docker compose run --rm gc.localhost <command...>`.
`./app` is bind mounted, so code changes are picked up without a rebuild.

## Things to know

- **Everything must happen in a single tool call.** The sandbox kills every
  process (including background processes) when a tool call ends, so `dockerd`
  cannot be left running. This is why every script starts and stops it.
- **The full suite takes about 11 minutes** with `-n 4` (4412 tests). The
  machine has 4 physical cores, so more workers do not help much. Always
  redirect output to a log file, use a long tool timeout (e.g. 1800000 ms),
  and wrap the command in `timeout` so a stall cannot run forever.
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
   `bash .kiro/sandbox/pre-commit.sh --files <files...>` (or `--all-files`).
   This runs pre-commit inside the test image, because on the sandbox host
   the git config rewrites `https://github.com/` to a gateway that cannot
   serve the hook repositories, and the node used by the biome hook is
   missing `libatomic`. The first run takes a few minutes to install the
   hooks, after which they are cached in the `gc-pre-commit-cache` volume.
   If a hook modifies files, re-run it and stage the changes.
2. Check migrations with `compose-run.sh python manage.py makemigrations --dry-run --check`.
3. Run the relevant tests, or the full suite, with `compose-run.sh pytest -n 4`.
4. Push a branch and open the pull request with `gh api` (see the
   `github-cli` power; `gh pr create` does not work in the sandbox).
