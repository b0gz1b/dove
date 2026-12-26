"""`fuzz.py` must fail when a method gives a wrong result (issue #205)."""

import dataclasses
import itertools

import pytest

import fuzz
import voting as v


@pytest.fixture(autouse=True)
def _keep_random_state():
    state = fuzz.random.getstate()
    yield
    fuzz.random.setstate(state)


def _run(monkeypatch, change):
    evaluate = v.evaluate
    monkeypatch.setattr(v, "evaluate", lambda *args: change(evaluate(*args), args))
    return fuzz.main(trials=1, typed_trials=1)


def test_correct_counts_pass(capsys):
    assert fuzz.main(trials=2, typed_trials=1) == 0
    assert "methods with problems: []" in capsys.readouterr().out


def test_every_rules_version_is_counted_twice(monkeypatch):
    seen = []
    _run(monkeypatch, lambda outcome, args: seen.append((args[0], args[-1])) or outcome)
    versions = range(v.CURRENT_RULES + 1)
    assert sorted(seen) == sorted([*itertools.product(v.RULES, versions)] * 2)


@pytest.mark.parametrize("change", [
    {"error": "broken"},
    {"winners": []},
    {"winners": ["not an option"]},
    {"winners": ["A", "A"]},
    {"order": []},
    {"order": [["A"]]},
    {"order": [["A", "B", "C", "D", "E", "F", "A"]]},
])
def test_wrong_results_fail(monkeypatch, capsys, change):
    assert _run(monkeypatch, lambda outcome, args: dataclasses.replace(outcome, **change)) == 1
    out = capsys.readouterr().out
    # With several winners, it is right to have none for sure, when they are all tied.
    wrong = set(v.RULES) - ({"phragmen"} if change == {"winners": []} else set())
    assert all(key in out for key in wrong)


def test_an_error_in_one_old_version_fails(monkeypatch, capsys):
    def change(outcome, args):
        broken = args[0] == "irv" and args[-1] == 0
        return dataclasses.replace(outcome, error="broken") if broken else outcome

    assert _run(monkeypatch, change) == 1
    assert "irv (rules version 0): broken" in capsys.readouterr().out


def test_two_different_counts_fail(monkeypatch, capsys):
    calls = itertools.count()
    assert _run(monkeypatch, lambda outcome, args: dataclasses.replace(
        outcome, ranking_note=str(next(calls)))) == 1
    assert "counting twice gave two results" in capsys.readouterr().out
