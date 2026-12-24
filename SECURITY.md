# Security policy

## Reporting a vulnerability

Report it privately through [GitHub's vulnerability reporting](https://github.com/b0gz1b/dove/security/advisories/new). Please don't open a public issue, pull request or discussion for a vulnerability.

Say what an attacker could do, how to reproduce it, and which version or commit you used. Use made-up data: don't include real ballots, a bot token or a copy of a database.

DOVE has one maintainer. Replies are best effort, with no promised time.

## Supported versions

Only `latest`, built from `main`, gets fixes. If you host the bot yourself, [update it](README.md#with-docker) to receive them. Fixed vulnerabilities are announced in the repository's [security advisories](https://github.com/b0gz1b/dove/security/advisories).

## In scope

- Ballot privacy: reading someone's ballot, or linking an anonymous ballot to a voter.
- Wrong or altered results.
- Permission checks, such as running a command or voting without the required rights.
- Access to polls across servers or channels.
- Leaks of the bot token or other secrets.

## Known limits

These are documented in [Data and privacy](README.md#data-and-privacy) and are not vulnerabilities:

- The database is not encrypted, and whoever operates the bot can read it.
- Publishing ballots without names omits voter IDs, but choices may still be guessed from context.
