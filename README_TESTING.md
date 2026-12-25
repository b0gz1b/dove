# Testing DOVE

DOVE's unit tests do not connect to Discord and do not require a bot token. The live tests use a separate test bot and guild; do not point it at a production server.

## Unit tests

Install development dependencies and run the complete local check (lint, randomized voting checks, pytest unit tests, and existing mocked command-flow tests):

```bash
python -m pip install -r requirements-dev.txt
make check
```

Run only the pytest unit suite with:

```bash
python -m pytest -m "not integration"
```

Election creation and rule-option validation live in `services.py`. The service accepts a `Store` dependency and does not depend on Discord objects, while command callbacks remain covered by mocked interactions.

## Discord integration tests

`test_discord_smoke.py` starts the bot against Discord, syncs its application commands to the configured test guild, checks the complete registered command surface, and verifies guild/channel/message API access. It exercises language settings and the open-poll workflow, including option descriptions, proposals, review/privacy, approval and rejection, proposal recaps, starting the poll, and identifying approved-option submitters. It then drives single-choice, veto, approval, grade, ranking, and repeat-ballot voting; checks ballot review, proxy delegation and proxy listings, closed results and ranked-method comparison; and verifies anonymous/identified ballot publication rules. Persisted state and the actual Discord poll, proposal, result, and publication messages are checked. Interaction objects are mocked because a bot token cannot create genuine user slash-command interactions; command registration and the resulting Discord message operations use the live API.

`test_discord_comprehensive.py` runs more polls from creation to closing: k-Approval, custom points, Instant-Runoff, Majority Judgment and Schulze with `compare`, scheduled and manual starts, a duration (closed by hand, without waiting), proxies held for several voters and revoked, French messages, `/election list` and `learn`, a suggestion with a description, the **Close** button and who may use it, and polls staying hidden from other servers.

`test_discord_data_commands.py` covers the commands that change, export or erase a poll's data: `delete`, `/privacy erase`, `/privacy export`, `/settings retention`, `cancel`, `edit`, `export` and `decline_proxy`. For those that erase data, it reads the test's temporary database directly and checks what is kept as well as what is removed.

Each test creates a uniquely named temporary text channel and messages and deletes them in a `finally` cleanup block. The two-round smoke election submits ranked ballots that produce a different first-round favorite and runoff winner, then checks that both round tallies are published.

1. Create a dedicated Discord application and bot in the Discord Developer Portal. Invite it only to a disposable test server with the `bot` and `applications.commands` scopes. Grant it **Manage Channels**, **View Channel**, **Send Messages**, **Embed Links**, **Attach Files**, and **Read Message History** permissions.
2. Set the bot token and test server ID locally:

   ```bash
   export TEST_BOT_TOKEN="your-test-bot-token"
   export TEST_GUILD_ID="your-test-server-id"
   export DEV_GUILD_ID="$TEST_GUILD_ID"
   ```

3. Run the integration tests:

   ```bash
   python -m pytest -m integration
   ```

The test bot is started and stopped by the suite. Ensure the bot is not already running elsewhere during the test, since slash-command syncing updates the test guild's command registration.

## GitHub Actions

Pushes to other branches run the `unit` job of the `Tests` workflow. Pull requests to `main`, pushes to `main` and release tags run the `CI and release` workflow. Its `integration` job runs on `main` (pushes and manual runs) and on release tags; if it fails, that run publishes and deploys nothing. It requires repository Actions secrets named `TEST_BOT_TOKEN` and `TEST_GUILD_ID`. Configure these secrets for a disposable server and test bot as described above.
