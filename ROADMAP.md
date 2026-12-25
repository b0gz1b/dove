# Roadmap

What to do next on DOVE, in order, for whoever picks it up (human or agent). `CLAUDE.md` has the rules and commands; the GitHub issues have the details. This file only gives the order, what is blocked, and what isn't obvious from either.

Written on 24 December 2026. Check it against `gh issue list` and `gh pr list` before starting, and trust GitHub if they disagree.

## 1. Plan

The issues come from an audit of `25a54af`, and the owner settled the order on 24 December 2026: **fixes before features**. Nothing is set aside for outside contributors, so take the steps in order. Someone who asks for an issue can still have it.

Each numbered line is one pull request unless it says otherwise.

### Safe deployments and data

3. #177: describe how to restore the copies that `backup.py` makes (#163), and the way back.

### Tests that protect the later changes

4. #178, #179 and #180: three pull requests. #179 comes before #172 and #181, and #180 before #190 and #201.
5. #205, before #169 and #188.

### Reliability

6. #166, then #165 with #189: they share the undo and retry logic.
7. #164, then #190: both change how a poll closes.
8. #192, before #173 and #181, which add screens.
9. #201.

### What voters and readers see

10. #167 with #196, then #168: the same results code.
11. #169 with #206.
12. #170 with #171: both change `_instructions`.
13. #172 with #197, then #173.
14. #174.
15. #194, before #183: both change how names are read.
16. #195.
17. #175, then #176, so that the policy describes the final behaviour, including the backups of #163.
18. Small ones, in any order: #188, #193, #198, #199 (after #167), #200, #204.

### Features

19. #183, then #181 (after #172, #173, #179 and #192). Both are needed for 1.0.
20. #182, after #167. Then #187, which uses the same kind of button under the results.
21. #209, with the new behaviour of `/privacy erase`. Then #216, which also changes **My ballot**.
22. #208, #211 and #213, after #183: they reuse its form.
23. #186 and #184, independent of the rest. Then the first phase of #231, a static guide that uses the table of #184.
24. #185 in two pull requests, blank ballots first. Then #218, which goes with the quorum.
25. #210, after #168.
26. #207, #214 and #217, independent of each other.
27. #212, alone: it touches many messages.

### Later, without a date

#215, #219 and #220 (after #183).

After 1.0: the other phases of #231, the web dashboard, in the order of the issue. Its groundwork comes after #164 and #166, and creating polls from the web after #165 and #189.

### Version 1.0

Release it when the high and medium bugs are fixed (#162 to #175), backup and restore are documented (#177), and #181 and #183 are done. Until then, release a 0.x version after each finished group. The next one must come before anything that adds an `Election` field, so that there is a version to go back to (#162).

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

- **Web dashboard (#231):** it runs in the bot's process and is off by default. `PRIVACY.md` is updated and published before it is enabled.
- **Hosting it (#231):** the owner's instance sits behind their own reverse proxy. Don't require a particular proxy from people who host DOVE themselves.

Defaults suggested by the audit, which the owner has not reviewed one by one:

- **#164:** a poll counts as closed as soon as its closing time passes, for ballots, proxies and edits.
- **#167:** totals for points and votes, two decimals for averages, exact fractions in the export.
- **#175:** `/privacy export` names the proxy holder the person chose, but not the people who gave them a proxy.
- **#187:** only for people who can already publish the ballots.
- **Command names** keep "election" and "candidates".

## 3. Decisions only the owner can make

- **#184:** which method to suggest for each set of answers. Propose a table in the pull request. The web guide (#231) uses the same one.
- **#219:** which method to start with.
- `PRIVACY.md` and `TERMS.md` are templates with blanks on purpose: the completed versions are the ones the owner published in the Discord developer portal. When `PRIVACY.md` changes, remind the owner to update the published version.

## 4. Voting rules (#116, #117)

- The owner's choices: split votes tied for first (IRV, two-round), no Bucklin support for options left out, median removal for Majority Judgment, "at or below the average" for Nanson, Coombs stops at a majority of first choices, Schulze keeps margins.
- Each poll stores the `rules_version` it was created with, and `voting.py` keeps every version. To change a method again, raise `CURRENT_RULES` and list the method in `_CHANGED_RULES`. Never change how an existing version counts.
- `tests/unit/test_voting_examples.py` has examples worked out by hand for all 23 methods, and `tests/unit/test_rule_versions.py` covers the cases where the versions differ.

## 5. After merging to `main`

Pull requests skip the publish job, so watch the run on `main` after each merge. If publish fails, nothing is deployed. Otherwise the production host fetches the new image within about 5 minutes. GitHub doesn't show whether that worked: check on the host with `systemctl status dove-update`, which fails if the bot didn't get ready, and `journalctl -u dove-update`. A change to `compose.yaml` or `deploy/` must be copied to the host by hand.

## 6. What the live tests don't cover

Direct messages that are delivered, because the test members don't exist. `tests/integration/test_discord_data_commands.py` covers the commands that change or delete data.

## Limits to know before adding a command

- `/election` has 24 of the 25 subcommands Discord allows, and about 7,700 of the 8,000 characters. A unit test fails when either limit is passed. Put new commands in `/settings`, `/privacy` or a new group.
- The bot deletes polls by itself in two cases: the `/settings retention` period, and 30 days after a server removes the bot. Both go through `services.expired_elections`. Treat any change there as high risk, and test which polls are kept as well as which are deleted.

## How to work through this

- Use one branch per step, with one pull request to `main` and one commit per issue where practical.
- Add a test with each fix, and check that it fails without the fix.
- Have the full diff reviewed once before opening the pull request.
- Update this file in the same pull request: remove what is done and add what you left out.
