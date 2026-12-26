"""Write site/data.js, what the static guide knows about DOVE, from voting.py and i18n.py.

    python3 scripts/site_data.py

tests/unit/test_site.py fails when the committed file is out of date, and checks the limits
below against what the bot accepts.
"""
import itertools
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import i18n  # noqa: E402
import voting as v  # noqa: E402

OUTPUT = ROOT / "site" / "data.js"

# What Discord and the bot accept in `/election create`
LIMITS = {
    "title_length": 150,
    "options": [2, 25],
    "option_length": 60,
    "forbidden_characters": "".join(sorted(v.SETTING_FORBIDDEN_CHARS)),
    "points_max": 1000,
    "k": [1, 24],
    "max_grade": [1, 100],
    "default_max_grade": 10,
    "duration_minutes": [1, 60 * 24 * 30],
    "reminder_minutes": [1, 60 * 24 * 30],
    "max_suggestions": [1, 100],
    "default_max_suggestions": 5,
    "message_length": 2000,  # a longer text can't be pasted in Discord without Nitro
}

# The settings of the command that the builder can write, in the command's order. `eligible_role`,
# `time_zone` and `more_settings` are left out: a role can only be picked in Discord, and dates and
# further settings are typed in a form.
SETTINGS = ("title", "rule", "candidates", "open_submissions", "k", "points", "max_grade",
            "duration_minutes", "public_ballots", "dummy", "start_at", "manual_start",
            "max_suggestions", "reminder_minutes")

# The bot's refusals that the builder repeats: code -> (English message, values in it)
_ERRORS = {
    "options_count": ("Give between 2 and 25 options, separated by commas.", ()),
    "option_unnamed": ("An option has no name.", ()),
    "option_long": ("“{name}…” is too long (max 60 characters).", ("name",)),
    "option_numeric": ("“{name}”: option names can't be purely numeric (numbers are used as "
                       "shortcuts when voting).", ("name",)),
    "option_characters": ("“{name}” contains a character used for ranking ({characters}). Options "
                          "can't contain `> = ~ : ; ,`.", ("name", "characters")),
    "option_twice": ("**{name}** is listed twice.", ("name",)),
    "k_too_big": ("`k` must be smaller than the number of options ({count}).", ("count",)),
    "k_missing": ("This method needs `k`, the number of winners.", ()),
    "points_missing": ("This method needs `points`, like `5,3,1`.", ()),
    "points_whole": ("Points must be whole numbers, like `5,3,1`.", ()),
    "points_empty": ("Give at least one number, like `5,3,1`.", ()),
    "points_many": ("There are more point values than options.", ()),
    "points_order": ("Points can't be negative or go up from one rank to the next. Example: "
                     "`5,3,1`.", ()),
    "points_big": ("Points can't be more than 1000.", ()),
    "points_same": ("With {count} options, the points `{points}` give every option the same "
                    "score, whatever people vote. Use points that differ, such as `5,3,1`.",
                    ("count", "points")),
    "reminder_late": ("The reminder must come after voting opens and before it closes.", ()),
    "start_past": ("The start time must be in the future.", ()),
    "start_format": ("Write the start time like `2026-12-25T18:00+00:00`.", ()),
}


def _plain(text: str) -> str:
    return text.replace("**", "").replace("`", "")


def _error(english: str, names: tuple[str, ...]) -> dict[str, str]:
    # Numbers stand for the values, because some translations expect digits.
    markers = {name: f"90009{i}" for i, name in enumerate(names)}
    french = i18n.ballot_error(ValueError(english.format(**markers)), "fr")
    for name, marker in markers.items():
        french = french.replace(marker, "{" + name + "}")
    return {"en": _plain(english), "fr": _plain(french)}


def _method(spec: v.RuleSpec) -> dict:
    return {
        "key": spec.key,
        "choice": v.rule_choice_name(spec),
        "ballot": spec.ballot,
        "needs": list(spec.needs),
        "wikipedia": spec.wikipedia_url,
        "en": {"name": spec.label, "blurb": _plain(spec.blurb)},
        "fr": {"name": spec.label_fr, "blurb": _plain(spec.blurb_fr)},
    }


def site_data() -> dict:
    questions = [
        {"key": key, "en": question, "fr": question_fr,
         "answers": [{"value": value, "en": en, "fr": fr} for value, en, fr in answers]}
        for key, question, question_fr, answers in v.QUESTIONS
    ]
    advice, table = {}, {}
    names = {id(value): name for name, value in v._ADVICE.items()}
    values = [[answer["value"] for answer in question["answers"]] for question in questions]
    for answers in itertools.product(*values):
        suggestions = v.suggest_methods(*answers)
        table["|".join(answers)] = [names[id(item)] for item in suggestions]
        for item in suggestions:
            advice[names[id(item)]] = {
                "method": item.rule_key,
                "max_grade": item.max_grade,
                "en": {"reason": item.reason, "drawback": item.drawback},
                "fr": {"reason": item.reason_fr, "drawback": item.drawback_fr},
            }
    return {
        "questions": questions,
        "table": table,
        "advice": advice,
        "methods": [_method(spec) for spec in v.RULES.values()],
        "settings": list(SETTINGS),
        "limits": LIMITS,
        "errors": {code: _error(*error) for code, error in _ERRORS.items()},
    }


def data_js() -> str:
    data = json.dumps(site_data(), ensure_ascii=False, indent=1)
    return ("// Generated by scripts/site_data.py from voting.py and i18n.py. Do not edit.\n"
            f"const DOVE_DATA = {data};\n"
            'if (typeof module !== "undefined") module.exports = DOVE_DATA;\n')


if __name__ == "__main__":
    OUTPUT.write_text(data_js(), encoding="utf-8")
