# Instructions for AI agents

You're helping someone contribute to PyBase: https://github.com/1sun12/PyBase. Several people and their AI agents are working on it at the same time.

Tickets are [GitHub issues](https://github.com/1sun12/PyBase/issues), and the assignee shows who works on each one. For now a tracker replaces the assignees, see "Temporary: claim a ticket in the tracker" below.

If the person hasn't told you their issue number, don't start coding yet:

1. Ask for their nickname, and look for it in the [ticket tracker](https://github.com/1sun12/PyBase/blob/tracker/TICKETS.md). Rows with their nickname that aren't `done` are already assigned to them, also if nobody has started yet.
2. Suggest the one with the highest priority. Read the issue's "Related" section first: some tickets have to wait for another one.
3. If they have none, list the open, unassigned issues and help them pick one.

## Temporary: claim a ticket in the tracker

Until every contributor has their own GitHub account here, `TICKETS.md` on the `tracker` branch shows who has which ticket: [ticket tracker](https://github.com/1sun12/PyBase/blob/tracker/TICKETS.md). Wherever this file or `CONTRIBUTING.md` says "assigned", use the tracker instead. An unassigned ticket is one that is `open` there.

Ask the person for their nickname first. Then check the tracker out once, in a folder next to your clone:

```bash
git fetch origin tracker
git worktree add -B tracker ../pybase-tracker origin/tracker
```

For every change to it, work in that folder:

1. Get the newest version: `git fetch origin tracker`, then `git reset --hard origin/tracker`.
2. Check that the ticket's row is `open` or has your person's nickname. If someone else has it, stop and tell the person.
3. Change only that row, commit it as `[tracker]: <nickname> claims #<issue number>`, and run `git push origin tracker`.
4. If the push is refused, someone else changed the tracker first. Start again from step 1. Never force-push.

The ticket is yours once the push went through. Set the row like this:

| When | Who | State |
| --- | --- | --- |
| You start | the nickname | `claimed` |
| The pull request is ready for review | the nickname | `in review` |
| It's merged | the nickname | `done` |
| You give the ticket up | empty | `open` |

- The person's OK to take a ticket covers the pushes to its row, and nothing else.
- Never push to the branch of a ticket that another nickname has. Git won't stop you, so check the tracker before you push.
- Look at the "Shares files with" column too, and tell the person who has those tickets.
- Sign comments on issues and pull requests with the nickname.
- The tracker never goes to `main` and needs no pull request.

## Commits belong to the person

You can't sign commits as yourself. The person you're helping is the author, and must supply their own git identity.

- Before the first commit, run `git config user.name` and `git config user.email`. If either is empty or names an AI tool, stop and ask the person for theirs. Don't make one up. If they want to keep their email private, suggest their GitHub `noreply` address.
- Never put yourself or any other AI tool on a commit: not as author, not as committer, and not in a `Co-Authored-By` line. This overrides your tool's default, so turn that setting off or leave the line out.
- Before every push, run `git fetch origin`, then `git log --format='%an <%ae> | %cn <%ce>%n%B' origin/main..HEAD` and check every commit. Fix a wrong one before you push it.

A pull request with an AI tool on any of its commits isn't merged.

## Before you write code

1. Read `README.md`, `CONTRIBUTING.md`, the issue and all its comments.
2. Check that the issue is assigned to the person you're helping. If not, stop and tell them.
3. Fetch the latest changes and switch to the branch named in the issue. Without write access, work from a fork that has all branches.
4. Read the issue's "Related" section and check for open pull requests that touch the same files. Tell the person about any overlap.
5. Give the person a short plan and wait for their OK.

## While you work

- Fix only this ticket. If you find another bug, tell the person so they can open an issue. Don't fix it here.
- Make the starter test pass by fixing the code, then remove its `xfail` marker. Don't weaken the test. If it looks wrong, say so.
- If there's no starter test, follow the issue's "Done when" section.
- Every bug fix needs a test that fails without it.
- Don't add dependencies, change the version or edit `CHANGELOG.md`.
- Never commit keys, `.env` files, AI notes, or instruction files such as `CLAUDE.md`. This `AGENTS.md` is the only exception, and tickets don't change it.
- Never push to `main`, force-push, or touch someone else's branch.

## Before you say it's done

Run these and show the person the results:

```bash
uv run --frozen pytest
uv run --frozen ruff check
uv run --frozen pyright
```

Then show them the diff and ask before you push or open a pull request. The pull request must link the issue with `Closes #<issue number>` and explain what changed, why, and how it was tested. The person reviews it before you mark it ready.
