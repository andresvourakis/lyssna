# Notes for coding agents

These rules are for any AI coding agent working in this repository. People should read
CONTRIBUTING.md.

## Checks before every push

GitHub runs the checks in `.github/workflows/ci.yml` on every push, on a Mac and on Windows.
They are the safety net, not the first test. Run the same commands here first, on the whole
repository and not only on the files you changed:

```
uv sync
uvx ruff@0.17.8 check lyssna tests
uv run pytest -q
uv run pytest -q tests/legacy
```

The last command runs on a Mac only. If a command fails, fix the cause before you push. If
`ci.yml` and this list ever differ, `ci.yml` is right, and this file should be updated.

## Branch first, then main

- Push work to a branch and wait for its run on GitHub to finish.
- A change reaches `main` only when the run on its branch is green.
- After every push, watch the run to its end. The Windows job tests what a Mac cannot. If
  it fails, fix it before you report the work as done.

## Tools the checks download

The style checker is pinned to one version in `ci.yml` (`ruff@0.17.8`), so a new release of
the tool cannot fail a push by itself. To move to a newer version, change the number in
`ci.yml`, in CONTRIBUTING.md and here in one commit, and fix whatever the new version reports
in that same commit.
