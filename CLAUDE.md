# DOVE

Discord bot for polls with 24 voting methods. Tallies are computed by `whalrus`, except Phragmén (`phragmen.py`). Production runs Python 3.13.

`ROADMAP.md` says what to work on next and what needs a decision from the owner.

## Working rules

The owner asked for these:

- Work through pull requests to `main`, one per step of the roadmap.
- Ask the owner before any merge, release, publication or change to a secret.
- Public texts written by an agent (issues, pull requests, comments, release notes, web pages) say that an AI agent wrote them at the owner's request.
- Never put tokens, the owner's personal details or unpublished security problems in public texts. That includes commits and the files of this repository.
- Keep a short list of what is waiting for the owner, and give it to them when you report.

## Commands

- `make check`: everything CI runs without Discord (lint, `fuzz.py`, unit tests, `test_bot.py`). Takes a few seconds; run it before calling a change done.
- `python3 -m pytest tests/unit/test_store.py -q`: one test file.
- Always pass `-m "not integration"` when running the whole pytest suite.
- `python3 -m pytest -m integration` uses the **live Discord API** with a test bot. Run it without asking when `TEST_BOT_TOKEN` and `TEST_GUILD_ID` are already set for the disposable test server; otherwise ask. Never point it at the production bot or server, and never print the token.

## Architecture

- `voting.py`: rule registry (`_SPECS`), ballot parsing and tallying. No Discord code.
- `services.py`: election workflows on top of `Store`. No Discord code.
- `counting.py`: which ballots count, their published order, the count in a thread and the export. No Discord code.
- `result_facts.py`: what to tell about a result (notices, ranking, chart, turnout), for Discord and the website. No Discord code.
- `access.py`: what a server member may see and do.
- `store.py`: `Election` dataclass and SQLite persistence.
- `bot.py`: Discord views, embeds and slash commands. Put new logic in the modules above so it can be tested without Discord.
- `web.py` and `pages/`: the web dashboard (#231), in the bot's process and off unless `WEB_BASE_URL` is set. It must never stop the bot, nor log who visits. `sign_in.py`: Discord sign-in and sessions, kept in memory only.
- `backup.py`: copies the database; `deploy/dove-update.sh` runs it on the host before each update.
- `i18n.py`: English and French messages.

## Gotchas

- **Merging or pushing to `main` deploys to production.** So does running the release workflow on `main`. A `v*.*.*` tag publishes a release.
- `elections.json` is a SQLite database despite its name, with `-wal`/`-shm` files beside it. It holds real ballots: never edit, delete or commit it.
- New `Election` fields need defaults, and data saved by older versions must still load. Add a test in `tests/unit/test_store.py`.
- The English text *is* the translation key. Changing a message means updating its key in `_FR`; `BallotError` messages with a variable part go in `ballot_error()`. A missing entry shows English at run time; `tests/unit/test_i18n.py` catches it.
- Say "poll" and "option" (never "election" or "candidate") in messages, in plain words.
- Ballots are private. Don't log them, and keep anonymous publication anonymous.
- New top-level modules must be added to the `COPY` line in `Dockerfile`.
- Lint with ruff, but don't run `ruff format`: the codebase isn't formatted with it.
