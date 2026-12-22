# Contributing to PyBase

Thank you for helping. Every open ticket is an [issue](https://github.com/1sun12/PyBase/issues), and each one has its own branch.

## Pick a ticket

1. Choose an open issue that nobody is assigned to. `good first issue` marks the easiest ones.
2. Comment on it, and wait until you're assigned, so that two people don't do the same work.
3. Read its "Related" section. Tickets that change the same file are merged one after the other.

For now, tickets are claimed in a [tracker](https://github.com/1sun12/PyBase/blob/tracker/TICKETS.md) instead of by assignee. [`AGENTS.md`](AGENTS.md#temporary-claim-a-ticket-in-the-tracker) explains how. Without write access, comment on the issue as above.

## Work on it

Most ticket branches start with a test that shows the bug. The test is marked `xfail`, an expected failure, and the branch has a draft pull request.

- **With write access:** push to the ticket's branch. Mark its draft pull request as ready when you're done.
- **Without write access:** fork the repository with all its branches, start from the ticket's branch, and open a pull request to `main`. The draft is then closed in favour of yours.

Fix the bug, then remove the `xfail` marker. The marker is strict: once the bug is fixed, the test run fails until the marker is gone. If the starter test asks for the wrong thing, say so in the issue.

## Set up and check

You need [uv](https://docs.astral.sh/uv/) and Python 3.12 or newer.

```bash
uv run --frozen pytest
uv run --frozen ruff check
uv run --frozen pyright
```

The JS SDK tests also need Node 24, and are skipped without it:

```bash
npm ci --ignore-scripts --prefix tests/sdk
```

CI runs all of this on every pull request.

## Rules

- One ticket per pull request, and no other changes in it.
- Every fix has a test that fails without it.
- Ask in the issue before you add a dependency.
- Start commit messages with the branch name: `[fix/0026-import-ids]: Check the ids of imported collections`.
- Update `docs/` when behaviour changes. Leave `CHANGELOG.md` and the version to the maintainer.
- Never commit passwords, keys, `.env` files or real accounts. Tests create their accounts while they run.
- Never commit notes or instruction files for AI assistants. The shared `AGENTS.md` is the only exception.
- In code, comments and commit messages, call the project that PyBase is compatible with "the reference server". Its name appears only in the README credits, `THIRD_PARTY_NOTICES` and the SDK package name.
