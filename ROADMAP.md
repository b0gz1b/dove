# Roadmap

What to do next on DOVE, in order, for whoever picks it up (human or agent). `CLAUDE.md` has the rules and commands; the GitHub issues have the details. This file only gives the order, what is blocked, and what isn't obvious from either.

Written on 24 December 2026. Check it against `gh issue list` and `gh pr list` before starting, and trust GitHub if they disagree.

## 1. Plan

The issues come from an audit of `25a54af`, and the owner settled the order on 24 December 2026: **fixes before features**. Nothing is set aside for outside contributors, so take the steps in order. Someone who asks for an issue can still have it.

Each numbered line is one pull request unless it says otherwise.

### Database and large servers

The aim is several servers with up to 100,000 members each, while staying easy to host. The times below were measured on 26 December 2026 with made-up polls on a desktop PC, not on the production host. SQLite isn't the limit: saving a vote took about 5 ms in a poll of 100,000 ballots. So keep it.

8. **Finished polls, for the web dashboard (#231).** The ballots of finished polls are only read when needed, but the polls themselves all stay in memory: 5,000 polls of 100 ballots take about 75 MB and 3.5 s to start, mostly to check that no ballot is damaged. If the dashboard needs lists or searches over many more polls, use SQL. Index `guild_id`, `status` and `closed_at` with expressions such as `CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.status') END` rather than new columns: an older version that saves a poll then can't leave them outdated, so the format of the database stays the same and going back stays possible. Test which polls retention deletes.

Only when the bot reaches these sizes:

- **About 2,000 servers:** switch `BallotBot` to `AutoShardedBot`. Discord requires sharding from 2,500 servers.
- **About 10,000 proxies in one poll:** move proxies to their own table.
- **Saves slower than 50 ms on the host:** keep one connection open. Erased data must then also be cleared from the `-wal` file.
- **More than one bot process:** only then consider PostgreSQL. It fixes none of the steps above and makes DOVE harder to host.

### Later, without a date

After 1.0: the other phases of #231, the web dashboard, in the order of the issue. Its groundwork comes after #164 and #166, and creating polls from the web after #165 and #189.

### Version 1.0

Release it when the high and medium bugs are fixed (#162 to #175), and #181 and #183 are done. Until then, release a 0.x version after each finished group. The next one must come before anything that adds an `Election` field, so that there is a version to go back to (#162).

## 2. Decisions already made

The owner chose these on 24 December 2026. Follow them instead of the "For the owner to decide" sections of the issues.

- **Backups (#163):** `backup.py` copies the database before each deployment. Keep the last 3 copies, and none older than 7 days, as `PRIVACY.md` says.
- **Failed deployments (#163):** the host reports them and doesn't go back by itself.
- **Detailed results (#182, #210):** everyone can see the rounds and the number of people who gave each grade, even in very small polls.
- **Blank ballots (#185):** only in polls where the organiser turns them on.
- **Word grades (#210):** the default for new Majority Judgment polls, with numbers still available. Excellent, Very good, Good, Fairly good, Poor, Reject; in French: Excellent, Très bien, Bien, Assez bien, Passable, À rejeter. Existing polls keep their numbers.
- **Erasing data (#209):** `/privacy erase` offers to withdraw ballots from open polls, and explains that this changes those polls.
- **Draws below the winner (#206):** say it in one sentence under the ranking.
- **Proxy label (#207):** "by proxy" on every poll published with names, older ones included. Never name the holder, and never show it without names.
- **Tie-break seed (#217):** draw it when voting opens and show its SHA-256 on the poll. No outside source of randomness.
- **#106:** turnout has its own issue (#218). A minimum time on the server is not planned.

Chosen on 25 December 2026:

- **Several winners (#219), chosen on 26 December 2026:** Phragmén's sequential method on approval ballots. A tie that changes who is elected is announced, with what the draw gives; approvals and earlier rounds never settle it. Ties that change nothing aren't mentioned.
- **Two activities (#215), chosen on 26 December 2026:** if fewer than 5 people cast ballots that choose something, only people who can publish the ballots can use it. The button is only under `/election results`, not under the results posted at closing, and not for rankings of 3 options.
- **Web dashboard (#231):** it runs in the bot's process and is off by default. `PRIVACY.md` is updated and published before it is enabled.
- **Hosting it (#231):** the owner's instance sits behind their own reverse proxy. Don't require a particular proxy from people who host DOVE themselves.

Defaults chosen while writing them, which the owner has not reviewed one by one:

- **#186:** opening a poll and its reminder mention the role only if the creator could mention it. Changing the reminder after it was posted turns the mention off if that person couldn't.
- **#185:** the quorum counts ballots, blank and proxy ones included. A blank ballot is called "vote blanc" in French, not an abstention.
- **#210:** the setting `max_grade` turns numbers on. The files exported keep numbers.
- **#212:** direct messages and dates used as option names stay in the server's language.

- **#220:** a poll made from a Discord poll has no closing time, and k-Approval and custom points aren't offered, as they need a setting.
- **#215:** an option suits a voter who approved it, ranked it first or second, or gave it their best grade. After two options tied for first, nothing is second.

Defaults suggested by the audit, which the owner has not reviewed one by one:

- **#164:** a poll counts as closed as soon as its closing time passes, for ballots, proxies and edits.
- **#167:** totals for points and votes, two decimals for averages, exact fractions in the export.
- **#175:** `/privacy export` names the proxy holder the person chose, but not the people who gave them a proxy.
- **#187:** only for people who can already publish the ballots.
- **Command names** keep "election" and "candidates".

## 3. Decisions only the owner can make

- **#184:** review the suggested methods, their reasons and drawbacks: `_ADVICE` and `_SUGGESTIONS` at the end of `voting.py`. The web guide in `site/` uses them too. Publishing it needs GitHub Pages to be enabled, then the `Publish the guide` workflow to be run by hand.
- `PRIVACY.md` and `TERMS.md` are templates with blanks on purpose: the completed versions are the ones the owner published in the Discord developer portal. When `PRIVACY.md` changes, remind the owner to update the published version.

## 4. Voting rules (#116, #117)

- The owner's choices: split votes tied for first (IRV, two-round), no Bucklin support for options left out, median removal for Majority Judgment, "at or below the average" for Nanson, Coombs stops at a majority of first choices, Schulze keeps margins.
- Each poll stores the `rules_version` it was created with, and `voting.py` keeps every version. To change a method again, raise `CURRENT_RULES` and list the method in `_CHANGED_RULES`. Never change how an existing version counts.
- `tests/unit/test_voting_examples.py` has examples worked out by hand for all 24 methods, and `tests/unit/test_rule_versions.py` covers the cases where the versions differ.

## 5. After merging to `main`

Pull requests skip the publish job, so watch the run on `main` after each merge. If publish fails, nothing is deployed. Otherwise the production host fetches the new image within about 5 minutes. GitHub doesn't show whether that worked: check on the host with `systemctl status dove-update`, which fails if the bot didn't get ready, and `journalctl -u dove-update`. A change to `compose.yaml` or `deploy/` must be copied to the host by hand.

## 6. What the live tests don't cover

Direct messages that are delivered, because the test members don't exist. `tests/integration/test_discord_data_commands.py` covers the commands that change or delete data.

## Limits to know before adding a command

- `election.ballots` of a finished poll may read the database. In a loop over all polls, ask `Store.ballots_of` or `ballot_count` first, or every ballot comes back into memory.
- `_MIGRATIONS` in `store.py` changes the format of the database. Once a new one is deployed, going back needs a backup, so add one only if older versions would misread the data.
- DOVE has 24 methods, and Discord allows 25 choices in the menus that list them.
- `/election` has 24 of the 25 subcommands Discord allows, and all but a few of the 8,000 characters. A unit test fails when either limit is passed. Put new commands in `/settings`, `/privacy` or a new group, and new settings of a poll in the form that `more_settings` opens (`OptionsForm`), which can have one more field.
- The bot deletes polls by itself in two cases: the `/settings retention` period, and 30 days after a server removes the bot. Both go through `services.expired_elections`. Treat any change there as high risk, and test which polls are kept as well as which are deleted.

## How to work through this

- Use one branch per step, with one pull request to `main` and one commit per issue where practical.
- Add a test with each fix, and check that it fails without the fix.
- Have the full diff reviewed once before opening the pull request.
- Update this file in the same pull request: remove what is done and add what you left out.
