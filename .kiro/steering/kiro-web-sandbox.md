---
inclusion: always
---

# Kiro Web sandbox

If the workspace is under `/projects/sandbox` (the Kiro Web cloud sandbox),
read `.kiro/sandbox/README.md` before building the image, running the tests,
running pre-commit or opening a pull request.

In the sandbox:

- Never run a command that can take 5 minutes or longer in a single tool
  call, as the Kiro Web UI stops responding. Use `timeout 270`, redirect
  output to a log file, and split the work over several tool calls (for
  example, run the full test suite in the directory groups described in the
  README).
- Work in the fork and open pull requests from it against
  `DIAGNijmegen/rse-grand-challenge`.

Otherwise, ignore `.kiro/sandbox/` and use `docker compose` and `make` as
described in `app/docs/development.rst`.
