# Contributing to PyBase

Thank you for helping. Every open ticket is an [issue](https://github.com/1sun12/PyBase/issues), and each one has its own branch.

Found a security hole? Don't open an issue, [report it privately](SECURITY.md).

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

The browser tests of the dashboard need Chromium, and are skipped without it:

```bash
uv run --frozen playwright install --only-shell chromium
```

CI runs all of this on every pull request.

## Attack tests

The attack suite tests PyBase the way an attacker would. Its tests are in `tests/test_attack_<topic>.py`, one file per ticket, and run with the normal `pytest`. They only attack a PyBase that they started themselves: a test that tries to reach another host fails.

`tests/conftest.py` has what they share:

- `visitors`: the login headers of a `guest`, an `owner`, an `other` user, a `staff` member (a second auth collection) and a `superuser`.
- `targets`: a record in each of the collections `closed` (superusers only), `owned` (its owner only) and `public` (everyone), with a hidden field and relations between them.
- `client`: sends requests to the app inside the test. Use it unless you need a raw connection.
- `server`: a real `pybase serve` process with the same data, as `(process, port)` on `127.0.0.1`.

```python
def test_a_stranger_cannot_read_an_owned_record(client, visitors, targets):
    url = f"/api/collections/owned/records/{targets['owned'].id}"
    assert client.get(url, headers=visitors["other"]).status_code == 404
```

- Write the test so that it passes when PyBase is safe.
- If the attack works, open an issue for the bug and mark the test with it: `@pytest.mark.xfail(strict=True, reason="#123")`. Don't fix the bug in the attack ticket.
- Lower time limits with `monkeypatch` instead of waiting for them. It doesn't reach the `server` process. The whole suite should add less than about a minute.

## Dashboard tests

The dashboard's pages are tested in a real browser, in `tests/test_ui*.py`. The `page` fixture is an empty tab for the `server`. Any error in the browser's console fails the test. If the test causes one on purpose, such as a refused login, take it off the `console` list:

```python
assert "status of 400" in console.pop()
```

## Rules

- One ticket per pull request, and no other changes in it.
- Every fix has a test that fails without it.
- Ask in the issue before you add a dependency.
- Start commit messages with the branch name: `[fix/0026-import-ids]: Check the ids of imported collections`.
- Update `docs/` when behaviour changes. Leave `CHANGELOG.md` and the version to the maintainer.
- Never commit passwords, keys, `.env` files or real accounts. Tests create their accounts while they run.
- Commit under your own git identity. AI tools are welcome as helpers, but never as author, committer or `Co-Authored-By` of a commit.
- Never commit notes or instruction files for AI assistants. The shared `AGENTS.md` is the only exception.
- In code, comments and commit messages, call the project that PyBase is compatible with "the reference server". Its name appears only in the README credits, `THIRD_PARTY_NOTICES` and the SDK package name.
