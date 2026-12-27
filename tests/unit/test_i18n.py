import ast
import itertools
from pathlib import Path

import jinja2

import i18n
import web

ROOT = Path(i18n.__file__).parent
TREES = {name: ast.parse((ROOT / name).read_text(encoding="utf-8")) for name in ("access.py", "bot.py", "counting.py", "dates.py", "edit_poll.py", "new_poll.py", "result_facts.py", "services.py", "voting.py")}
# The texts of the web pages: t("...") and tn(count, "one", "many")
PAGE_TEXTS = {
    (page.name, text.value)
    for page in web.PAGES.glob("*.html")
    for call in web.load_pages().parse(page.read_text(encoding="utf-8")).find_all(jinja2.nodes.Call)
    for text in {"t": call.args[:1], "tn": call.args[1:3]}.get(getattr(call.node, "name", None), ())
}


def _texts(node):
    """Return the texts an expression can produce, with 7 in place of formatted values."""
    if isinstance(node, ast.Constant):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _texts(node.body) + _texts(node.orelse)
    if isinstance(node, ast.BinOp):
        return [a + b for a, b in itertools.product(_texts(node.left), _texts(node.right))]
    if isinstance(node, ast.JoinedStr):
        return ["".join(part.value if isinstance(part, ast.Constant) else "7" for part in node.values)]
    if isinstance(node, ast.Call):  # such as ", ".join(names)
        return ["7"]
    return []


def _arguments(function, position):
    for name, tree in TREES.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and len(node.args) > position:
                if getattr(node.func, "id", getattr(node.func, "attr", None)) == function:
                    for text in _texts(node.args[position]):
                        yield f"{name}:{node.lineno}", text


def test_every_message_has_a_french_translation():
    missing = {where: text for where, text in _arguments("_t", 1) if text not in i18n._FR}

    assert missing == {}
    assert PAGE_TEXTS
    assert {(page, text) for page, text in PAGE_TEXTS if text not in i18n._FR} == set()


def test_every_validation_error_has_a_french_translation():
    fallback = i18n.ballot_error(ValueError("not a known message"), "fr")
    errors = list(_arguments("BallotError", 0))

    assert len(errors) > 30
    assert {
        where: text for where, text in errors
        if i18n.ballot_error(ValueError(text), "fr") == fallback
    } == {}


def test_translations_keep_the_placeholders_and_are_all_used():
    used = {
        node.value for tree in TREES.values() for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
    } | {text for _, text in _arguments("_t", 1)} | {text for _, text in PAGE_TEXTS}

    for english, french in i18n._FR.items():
        assert sorted(_placeholders(english)) == sorted(_placeholders(french)), english
        assert english in used, english


def _placeholders(text):
    return [part.split("}")[0] for part in text.split("{")[1:]]
