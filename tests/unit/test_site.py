"""The static guide in site/ (#231): its data, its commands and its page."""

import asyncio
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import bot
import i18n
import services
import voting as v
from store import Store

ROOT = Path(__file__).parents[2]
SITE = ROOT / "site"
sys.path.insert(0, str(ROOT / "scripts"))

import site_data  # noqa: E402

DATA = site_data.site_data()
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")
PARAMETERS = {parameter.name: parameter for parameter in bot.create.parameters}


def test_the_committed_data_is_up_to_date():
    committed = (SITE / "data.js").read_text(encoding="utf-8")

    assert committed == site_data.data_js(), "run: python3 scripts/site_data.py"


def test_the_data_matches_the_command():
    limits = DATA["limits"]

    assert set(DATA["settings"]) | {"eligible_role", "time_zone", "more_settings"} == set(PARAMETERS)
    for name in ("k", "max_grade", "duration_minutes", "reminder_minutes", "max_suggestions"):
        assert limits[name] == [PARAMETERS[name].min_value, PARAMETERS[name].max_value], name
    assert limits["title_length"] == PARAMETERS["title"].max_value
    assert limits["default_max_suggestions"] == PARAMETERS["max_suggestions"].default
    assert {method["choice"]: method["key"] for method in DATA["methods"]} == {
        choice.name: choice.value for choice in bot.RULE_CHOICES
    }


def test_the_data_matches_the_parser():
    fewest, most = DATA["limits"]["options"]
    longest = DATA["limits"]["option_length"]

    names = ",".join(f"Option {i}" for i in range(most + 1))
    assert len(v.parse_candidates(names.rsplit(",", 1)[0])) == most
    assert len(v.parse_candidate_name("x" * longest)) == longest
    for text in (names, ",".join(["a"] * (fewest - 1)), "x" * (longest + 1) + ",b"):
        with pytest.raises(v.BallotError):
            v.parse_candidates(text)
    top = DATA["limits"]["points_max"]
    assert v.parse_points(str(top), 2) == [top, 0]
    with pytest.raises(v.BallotError):
        v.parse_points(str(top + 1), 2)


def test_the_table_is_the_bots():
    assert len(DATA["table"]) == 30
    for key, ids in DATA["table"].items():
        expected = v.suggest_methods(*key.split("|"))
        for advice, item in zip((DATA["advice"][i] for i in ids), expected, strict=True):
            assert advice["method"] == item.rule_key
            assert advice["en"]["reason"] == item.reason
            assert advice["fr"]["drawback"] == item.drawback_fr


def test_the_errors_are_the_bots_in_both_languages():
    fallback = i18n.ballot_error(ValueError("not a known message"), "fr")

    for code, texts in DATA["errors"].items():
        assert texts["fr"] != texts["en"], code
        assert texts["fr"] != fallback.replace("**", "").replace("`", ""), code
        assert sorted(re.findall(r"\{\w+\}", texts["en"])) == sorted(
            re.findall(r"\{\w+\}", texts["fr"])), code


# ---------- the page
def test_the_page_makes_no_external_request():
    html = (SITE / "index.html").read_text(encoding="utf-8")

    assert not re.findall(r'(?:src|href)="(?:https?:)?//', html)
    assert "default-src 'none'" in html
    for name in ("style.css", "app.js", "builder.js"):
        code = (SITE / name).read_text(encoding="utf-8")
        assert not re.search(r"https?://|@import|url\(|fetch\(|XMLHttpRequest|WebSocket", code), name


def test_nothing_is_inserted_as_html():
    for name in ("app.js", "builder.js"):
        code = (SITE / name).read_text(encoding="utf-8")
        assert not re.search(
            r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|createContextualFragment|"
            r"\beval\(|new Function", code), name


def test_the_page_has_every_text_in_both_languages():
    html = (SITE / "index.html").read_text(encoding="utf-8")
    code = (SITE / "app.js").read_text(encoding="utf-8")
    english = code.split("    en: {", 1)[1].split("\n    },", 1)[0]
    french = code.split("    fr: {", 1)[1].split("\n    },", 1)[0]
    keys = [set(re.findall(r"^      (\w+):", block, re.M)) for block in (english, french)]

    assert keys[0] == keys[1]
    assert set(re.findall(r'data-i18n="(\w+)"', html)) <= keys[0]
    for field in re.findall(r'<(?:input|select|textarea) id="(\w+)"', html):
        assert f'for="{field}"' in html, field


def test_the_page_says_that_an_agent_wrote_it():
    html = (SITE / "index.html").read_text(encoding="utf-8")
    code = (SITE / "app.js").read_text(encoding="utf-8")

    assert re.search(r'<footer>\s*<p [^>]*data-i18n="written_by">Written by an AI agent', html)
    assert 'written_by: "Written by an AI agent' in code
    assert 'written_by: "Écrit par un agent d\'IA' in code


def test_the_site_stays_out_of_the_image():
    assert "site" not in (ROOT / "Dockerfile").read_text(encoding="utf-8").split()
    assert "site" in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()


def test_the_guide_is_only_published_by_hand():
    workflow = (ROOT / ".github" / "workflows" / "pages.yml").read_text(encoding="utf-8")
    triggers = workflow.split("\non:\n", 1)[1].split("\n\n", 1)[0]

    assert triggers.strip() == "workflow_dispatch:"
    assert all(re.search(r"@[0-9a-f]{40} # v", line)
               for line in workflow.splitlines() if "uses:" in line)


# ---------- the commands
_RUNNER = """
const data = require(process.argv[1]);
const builder = require(process.argv[2]);
const states = JSON.parse(require("fs").readFileSync(0, "utf8"));
console.log(JSON.stringify(states.map((state) => builder.build(data, state))));
"""


def build(states):
    done = subprocess.run(
        [NODE, "-e", _RUNNER, str(SITE / "data.js"), str(SITE / "builder.js")],
        input=json.dumps(states), capture_output=True, encoding="utf-8", check=True, timeout=60,
    )
    return json.loads(done.stdout)


def state(method="approval", **values):
    return {"method": method, "title": "Friday game", "candidates": "Tea\nCoffee\nCocoa", **values}


def bot_accepts(store, command):
    """Read a command as Discord would, and give it to the bot."""
    words = command.removeprefix("/election create ")
    parts = re.split(rf"(?:^| )({'|'.join(PARAMETERS)}):", words)
    assert parts[0] == "", command
    settings = dict(zip(parts[1::2], parts[2::2]))
    assert len(settings) == len(parts) // 2, command
    for name, value in settings.items():
        parameter = PARAMETERS[name]
        if parameter.type.name == "integer":
            settings[name] = int(value)
        elif parameter.type.name == "boolean":
            settings[name] = {"True": True, "False": False}[value]
        if parameter.min_value is not None:
            measured = settings[name] if parameter.type.name == "integer" else len(value)
            assert parameter.min_value <= measured <= parameter.max_value, command
    choices = {choice.name: choice.value for choice in bot.RULE_CHOICES}
    settings["rule_key"] = choices[settings.pop("rule")]
    settings.setdefault("candidates", None)
    return asyncio.run(services.create_election(
        store, guild_id=1, channel_id=2, creator_id=3, **settings
    ))


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "elections.db"))


def _later(days=2):
    return (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M")


@needs_node
def test_the_bot_accepts_a_command_for_the_whole_table(store):
    states = [
        state(advice["method"], max_grade=str(advice["max_grade"] or ""))
        for ids in DATA["table"].values() for advice in (DATA["advice"][i] for i in ids)
    ]

    for written, result in zip(states, build(states), strict=True):
        assert result["errors"] == [], written
        election = bot_accepts(store, result["command"])
        assert election.rule_key == written["method"]


@needs_node
def test_the_bot_accepts_every_setting_of_every_method(store):
    settings = {
        "kapproval": {"k": "2"}, "positional": {"points": "5 3;1"},
        "phragmen": {"k": "2"},
        "range": {"max_grade": "100"}, "majority_judgment": {"max_grade": "1"},
    }
    variants = [
        {"duration_minutes": "43200", "reminder_minutes": "43199", "public_ballots": True},
        {"manual_start": True, "dummy": True, "duration_minutes": "60"},
        {"start_at": _later()},
        {"open_submissions": True, "candidates": "", "max_suggestions": "100"},
        {"open_submissions": True, "candidates": "Tea", "manual_start": True,
         "start_at": _later()},  # both are hidden, so neither is written
        {"title": "Tea: which one? " + "x" * 134, "candidates": "A » B, 2nd\n２ €, O'Neil"},
    ]
    states = [
        state(method["key"], **{**settings.get(method["key"], {}), **variant})
        for method in DATA["methods"] for variant in variants
    ]

    for written, result in zip(states, build(states), strict=True):
        assert result["errors"] == [], written
        election = bot_accepts(store, result["command"])
        assert election.rule_key == written["method"]
        assert election.status == (
            "submitting" if written.get("open_submissions") else
            "draft" if written.get("manual_start") else
            "scheduled" if written.get("start_at") else "open"
        )


REFUSED = [
    ({"candidates": "Tea"}, "options_count"),
    ({"candidates": ",".join(f"o{i}" for i in range(26))}, "options_count"),
    ({"candidates": "Tea, tea"}, "option_twice"),
    ({"candidates": "STRASSE, straße"}, "option_twice"),
    ({"candidates": "Tea, T\u200bea"}, "option_twice"),
    ({"candidates": "Tea, \u200b"}, "option_unnamed"),
    ({"candidates": "Tea, 12"}, "option_numeric"),
    ({"candidates": "Tea, ١٢"}, "option_numeric"),
    ({"candidates": "Tea, a > b"}, "option_characters"),
    ({"candidates": "Tea, a\u037eb"}, "option_characters"),
    ({"candidates": "Tea, " + "x" * 61}, "option_long"),
    ({"method": "kapproval", "k": "3"}, "k_too_big"),
    ({"method": "kapproval", "candidates": "Tea", "k": "25", "open_submissions": True}, "number"),
    ({"method": "phragmen"}, "k_missing"),
    ({"method": "phragmen", "k": "3"}, "k_too_big"),
    ({"method": "positional"}, "points_missing"),
    ({"method": "positional", "points": "5,x"}, "points_whole"),
    ({"method": "positional", "points": ","}, "points_empty"),
    ({"method": "positional", "points": "4,3,2,1"}, "points_many"),
    ({"method": "positional", "points": "1,3"}, "points_order"),
    ({"method": "positional", "points": "3,-1"}, "points_order"),
    ({"method": "positional", "points": "1001"}, "points_big"),
    ({"method": "positional", "points": "1,1,1"}, "points_same"),
    ({"method": "range", "max_grade": "101"}, "number"),
    ({"duration_minutes": "0"}, "number"),
    ({"duration_minutes": "1.5"}, "number"),
    ({"duration_minutes": "5", "reminder_minutes": "5"}, "reminder_late"),
    ({"start_at": "2001-01-01T10:00"}, "start_past"),
    ({"start_at": "2099-02-30T10:00"}, "start_format"),
    ({"title": " "}, "title_missing"),
    ({"title": "x" * 151}, "title_long"),
    ({"title": "Vote k:2"}, "title_setting"),
]


@needs_node
def test_the_page_refuses_what_would_be_refused():
    results = build([state(**values) for values, _ in REFUSED])

    for (values, code), result in zip(REFUSED, results, strict=True):
        assert result["command"] is None, values
        assert code in [error["code"] for error in result["errors"]], (values, result)
        for error in result["errors"]:  # every value of the message is given
            if error["code"] in DATA["errors"]:
                wanted = re.findall(r"\{(\w+)\}", DATA["errors"][error["code"]]["en"])
                assert set(wanted) <= set(error["values"])


@needs_node
def test_a_hidden_field_is_ignored():
    """A field that the page no longer shows can't be corrected, so it mustn't block."""
    result = build([state(reminder_minutes="5", k="x", points="x", max_suggestions="x",
                          max_grade="x")])[0]

    assert result["errors"] == []
    assert result["command"].endswith("candidates:Tea, Coffee, Cocoa")


@needs_node
def test_typed_markup_stays_text_in_the_command(store):
    result = build([state(title="<img src=x>", candidates="<b, & \"q\"")])[0]

    assert bot_accepts(store, result["command"]).candidates == ["<b", '& "q"']
