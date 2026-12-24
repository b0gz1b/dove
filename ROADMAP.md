# Roadmap

What to do next on DOVE, in order, for whoever picks it up (human or agent). `CLAUDE.md` has the rules and commands; the GitHub issues have the details. This file only gives the order, what is blocked, and what isn't obvious from either.

Written on 24 December 2026. Check it against `gh issue list` and `gh pr list` before starting, and trust GitHub if they disagree.

## 1. Ship `fix/closing-results` (done)

Merged and deployed on 24 December 2026 (#132).

## 2. Decisions only the owner can make

A native French speaker should read `i18n.py` and the French texts in `voting.py`: every message was rewritten.

`PRIVACY.md` and `TERMS.md` are templates with blanks on purpose: the completed versions are the ones the owner published in the Discord developer portal. When `PRIVACY.md` changes, remind the owner to update the published version.

## 3. Voting rules (#116, #117) (done)

- The owner's choices: split votes tied for first (IRV, two-round), no Bucklin support for options left out, median removal for Majority Judgment, "at or below the average" for Nanson, Coombs stops at a majority of first choices, Schulze keeps margins.
- Each poll stores the `rules_version` it was created with, and `voting.py` keeps every version. To change a method again, raise `CURRENT_RULES` and list the method in `_CHANGED_RULES`. Never change how an existing version counts.
- `tests/unit/test_voting_examples.py` has examples worked out by hand for all 23 methods, and `tests/unit/test_rule_versions.py` covers the cases where the versions differ.

## 4. Dependency updates (#120 to #124) (done)

The five GitHub Actions updates are combined in one pull request. Every action now runs on Node 24, which needs Actions runner 2.327.1 or later; the self-hosted deploy runner had 2.338.2 on 24 December 2026.

Pull requests skip the publish and deploy jobs, so watch the first run on `main` after the merge. If publish fails, nothing is deployed. If deploy fails, check that the bot is still running.

## 5. Gaps left by `fix/closing-results` (live tests done)

- `tests/integration/test_discord_data_commands.py` covers the commands the live tests didn't call: `edit`, `export`, `cancel`, `delete`, `decline_proxy`, `/settings retention`, `/privacy export` and `/privacy erase`. One thing stays untested against Discord: direct messages that are delivered, because the test members don't exist.
- **For the owner:** #106 left out two optional parts, a minimum time on the server and turnout in the results. Open a new issue if you want them.

## Limits to know before adding a command

- `/election` has 24 of the 25 subcommands Discord allows, and about 7,700 of the 8,000 characters. A unit test fails when either limit is passed. Put new commands in `/settings`, `/privacy` or a new group.
- The bot deletes polls by itself in two cases: the `/settings retention` period, and 30 days after a server removes the bot. Both go through `services.expired_elections`. Treat any change there as high risk, and test which polls are kept as well as which are deleted.

## How to work through this

- Use one branch per step, with one pull request to `main` and one commit per issue where practical.
- Add a test with each fix, and check that it fails without the fix.
- Have the full diff reviewed once before opening the pull request.
- Update this file in the same pull request: remove what is done and add what you left out.
