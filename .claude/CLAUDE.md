# Working in this repository

The build order is in `docs/plans/`; work inside the current plan's scope. Use the vocabulary
in `.claude/CONTEXT.md`.

## Checks

Run all of these before calling anything done:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

No `# type: ignore` or `# noqa` without a reason on the same line. ruff rule families are
added one at a time, each agreed first.

## Tests

- Test first: write it, run it red, then write the code.
- Tests run offline outside `tests/live/`. Fake every provider; never touch a real output
  directory.
- Never loosen a golden tolerance or regenerate a golden file to get green.
- Numerical tolerances have physical meaning (mm of SSH, hPa of SLP).
- Never lower the coverage fail-under.
- Paste failing output. Never claim a suite passes without running it.

## Docs

Update the docs a change invalidates, including `CHANGELOG.md` under `[Unreleased]`: what
changed, in one or two lines, with any action an operator must take in bold. A decision
whose obvious alternative was rejected for a non-obvious reason gets an ADR; ADRs are
append-only.

Comments explain why, only where the code can't. No em-dashes, no LLM register, and no
reference to Claude, Anthropic, or AI in any tracked file.

## Never

- Git writes or the `gh` CLI. The author commits.
- Running anything that writes to a real store or contacts a provider outside `tests/live/`.
- Editing `.netrc` or credentials.
- Deleting or rewriting anything under `tests/fixtures/` or `grids/`, except a `README.md`
  that describes them.
- Refactors or renames outside the given scope; propose them instead.
