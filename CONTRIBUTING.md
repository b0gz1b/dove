# Contributing to DOVE

Thanks for helping. For questions, see [SUPPORT.md](SUPPORT.md). Report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).

## Before you start

- Comment on the issue you want to work on, and wait for the maintainer to assign it to you. An assigned issue is taken.
- Discuss a new feature or a change to a voting method in an issue before writing code.
- [ROADMAP.md](ROADMAP.md) gives the order of planned work and what is waiting for a decision.

## Setup

You need Git, `make` and Python 3.13. Fork the repository if you don't have write access, then:

```bash
git clone https://github.com/b0gz1b/dove.git   # or your fork
cd dove
python3.13 -m venv .venv && . .venv/bin/activate
python -m pip install -r requirements-dev.txt
make check
```

`make check` runs lint, randomized voting checks, unit tests and simulated Discord flows. It needs no Discord token. The live tests use a real test bot and server: see [README_TESTING.md](README_TESTING.md). Never run them against a production bot or server.

To run a single test file:

```bash
python -m pytest tests/unit/test_store.py -q
```

When running the whole test suite with pytest, pass `-m "not integration"`.

## Code rules

- Put logic in `voting.py` (methods, ballots, tallies), `services.py` (poll workflows), `counting.py` (which ballots count, the count and the export), `result_facts.py` (what to tell about a result) or `store.py` (data and SQLite), so it can be tested without Discord. `access.py` tells what a server member may see and do, for the bot and for the planned web dashboard. `bot.py` holds Discord views, embeds and commands.
- New `Election` fields need defaults, and data saved by older versions must still load. Add a test in `tests/unit/test_store.py`.
- The English text of a message is its translation key. When you change a message, update its French entry in `_FR` in `i18n.py`. `BallotError` messages with a variable part go in `ballot_error()`.
- In messages, say "poll" and "option", never "election" or "candidate", in plain words.
- Ballots are private: don't log them, and keep anonymous publication anonymous.
- Add any new top-level module to the `COPY` line in `Dockerfile`.
- Lint with ruff (`make lint`), but don't run `ruff format`: the codebase isn't formatted with it.
- Never edit, delete or commit `elections.json`. Despite its name it is a SQLite database holding real ballots, and the same goes for its `-wal` and `-shm` files.

## Voting rules

Never change how an existing rules version counts: saved polls must keep their results. To change a method, raise `CURRENT_RULES` and list the method in `_CHANGED_RULES` in `voting.py`. [ROADMAP.md](ROADMAP.md) records the choices already made.

## Pull requests

- One subject per pull request.
- For a fix, add a test that fails without it.
- Start commit messages with `fix:`, `feat:` or `docs:`, as in the history.
- Run `make check` first.

## AI-assisted contributions

They are welcome. Say so in the pull request, and understand and test what you submit.

## Contributions without code

- Improve the French wording in `i18n.py` or `voting.py`.
- Fix or clarify the documentation.
- Check a voting method's results by hand, and report any difference in an issue.

## What to expect

[@b0gz1b](https://github.com/b0gz1b) reviews pull requests. Replies are best effort, with no promised time. Merging to `main` deploys to production, so a merge may wait for a good moment. See [GOVERNANCE.md](GOVERNANCE.md) for how decisions are made.
