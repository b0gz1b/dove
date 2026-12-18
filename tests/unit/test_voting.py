import pytest

import voting


def test_parse_ranking_accepts_ties_and_implicitly_ranks_omitted_candidates():
    assert voting.parse_ranking("1 = Beta", ["Alpha", "Beta", "Gamma"]) == [
        ["Alpha", "Beta"],
        ["Gamma"],
    ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "ranking is empty"),
        ("Alpha > Alpha", "appears twice"),
        ("Unknown", "Unknown candidate"),
    ],
)
def test_parse_ranking_rejects_invalid_ballots(text, message):
    with pytest.raises(voting.BallotError, match=message):
        voting.parse_ranking(text, ["Alpha", "Beta"])


def test_parse_grades_requires_every_candidate_and_enforces_bounds():
    with pytest.raises(voting.BallotError, match="grade every candidate"):
        voting.parse_grades("Alpha: 3", ["Alpha", "Beta"], 5)
    with pytest.raises(voting.BallotError, match="between 0 and 5"):
        voting.parse_grades("Alpha: 6, Beta: 2", ["Alpha", "Beta"], 5)


def test_evaluate_returns_explicit_error_when_no_ballots_were_cast():
    result = voting.evaluate("plurality", "single", [], ["Alpha", "Beta"])

    assert result.winners == []
    assert result.error == "No ballots were cast."
