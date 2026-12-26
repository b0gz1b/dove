"""Sign-in to the web dashboard with Discord (#231), and the sessions of the people signed in.

Sessions stay in memory: nothing about who uses the website is saved or logged, and restarting the
bot signs everyone out. Discord's access token is used for two requests, then forgotten.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from collections import deque
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import aiohttp
from yarl import URL

import i18n

if TYPE_CHECKING:
    from new_poll import Draft

DISCORD = "https://discord.com"
HEADERS = {"User-Agent": "DiscordBot (https://github.com/b0gz1b/dove, 1)"}
TIMEOUT = aiohttp.ClientTimeout(total=10)

MAX_AGE = 12 * 3600
MAX_IDLE = 2 * 3600
# For everyone together. Discord counts refused requests per address and could block the bot's.
MAX_PER_MINUTE = 30


class Refused(Exception):
    """Discord doesn't accept this sign-in: it is invalid, too old or already used."""


class Unavailable(Exception):
    """The sign-in can't be checked right now. The message can be logged."""


@dataclass(frozen=True)
class Account:
    user_id: int
    name: str
    language: str | None  # None: Discord's language has no translation
    server_ids: frozenset[int]  # only the servers shared with DOVE


@dataclass
class Session:
    account: Account
    language: str
    created: float
    used: float
    form_token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    drafts: dict[str, Draft] = field(default_factory=dict)  # the polls being written


class Sessions:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._sessions: dict[str, Session] = {}

    def _expired(self, session: Session) -> bool:
        now = self._clock()
        return now - session.created >= MAX_AGE or now - session.used >= MAX_IDLE

    def open(self, account: Account, language: str) -> str:
        """Return the secret that the browser must send back."""
        for key in [key for key, session in self._sessions.items() if self._expired(session)]:
            del self._sessions[key]
        key, now = secrets.token_urlsafe(32), self._clock()
        self._sessions[key] = Session(account, language, now, now)
        return key

    def get(self, key: str | None) -> Session | None:
        session = self._sessions.get(key or "")
        if session is None:
            return None
        if self._expired(session):
            self.close(key)
            return None
        session.used = self._clock()
        return session

    def close(self, key: str | None) -> None:
        self._sessions.pop(key or "", None)

    def forget(self, user_id: int) -> None:
        """Sign someone out everywhere."""
        for key in [k for k, s in self._sessions.items() if s.account.user_id == user_id]:
            del self._sessions[key]


def authorize_url(client_id: int, redirect_uri: str, state: str, verifier: str) -> str:
    """Return Discord's page that asks the person to sign in to DOVE."""
    digest = hashlib.sha256(verifier.encode()).digest()
    return str(URL(f"{DISCORD}/oauth2/authorize").with_query({
        "response_type": "code",
        "client_id": str(client_id),
        "scope": "identify guilds",
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
        "code_challenge_method": "S256",
        "prompt": "none",  # ask only the first time
    }))


class Discord:
    """Asks Discord who is signing in, without sending it too many requests."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._recent: deque[float] = deque()
        self._paused_until = 0.0

    def _take_turn(self) -> None:
        now = self._clock()
        while self._recent and now - self._recent[0] >= 60:
            self._recent.popleft()
        if now < self._paused_until or len(self._recent) >= MAX_PER_MINUTE:
            raise Unavailable("too many sign-ins")
        self._recent.append(now)

    async def _json(self, answer: aiohttp.ClientResponse):
        if answer.status == 429:
            try:
                delay = float(answer.headers.get("Retry-After", ""))
            except ValueError:
                delay = 60
            self._paused_until = self._clock() + delay
        if answer.status != 200:
            raise Unavailable(f"Discord answered {answer.status}")
        return await answer.json()

    async def account(
        self, client_id: int, redirect_uri: str, code: str, verifier: str,
        shared: Collection[int],
    ) -> Account:
        """Return who is signing in. `shared` holds the servers that DOVE is in.

        PKCE protects the exchange, so Discord asks for no client secret.
        """
        self._take_turn()
        try:
            async with aiohttp.ClientSession(headers=HEADERS, timeout=TIMEOUT) as http:
                form = {
                    "grant_type": "authorization_code",
                    "client_id": str(client_id),
                    "redirect_uri": redirect_uri,
                    "code": code,
                    "code_verifier": verifier,
                }
                async with http.post(f"{DISCORD}/api/v10/oauth2/token", data=form) as answer:
                    if answer.status == 400:
                        raise Refused
                    token = await self._json(answer)
                # The person can untick a permission on Discord's page.
                if not {"identify", "guilds"} <= set(token["scope"].split()):
                    raise Refused
                bearer = {"Authorization": f"Bearer {token['access_token']}"}
                async with http.get(f"{DISCORD}/api/v10/users/@me", headers=bearer) as answer:
                    user = await self._json(answer)
                async with http.get(
                    f"{DISCORD}/api/v10/users/@me/guilds", headers=bearer
                ) as answer:
                    servers = await self._json(answer)
            return Account(
                user_id=int(user["id"]),
                name=user.get("global_name") or user["username"],
                language=i18n.supported(user.get("locale")),
                server_ids=frozenset(int(server["id"]) for server in servers) & frozenset(shared),
            )
        except (aiohttp.ClientError, TimeoutError, KeyError, TypeError, ValueError,
                AttributeError) as error:
            # Its message could repeat what Discord or the person sent.
            raise Unavailable(type(error).__name__) from None
