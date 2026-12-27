# DOVE

English | [Français](README.fr.md)

[![CI](https://github.com/b0gz1b/dove/actions/workflows/release.yml/badge.svg?branch=main)](https://github.com/b0gz1b/dove/actions/workflows/release.yml) [![License](https://img.shields.io/github/license/b0gz1b/dove?label=License)](LICENSE)

**Discord Options & Voting Engine** is a Discord bot that runs polls with 24 voting methods, from plurality to Schulze. Members vote through buttons and forms, and ballots stay private unless they are published after the poll closes. Tallies are computed locally by [whalrus](https://github.com/francois-durand/whalrus). Polls are in English or French, as each server chooses, and private answers follow each member's Discord language.

**[Add DOVE to your server](https://discord.com/oauth2/authorize?client_id=1582733083214483588)**, or [host it yourself](#running-the-bot).

![An open poll called "Saturday outing" with four options to rank and buttons to vote, next to its results: Cinema wins by instant-runoff, although Board games had the most first choices.](docs/poll-en.png)

*Drawn from the bot's real messages, with made-up ballots. Discord's display may differ slightly.*

DOVE is ready for everyday use. Updates don't change how existing polls are counted, and [version numbers](#upgrade) tell people who host it when an update may need action from them.

- [Voting methods](#voting-methods)
- [Usage](#usage)
- [Running the bot](#running-the-bot)
- [Data and privacy](#data-and-privacy)
- [Development](#development)
- [Help and contributing](#help-and-contributing)

## Voting methods

| Ballot | Methods |
|---|---|
| Pick one | Plurality |
| One vote against | Veto (anti-plurality) |
| Approve any number | Approval<br>**Several winners:** Phragmén |
| Grade every option | Range voting, Majority Judgment |
| Rank the options | **Positional:** Borda, k-Approval, custom points, Bucklin (instant), Bucklin (by rounds)<br>**Elimination:** Instant-Runoff, Two-round, Coombs, Baldwin, Nanson, Kim-Roush<br>**Condorcet:** Condorcet, Copeland, Maximin, Schulze, Ranked Pairs, Black, Simplified Dodgson |

`/method choose` asks three questions and privately suggests a method and an alternative, each with a drawback and a command to copy. `/election learn` explains each method in Discord.

**Ranking.** **Vote** opens a private menu where you pick the options one at a time, best first. **Tie with the previous one** ties your last choice with the one before, **Undo** and **Start over** take choices back, and nothing is saved until you press **Save**. Options you don't rank count as explained below. You can also press **Type it instead** and write the ranking.

**Ranking syntax.** In that form, `2 > 1 = 3` ranks option 2 first and ties options 1 and 3. Options can be written by number or by name, and `~` also marks a tie. Options left out are tied for last, except in Bucklin (by rounds), where they get no support from that ballot. k-Approval and custom points need every option ranked, without ties.

**Ties.** If a method ends with several winners, they are announced as tied. Instant-Runoff, Two-round, Coombs, Baldwin and Ranked Pairs may also have to break ties during the count. For these, DOVE draws a random seed when voting opens and favours options in ascending order of `sha256(seed + "\0" + name)`, encoded in UTF-8. The seed is saved, so the result is stable. The poll shows its SHA-256 from the start and the seed itself once closed, so anyone can check the tie-break, and that the seed wasn't drawn again after the votes (`printf %s SEED | sha256sum`). Whoever runs the bot can read the seed during the vote. Polls opened by older versions draw theirs at closing. The results say when such a tie-break decided the winner. In Ranked Pairs, it is duels that are put in order: equally strong duels are taken in the order of their winner, the option favoured by the tie-break first. Duels with the same winner are taken in the reverse order of their loser. An exactly tied duel is included too, once in each direction.

**Several winners.** Phragmén's method fills the number of seats given by `k`, from approval ballots. Each seat costs 1, shared by everyone who approved the option that gets it, and goes to the option whose supporters would then have paid the least each. With 60 people who approve one group of options and 40 another, 5 seats go 3 and 2. If a tie changes who is elected, DOVE announces which options are tied and for how many seats, with what the draw described above gives, in case a decision is needed. If it doesn't change who is elected, nothing is said. With too many ties to check, the draw settles them and the results say so.

**Tied ranks in a ballot.** In Instant-Runoff and Two-round, a ballot with several remaining options tied first splits its vote equally between them. A ballot that ties every remaining option doesn't count in that round. In Coombs and Kim-Roush, a ballot with several options tied for last splits its vote against equally between them.

A web page in [`site/`](site/) asks the same three questions and writes the `/election create` command for you, with only the settings that apply to the method. It is in English and French, and nothing typed in it leaves your browser. To use it from a copy of this repository, run `python3 -m http.server -b 127.0.0.1 -d site` and open <http://127.0.0.1:8000>.

## Usage

Create a poll with `/election create`: give a title and a method, then type 2 to 25 options, one per line, in the form that opens. You can also list them in `candidates`, separated by commas. In the form and in suggestions, names can contain commas, semicolons and colons, such as `Dune: Part Two`, but not `>`, `=` or `~`; `candidates` refuses all of these. When a name contains a comma or a semicolon, voters type one grade per line. With `open_submissions`, you can start with one option or none. Voting opens immediately unless you choose otherwise. Members use the buttons on the poll to vote, check their ballot or give a proxy, and can change their ballot until the poll closes.

Before voting opens, the creator and members with **Manage Server** can correct the options with the **Correct options** button of the poll: choose an option, then rename it, remove it, or remove its description. A renamed option keeps its description and who suggested it; a removed suggestion stays in `option_recap` as rejected. Nothing can be corrected once voting opens or a ballot exists.

To run a similar poll again, open the menu of a poll's message and choose **Apps > Copy this poll**. A form proposes its title and options, and submitting it creates a poll in the same channel with the same method and settings: `k`, `points`, `max_grade`, duration, reminder, who can vote, mention of the role (if you could mention it yourself), whether ballots can be published with names, test poll, quorum, blank ballots, collecting options and its limit of suggestions, and draft. Descriptions of options kept under the same name are copied. Ballots, proxies, suggestions, options suggested by members, names and the start time are not, and the new poll uses the current rules. Polls created by earlier versions may not have kept their duration: you are told when something couldn't be copied. It works on finished polls, for anyone who can see the poll and write in the channel. **If your server limits who can use `/election`** (Server Settings > Integrations), set the same limit on **Copy this poll**: Discord treats it as a separate command.

To turn one of Discord's own polls into a DOVE poll, open the menu of its message and choose **Apps > Turn into a DOVE poll**. A form proposes its question and answers, and you choose the voting method. The new poll is open at once, with no closing time: set one with `/election edit`. Votes already cast are not copied, and the Discord poll doesn't change. k-Approval and custom points need a setting, so use `/election create` for them. This menu needs the same limit as **Copy this poll**.

Optional settings of `/election create`:

| Setting | Effect |
|---|---|
| `k`, `points`, `max_grade` | Parameters of k-Approval, custom points, and the graded methods. For Phragmén, `k` is the number of winners and is required. Without `max_grade`, Range voting goes up to 10 and Majority Judgment uses words |
| `duration_minutes` | Closes the poll automatically, up to 30 days after voting opens. `/election edit` on an open poll counts from the moment you use it, so the poll can then last longer |
| `reminder_minutes` | Posts a reminder this long before closing |
| `start_at` | Opens voting at an ISO 8601 time with a timezone, such as `2030-01-31T18:00+00:00` |
| `manual_start` | Keeps the poll as a draft until `/election start` |
| `open_submissions`, `max_suggestions` | Lets members suggest options for approval before voting opens, with a limit on pending suggestions per member (5 by default) |
| `eligible_role` | Only members with this role can vote or give a proxy. A proxy holder doesn't need the role to vote for someone who has it. The role is checked when a ballot is cast, including by proxy; ballots already cast stay valid |
| `public_ballots` | Allows ballots to be published with names |
| `dummy` | Test poll: one person can cast several ballots, up to 100 including those cast by proxy |
| `time_zone` | Makes a poll about dates, with Approval voting: type one date and time per line, such as `2027-01-09 20:00`, `9 January 2027 8pm` or `samedi 9 janvier 2027 à 20h`, in the time zone given, such as `Europe/Paris`. Each option is named after its written date and time zone, and the poll and its results also show it in each reader's own time. Dates in the past and hours that clocks skip or repeat are refused |
| `more_settings` | Shows the options form with further settings, even if you gave `candidates`. It can set a quorum and allow blank ballots. With `eligible_role`, it also offers to mention that role when voting opens and with the reminder, if you could mention the role yourself. DOVE then needs the **Mention @everyone, @here, and All Roles** permission, unless anyone can mention the role |

### Commands

Commands marked with * are limited to the poll creator and members with **Manage Server**. All `/settings` commands require **Manage Server**. Commands only find polls in channels you can see. Finished polls also need the **Read Message History** permission in their channel, unless you manage them.

| Purpose | Commands |
|---|---|
| Run a poll | `/election create`, `start`\*, `edit`\*, `close`\*, `cancel`\*, `delete`\* |
| Collect options | `/election suggest`, `review_options`, `approve_option`\*, `reject_option`\*, `option_recap`, `candidates`\* |
| Describe options | `/election option_info`, `describe_option`\* |
| Delegate a vote | `/election proxy`, `revoke_proxy`, `decline_proxy`, `proxies`\* |
| Read results | `/election results`, `ballots`\*, `export`\* |
| Browse | `/election list`, `rules`, `learn` |
| Choose a method | `/method choose` |
| Configure the server | `/settings language`, `proxies`, `retention` |
| Manage your data | `/privacy export`, `erase` |

- **Editing:** once voting is open, only the closing time and the reminder can change.
- **Languages:** `/settings language` sets the language of polls, results and direct messages. Private answers and forms are in the member's Discord language if it is English or French, and in the server's otherwise.
- **Finding your ballot:** a closed poll keeps the **My ballot** button, which privately gives the number of your ballot in the published list and in the export. It lets you spot a mistake, but doesn't prove that the bot is honest.
- **Blank ballots:** if the poll allows them, the voting screen also offers to cast a blank ballot, for people who want to take part without choosing. Blank ballots are included in the number of ballots, and the results say how many there are. They are published and exported like the others, but the method never counts them.
- **Word grades:** in Majority Judgment, voters choose a word for each option: Excellent, Very good, Good, Fairly good, Poor or Reject. The results show the median word of each option and how many people gave each grade, however few ballots there are. The words are saved and exported as numbers, from 5 (Excellent) to 0 (Reject). Set `max_grade` to grade with numbers instead.
- **Quorum:** a poll can need a minimum number of ballots, shown on the poll. Blank ballots and ballots cast by proxy are included. If there are fewer, the results start by saying so and are marked as indicative. The poll doesn't reopen by itself.
- **Turnout:** in a poll limited to a role, the results compare the ballots with the number of members who had the role when the poll closed. It is an estimate: bots with the role are included, and people can get or lose the role during the poll. It is left out of test polls, and when Discord doesn't give the number.
- **Results:** they appear only after closing. For ranked ballots, `compare` shows what the other applicable methods would have given. When a method changes, existing polls keep the rules they were created with; `recompute` counts a poll again with the current rules, without changing its official result.
- **Rounds:** for Instant-Runoff, Coombs, Baldwin, Nanson and Kim-Roush, the **Show the count** button under the results shows each round privately: what was counted, who was eliminated, and whether the tie-break was needed. Anyone who can see the poll can use it, however few ballots it has.
- **Seats:** for Phragmén, the same button shows how each seat was filled.
- **Withdrawn options:** if an option is no longer possible after the vote, the poll creator and people with **Manage Server** can use the **An option is no longer possible** button under the results. They choose one or more options, preview privately the count without them (same ballots, method, rules and tie-break draw), then can publish it in the poll's channel. The official result doesn't change. Not available for Plurality, Veto, k-Approval or custom points.
- **Two activities:** the **Two activities?** button under the answer to `/election results` privately suggests the two options that suit the most people together, when a group can split in two. An option suits a voter who approved it, ranked it first or second, or gave it their best grade. Pairs that do equally well are all mentioned, and the result doesn't change. If fewer than 5 people cast ballots that choose something (someone voting for others counts once), only the poll creator and people with **Manage Server** can use it. It needs at least 3 options, or 4 for rankings, and isn't available for Plurality or Veto.
- **Publishing:** `ballots` posts the ballots when used in the poll's channel; anywhere else, only you see them. `results` follows the same rule, except that the poll creator and people with **Manage Server** can post results anywhere. Finally, `export` sends a JSON file with everything needed to count them again, and a CSV file of the ballots for a spreadsheet: tied options share a rank, an option left out has an empty cell, and a blank ballot has empty cells only. Ballots published with names say which were cast by proxy, without naming the holder. Both omit names unless `identified` is set, which the poll must allow through `public_ballots`.
- **Proxies:** the holder casts a separate ballot for each person they represent, and must be able to see the poll. By default, a person can hold only one proxy per poll. A voter can't change who holds theirs: they can only revoke it, and then can't give another. If the holder declines it, they can choose someone else. `/settings proxies` changes both limits.

## Running the bot

### Hosted bot

The [hosted bot](https://discord.com/oauth2/authorize?client_id=1582733083214483588) is open to everyone and is run by the maintainer, [@b0gz1b](https://github.com/b0gz1b). See its [privacy policy](https://gist.github.com/b0gz1b/5b21652370eaa32cce50a67a6d4ca835) and [terms of service](https://gist.github.com/b0gz1b/d6002b162d1781a02014170b0cad4f7e). It always runs the latest code from `main`.

To run your own instead, follow the steps below.

### Discord application

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications) and copy its bot token.
2. Invite it with the `bot` and `applications.commands` scopes and these permissions: **View Channel**, **Send Messages**, **Embed Links**, **Read Message History**, and **Send Messages in Threads** if you use polls in threads. To mention roles that not everyone can mention, it also needs **Mention @everyone, @here, and All Roles**. No privileged intent is needed.

### Configuration

Set these as environment variables or in a `.env` file:

| Variable | Description |
|---|---|
| `DISCORD_TOKEN` | Bot token (required) |
| `BALLOTBOT_DB` | Path of the SQLite database. Default: `elections.json`; the container uses `/data/elections.json` |
| `DEV_GUILD_ID` | Syncs commands to this server only, for development. Otherwise they are synced globally, which can take time to appear |
| `WEB_BASE_URL` | Address of the optional [website](#website), such as `https://dove.example.org`. Empty: no website |
| `WEB_HOST`, `WEB_PORT` | Where the bot listens for the website. Default: `127.0.0.1` and `8080`; the container uses `0.0.0.0` |

### From source

Requires Python 3.13.

```bash
git clone https://github.com/b0gz1b/dove.git
cd dove
python -m venv .venv && . .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env   # then set DISCORD_TOKEN
python bot.py
```

### With Docker

`compose.yaml` runs `ghcr.io/b0gz1b/dove:latest`, reads `.env` from its own directory and stores data in `../dove`. The container runs as UID/GID 10001, which must be able to write to the data directory.

```bash
sudo install -d -o "$(id -u)" -g "$(id -g)" -m 0750 /opt/appdata/compose
sudo install -d -o 10001 -g 10001 -m 0750 /opt/appdata/dove
cp compose.yaml /opt/appdata/compose/
cp .env.example /opt/appdata/compose/.env   # then set DISCORD_TOKEN
chmod 600 /opt/appdata/compose/.env
cd /opt/appdata/compose
docker compose up -d
```

To update, see [Backing up, restoring and upgrading](#backing-up-restoring-and-upgrading). To stay on a fixed version, set it in `.env`, for example `DOVE_IMAGE=ghcr.io/b0gz1b/dove:0.1.0`.

### Website

DOVE can also show polls and their results on a website, where members sign in with Discord. It is off by default, and nothing changes if you leave it off.

Each person finds there the same polls as with the commands. Voting stays in Discord. The poll creator and people with **Manage Server** can also read the ballots without names and download the files of `/election export`. Every server that uses your bot gets the website, and its admins can turn it off with `/settings website`. Posted results then link to their page.

The bot only speaks HTTP: a reverse proxy must provide HTTPS. To turn the website on:

1. Complete your privacy policy from the current [PRIVACY.md](PRIVACY.md), including what your proxy records, and publish it. Put its address in the Discord Developer Portal, under **General Information**: the pages of the website link to it.
2. Choose an address used by nothing else, such as `dove.example.org`, and make it lead to your proxy. Sign-in cookies must not be shared with another site, and links already posted in Discord stop working if it changes.
3. In the Developer Portal, under **OAuth2**, add `https://dove.example.org/callback` to the redirects. No client secret is needed.
4. Set up the proxy, as described below.
5. Add `WEB_BASE_URL=https://dove.example.org` to `.env` and restart the bot (`docker compose up -d` with Docker). The log shows `The website is at`.

If the website can't start, the log says why and the bot works without it. Updating or restarting the bot signs everyone out.

**With your own proxy.** Send the whole address to port 8080 of the bot, and limit the requests of each visitor, for example to 20 a minute for `/sign-in` and `/callback` together. DOVE never reads visitors' addresses, so only the proxy can tell them apart. The proxy should also receive a whole request before passing it on, as nginx does by default. Look at what the proxy records about visitors, and keep it only as long as your policy says.

With Docker, `compose.yaml` doesn't publish the port. A proxy in a container can join the network of the bot, `compose_default` with the directories above, and find it at `dove:8080`. For a proxy installed on the same machine, create `compose.override.yaml` next to `compose.yaml`:

```yaml
services:
  dove:
    ports:
      - "127.0.0.1:8080:8080"
```

If the proxy is on another machine, put the private address of the bot's machine instead of `127.0.0.1`. The traffic between the two isn't encrypted, so use a network you trust, and never publish this port on the internet.

**Without a proxy.** [`deploy/caddy`](deploy/caddy) is an example with [Caddy](https://caddyserver.com), which gets the HTTPS certificate by itself. It has the limits above and records no visitor's address. Ports 80 and 443 must be free and reachable from the internet. Start the bot first, then run this from the copy of the repository:

```bash
mkdir -p /opt/appdata/compose/caddy
cp deploy/caddy/* /opt/appdata/compose/caddy/
cd /opt/appdata/compose/caddy
echo "SITE=dove.example.org" > .env
docker compose up -d --build
```

It is separate from the bot, so a problem there can't stop votes or updates. You update it yourself, by copying the files again and running the last command.

To turn the website off, remove `WEB_BASE_URL` and restart the bot. Links already posted stop working.

### Backing up, restoring and upgrading

With Docker, run these commands from `/opt/appdata/compose`. From source, run them from the `dove` directory, with the virtual environment active. `backups/` is always next to the database. If `BALLOTBOT_DB` points elsewhere, restore from the database's directory, with its file name instead of `elections.json`, then return to `dove` to start the bot.

#### Back up

This works whether the bot is running or stopped:

```bash
docker compose run --rm --no-deps dove python backup.py   # with Docker
python backup.py                                          # from source
```

It saves a copy in `backups/`, next to the database (`/opt/appdata/dove/backups` with Docker), and deletes the copies beyond the last 3 or older than 7 days. The image has no `sqlite3` command, and versions up to 0.1.1 have no `backup.py`: get a newer version first, as described under [Upgrade](#upgrade).

**Copies contain ballots and identities**, including those erased since. Protect them like the database. They are on the same disk: if you also keep some elsewhere, delete those in time too. Without the [timer](#continuous-deployment), old copies are only deleted when you make a new one: delete them yourself after 7 days.

#### Restore

Everything that happened since the copy is lost, including votes. Don't make a new copy first: it could delete the one you need.

With Docker, stop the bot, and the timer first if you [installed it](#continuous-deployment). Otherwise it would start the bot again:

```bash
sudo systemctl stop dove-update.timer dove-update.service   # only with the timer
docker compose stop
sudo ls -l /opt/appdata/dove/backups
```

Choose a copy and put its name in the first line. These commands move the current database to `/opt/appdata/dove/replaced` and put the copy in its place, owned by user 10001. The `-wal` and `-shm` files must move too: left beside another database, they can damage it or mix old data into it.

```bash
copy=elections-20260131T180000Z.sqlite3
sudo sh -euc '
  cd /opt/appdata/dove
  install -o 10001 -g 10001 -m 0600 "backups/$1" backups/restored.tmp
  mkdir -m 0700 replaced
  find . -maxdepth 1 -name "elections.json*" -exec mv {} replaced/ \;
  mv backups/restored.tmp elections.json
' sh "$copy"
```

If this shows an error, fix it and run it again before going on. If `replaced` is still there from an earlier restore, check that the bot works with the current database, then delete it. To [go back to an older version](#go-back-to-an-earlier-version) as well, set `DOVE_IMAGE` now. Then start the bot, and the timer last:

```bash
docker compose up -d --wait
docker compose logs --tail 20 dove
sudo systemctl start dove-update.timer   # only with the timer
```

From source, stop the bot with Ctrl+C and choose a copy with `ls -l backups`. The commands do the same, and start the bot only if there was no error:

```bash
copy=elections-20260131T180000Z.sqlite3
sh -euc '
  install -m 0600 "backups/$1" backups/restored.tmp
  mkdir -m 0700 replaced
  find . -maxdepth 1 -name "elections.json*" -exec mv {} replaced/ \;
  mv backups/restored.tmp elections.json
' sh "$copy" && python bot.py
```

The log shows `Logged in as` with the number of active polls. After a restore:

- **Erase again what was erased since the copy.** Deleted polls and identities removed with `/privacy erase` are back. Delete those polls again, and ask the people concerned to run `/privacy erase` again: only they can. Polls past the `/settings retention` period are deleted again by themselves, but a period set since the copy must be set again.
- **Polls that closed since the copy are open again.** Those past their closing time close at once and post their results again, without the lost votes.
- **Delete the Discord messages of polls created since the copy.** Those polls no longer exist, and new polls get the same numbers: a button on an old message would then act on a new poll.
- **Delete the `replaced` directory** once everything works, within 7 days: it contains ballots too, and nothing deletes it for you. With Docker, run `sudo rm -r /opt/appdata/dove/replaced`.

#### Upgrade

The [releases](https://github.com/b0gz1b/dove/releases) list what changed. From 1.0, a new first number (**2**.0.0) may need action from you, a new middle number (1.**1**.0) adds features without needing any, and a new last number (1.0.**1**) only brings fixes.

With Docker, the [timer](#continuous-deployment) does all this by itself. Without it, change `DOVE_IMAGE` first if you set it, then run these commands. The copy is made before the new version opens the database:

```bash
docker compose pull &&
  docker compose run --rm --no-deps dove python backup.py &&
  docker compose up -d --wait
```

It fails if the bot doesn't get ready: `docker compose logs dove` shows why. Don't run the whole block again: each run makes a copy, and only the last 3 are kept. Once the problem is fixed, run only the last command.

Version 0.1.1 has no `backup.py`. To move to it, make the copy with `DOVE_IMAGE=ghcr.io/b0gz1b/dove:latest docker compose run --rm --no-deps dove python backup.py`, then run the first and last commands.

If `compose.yaml` changed in this repository, copy the change to `/opt/appdata/compose/` before these commands, even with the timer.

From source, stop the bot with Ctrl+C, then:

```bash
git pull &&
  python -m pip install -r requirements.txt &&
  python backup.py &&
  python bot.py
```

This follows `main`. The bot is ready when it shows `Logged in as`.

#### Go back to an earlier version

This is possible, but only to versions released after 0.1.0. If the new version damaged the data, don't make a new copy: [restore](#restore) the one made before the upgrade. Otherwise, back up first. The earlier version keeps the saved information it doesn't know, but ignores it: newer settings of a poll have no effect, `/privacy` doesn't cover them, and a poll that uses a newer voting method or newer counting rules may not work or may be counted differently. Version 0.1.0 may not start with a database used by a later version: restore a backup made before you left 0.1.0 instead. If an upgrade changed the format of the database, earlier versions refuse to open it and say so in the log: restore the copy made before that upgrade.

With Docker, set `DOVE_IMAGE` in `.env` to a release or to any build of `main`, for example `ghcr.io/b0gz1b/dove:sha-<full commit>`, then run `docker compose up -d --wait`. The timer keeps to this version until you remove the line. Builds of `main` up to 0.1.1 have no `sha-` tag.

From source, stop the bot, then run `git checkout v0.1.1` (or a commit), `python -m pip install -r requirements.txt` and `python bot.py`. Run `git checkout main` before the next upgrade.

### Continuous deployment

The [release workflow](.github/workflows/release.yml) runs the checks and the live Discord tests, then publishes the image:

- a push to `main`, or a manual run on `main`, publishes `latest`, which the production host then **deploys by itself**;
- a `vX.Y.Z` tag publishes a versioned image and creates a GitHub release, without moving `latest`. Check that its run finished: a merge at the same moment can cancel its live tests, and nothing is then published. If so, run it again.

GitHub has no access to the host. A systemd timer on the host looks for a new image every 5 minutes and updates the bot when there is one. With the directories and `.env` set up as above, install it from a copy of this repository:

```bash
sudo install -m 0755 deploy/dove-update.sh /usr/local/sbin/dove-update
sudo cp deploy/dove-update.service deploy/dove-update.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now dove-update.timer
```

Before each update, it copies the database to `/opt/appdata/dove/backups`. It keeps the last 3 copies, and none older than 7 days. If the copy fails, the bot isn't updated. Versions up to 0.1.1 can't make copies: to move from one of them to another, run `docker compose up -d` by hand.

After an update, it waits up to 2 minutes for the bot to connect to Discord. If the bot doesn't, `systemctl status dove-update` shows a failure, and nothing goes back by itself. `journalctl -u dove-update` shows what was done, including the commit of the version before and after.

To restore a copy or go back, see [Backing up, restoring and upgrading](#backing-up-restoring-and-upgrading).

Changes to `compose.yaml` and to the files in `deploy/` must be copied to the host by hand. Don't register a self-hosted runner on this repository: it is public, so a pull request could run code on that machine.

The live tests need the `TEST_BOT_TOKEN` and `TEST_GUILD_ID` secrets, described in [README_TESTING.md](README_TESTING.md).

## Data and privacy

Polls, voter IDs, ballots, suggestions and proxies are stored unencrypted in one SQLite database.

- **Erased data:** what is deleted is overwritten in the file. If you ran an older version from source, stop the bot and run `sqlite3 elections.json VACUUM` once to clean up what was left before.
- **Backups:** copies contain ballots and identities, including those erased since. See [how to make and restore them](#backing-up-restoring-and-upgrading).
- **Damaged polls:** a poll that can't be read when the bot starts is ignored, and its number is written in the log. Its data stays in the file, out of reach of the commands and of automatic deletion: `/privacy` and `/settings retention` don't cover it. Repair it or [restore a backup](#restore).
- **Retention:** finished polls are kept unless `/settings retention` sets a number of days or someone deletes them. When a server removes the bot, its polls and settings are deleted after 30 days unless the bot is invited back.
- **Personal data:** `/privacy export` sends you your data. `/privacy erase` removes your identity from finished polls without changing their results. It can also, as a separate choice, withdraw your ballots, proxies and waiting suggestions from polls that are taking votes or haven't started, which changes them.
- **Withdrawing:** while a poll is open, **My ballot** offers **Withdraw my ballot** for the ballot you cast yourself (a proxy's ballot goes when you take back your proxy). The author of a suggestion waiting for approval can withdraw it with the button on its message.
- **Anonymity:** publishing without names omits voter IDs, but choices may still be guessed from context. The operator can read the database.

[PRIVACY.md](PRIVACY.md) and [TERMS.md](TERMS.md) are templates: complete them before offering the bot to others.

## Development

Contributors and participants are expected to follow the [code of conduct](CODE_OF_CONDUCT.md).

```bash
python -m pip install -r requirements-dev.txt
make check   # lint, randomized voting checks, unit tests, simulated Discord flows
make build   # build the container image as dove:local
```

| File | Role |
|---|---|
| `voting.py` | Voting method registry, ballot parsing and tallying |
| `phragmen.py` | Counts Phragmén's method, with several winners |
| `tie_search.py` | Looks for draws that would have changed a result |
| `counting.py` | Which ballots count, their published order, the count in a thread, and the export |
| `result_facts.py` | What to tell about a result: notices, ranking, chart and turnout |
| `services.py` | Poll workflows, independent of Discord |
| `store.py` | Data model and SQLite persistence |
| `access.py` | Who can see, manage and vote in a poll |
| `bot.py` | Discord commands, views and embeds |
| `i18n.py` | English and French messages |
| `site/` | Static guide and command builder. `site/data.js` is generated: run `python3 scripts/site_data.py` after changing methods, suggestions or their messages |

Dependencies are pinned with hashes. To change one, edit the matching `.in` file and run `make lock`, which requires [uv](https://docs.astral.sh/uv/). See [README_TESTING.md](README_TESTING.md) for the live Discord tests and [ROADMAP.md](ROADMAP.md) for planned work.

## Help and contributing

- [Getting help](SUPPORT.md): questions, ideas and bugs.
- [Contributing](CONTRIBUTING.md): setup, code rules and pull requests.
- [Security policy](SECURITY.md): report vulnerabilities privately.
- [Governance](GOVERNANCE.md): who decides.

## License

[GNU General Public License v3.0](LICENSE). whalrus is distributed separately under its own license.

The dove in the repository's [preview image](.github/social-preview.png) comes from [OpenMoji](https://openmoji.org/), under the [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) license.
