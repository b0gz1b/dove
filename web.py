"""The web dashboard (#231): a small website that runs in the bot's process.

It is off unless WEB_BASE_URL is set, and nothing that fails here may stop the bot. It never logs
who visits: no access log, no address.
"""

from __future__ import annotations

import asyncio
import functools
import hmac
import logging
import os
import time
import traceback
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import jinja2
from aiohttp import web
from yarl import URL

import access
import dashboard
import dates
import i18n
import sign_in
import voting as v

if TYPE_CHECKING:
    import discord

    from store import Store

log = logging.getLogger("ballotbot")

PAGES = Path(__file__).parent / "pages"
LANGUAGES = {"en": "English", "fr": "Français"}
# Seconds left to answer the requests in progress when the bot stops. Docker allows 10 in all.
STOP_TIMEOUT = 2
# The website shares its process, and the files it may open, with the bot.
MAX_CONNECTIONS = 64
CONNECTION_TIMEOUT = 30  # seconds in all, from opening a connection to the end of the answer
FORM_TIMEOUT = 5  # seconds to send a form
MAX_FORM_SIZE = 16 * 1024  # bytes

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
        time_left=_time_left, **values,
    )
    return web.Response(text=html, status=status, content_type="text/html")


def _server_number(text: str) -> int | None:
    """Read the number of a server in an address."""
    return int(text) if text.isascii() and text.isdecimal() and len(text) <= 20 else None


async def home(request: web.Request) -> web.Response:
    """Show the person's servers, or how to sign in."""
    session, facts = session_of(request), request.app[_FACTS]
    if session is None:
        return render(request, "home.html", server=None)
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


async def server_polls(request: web.Request) -> web.Response:
    """Show the polls of a server. A server that the person isn't in looks like a missing one."""
    number = _server_number(request.match_info["server"])
    if number is None:
        raise web.HTTPNotFound
    session, facts = session_of(request), request.app[_FACTS]
    if session is None:
        return render(request, "home.html", server=number, here=URL(f"/servers/{number}"))
    if number not in session.account.server_ids:
        raise web.HTTPNotFound
    if facts.server_ids() is None:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "discord")
    try:
        visit = await dashboard.start_visit(
            facts.server(number), session.account.user_id, request.app[_ANSWERS]
        )
    except dashboard.Unavailable:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "discord")
    if visit is None:
        raise web.HTTPNotFound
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
        older=str(address.with_query(query | {"before": polls.finished.older}))
        if polls.finished and polls.finished.older else "",
    )


def _redirect(address: str) -> web.Response:
    return web.Response(status=HTTPStatus.SEE_OTHER, headers={"Location": address})


async def start_sign_in(request: web.Request) -> web.Response:
    """Send the browser to Discord. Its cookie proves later that it started this sign-in."""
    client_id = request.app[_FACTS].application_id()
    if client_id is None:
        return _error(request, HTTPStatus.SERVICE_UNAVAILABLE, "unavailable")
    server = _server_number(request.query.get("server", ""))
    attempt, cookie = request.app[_ATTEMPTS].start(_chosen_language(request), server)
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
    server = attempt.server
    # The server whose page they opened before signing in.
    response = _redirect(f"/servers/{server}" if server in account.server_ids else "/")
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
    app[_PAGES] = load_pages()
    app[_STYLE] = (PAGES / "style.css").read_text(encoding="utf-8")
    app.on_response_prepare.append(_add_headers)
    app.router.add_get("/", home)
    app.router.add_get("/servers/{server}", server_polls)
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
