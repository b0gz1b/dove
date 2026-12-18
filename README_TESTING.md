# Testing DOVE

DOVE's unit tests do not connect to Discord and do not require a bot token. The live smoke test uses a separate test bot and guild; do not point it at a production server.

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

## Discord integration smoke test

The integration test starts the bot against Discord, syncs its application commands to the configured test guild, checks the registered command tree, and verifies guild/channel/message API access. It then drives the open-poll workflow through the bot's real command callbacks: create a poll with prefilled options, submit alternatives, reject a duplicate, approve one and reject another, start voting, cast a ballot for the approved option, and close the poll. The test checks the persisted candidates/ballot and the actual Discord poll and results embeds. Interaction objects are mocked because a bot token cannot create genuine user slash-command interactions; command registration and the resulting Discord message operations use the live API.

The test creates a uniquely named temporary text channel and messages and deletes them in a `finally` cleanup block.

1. Create a dedicated Discord application and bot in the Discord Developer Portal. Invite it only to a disposable test server with the `bot` and `applications.commands` scopes. Grant it **Manage Channels**, **Send Messages**, and **Embed Links** permissions.
2. Set the bot token and test server ID locally:

   ```bash
   export TEST_BOT_TOKEN="your-test-bot-token"
   export TEST_GUILD_ID="your-test-server-id"
   export DEV_GUILD_ID="$TEST_GUILD_ID"
   ```

3. Run the integration smoke test:

   ```bash
   python -m pytest -m integration
   ```

The test bot is started and stopped by the suite. Ensure the bot is not already running elsewhere during the test, since slash-command syncing updates the test guild's command registration.

## GitHub Actions

The `unit` job runs on every push and pull request. The `integration` job runs only for pushes to `main` (including merge commits) and requires repository Actions secrets named `TEST_BOT_TOKEN` and `TEST_GUILD_ID`. Configure these secrets for a disposable server and test bot as described above.
