"""`/privacy export` gives everything that `/privacy erase` would remove (issue #175)."""

import json

import services
from store import Election, OptionSubmission, Store

ME, HOLDER, GIVER, OTHER = "111111", "222222", "333333", "444444"


def _poll(poll_id=1, **kwargs):
    values = dict(
        id=poll_id, guild_id=1, channel_id=2, creator_id=int(OTHER), title="Outing",
        rule_key="plurality", ballot_kind="single", candidates=["Alpha", "Beta", "Gamma"],
    )
    return Election(**(values | kwargs))


def _export(tmp_path, *polls):
    store = Store(str(tmp_path / "db"))
    store.elections = {poll.id: poll for poll in polls}
    return services.member_data(store, ME)["polls"]


def test_every_field_that_can_hold_an_id_shows_up(tmp_path):
    mine = OptionSubmission(1, "Alpha", "mine", ME, OTHER, "approved")
    reviewed = OptionSubmission(2, "Beta", "theirs", OTHER, ME, "approved")
    waiting = OptionSubmission(3, "Delta", "waiting", ME)
    poll = _poll(
        creator_id=int(ME),
        dummy=True,
        ballots={ME: "Alpha", OTHER: "Beta"},
        ballot_order=[OTHER, f'["effective-ballot", "{ME}", 0]', GIVER],
        procurations={ME: HOLDER, GIVER: ME},
        proxy_ballots={HOLDER: {ME: "Gamma"}, ME: {GIVER: "Beta"}},
        proxy_revocations={ME: 1, OTHER: 2},
        proxy_declines={ME: [OTHER], OTHER: [ME]},
        option_submitters={"Alpha": ME, "Beta": OTHER},
        candidate_users={"Gamma": ME},
        pending_options=[waiting],
        option_submissions=[mine, reviewed, waiting],
    )

    (data,) = _export(tmp_path, poll)

    assert data == {
        "server_id": "1",
        "poll": 1,
        "title": "Outing",
        "status": "open",
        "ballot": "Alpha",
        "published_ballot_numbers": [2],
        "gave_a_proxy": True,
        "proxy_holder": HOLDER,
        "ballot_cast_by_proxy": "Gamma",
        "proxies_received": 1,
        "ballots_cast_for_others": ["Beta"],
        "proxies_declined": 1,
        "your_proxy_declined": 1,
        "proxy_revocations": 1,
        "suggestions": [
            {"option": "Alpha", "description": "mine", "status": "approved"},
            {"option": "Delta", "description": "waiting", "status": "pending"},
        ],
        "suggestions_reviewed": 1,
        "options_credited_to_you": ["Gamma", "Alpha"],
        "created_this_poll": True,
    }
    text = json.dumps(data)
    assert HOLDER in text
    assert GIVER not in text and OTHER not in text


def test_each_trace_on_its_own_lists_the_poll(tmp_path):
    """A field must not show up only because another one already listed the poll."""
    traces = [
        ({"creator_id": int(ME)}, "created_this_poll"),
        ({"ballots": {ME: "Alpha"}}, "ballot"),
        ({"ballot_order": [ME]}, "published_ballot_numbers"),
        ({"procurations": {ME: HOLDER}}, "proxy_holder"),
        ({"procurations": {GIVER: ME}}, "proxies_received"),
        ({"proxy_ballots": {ME: {GIVER: "Beta"}}}, "ballots_cast_for_others"),
        ({"proxy_revocations": {ME: 1}}, "proxy_revocations"),
        ({"proxy_declines": {ME: []}}, "proxies_declined"),
        ({"proxy_declines": {OTHER: [ME]}}, "your_proxy_declined"),
        ({"option_submitters": {"Alpha": ME}}, "options_credited_to_you"),
        ({"candidate_users": {"Alpha": ME}}, "options_credited_to_you"),
        ({"option_submissions": [OptionSubmission(1, "Alpha", "", ME)]}, "suggestions"),
        ({"option_submissions": [OptionSubmission(1, "Alpha", "", OTHER, ME)]},
         "suggestions_reviewed"),
    ]
    polls = [_poll(number, **fields) for number, (fields, _) in enumerate(traces, 1)]

    exported = _export(tmp_path, *polls)

    assert [data["poll"] for data in exported] == list(range(1, len(traces) + 1))
    for data, (_, key) in zip(exported, traces):
        assert data.get(key) is not None, key
    text = json.dumps(exported)
    assert GIVER not in text and OTHER not in text


def test_nothing_about_a_poll_that_does_not_involve_them(tmp_path):
    poll = _poll(
        ballots={OTHER: "Beta"}, procurations={GIVER: HOLDER},
        proxy_ballots={HOLDER: {GIVER: "Alpha"}}, proxy_declines={OTHER: [GIVER]},
    )

    assert _export(tmp_path, poll) == []


def test_a_holder_who_erased_their_data_is_only_an_alias(tmp_path):
    alias = services.ERASED_PREFIX + "0123456789abcdef"

    (data,) = _export(tmp_path, _poll(status="closed", procurations={ME: alias}))

    assert data["proxy_holder"] == alias
