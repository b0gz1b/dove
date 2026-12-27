"""The web dashboard (#231): a small website that runs in the bot's process.

It is off unless WEB_BASE_URL is set, and nothing that fails here may stop the bot. It never logs
who visits: no access log, no address.
"""

from __future__ import annotations

import asyncio
import functools
import hmac
import logging
import math
import os
import re
import time
import traceback
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import jinja2
from aiohttp import web
from yarl import URL

import access
import counting
import dashboard
import dates
import edit_poll
import i18n
import new_poll
import poll_page
import services
import sign_in
import voting as v
from store import FINISHED

if TYPE_CHECKING:
    import discord

    from store import Election, Store

log = logging.getLogger("ballotbot")

PAGES = Path(__file__).parent / "pages"
LANGUAGES = {"en": "English", "fr": "Français"}
# Seconds left to answer the requests in progress when the bot stops. Docker allows 10 in all.
STOP_TIMEOUT = 2
# The website shares its process, and the files it may open, with the bot.
MAX_CONNECTIONS = 64
CONNECTION_TIMEOUT = 30  # seconds in all, from opening a connection to the end of the answer
FORM_TIMEOUT = 5  # seconds to send a form
MAX_FORM_SIZE = 64 * 1024  # bytes: 25 long options in any alphabet, once encoded
CLEAN_UP_EVERY = 60  # seconds
BALLOTS_ON_A_PAGE = 100
FILE_TIMEOUT = 3  # seconds to wait for another file being written
FILES = {"csv": "text/csv", "json": "application/json"}

HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Robots-Tag": "noindex",
    "Cache-Control": "no-store",
    "Server": "DOVE",  # instead of the versions of Python and aiohttp
}

# aiohttp's own messages give the visitor's address, for example when a request is malformed.
_silent = logging.getLogger("ballotbot.web.aiohttp")
_silent.disabled = True


@dataclass(frozen=True)
class Settings:
    base_url: str  # without a final slash
    host: str = "127.0.0.1"
    port: int = 8080

    @property
    def callback(self) -> str:
        """The address that must be listed in the OAuth2 redirects of the Discord application."""
        return f"{self.base_url}/callback"

    @property
    def secure(self) -> bool:
        return self.base_url.startswith("https:")


@dataclass(frozen=True)
class BotFacts:
    """What the website asks the bot. The first two return None while the bot isn't connected."""

    application_id: Callable[[], int | None] = lambda: None
    server_ids: Callable[[], Collection[int] | None] = lambda: None
    server: Callable[[int], discord.Guild | None] = lambda number: None
    store: Callable[[], Store | None] = lambda: None
    # Whether a server's Integrations settings limit who can create a poll. Can raise Discord errors.
    restricted: Callable[[discord.Guild], Awaitable[bool]] | None = None
    # Creates a poll and posts it, from the server, the person, the channel and the settings.
    create_poll: Callable[..., Awaitable[Election]] | None = None
    # Changes a poll, from the server, the person, the poll and the action.
    manage_poll: Callable[..., Awaitable[None]] | None = None
    # Its address, if one is given in Discord's developer portal
    privacy_policy: Callable[[], str | None] = lambda: None


def is_wanted(environ: Mapping[str, str] = os.environ) -> bool:
    """Tell whether whoever runs the bot asked for the website, even if its settings are wrong."""
    return bool(environ.get("WEB_BASE_URL", "").strip())


def read_settings(environ: Mapping[str, str]) -> Settings | None:
    """Read the settings of the website. None: it is off. Raises ValueError if one is wrong."""
    address = environ.get("WEB_BASE_URL", "").strip()
    if not address:
        return None
    parts = urlsplit(address)
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise ValueError("WEB_BASE_URL must start with https:// (or http://localhost for a test).")
    # Its cookies would be sent to the other pages of an address shared with something else.
    if not parts.hostname or parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("WEB_BASE_URL must be an address of its own, like https://dove.example.org.")
    if "@" in parts.netloc:
        raise ValueError("WEB_BASE_URL can't contain a user name or a password.")
    try:
        parts.port
    except ValueError:
        raise ValueError("The port in WEB_BASE_URL isn't valid.") from None
    port = environ.get("WEB_PORT", "").strip() or "8080"
    if not (port.isascii() and port.isdecimal() and 1 <= int(port) <= 65535):
        raise ValueError("WEB_PORT must be a number from 1 to 65535.")
    return Settings(
        base_url=str(URL(address).origin()),  # written as browsers do in the Origin header
        host=environ.get("WEB_HOST", "").strip() or "127.0.0.1",
        port=int(port),
    )


def _chosen_language(request: web.Request) -> str:
    """Return the language chosen with a link, or "". It is one of our texts, never the visitor's."""
    chosen = request.query.get("lang")
    return next((language for language in LANGUAGES if language == chosen), "")


def language_of(request: web.Request) -> str:
    """Return the language chosen with a link, or else that of the session or of the browser."""
    chosen = _chosen_language(request)
    if chosen:
        return chosen
    session = session_of(request)
    if session:
        return session.language
    for wanted in request.headers.get("Accept-Language", "").split(","):
        language = i18n.supported(wanted.partition(";")[0].strip().lower())
        if language:
            return language
    return "en"


def load_pages() -> jinja2.Environment:
    """Compile all the pages, so that a mistake or a missing file shows before the first visit."""
    pages = jinja2.Environment(
        loader=jinja2.FileSystemLoader(PAGES),
        autoescape=True,  # titles and options are typed by members
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    for name in pages.list_templates(extensions=["html"]):
        pages.get_template(name)
    return pages


_PAGES = web.AppKey("pages", jinja2.Environment)
_STYLE = web.AppKey("style", str)
_SETTINGS = web.AppKey("settings", Settings)
_FACTS = web.AppKey("facts", BotFacts)
_SESSIONS = web.AppKey("sessions", sign_in.Sessions)
_ATTEMPTS = web.AppKey("attempts", sign_in.Attempts)
_DISCORD = web.AppKey("discord", sign_in.Discord)
_ANSWERS = web.AppKey("answers", access.Answers)
_WRITING = web.AppKey("writing", asyncio.Lock)  # held while a file is written, one at a time


def _cookie_name(request: web.Request, name: str) -> str:
    # Browsers refuse a __Host- cookie set by another subdomain, but want HTTPS for it.
    return f"__Host-{name}" if request.app[_SETTINGS].secure else name


def _set_cookie(
    request: web.Request, response: web.Response, name: str, value: str, max_age: int
) -> None:
    """Set a cookie, or delete it if `max_age` is 0."""
    # Not Strict: the browser comes back from Discord, or from a link in a message.
    response.set_cookie(
        _cookie_name(request, name), value, max_age=max_age, path="/", httponly=True,
        samesite="Lax", secure=request.app[_SETTINGS].secure,
    )


def _cookie(request: web.Request, name: str) -> str:
    return request.cookies.get(_cookie_name(request, name), "")


def session_of(request: web.Request) -> sign_in.Session | None:
    return request.app[_SESSIONS].get(_cookie(request, "session"))


def _same(one: str, other: str) -> bool:
    return hmac.compare_digest(one.encode(errors="replace"), other.encode(errors="replace"))


def _time_left(timestamp: float) -> tuple[str, int]:
    """Say how far a date is, in the largest unit that gives at least two."""
    minutes = max(1, int((timestamp - time.time()) // 60))
    if minutes >= 2 * 24 * 60:
        return "days", minutes // (24 * 60)
    return ("hours", minutes // 60) if minutes >= 120 else ("minutes", minutes)


def _privacy_policy(request: web.Request) -> str:
    address = request.app[_FACTS].privacy_policy() or ""
    return address if address.startswith("https://") else ""


def render(
    request: web.Request, page: str, *, status: int = 200, here: URL = URL("/"), **values
) -> web.Response:
    """Make a page. `here` is its address, for the links that change the language."""
    language, session = language_of(request), session_of(request)
    if session:
        session.language = language  # keep the one just chosen with a link

    def t(text: str, /, **parts) -> str:
        return i18n.translate(language, text, **parts)

    def tn(count: int, one: str, many: str, /, **parts) -> str:
        return t(one if v.is_singular(count, language) else many, count=count, **parts)

    html = request.app[_PAGES].get_template(page).render(
        t=t, tn=tn, language=language, languages=LANGUAGES, session=session,
        links={code: str(here.update_query(lang=code)) for code in LANGUAGES},
        # Discord doesn't tell a website the person's time zone.
        moment=lambda timestamp: dates.label(timestamp, "UTC", language),
        day=lambda timestamp: dates.day_label(timestamp, "UTC", language),
        time_left=_time_left, privacy_policy=_privacy_policy(request),
        number=lambda value, decimals=2, trim=True: i18n.local_number(
            v.format_number(value, decimals=decimals, trim=trim), language
        ),
        percent=lambda share: i18n.local_number(f"{share:.0%}", language),
        **values,
    )
    return web.Response(text=html, status=status, content_type="text/html")


def _number(text: str) -> int | None:
    """Read the number of a server or of a poll in an address."""
    return int(text) if text.isascii() and text.isdecimal() and len(text) <= 20 else None


async def home(request: web.Request) -> web.Response:
    """Show the person's servers, or how to sign in."""
    session, facts = session_of(request), request.app[_FACTS]
    if session is None:
        return render(request, "home.html", server=None, poll=None)
    shared = facts.server_ids()
    if shared is None:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "discord")
    numbers = session.account.server_ids & set(shared)
    if len(numbers) == 1:
        session.language = language_of(request)
        return _redirect(f"/servers/{min(numbers)}")
    servers = await dashboard.servers(
        [guild for guild in map(facts.server, numbers) if guild],
        session.account.user_id, facts.store(), request.app[_ANSWERS],
    )
    return render(request, "servers.html", servers=servers)


async def _start_visit(
    request: web.Request, server: int, poll: int | None = None
) -> dashboard.Visit | web.Response:
    """Start a visit to a page about a server, or return the page to show instead.

    A server that the person isn't in looks like a missing one."""
    session, facts = session_of(request), request.app[_FACTS]
    if session is None:
        return render(request, "home.html", server=server, poll=poll, here=URL(request.path))
    if server not in session.account.server_ids:
        raise web.HTTPNotFound
    if facts.server_ids() is None:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "discord")
    try:
        visit = await dashboard.start_visit(
            facts.server(server), session.account.user_id, request.app[_ANSWERS]
        )
    except dashboard.Unavailable:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "discord")
    if visit is None:
        raise web.HTTPNotFound
    if not services.website_is_on(facts.store(), server):
        return _error(request, HTTPStatus.FORBIDDEN, "turned off")
    return visit


async def server_polls(request: web.Request) -> web.Response:
    """Show the polls of a server."""
    number = _number(request.match_info["server"])
    if number is None:
        raise web.HTTPNotFound
    visit = await _start_visit(request, number)
    if isinstance(visit, web.Response):
        return visit
    session, facts = session_of(request), request.app[_FACTS]
    shown = request.query.get("show", "all")
    if shown not in dashboard.SHOWN:
        shown = "all"
    text = " ".join(request.query.get("q", "")[:dashboard.MAX_SEARCH].split())
    before = request.query.get("before", "")
    if dashboard.position(before) is None:
        before = ""
    polls = await dashboard.server_polls(
        visit, facts.store(), shown=shown, text=text, before=before
    )
    address = URL(f"/servers/{number}")
    query = ({"show": shown} if shown != "all" else {}) | ({"q": text} if text else {})
    return render(
        request, "server.html", here=address.with_query(query | ({"before": before} if before else {})),
        server=visit.guild, polls=polls, shown=shown, text=text, before=before,
        only_server=len(session.account.server_ids) == 1, address=str(address),
        can_create=bool(access.channels_for_polls(visit.guild, visit.member)),
        older=str(address.with_query(query | {"before": polls.finished.older}))
        if polls.finished and polls.finished.older else "",
    )


async def _find_poll(
    request: web.Request,
) -> tuple[dashboard.Visit, Election] | web.Response:
    """Find the poll of an address, or return the page to show instead.

    A hidden poll looks like a missing one."""
    server, number = (_number(request.match_info[name]) for name in ("server", "poll"))
    if server is None or number is None:
        raise web.HTTPNotFound
    visit = await _start_visit(request, server, number)
    if isinstance(visit, web.Response):
        return visit
    e = request.app[_FACTS].store().get(number, server)
    if e is None:
        raise web.HTTPNotFound
    if not await visit.can_see(e):  # or Discord didn't say: the page mentions it
        raise web.HTTPNotFound
    return visit, e


def _address(e: Election) -> URL:
    return URL(f"/servers/{e.guild_id}/polls/{e.id}")


async def _count(e: Election, count, store: Store) -> tuple[object | None, str]:
    """Return what `count` gives for a closed poll, and why if it gives nothing."""
    if not dashboard.is_published(e):
        return None, "not posted"
    try:
        found = await count(store, e)
    except counting.CountFailed:
        return None, "failed"
    return found, "" if found else "counting"


async def poll(request: web.Request) -> web.Response:
    """Show a poll, with its result once it is posted."""
    found = await _find_poll(request)
    if isinstance(found, web.Response):
        return found
    visit, e = found
    session, store = session_of(request), request.app[_FACTS].store()
    result, problem = None, ""
    if e.status == "closed":
        result, problem = await _count(e, poll_page.result_of, store)
    manages = _manages(visit, e)
    organises = manages and e.status not in FINISHED and access.can_act(visit.member)
    limited = organises and await _commands_are_restricted(request, visit)
    show_duels = bool(result and result.duels) and (
        manages or await poll_page.duels_are_public(store, e)
    )
    language = language_of(request)
    decimals = v.score_decimals(result.outcome.scores.values()) if (
        result and result.outcome.scores) else 2

    def score(exact: str) -> str:
        """Write a score of the ranking, such as "3 votes"."""
        text, values = v.score_message(
            result.outcome.score_unit, exact, language, decimals=decimals
        )
        return i18n.translate(language, text, **{
            name: i18n.local_number(value, language) for name, value in values.items()
        })

    role = visit.guild.get_role(e.eligible_role_id) if e.eligible_role_id else None
    return render(
        request, "poll.html", here=_address(e),
        server=visit.guild, only_server=len(session.account.server_ids) == 1,
        e=e, method=v.RULES[e.rule_key], role=role.name if role else "", problem=problem,
        state=dashboard.state_of(e, visit.member) if e.status not in FINISHED else "",
        ballots=counting.count_effective_ballots(e) if e.is_open else 0,
        address=str(_address(e)), own=await poll_page.own_ballots(store, e, str(visit.member.id))
        if result else None, organises=organises, limited=limited, manages=manages,
        show_duels=show_duels, can_compare=poll_page.can_compare(e), left_out=v.left_out,
        is_blank=v.is_blank, result=result, score=score, grade_words=v.GRADE_WORDS[language],
        old_rules=v.rules_changed_since(e.rule_key, e.rules_version),
        # A poll that collects options keeps the settings as typed until voting opens.
        k=e.options.get("k") or e.options.get("pending_k"),
        points=e.options.get("points") or re.findall(r"\d+", e.options.get("pending_points") or ""),
    )


async def methods(request: web.Request) -> web.Response:
    """Show what the other methods give with the ballots of a closed poll, if they are rankings."""
    found = await _find_poll(request)
    if isinstance(found, web.Response):
        return found
    visit, e = found
    if e.status != "closed" or not poll_page.can_compare(e):
        return _redirect(str(_address(e)))
    comparison, problem = await _count(e, poll_page.comparison_of, request.app[_FACTS].store())
    if comparison and comparison.outcome.error:  # nothing to compare
        return _redirect(str(_address(e)))
    return render(
        request, "methods.html", here=_address(e) / "methods", server=visit.guild,
        only_server=len(session_of(request).account.server_ids) == 1, address=str(_address(e)),
        e=e, method=v.RULES[e.rule_key], comparison=comparison, problem=problem,
        translated=lambda text: i18n.translate(language_of(request), text),
        older_than_now=e.rules_version != v.CURRENT_RULES,
    )


def _manages(visit: dashboard.Visit, e: Election) -> bool:
    return access.can_manage(visit.member, e, visit.member.guild_permissions)


async def _find_published(
    request: web.Request, *, identified: bool = False
) -> tuple[dashboard.Visit, Election] | web.Response:
    """Find a closed poll whose ballots this person may have, or return the page to show instead."""
    found = await _find_poll(request)
    if isinstance(found, web.Response):
        return found
    visit, e = found
    manages = _manages(visit, e)
    if not manages:
        return _error(request, HTTPStatus.FORBIDDEN, "organisers")
    if e.status != "closed" or not dashboard.is_published(e):  # the page of the poll says why
        return _redirect(str(_address(e)))
    try:
        services.check_can_publish(e, identified, is_manager=manages)
    except v.BallotError:  # nothing leads to the voters of a poll that doesn't allow it
        raise web.HTTPNotFound from None
    return visit, e


async def ballots(request: web.Request) -> web.Response:
    """Show the ballots of a closed poll to the people who run it. Never whose they are."""
    found = await _find_published(request)
    if isinstance(found, web.Response):
        return found
    visit, e = found
    store = request.app[_FACTS].store()
    page = max(1, _number(request.query.get("page", "")) or 1)
    last = max(1, math.ceil(counting.count_effective_ballots(e) / BALLOTS_ON_A_PAGE))
    page = min(page, last)
    start = (page - 1) * BALLOTS_ON_A_PAGE
    try:
        count, published = await poll_page.published_ballots(
            store, e, slice(start, start + BALLOTS_ON_A_PAGE)
        )
    except poll_page.NotSaved:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "not saved")
    here = _address(e) / "ballots"
    return render(
        request, "ballots.html", here=here.with_query(page=page) if page > 1 else here,
        server=visit.guild, only_server=len(session_of(request).account.server_ids) == 1,
        address=str(_address(e)), e=e, count=count, first=start + 1, ballots=published, part=page, last=last,
        left_out=v.left_out, is_blank=v.is_blank, grade_words=v.GRADE_WORDS[language_of(request)],
    )


async def poll_file(request: web.Request) -> web.Response:
    """Give a file of `/election export`. With voter IDs only on request, if the poll allows it."""
    kind = request.match_info["kind"]
    if kind not in FILES:
        raise web.HTTPNotFound
    identified = "voters" in request.query
    found = await _find_published(request, identified=identified)
    if isinstance(found, web.Response):
        return found
    _, e = found
    store = request.app[_FACTS].store()
    result, _ = await _count(e, poll_page.result_of, store)
    if result is None:  # the page of the poll says why
        return _redirect(str(_address(e)))
    writing = request.app[_WRITING]
    try:
        async with asyncio.timeout(FILE_TIMEOUT):
            await writing.acquire()
    except TimeoutError:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "busy")
    try:
        content = await poll_page.file_of(
            store, e, result.outcome, kind, identified=identified, language=language_of(request)
        )
    except poll_page.NotSaved:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "not saved")
    finally:
        writing.release()
    name = counting.export_name(e, kind)
    return web.Response(
        body=content, content_type=FILES[kind], charset="utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


def _redirect(address: str) -> web.Response:
    return web.Response(status=HTTPStatus.SEE_OTHER, headers={"Location": address})


async def start_sign_in(request: web.Request) -> web.Response:
    """Send the browser to Discord. Its cookie proves later that it started this sign-in."""
    client_id = request.app[_FACTS].application_id()
    if client_id is None:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "unavailable")
    server, poll = (_number(request.query.get(name, "")) for name in ("server", "poll"))
    attempt, cookie = request.app[_ATTEMPTS].start(_chosen_language(request), server, poll)
    response = _redirect(sign_in.authorize_url(
        client_id, request.app[_SETTINGS].callback, attempt.state, attempt.verifier
    ))
    _set_cookie(request, response, "sign-in", cookie, sign_in.ATTEMPT_AGE)
    return response


async def finish_sign_in(request: web.Request) -> web.Response:
    """Discord sends the browser back here, with a code that works once."""
    response = await _finish_sign_in(request)
    _set_cookie(request, response, "sign-in", "", 0)
    return response


async def _finish_sign_in(request: web.Request) -> web.Response:
    app = request.app
    try:
        attempt = app[_ATTEMPTS].check(_cookie(request, "sign-in"), request.query.get("state", ""))
    except sign_in.Refused:
        return _error(request, HTTPStatus.BAD_REQUEST, "sign-in")
    if request.query.get("error") == "access_denied":  # they chose Cancel
        return _redirect(f"/?lang={attempt.language}" if attempt.language else "/")
    code = request.query.get("code")
    if not code:
        return _error(request, HTTPStatus.BAD_REQUEST, "sign-in")
    client_id, shared = app[_FACTS].application_id(), app[_FACTS].server_ids()
    if client_id is None or shared is None:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "unavailable")
    try:
        app[_DISCORD].take_turn()
        app[_ATTEMPTS].use(attempt)
        account = await app[_DISCORD].account(
            client_id, app[_SETTINGS].callback, code, attempt.verifier, shared
        )
    except sign_in.Refused:
        return _error(request, HTTPStatus.BAD_REQUEST, "sign-in")
    except sign_in.Unavailable as error:
        log.warning("A sign-in to the website failed: %s", error)
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "unavailable")
    language = attempt.language or account.language or "en"
    app[_SESSIONS].close(_cookie(request, "session"))
    # The page they opened before signing in
    page = f"/servers/{attempt.server}" if attempt.server in account.server_ids else "/"
    if page != "/" and attempt.poll is not None:
        page += f"/polls/{attempt.poll}"
    response = _redirect(page)
    _set_cookie(
        request, response, "session", app[_SESSIONS].open(account, language), sign_in.MAX_AGE
    )
    return response


def form(handler):
    """Accept a form only if it comes from our own page. Every POST must go through this."""

    @functools.wraps(handler)
    async def checked(request: web.Request) -> web.StreamResponse:
        if request.headers.get("Origin") != request.app[_SETTINGS].base_url:
            raise web.HTTPForbidden
        session = session_of(request)
        if session is None:  # it expired while the page was open
            return _redirect("/")
        try:
            async with asyncio.timeout(FORM_TIMEOUT):
                token = (await request.post()).get("token")
        except TimeoutError:
            raise web.HTTPRequestTimeout from None
        if not isinstance(token, str) or not _same(token, session.form_token):
            raise web.HTTPForbidden
        return await handler(request)

    return checked


# ---- managing a poll --------------------------------------------------------
async def _commands_are_restricted(request: web.Request, visit: dashboard.Visit) -> bool | None:
    """Tell whether the server's settings may keep someone from DOVE's commands. None: unknown.

    The bot checks it again before doing anything.
    """
    guild, member = visit.guild, visit.member
    if member.guild_permissions.manage_guild:
        return False
    try:
        return await request.app[_ANSWERS].ask(
            ("commands", guild.id), lambda: request.app[_FACTS].restricted(guild), member.id
        )
    except access.TooManyRequests:
        return None
    except access.DISCORD_ERRORS as error:
        log.warning("Couldn't check a server's settings for the website: %s", type(error).__name__)
        return None


async def _find_managed(
    request: web.Request, *, commands: bool = False
) -> tuple[dashboard.Visit, Election] | web.Response:
    """Find an unfinished poll that this person manages, or return the page to show instead.

    `commands`: Discord only offers this as a command, which a server can limit.
    """
    found = await _find_poll(request)
    if isinstance(found, web.Response):
        return found
    visit, e = found
    if not _manages(visit, e):
        return _error(request, HTTPStatus.FORBIDDEN, "organisers")
    if not e.is_open and not services.is_not_started(e):  # the page of the poll says how it ended
        return _redirect(str(_address(e)))
    if commands and await _commands_are_restricted(request, visit):
        return _error(request, HTTPStatus.FORBIDDEN, "commands")
    return visit, e


async def _find_action(request: web.Request) -> tuple[dashboard.Visit, Election, str] | web.Response:
    """Find the poll and what to do with it, if it can still be done."""
    action = request.match_info["action"]
    if action not in ("start", "close", "cancel"):
        raise web.HTTPNotFound
    found = await _find_managed(request, commands=action != "close")
    if isinstance(found, web.Response):
        return found
    visit, e = found
    if e.is_open if action == "start" else action == "close" and not e.is_open:
        return _redirect(str(_address(e)))
    return visit, e, action


def _show_action(
    request: web.Request, visit: dashboard.Visit, e: Election, action: str,
    problem: v.BallotError | None = None,
) -> web.Response:
    """Say what an action will do, and ask to confirm it."""
    refusal = None
    if action == "start":
        try:
            services.check_can_start(e)
            services.check_before_dates(e, time.time())
        except v.BallotError as error:
            refusal = error
    language = language_of(request)
    shown = refusal or problem
    role = visit.guild.get_role(e.eligible_role_id) if e.eligible_role_id else None
    minutes = e.options.get("duration_minutes")
    return render(
        request, "confirm.html", here=_address(e) / action,
        status=HTTPStatus.UNPROCESSABLE_ENTITY if problem else 200,
        server=visit.guild, only_server=_only_server(request), address=str(_address(e)), e=e,
        action=action, ballots=counting.count_effective_ballots(e) if e.is_open else 0,
        channel=visit.guild.get_channel_or_thread(e.channel_id), role=role.name if role else "",
        problem=_refusal(shown, language) if shown else "", possible=refusal is None,
        closes_at=time.time() + minutes * 60 if minutes else None,
    )


async def confirm_action(request: web.Request) -> web.Response:
    """Ask to confirm the start, the closure or the cancellation of a poll."""
    found = await _find_action(request)
    return found if isinstance(found, web.Response) else _show_action(request, *found)


async def _manage(
    request: web.Request, e: Election, action: str, **values
) -> v.BallotError | None:
    """Ask the bot to change a poll, and wait a little. Return why it refused."""
    # The bot goes on after that, or if the visitor leaves.
    task = asyncio.create_task(request.app[_FACTS].manage_poll(
        e.guild_id, session_of(request).account.user_id, e.id, action, **values
    ))
    task.add_done_callback(lambda task: task.cancelled() or task.exception())
    await asyncio.wait({task}, timeout=new_poll.POST_TIMEOUT)
    if not task.done():
        return None
    try:
        task.result()
    except v.BallotError as error:
        return error
    return None


@form
async def do_action(request: web.Request) -> web.Response:
    """Start, close or cancel a poll."""
    found = await _find_action(request)
    if isinstance(found, web.Response):
        return found
    visit, e, action = found
    problem = await _manage(request, e, action)
    if problem:
        # Someone else may have done it in the meantime, or a second click.
        found = await _find_action(request)
        return found if isinstance(found, web.Response) else _show_action(
            request, visit, e, action, problem)
    return _redirect(str(_address(e)))


def _show_edit(
    request: web.Request, visit: dashboard.Visit, e: Election,
    typed: Mapping[str, str] | None = None, errors: new_poll.Errors | None = None,
    failure: v.BallotError | None = None,
) -> web.Response:
    """Show the form that changes a poll, with what is wrong with what was typed."""
    language = language_of(request)
    fixed = ""  # why the options can't be corrected
    try:
        services.check_can_correct(e)
    except v.BallotError as error:
        fixed = _refusal(error, language)
    role = visit.guild.get_role(e.eligible_role_id) if e.eligible_role_id else None
    channel = visit.guild.get_channel_or_thread(e.channel_id)
    zone = (e.date_options.get("zone")
            or new_poll.usual_zone(session_of(request), language) or "UTC")
    return render(
        request, "edit.html", here=_address(e) / "edit",
        status=HTTPStatus.UNPROCESSABLE_ENTITY if errors or failure else 200,
        server=visit.guild, only_server=_only_server(request), address=str(_address(e)), e=e,
        typed=typed or edit_poll.shown(e, zone), seen=services.settings_version(e),
        errors={name: _refusal(error, language) for name, error in (errors or {}).items()},
        failure=_refusal(failure, language) if failure else "", fixed=fixed,
        max_title=services.MAX_TITLE, zones=new_poll.zones(), reminders=edit_poll.reminders(e),
        # As the bot does: a reminder posted again only mentions a role that they can mention.
        silent=e.mention_role and e.reminded_for is not None and not (
            role and channel and access.can_mention(role, channel.permissions_for(visit.member))),
    )


async def show_edit(request: web.Request) -> web.Response:
    """Show the form that changes a poll."""
    found = await _find_managed(request, commands=True)
    return found if isinstance(found, web.Response) else _show_edit(request, *found)


@form
async def save_edit(request: web.Request) -> web.Response:
    """Change the settings of a poll."""
    found = await _find_managed(request, commands=True)
    if isinstance(found, web.Response):
        return found
    visit, e = found
    answers = await request.post()
    typed, seen = edit_poll.read(answers), answers.get("seen")
    if seen != services.settings_version(e):
        return _show_edit(request, visit, e, failure=v.BallotError(
            "This poll changed in the meantime. Check it, then try again."))
    changes, errors = edit_poll.changes(e, typed)
    if errors:
        return _show_edit(request, visit, e, typed, errors)
    problem = await _manage(request, e, "edit", seen=seen, **changes) if changes else None
    if problem:
        found = await _find_managed(request, commands=True)
        return found if isinstance(found, web.Response) else _show_edit(
            request, visit, e, typed, failure=problem)
    return _redirect(str(_address(e)))


async def _find_correctable(
    request: web.Request,
) -> tuple[dashboard.Visit, Election] | web.Response:
    """Find a poll whose options can still be corrected by this person."""
    found = await _find_managed(request)
    if isinstance(found, web.Response):
        return found
    try:
        services.check_can_correct(found[1])
    except v.BallotError:  # the page before says why
        return _redirect(str(_address(found[1]) / "edit"))
    return found


def _show_option(
    request: web.Request, visit: dashboard.Visit, e: Election, name: str,
    typed: str | None = None, errors: new_poll.Errors | None = None,
) -> web.Response:
    """Show what can be corrected in an option."""
    errors, language = errors or {}, language_of(request)
    return render(
        request, "option.html", here=(_address(e) / "option").with_query(
            number=e.candidates.index(name) + 1),
        status=HTTPStatus.UNPROCESSABLE_ENTITY if errors else 200,
        server=visit.guild, only_server=_only_server(request), address=str(_address(e)), e=e,
        name=name, typed=name if typed is None else typed,
        errors={field: _refusal(error, language) for field, error in errors.items()},
    )


async def show_option(request: web.Request) -> web.Response:
    """Show an option to correct."""
    found = await _find_correctable(request)
    if isinstance(found, web.Response):
        return found
    visit, e = found
    number = _number(request.query.get("number", ""))
    if not number or number > len(e.candidates):
        return _redirect(str(_address(e) / "edit"))
    return _show_option(request, visit, e, e.candidates[number - 1])


@form
async def correct_option(request: web.Request) -> web.Response:
    """Rename or remove an option, or remove its description."""
    found = await _find_correctable(request)
    if isinstance(found, web.Response):
        return found
    visit, e = found
    answers = await request.post()
    name, action, new = (answers.get(field) for field in ("name", "action", "new"))
    if action not in ("rename", "remove", "remove_description"):
        raise web.HTTPBadRequest
    values = {"name": name}
    if action == "rename":
        new = new[:new_poll.MAX_TYPED] if isinstance(new, str) else ""
        values |= {"new": new, "language": language_of(request)}
    if name in e.candidates and (action != "rename" or new != name):
        problem = await _manage(request, e, action, **values)
        if problem and name in e.candidates and services.is_not_started(e):
            if action == "rename":
                return _show_option(request, visit, e, name, new, {"new": problem})
            return _show_option(request, visit, e, name, errors={"change": problem})
    return _redirect(str(_address(e) / "edit"))


async def _find_collecting(
    request: web.Request,
) -> tuple[dashboard.Visit, Election] | web.Response:
    """Find a poll that collects options, managed by this person."""
    found = await _find_managed(request)
    if not isinstance(found, web.Response) and found[1].status not in ("submitting", "nominating"):
        return _redirect(str(_address(found[1])))
    return found


def _show_suggestions(
    request: web.Request, visit: dashboard.Visit, e: Election, problem: v.BallotError | None = None
) -> web.Response:
    """Show the suggestions waiting for approval."""
    return render(
        request, "suggestions.html", here=_address(e) / "suggestions",
        status=HTTPStatus.UNPROCESSABLE_ENTITY if problem else 200,
        server=visit.guild, only_server=_only_server(request), address=str(_address(e)), e=e,
        problem=_refusal(problem, language_of(request)) if problem else "",
    )


async def suggestions(request: web.Request) -> web.Response:
    """Show the suggestions waiting for approval."""
    found = await _find_collecting(request)
    return found if isinstance(found, web.Response) else _show_suggestions(request, *found)


@form
async def review_suggestion(request: web.Request) -> web.Response:
    """Approve or reject a suggestion."""
    found = await _find_collecting(request)
    if isinstance(found, web.Response):
        return found
    visit, e = found
    answers = await request.post()
    number, decision = _number(str(answers.get("number"))), answers.get("decision")
    if number is None or decision not in ("approve", "reject"):
        raise web.HTTPBadRequest
    problem = await _manage(
        request, e, "review", submission_id=number, accept=decision == "approve")
    if problem:
        found = await _find_collecting(request)
        return found if isinstance(found, web.Response) else _show_suggestions(
            request, visit, e, problem)
    return _redirect(str(_address(e) / "suggestions"))


# ---- creating a poll --------------------------------------------------------
async def _new_poll_place(request: web.Request) -> new_poll.Place | web.Response:
    """Return where someone can create polls, or the page to show instead."""
    server = _number(request.match_info["server"])
    if server is None:
        raise web.HTTPNotFound
    visit = await _start_visit(request, server)
    if isinstance(visit, web.Response):
        return visit
    guild, member = visit.guild, visit.member
    # Everything is checked again before posting.
    restricted = await _commands_are_restricted(request, visit)
    if restricted is None:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "permissions")
    channels = access.channels_for_polls(guild, member)
    if restricted or not channels:
        return render(
            request, "new_refused.html", status=HTTPStatus.FORBIDDEN, here=URL(request.path),
            server=guild, only_server=_only_server(request), restricted=restricted,
        )
    return new_poll.Place(guild, member, channels)


def _only_server(request: web.Request) -> bool:
    return len(session_of(request).account.server_ids) == 1


def _new_poll_address(place: new_poll.Place, draft: new_poll.Draft, step: str) -> str:
    return f"/servers/{place.guild.id}/new/{draft.key}/{step}"


def _show_step(
    request: web.Request, place: new_poll.Place, draft: new_poll.Draft, step: str,
    typed: Mapping[str, str] | None = None, errors: new_poll.Errors | None = None, **values,
) -> web.Response:
    """Show a page of a new poll, with what was typed on it and what is wrong with it."""
    language = language_of(request)
    if errors is None:
        errors = new_poll.problems(draft, step, place) if step in draft.answers else {}
    if typed is None:
        typed = draft.answers.get(step) or dict.fromkeys(new_poll.FIELDS.get(step, ()), "")
    values |= {
        "about": lambda: {"max_title": services.MAX_TITLE},
        "voting": lambda: {"questions": new_poll.QUESTIONS},
        "method": lambda: {"suggestions": new_poll.suggestions(draft), "rules": v.RULES},
        "numbers": lambda: {"method": new_poll.method_of(draft)[0],
                            "count": len(new_poll.option_names(draft))},
        "place": lambda: {
            "place": place, "roles": new_poll.roles(place.guild), "zones": new_poll.zones(),
            "zone": typed["zone"] or new_poll.usual_zone(session_of(request), language),
            "reminders": new_poll.REMINDERS,
            # Show the other settings at once if one is chosen or wrong.
            "others": any(typed[name] or name in errors for name in new_poll.OTHER_SETTINGS),
        },
        "check": lambda: _summary(draft, place, language),
    }[step]()
    return render(
        request, f"new_{step}.html", status=HTTPStatus.UNPROCESSABLE_ENTITY if errors else 200,
        here=URL(request.path), server=place.guild, only_server=_only_server(request),
        address=f"/servers/{place.guild.id}/new" + (f"/{draft.key}" if draft.answers else ""),
        typed=typed, errors={name: _refusal(error, language) for name, error in errors.items()},
        draft=draft, **values,
    )


def _refusal(error: Exception, language: str) -> str:
    return new_poll.plain(i18n.ballot_error(error, language))


def _summary(draft: new_poll.Draft, place: new_poll.Place, language: str) -> dict:
    """Return what the last page shows of a poll."""
    settings, typed = new_poll.settings(draft), draft.answers["place"]
    spec, role = v.RULES[settings["rule_key"]], new_poll.role_of(typed, place)
    rules = services.build_rule_options(
        spec, len(new_poll.option_names(draft)), settings["k"], settings["points"], settings["max_grade"]
    )
    return {
        "poll": settings, "method": spec, "rules": rules, "options": new_poll.option_names(draft),
        "channel": new_poll.channel_of(typed, place), "role": role.name if role else "",
        "quorum": services.parse_quorum(settings["quorum"]),
        "closes": dates.label(settings["closes_at"], dates.find_zone(typed["zone"]), language)
        if settings["closes_at"] else "",
        "e": SimpleNamespace(rule_key=spec.key, rules_version=v.CURRENT_RULES),  # for how.html
        "failure": None if draft.failure is None else _refusal(draft.failure, language)
        if isinstance(draft.failure, v.BallotError) else "",
    }


async def start_new_poll(request: web.Request) -> web.Response:
    """Show the first page of a new poll. Nothing is kept until it is filled in."""
    place = await _new_poll_place(request)
    if isinstance(place, web.Response):
        return place
    return _show_step(request, place, new_poll.Draft(place.guild.id), "about")


@form
async def add_new_poll(request: web.Request) -> web.Response:
    """Read the first page of a new poll."""
    place = await _new_poll_place(request)
    if isinstance(place, web.Response):
        return place
    draft, typed = new_poll.Draft(place.guild.id), new_poll.read("about", await request.post())
    errors = new_poll.save(draft, "about", typed, place)
    if errors:
        return _show_step(request, place, draft, "about", typed, errors)
    new_poll.keep(session_of(request), draft)
    return _redirect(_new_poll_address(place, draft, new_poll.next_step(draft, place)))


async def _find_draft(
    request: web.Request,
) -> tuple[new_poll.Place, new_poll.Draft, str] | web.Response:
    """Return the poll being written and the page of an address, or the page to show instead."""
    step = request.match_info["step"]
    if step not in (*new_poll.STEPS, "check", "posted"):
        raise web.HTTPNotFound
    place = await _new_poll_place(request)
    if isinstance(place, web.Response):
        return place
    draft = session_of(request).drafts.get(request.match_info["draft"])
    if draft is None or draft.guild_id != place.guild.id:  # the bot restarted, or it is too old
        return _redirect(f"/servers/{place.guild.id}/new")
    if draft.posting:
        return (place, draft, step) if step == "posted" else _redirect(
            _new_poll_address(place, draft, "posted"))
    upcoming = new_poll.next_step(draft, place)
    pages = (*new_poll.STEPS, "check")
    if step == "posted" or pages.index(step) > pages.index(upcoming) or (
        step == "numbers" and not new_poll.needs_numbers(draft)
    ):
        return _redirect(_new_poll_address(place, draft, upcoming))
    return place, draft, step


async def show_new_poll(request: web.Request) -> web.Response:
    """Show a page of a poll being written, or what became of it."""
    found = await _find_draft(request)
    if isinstance(found, web.Response):
        return found
    place, draft, step = found
    if step != "posted":
        return _show_step(request, place, draft, step)
    state, e = new_poll.outcome(draft)
    if state == "failed":
        return _redirect(_new_poll_address(place, draft, "check"))
    return render(
        request, "new_posted.html", here=URL(request.path), server=place.guild,
        only_server=_only_server(request), state=state, e=e,
        channel=place.guild.get_channel_or_thread(int(draft.answers["place"]["channel"])),
        closes=dates.label(e.closes_at, dates.find_zone(draft.answers["place"]["zone"]),
                           language_of(request)) if e and e.closes_at else "",
    )


@form
async def save_new_poll(request: web.Request) -> web.Response:
    """Read a page of a poll being written, or post the poll from the last one."""
    found = await _find_draft(request)
    if isinstance(found, web.Response):
        return found
    place, draft, step = found
    if step == "posted":
        return _redirect(request.path)
    answers = await request.post()
    if step != "check":
        typed = new_poll.read(step, answers)
        errors = new_poll.save(draft, step, typed, place)
        if errors:
            return _show_step(request, place, draft, step, typed, errors)
        return _redirect(_new_poll_address(place, draft, new_poll.next_step(draft, place)))
    if answers.get("revision") != str(draft.revision):  # changed in another tab
        return _show_step(request, place, draft, step, changed=True)
    await new_poll.post(draft, request.app[_FACTS].create_poll, place.member.id)
    return _redirect(_new_poll_address(place, draft, "posted"))


@form
async def sign_out(request: web.Request) -> web.Response:
    response = _redirect(f"/?lang={language_of(request)}")
    request.app[_SESSIONS].close(_cookie(request, "session"))
    _set_cookie(request, response, "session", "", 0)
    return response


async def style(request: web.Request) -> web.Response:
    return web.Response(text=request.app[_STYLE], content_type="text/css")


def _error(request: web.Request, status: int, problem: str = "") -> web.Response:
    return render(request, "error.html", status=status, problem=problem)


@web.middleware
async def _show_errors(request: web.Request, handler) -> web.StreamResponse:
    """Answer errors with a page. Log a crash without what the person sent, nor who they are."""
    try:
        return await handler(request)
    except web.HTTPException as error:
        if error.status < 400:  # a redirection
            raise
        status, allowed = error.status, error.headers.get("Allow")
    except Exception as error:
        # The message of an error can repeat what was typed.
        log.error(
            "A page of the website failed: %s\n%s",
            type(error).__name__,
            "".join(traceback.format_tb(error.__traceback__)),
        )
        status, allowed = HTTPStatus.INTERNAL_SERVER_ERROR, None
    response = _error(request, status, "missing" if status == HTTPStatus.NOT_FOUND else "")
    if allowed:
        response.headers["Allow"] = allowed
    return response


async def _drop_sessions(app: web.Application):
    """Forget the people whose session ended, even if nobody visits: PRIVACY.md says when."""
    async def regularly():
        while True:
            await asyncio.sleep(CLEAN_UP_EVERY)
            app[_SESSIONS].drop_expired()

    task = asyncio.create_task(regularly())
    yield
    task.cancel()


async def _add_headers(request: web.Request, response: web.StreamResponse) -> None:
    response.headers.update(HEADERS)
    # One request per connection, so that CONNECTION_TIMEOUT never cuts a second one.
    response.headers["Connection"] = "close"
    response.force_close()


def make_app(
    settings: Settings = Settings("http://localhost:8080"), facts: BotFacts = BotFacts()
) -> web.Application:
    app = web.Application(middlewares=[_show_errors], client_max_size=MAX_FORM_SIZE)
    app[_SETTINGS] = settings
    app[_FACTS] = facts
    app[_SESSIONS] = sign_in.Sessions()
    app[_ATTEMPTS] = sign_in.Attempts()
    app[_DISCORD] = sign_in.Discord()
    app[_ANSWERS] = access.Answers()
    app[_WRITING] = asyncio.Lock()
    app[_PAGES] = load_pages()
    app[_STYLE] = (PAGES / "style.css").read_text(encoding="utf-8")
    app.on_response_prepare.append(_add_headers)
    app.cleanup_ctx.append(_drop_sessions)
    app.router.add_get("/", home)
    app.router.add_get("/servers/{server}", server_polls)
    app.router.add_get("/servers/{server}/new", start_new_poll)
    app.router.add_post("/servers/{server}/new", add_new_poll)
    app.router.add_get("/servers/{server}/new/{draft}/{step}", show_new_poll)
    app.router.add_post("/servers/{server}/new/{draft}/{step}", save_new_poll)
    app.router.add_get("/servers/{server}/polls/{poll}", poll)
    app.router.add_get("/servers/{server}/polls/{poll}/methods", methods)
    app.router.add_get("/servers/{server}/polls/{poll}/ballots", ballots)
    app.router.add_get("/servers/{server}/polls/{poll}/files/{kind}", poll_file)
    app.router.add_get("/servers/{server}/polls/{poll}/edit", show_edit)
    app.router.add_post("/servers/{server}/polls/{poll}/edit", save_edit)
    app.router.add_get("/servers/{server}/polls/{poll}/option", show_option)
    app.router.add_post("/servers/{server}/polls/{poll}/option", correct_option)
    app.router.add_get("/servers/{server}/polls/{poll}/suggestions", suggestions)
    app.router.add_post("/servers/{server}/polls/{poll}/suggestions", review_suggestion)
    app.router.add_get("/servers/{server}/polls/{poll}/{action}", confirm_action)
    app.router.add_post("/servers/{server}/polls/{poll}/{action}", do_action)
    app.router.add_get("/style.css", style)
    app.router.add_get("/sign-in", start_sign_in, allow_head=False)
    app.router.add_get("/callback", finish_sign_in, allow_head=False)
    app.router.add_post("/sign-out", sign_out)
    return app


class _Refused(asyncio.Protocol):
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        transport.abort()


def _limited(server: web.Server) -> Callable[[], asyncio.Protocol]:
    """Limit how many connections are open and how long each lasts, which aiohttp doesn't do."""
    loop = asyncio.get_running_loop()

    def drop(connection: web.RequestHandler) -> None:
        if connection.transport is not None:
            connection.transport.abort()

    def connect() -> asyncio.Protocol:
        if len(server.connections) >= MAX_CONNECTIONS:
            return _Refused()
        connection = server()
        loop.call_later(CONNECTION_TIMEOUT, drop, connection)
        return connection

    return connect


class Website:
    """Starts and stops with the bot. Neither can raise an error."""

    def __init__(self, facts: BotFacts = BotFacts()):
        self._facts = facts
        self._runner: web.AppRunner | None = None
        self._listener: asyncio.Server | None = None

    @property
    def address(self) -> str | None:
        """Where it is. None: it is off, or it couldn't start."""
        return self._runner.app[_SETTINGS].base_url if self._runner else None

    def address_of(self, e: Election) -> str | None:
        """Return the address of a poll, unless the website doesn't show it."""
        if self.address is None or not services.website_is_on(self._facts.store(), e.guild_id):
            return None
        return f"{self.address}{_address(e)}"

    async def start(self, environ: Mapping[str, str] = os.environ) -> None:
        runner = None
        try:
            settings = read_settings(environ)
            if settings is None:
                return
            runner = web.AppRunner(
                make_app(settings, self._facts), access_log=None, logger=_silent, shutdown_timeout=STOP_TIMEOUT
            )
            await runner.setup()
            # Accept few connections at a time: they are only counted once open.
            self._listener = await asyncio.get_running_loop().create_server(
                _limited(runner.server), settings.host, settings.port, backlog=16
            )
        except Exception as error:
            log.error("The website didn't start, but the bot works without it: %s", error)
            if runner is not None:
                await self._clean_up(runner)
            return
        self._runner = runner
        log.info("The website is at %s (port %d)", settings.base_url, settings.port)

    def forget(self, user_id: int) -> None:
        """Sign someone out, when they erase their data."""
        if self._runner is not None:
            self._runner.app[_SESSIONS].forget(user_id)
            self._runner.app[_ANSWERS].forget(user_id)

    async def stop(self) -> None:
        runner, self._runner = self._runner, None
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.close()
        if runner is not None:
            await self._clean_up(runner)

    @staticmethod
    async def _clean_up(runner: web.AppRunner) -> None:
        try:
            await runner.cleanup()
        except Exception as error:
            log.error("The website didn't stop properly: %s", type(error).__name__)
