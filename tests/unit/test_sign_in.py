"""Signing in to the web dashboard, against an imitation of Discord."""

import asyncio
import base64
import hashlib
import html
import itertools
import logging
import re

import pytest
from aiohttp import CookieJar
from aiohttp import web as http
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL

import bot
import sign_in
import web

SITE = web.Settings("http://localhost:8080")
HTTPS_SITE = web.Settings("https://dove.example.org")
FACTS = web.BotFacts(lambda: 99, lambda: {1, 2})
ORIGIN = {"Origin": SITE.base_url}


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class FakeDiscord:
    def __init__(self):
        self.challenges = {}  # by code; removed when used
        self.numbers = itertools.count()
        self.requests = []
        self.failures = {}  # path: status
        self.scope = "identify guilds"
        self.user = {"id": "7", "username": "milo", "global_name": "Milo <b>", "locale": "fr"}

    def accept(self, address):
        """Do what Discord does when the person accepts. Return the query of the callback."""
        query = URL(address).query
        assert query["client_id"] == "99" and query["scope"] == "identify guilds"
        assert query["code_challenge_method"] == "S256" and query["response_type"] == "code"
        assert query["redirect_uri"] == "http://localhost:8080/callback"
        code = f"code-{next(self.numbers)}"
        self.challenges[code] = query["code_challenge"]
        return {"code": code, "state": query["state"]}

    async def answer(self, request):
        path = request.path.removeprefix("/api/v10")
        self.requests.append(path)
        if path in self.failures:
            return http.json_response({}, status=self.failures[path], headers={"Retry-After": "90"})
        if path == "/oauth2/token":
            form = await request.post()
            assert form["client_id"] == "99" and "client_secret" not in form
            assert form["redirect_uri"] == "http://localhost:8080/callback"
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if self.challenges.pop(form["code"], None) != challenge:
                return http.json_response({"error": "invalid_grant"}, status=400)
            return http.json_response({"access_token": "secret-token", "scope": self.scope})
        assert request.headers["Authorization"] == "Bearer secret-token"
        if path == "/users/@me":
            return http.json_response(self.user)
        return http.json_response([{"id": "2", "name": "Shared"}, {"id": "3", "name": "Other"}])


def _run(scenario, monkeypatch, *, facts=FACTS, settings=SITE):
    async def run():
        discord, app = FakeDiscord(), web.make_app(settings, facts)
        api = http.Application()
        api.router.add_route("*", "/{path:.*}", discord.answer)
        async with TestServer(api) as server:
            monkeypatch.setattr(sign_in, "DISCORD", str(server.make_url("")).rstrip("/"))

            async with TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True)) as client:
                await scenario(client, discord, app)

    asyncio.run(run())


async def _start(client, discord, path="/sign-in"):
    response = await client.get(path, allow_redirects=False)
    assert response.status == 303
    return discord.accept(response.headers["Location"])


async def _come_back(client, query):
    return await client.get("/callback", params=query, allow_redirects=False)


async def _sign_in(client, discord, path="/sign-in"):
    response = await _come_back(client, await _start(client, discord, path))
    assert (response.status, response.headers["Location"]) == (303, "/")


def _sessions(app):
    return list(app[web._SESSIONS]._sessions.values())


async def _signed_in(client):
    return "/sign-out" in await (await client.get("/")).text()


def test_signing_in_and_out(monkeypatch, caplog):
    async def scenario(client, discord, app):
        assert not await _signed_in(client)
        await _sign_in(client, discord)
        (session,) = _sessions(app)
        # Of the person's servers, only those shared with DOVE are kept.
        assert session.account == sign_in.Account(7, "Milo <b>", "fr", frozenset({2}))
        text = await (await client.get("/")).text()
        assert "Connecté en tant que Milo &lt;b&gt;" in text

        response = await client.post(
            "/sign-out", data={"token": session.form_token}, headers=ORIGIN, allow_redirects=False
        )
        assert (response.status, response.headers["Location"]) == (303, "/?lang=fr")
        assert _sessions(app) == []
        assert not await _signed_in(client)

    with caplog.at_level(logging.INFO, logger="ballotbot"):
        _run(scenario, monkeypatch)
    assert [record for record in caplog.records if record.name == "ballotbot"] == []


def test_the_language_chosen_with_a_link_is_kept(monkeypatch):
    async def scenario(client, discord, app):
        await _sign_in(client, discord, "/sign-in?lang=en")
        assert 'lang="en"' in (await (await client.get("/")).text())[:40]
        await client.get("/?lang=fr")
        assert 'lang="fr"' in (await (await client.get("/")).text())[:40]

    _run(scenario, monkeypatch)


def test_forged_and_reused_sign_ins_are_refused(monkeypatch):
    async def scenario(client, discord, app):
        async def refused(query):
            response = await _come_back(client, query)
            assert response.status == 400
            assert "You aren't signed in" in html.unescape(await response.text())
            assert _sessions(app) == []

        # Someone else's sign-in, opened in a browser that started none.
        await refused({"code": "stolen", "state": "x"})
        await refused({})
        # The same, in a browser that started its own.
        query = await _start(client, discord)
        await refused(query | {"state": "another"})
        await refused(query)  # the first refusal ended it
        query = await _start(client, discord)
        await refused(query | {"state": "é\ud800".encode("utf-8", "replace").decode()})
        query = await _start(client, discord)
        await refused({"state": query["state"]})
        assert discord.requests == []

        # A code from another sign-in has another verifier.
        other = await _start(client, discord)
        query = await _start(client, discord)
        await refused(query | {"code": other["code"]})

        query = await _start(client, discord)
        cookies = {cookie.key: cookie.value for cookie in client.session.cookie_jar}
        assert (await _come_back(client, query)).status == 303
        app[web._SESSIONS].forget(7)
        await refused(query)
        client.session.cookie_jar.update_cookies(cookies)  # even with the old cookie
        requests = len(discord.requests)
        await refused(query)
        assert len(discord.requests) == requests
        # A cookie that DOVE didn't make.
        client.session.cookie_jar.update_cookies({"sign-in": "a.b..1000.signature"})
        await refused({"code": "x", "state": "a"})
        assert len(discord.requests) == requests

    _run(scenario, monkeypatch)


def test_cancelling_on_discord_goes_back_home(monkeypatch):
    async def scenario(client, discord, app):
        query = await _start(client, discord, "/sign-in?lang=fr")
        response = await _come_back(client, {"error": "access_denied", "state": query["state"]})
        assert (response.status, response.headers["Location"]) == (303, "/?lang=fr")
        assert _sessions(app) == [] and discord.requests == []

    _run(scenario, monkeypatch)


def test_a_permission_unticked_on_discord_is_refused(monkeypatch):
    async def scenario(client, discord, app):
        discord.scope = "identify"
        assert (await _come_back(client, await _start(client, discord))).status == 400
        assert _sessions(app) == []

    _run(scenario, monkeypatch)


@pytest.mark.parametrize("path", ["/oauth2/token", "/users/@me", "/users/@me/guilds"])
def test_nobody_is_signed_in_when_discord_fails(monkeypatch, caplog, path):
    async def scenario(client, discord, app):
        discord.failures[path] = 500
        response = await _come_back(client, await _start(client, discord))
        assert response.status == 503
        assert "Signing in doesn't work right now" in html.unescape(await response.text())
        assert _sessions(app) == []

    with caplog.at_level(logging.INFO, logger="ballotbot"):
        _run(scenario, monkeypatch)
    (record,) = [record for record in caplog.records if record.name == "ballotbot"]
    assert record.getMessage() == "A sign-in to the website failed: Discord answered 500"


def test_an_unexpected_answer_is_a_failure(monkeypatch):
    async def scenario(client, discord, app):
        discord.user = ["unexpected"]
        assert (await _come_back(client, await _start(client, discord))).status == 503

    _run(scenario, monkeypatch)


def test_requests_to_discord_are_limited(monkeypatch):
    async def scenario(client, discord, app):
        clock = app[web._DISCORD]._clock = Clock()
        discord.failures["/oauth2/token"] = 429

        async def status():
            return (await _come_back(client, await _start(client, discord))).status

        assert await status() == 503
        del discord.failures["/oauth2/token"]
        clock.now += 89
        assert await status() == 503
        assert len(discord.requests) == 1  # Discord asked to wait 90 seconds
        clock.now += 1
        monkeypatch.setattr(sign_in, "MAX_PER_MINUTE", 2)
        assert [await status() for _ in range(3)] == [303, 303, 503]
        clock.now += 60
        assert await status() == 303

    _run(scenario, monkeypatch)


@pytest.mark.parametrize("facts", [web.BotFacts(), web.BotFacts(lambda: 99, lambda: None)])
def test_signing_in_waits_for_the_bot_to_be_connected(monkeypatch, facts):
    async def scenario(client, discord, app):
        response = await client.get("/sign-in", allow_redirects=False)
        if response.status == 303:
            response = await _come_back(client, discord.accept(response.headers["Location"]))
        assert response.status == 503
        assert discord.requests == []

    _run(scenario, monkeypatch, facts=facts)


def test_attempts_are_signed_and_end():
    clock = Clock()
    attempts = sign_in.Attempts(clock)
    attempt, cookie = attempts.start("fr")
    assert attempts.check(cookie, attempt.state) == attempt

    def refused(cookie, state=attempt.state):
        with pytest.raises(sign_in.Refused):
            attempts.check(cookie, state)

    refused(cookie, "another")
    refused(cookie.replace(".fr.", ".en."))
    refused(sign_in.Attempts(clock).start("fr")[1])  # before a restart
    for wrong in ("", ".", "é.", "...."):
        refused(wrong, "")
    clock.now += sign_in.ATTEMPT_AGE
    refused(cookie)

    first, second = attempts.start("")[0], attempts.start("")[0]
    attempts.use(first)
    clock.now += sign_in.ATTEMPT_AGE
    attempts.use(second)
    assert list(attempts._used) == [second.state]  # the old one can't come back


def test_each_person_has_a_few_sessions():
    sessions = sign_in.Sessions()
    other = sessions.open(sign_in.Account(8, "Ana", "en", frozenset()), "en")
    account = sign_in.Account(7, "Milo", "en", frozenset())
    keys = [sessions.open(account, "en") for _ in range(sign_in.MAX_SESSIONS_EACH + 2)]

    assert [bool(sessions.get(key)) for key in keys] == [False] * 2 + [True] * 5
    assert sessions.get(other)


def test_sessions_end():
    clock = Clock()
    sessions = sign_in.Sessions(clock)
    account = sign_in.Account(7, "Milo", "en", frozenset())

    idle = sessions.open(account, "en")
    clock.now += sign_in.MAX_IDLE - 1
    assert sessions.get(idle)
    clock.now += sign_in.MAX_IDLE
    assert sessions.get(idle) is None

    used = sessions.open(account, "en")
    for _ in range(sign_in.MAX_AGE // 3600 - 1):
        clock.now += 3600
        assert sessions.get(used)
    clock.now += 3600
    assert sessions.get(used) is None

    sessions.open(account, "en")
    clock.now += sign_in.MAX_IDLE
    sessions.open(account, "en")
    assert len(sessions._sessions) == 1  # the expired one is gone even if nobody comes back


def test_signing_in_again_replaces_the_session(monkeypatch):
    async def scenario(client, discord, app):
        await _sign_in(client, discord)
        (first,) = _sessions(app)
        await _sign_in(client, discord)
        (second,) = _sessions(app)
        assert second is not first

    _run(scenario, monkeypatch)


def test_every_form_refuses_requests_from_elsewhere(monkeypatch):
    async def scenario(client, discord, app):
        await _sign_in(client, discord)
        (session,) = _sessions(app)
        good = {"token": session.form_token}
        paths = [re.sub("{.*?}", "1", route.resource.canonical)
                 for route in app.router.routes() if route.method == "POST"]
        assert "/sign-out" in paths
        for path in paths:
            for headers, data in (
                ({}, good),
                ({"Origin": "https://evil.example"}, good),
                ({"Origin": "null"}, good),
                (ORIGIN, {}),
                (ORIGIN, {"token": "wrong"}),
            ):
                response = await client.post(path, data=data, headers=headers)
                assert response.status == 403
        assert _sessions(app) == [session]
        # A page left open until the session ended.
        app[web._SESSIONS].forget(7)
        response = await client.post(
            "/sign-out", data=good, headers=ORIGIN, allow_redirects=False
        )
        assert (response.status, response.headers["Location"]) == (303, "/")

    _run(scenario, monkeypatch)


def test_a_form_must_be_small_and_arrive_in_time(monkeypatch):
    monkeypatch.setattr(web, "FORM_TIMEOUT", 0.1)

    async def scenario(client, discord, app):
        await _sign_in(client, discord)

        async def unfinished():
            yield b"token="
            await asyncio.sleep(30)

        form = {"Content-Type": "application/x-www-form-urlencoded"}
        response = await client.post("/sign-out", data=unfinished(), headers=ORIGIN | form)
        assert response.status == 408
        response.close()
        response = await client.post(
            "/sign-out", data={"token": "x" * web.MAX_FORM_SIZE}, headers=ORIGIN
        )
        assert response.status == 413
        assert len(_sessions(app)) == 1

    _run(scenario, monkeypatch)


def test_cookies_are_protected(monkeypatch):
    async def scenario(client, discord, app):
        response = await client.get("/sign-in", allow_redirects=False)
        cookie = response.headers["Set-Cookie"]
        assert cookie.startswith("__Host-sign-in=")
        for part in ("HttpOnly", "Secure", "Path=/", "SameSite=Lax", "Max-Age=600"):
            assert part in cookie
        assert "Domain" not in cookie

    _run(scenario, monkeypatch, settings=HTTPS_SITE)


def test_erasing_data_signs_out(monkeypatch):
    async def scenario(client, discord, app):
        await _sign_in(client, discord)
        site = web.Website()
        site.forget(7)  # the website is off
        site._runner = type("Runner", (), {"app": app})
        site.forget(8)
        assert await _signed_in(client)
        site.forget(7)
        assert not await _signed_in(client)

    _run(scenario, monkeypatch)


def test_the_bot_gives_its_servers_only_once_connected(monkeypatch):
    client = bot.BallotBot()
    assert client.website._facts.server_ids() is None
    monkeypatch.setattr(client, "is_ready", lambda: True)
    assert client.website._facts.server_ids() == set()
