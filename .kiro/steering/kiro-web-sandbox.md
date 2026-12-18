---
inclusion: always
---

# Kiro Web sandbox

If the workspace is under `/projects/sandbox` (the Kiro Web cloud sandbox),
read `.kiro/sandbox/README.md` before building the image, running the tests,
running pre-commit or opening a pull request.

In the sandbox:

- Keep every tool call under 7 minutes, for every command, not only the
  tests. A longer tool call may never return to the agent. Wrap anything that
  might take longer than a minute in `timeout 400`, set the tool call timeout
  to at least 420000 ms, redirect the output to a log file and `tail` it.
  Run one such command at a time, not in parallel, and do not chain many
  long calls in one turn.
- Do not try to detach and poll: every process a tool call starts
  (including `dockerd` and its containers) is killed when the call ends.
  Split long work into steps that fit within the limit, and leave what
  cannot be split (such as the full test suite) to CI.
- Run the checks from `.kiro/sandbox/README.md` before opening a pull
  request. The docker-based scripts need `CAP_SYS_ADMIN`, which the sandbox
  stopped granting on 2026-12-09. `with-docker.sh` exits with code 3 when it
  is missing. Then follow "Check that docker can run" in the README: run
  pre-commit with `pre-commit-host.sh` and report exactly which checks were
  not run and why. Do not just say docker does not work.
- Work in the fork and open pull requests from it against
  `DIAGNijmegen/rse-grand-challenge`.

Otherwise, ignore `.kiro/sandbox/` and use `docker compose` and `make` as
described in `app/docs/development.rst`.
