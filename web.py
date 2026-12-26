"""The web dashboard (#231): a small website that runs in the bot's process.

It is off unless WEB_BASE_URL is set, and nothing that fails here may stop the bot. It never logs
who visits: no access log, no address.
"""

from __future__ import annotations

import logging
import os
import traceback
from collections.abc import Mapping
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlsplit

import jinja2
from aiohttp import web

import i18n

log = logging.getLogger("ballotbot")

PAGES = Path(__file__).parent / "pages"
LANGUAGES = {"en": "English", "fr": "Français"}
# Seconds left to answer the requests in progress when the bot stops. Docker allows 10 in all.
STOP_TIMEOUT = 2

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
        base_url=f"{parts.scheme}://{parts.netloc}",
        host=environ.get("WEB_HOST", "").strip() or "127.0.0.1",
        port=int(port),
    )


def language_of(request: web.Request) -> str:
    """Return the language chosen with a link, or else the first one the browser asks for."""
    chosen = request.query.get("lang")
    if chosen in LANGUAGES:
        return chosen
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


def render(request: web.Request, page: str, *, status: int = 200, **values) -> web.Response:
    language = language_of(request)

    def t(text: str, **parts) -> str:
        return i18n.translate(language, text, **parts)

    html = request.app[_PAGES].get_template(page).render(
        t=t, language=language, languages=LANGUAGES, **values
    )
    return web.Response(text=html, status=status, content_type="text/html")


async def home(request: web.Request) -> web.Response:
    return render(request, "home.html")


async def style(request: web.Request) -> web.Response:
    return web.Response(text=request.app[_STYLE], content_type="text/css")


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
    response = render(request, "error.html", status=status, missing=status == HTTPStatus.NOT_FOUND)
    if allowed:
        response.headers["Allow"] = allowed
    return response


async def _add_headers(request: web.Request, response: web.StreamResponse) -> None:
    response.headers.update(HEADERS)


def make_app() -> web.Application:
    app = web.Application(middlewares=[_show_errors])
    app[_PAGES] = load_pages()
    app[_STYLE] = (PAGES / "style.css").read_text(encoding="utf-8")
    app.on_response_prepare.append(_add_headers)
    app.router.add_get("/", home)
    app.router.add_get("/style.css", style)
    return app


class Website:
    """Starts and stops with the bot. Neither can raise an error."""

    def __init__(self):
        self._runner: web.AppRunner | None = None

    async def start(self, environ: Mapping[str, str] = os.environ) -> None:
        runner = None
        try:
            settings = read_settings(environ)
            if settings is None:
                return
            runner = web.AppRunner(
                make_app(), access_log=None, logger=_silent, shutdown_timeout=STOP_TIMEOUT
            )
            await runner.setup()
            await web.TCPSite(runner, settings.host, settings.port).start()
        except Exception as error:
            log.error("The website didn't start, but the bot works without it: %s", error)
            if runner is not None:
                await self._clean_up(runner)
            return
        self._runner = runner
        log.info("The website is at %s (port %d)", settings.base_url, settings.port)

    async def stop(self) -> None:
        runner, self._runner = self._runner, None
        if runner is not None:
            await self._clean_up(runner)

    @staticmethod
    async def _clean_up(runner: web.AppRunner) -> None:
        try:
            await runner.cleanup()
        except Exception as error:
            log.error("The website didn't stop properly: %s", type(error).__name__)
