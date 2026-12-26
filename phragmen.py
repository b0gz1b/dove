"""Phragmén's sequential method, which fills several seats fairly from approval ballots (#219).

Each seat costs 1, shared by everyone who approved the option that gets it, so that they all carry
the same total. Each seat goes to the option whose supporters would then carry the least. See
https://arxiv.org/abs/1611.08826.

Ties are not settled: `fill_seats` follows every way of settling them, and tells the options
elected in all of them from those that are only elected in some.
"""
import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from fractions import Fraction

# Limit of the search, in additions: about two seconds. Beyond it, the draw settles the ties.
MAX_SEARCH_WORK = 3_000_000


@dataclass
class Tie:
    options: list[str]
    seats: int
    any_of_them: bool = True  # False: some choices of `seats` options are not possible


@dataclass
class Seats:
    """Who gets the seats. Lists of options are in the poll's order."""

    count: int                # seats to fill
    elected: list[str]        # elected however ties are settled
    tied: list[str]           # elected or not, depending on how ties are settled
    drawn: list[str]          # those of `tied` that the draw elects
    empty: int = 0            # seats left, as nobody approved another option
    # `tied`, split in ties that don't depend on each other
    ties: list[Tie] = field(default_factory=list)
    unchecked: bool = False   # too many ties to follow: the draw settled them all


@dataclass
class Seat:
    """How one seat was filled, with ties settled by the draw."""

    # What each supporter of an option would carry with this seat, for the options left
    totals: dict[str, Fraction]
    elected: str
    drawn: bool  # other options had the same total


@dataclass(frozen=True)
class _State:
    """Seats filled so far. Options approved on the same ballots are interchangeable, so only
    how many of each class are elected matters."""

    elected: tuple[int, ...]       # for each class of options
    totals: tuple[Fraction, ...]   # different totals carried by voters, lowest first
    carried: tuple[int, ...]       # for each group of identical ballots, an index of `totals`


class _Count:
    def __init__(self, ballots: Iterable[Iterable[str]], candidates: list[str]):
        groups = Counter(frozenset(ballot) & set(candidates) for ballot in ballots)
        self.voters = list(groups.values())
        supporters: dict[tuple[int, ...], list[str]] = {}
        for option in candidates:
            approved = tuple(i for i, group in enumerate(groups) if option in group)
            if approved:
                supporters.setdefault(approved, []).append(option)
        self.classes = list(supporters.values())
        self.supporters = list(supporters)
        self.sizes = [sum(self.voters[i] for i in groups) for groups in supporters]
        # Finding the totals of one state: exact fractions cost as much as many additions.
        self.work = sum(50 + len(groups) for groups in supporters)
        self.start = _State((0,) * len(supporters), (Fraction(0),), (0,) * len(groups))

    def totals(self, state: _State) -> dict[int, Fraction]:
        """What each supporter of the options left would carry with one more seat, by class."""
        result = {}
        for number, groups in enumerate(self.supporters):
            if state.elected[number] == len(self.classes[number]):
                continue
            voters = [0] * len(state.totals)
            for i in groups:
                voters[state.carried[i]] += self.voters[i]
            carried = sum(n * total for n, total in zip(voters, state.totals) if n)
            result[number] = (1 + carried) / Fraction(self.sizes[number])
        return result

    def elect(self, state: _State, number: int, total: Fraction) -> _State:
        # The lowest total never goes down from one seat to the next.
        totals = state.totals if state.totals[-1] == total else (*state.totals, total)
        carried = list(state.carried)
        for i in self.supporters[number]:
            carried[i] = len(totals) - 1
        elected = list(state.elected)
        elected[number] += 1
        return _State(tuple(elected), totals, tuple(carried))


def _fill_by_draw(count: _Count, seats: int, order: list[str]) -> list[Seat]:
    place = {option: i for i, option in enumerate(order)}
    left = [sorted(options, key=place.__getitem__) for options in count.classes]
    state, filled = count.start, []
    for _ in range(min(seats, sum(map(len, left)))):
        totals = count.totals(state)
        lowest = min(totals.values())
        tied = [number for number, total in totals.items() if total == lowest]
        chosen = min(tied, key=lambda number: place[left[number][0]])
        shown = {option: total for number, total in totals.items() for option in left[number]}
        filled.append(Seat(shown, left[chosen].pop(0), sum(x == lowest for x in shown.values()) > 1))
        state = count.elect(state, chosen, lowest)
    return filled


def fill_by_draw(ballots, candidates: list[str], seats: int, order: list[str]) -> list[Seat]:
    """Fill the seats one by one. A tie goes to the option that comes first in `order`."""
    return _fill_by_draw(_Count(ballots, candidates), seats, order)


def _every_way(count: _Count, seats: int) -> set[tuple[int, ...]] | None:
    """How many options of each class can be elected, or None if there is too much to follow."""
    states, work = {count.start}, 0
    for _ in range(seats):
        work += len(states) * count.work
        if work > MAX_SEARCH_WORK:
            return None
        following = set()
        for state in states:
            totals = count.totals(state)
            lowest = min(totals.values())
            following.update(count.elect(state, number, lowest)
                             for number, total in totals.items() if total == lowest)
        states = following
    return {state.elected for state in states}


def fill_seats(ballots, candidates: list[str], seats: int, order: list[str]) -> Seats:
    """Return who is elected, with the ties that change it."""
    count = _Count(ballots, candidates)
    by_draw = _fill_by_draw(count, seats, order)
    winners = {seat.elected for seat in by_draw}
    result = Seats(seats, [c for c in candidates if c in winners], [], [], seats - len(by_draw))
    if not any(seat.drawn for seat in by_draw):
        return result
    ways = _every_way(count, len(by_draw))
    if ways is None:
        result.unchecked = True
        return result
    always, varying = set(), []
    for number, elected in enumerate(zip(*ways)):
        options = count.classes[number]
        if min(elected) == len(options):
            always.update(options)
        elif min(elected) == max(elected) > 0:
            result.ties.append(Tie(options, elected[0]))
        elif max(elected):
            varying.append(number)
    if varying:
        options = [c for c in candidates if any(c in count.classes[n] for n in varying)]
        seats_left = sum(next(iter(ways))[n] for n in varying)
        possible = sum(math.prod(math.comb(len(count.classes[n]), way[n]) for n in varying)
                       for way in ways)
        result.ties.append(
            Tie(options, seats_left, possible == math.comb(len(options), seats_left)))
    result.elected = [c for c in candidates if c in always]
    result.tied = [c for c in candidates if any(c in tie.options for tie in result.ties)]
    result.drawn = [c for c in result.tied if c in winners]
    return result
