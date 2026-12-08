---
inclusion: always
---

# Kiro Web sandbox

If the workspace is under `/projects/sandbox` (the Kiro Web cloud sandbox),
read `.kiro/sandbox/README.md` before building the image, running the tests,
running pre-commit or opening a pull request.

In the sandbox:

- Keep every tool call under about a minute, for every command, not only the
  tests. A long tool call may never return to the agent. Wrap anything that
  might take longer in `timeout 55`, redirect its output to a log file and
  `tail` it. Run one such command at a time, not in parallel.
- Do not try to detach and poll: every process a tool call starts
  (including `dockerd` and its containers) is killed when the call ends.
  Split long work into resumable steps of under a minute, and leave what
  cannot be split (such as the full test suite) to CI.
- Work in the fork and open pull requests from it against
  `DIAGNijmegen/rse-grand-challenge`.

Otherwise, ignore `.kiro/sandbox/` and use `docker compose` and `make` as
described in `app/docs/development.rst`.
