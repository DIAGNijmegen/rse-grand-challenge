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
- Always run the pre-commit and test commands from `.kiro/sandbox/README.md`
  (`pre-commit.sh`, `compose-run.sh`) before opening a pull request, and
  run the new test on the unfixed code first (red/green). Never claim that
  docker, the tests or pre-commit "do not work in the sandbox" without having
  run those scripts in the current session. If a script fails, follow
  "If a script fails" in the README, and report the exact error in the pull
  request and to the user. Do not describe it as a general limitation.
- Work in the fork and open pull requests from it against
  `DIAGNijmegen/rse-grand-challenge`.

Otherwise, ignore `.kiro/sandbox/` and use `docker compose` and `make` as
described in `app/docs/development.rst`.
